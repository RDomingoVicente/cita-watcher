"""`vigilar`: el bucle de vigilancia (paso 1c), con coordinador y trabajadores (fase 3b).

- Comprueba que el esquema es el que espera la imagen (si no, termina con error).
- Escucha `LISTEN cita_busquedas`: altas, activaciones, pausas, horarios y parámetros se
  aplican en caliente, sin reiniciar.
- **Coordinador** (este hilo, `Coordinador`): decide. En cada vuelta: si el breaker está
  abierto, no toca ICP. Si no, el planificador elige qué búsqueda activa (dentro de su
  ventana de `busqueda_horario`) toca según la franja horaria de la tabla `parametro`, y
  manda la orden a su trabajador. Nunca ejecuta consultas ni toca un `EstadoBusqueda`.
- **Trabajadores** (trabajador.py, fase 3b): un hilo por búsqueda activa, con su conexión,
  su estado y su navegador; ejecuta `recorrido.ejecutar` y publica un resumen. Otro para
  los reconocimientos. Como mucho `motor.concurrencia_max` órdenes en curso a la vez
  (0031, fase 3c; por defecto 1: una a una), sin contar la reserva que espera a la
  persona. La base pone la última barrera (icp/intervalo.py). Una excepción en un trabajador deja su búsqueda en
  pausa hasta el próximo aviso, sin reintentos; las demás siguen.
- Tras HAY_CITA, esa búsqueda deja de consultarse y su sesión se queda abierta para la
  persona (aviso y noVNC: paso 1d). Salvo en modo `detectar` (0029, fase 3d): avisa, cierra
  el navegador y sigue vigilándose (recorrido.py). Agotado `reserva.relevo_max_s` (0014),
  el coordinador pide al trabajador que la libere.
- Reconocimientos de perfiles pedidos desde el CMS o la CLI (fase 2f-3, 0027): con el
  breaker cerrado y sin ninguna sesión en manos de la persona (su navegador saldría en la
  misma pantalla de Xvfb que ve por noVNC), la petición pendiente más antigua pasa por
  delante de la siguiente consulta en cuanto lo permiten el suelo global y
  `sesion.nueva_min_s`. Mientras espera, solo consultan las búsquedas con su sesión
  abierta (no abren navegador). Al arrancar, la que quedó en curso pasa a fallo.
- Reserva (fase 3a, 0028, `reserva.vigilar_durante`): corre en el trabajador de su
  búsqueda, con la `Pantalla` (una a la vez). Mientras dura: su sesión no se cierra, libera
  ni borra; solo consultan las búsquedas con su navegador abierto (ninguna ventana nueva
  tapa el CAPTCHA en Xvfb) y no se atienden reconocimientos. Un segundo HAY_CITA no
  reserva: avisa (recorrido.py). Con `reserva.vigilar_durante` apagado, la reserva ocupa
  el turno y nada más se consulta hasta que termina, como antes de la 0028.
- Log de espera: una línea INFO cuando cambia el motivo por el que no se consulta
  (franja, suelo global, navegador nuevo, breaker, reconocimiento, reserva en curso).
- Supervisión (fase 3b-2, 0030): un fallo no previsto, un hilo muerto o una consulta que
  pasa de `motor.consulta_max_s` (salvo la reserva, con sus plazos) dejan la búsqueda en
  pausa hasta el próximo aviso y avisan «Fallo interno · X», deduplicado (problemas.py,
  `trabajador:<id>`); al volver a consultar bien, «Búsqueda de nuevo en marcha». Del hilo
  colgado se descarta lo que devuelva. Con `motor.navegadores_max` abiertos, antes de abrir
  otro se cierra el que lleva más tiempo sin usarse (nunca el de la persona).
- Parada (SIGTERM de supervisord): se pide `parar` a todos los trabajadores (cada uno
  cierra su sesión) y se les espera hasta `PARADA_S`. La sesión que está reservando no se
  corta: muere con el proceso.
- Motores (0032, fase 4a): cada `vigilar` es un motor (`CITA_MOTOR`, dado de alta en la
  tabla `motor`; si no, no arranca). Solo vigila las búsquedas y atiende los
  reconocimientos asignados a él, y su suelo, sesión nueva, concurrencia y breaker son los
  suyos (icp/intervalo.py, breaker.py). Registra su arranque y su versión y late en cada
  vuelta del coordinador. Una búsqueda reasignada a otro motor se cierra aquí como una
  pausa.
"""

from __future__ import annotations

import logging
import os
import queue
import signal
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg

from cita_watcher import __version__, avisos, breaker, config, db, logs, motores, planificador, problemas, reconocer, recorrido
from cita_watcher.datos import CANAL_BUSQUEDAS, busquedas, consultas, justificantes, parametros, reconocimientos
from cita_watcher.datos.parametros import Parametros
from cita_watcher.icp import intervalo
from cita_watcher.icp import sesion as sesion_icp
from cita_watcher.tiempo import MADRID, local
from cita_watcher.trabajador import CERRAR, CONSULTAR, LIBERAR, RECONOCER, TOCAN_ICP, Hecho, Pantalla, Trabajador

log = logging.getLogger(__name__)

# Espera máxima sin hacer nada (y latido de la conexión mientras no llegan avisos).
LATIDO_S = 60.0
PURGA_LOGS_S = 3600.0  # el NAS purga log_motor como mucho cada hora (4c, 0034; 4e)
# Tras una consulta se vuelve a planificar enseguida.
TRAS_CONSULTA_S = 1.0
# La espera se trocea: la parada y los resultados de los trabajadores se ven en ≤ 1 s.
TROZO_S = 1.0
# Plazo para que los trabajadores cierren sus sesiones al parar. Menor que el
# `stopwaitsecs` de docker/supervisord.conf (30 s; lo comprueba un test).
PARADA_S = 20.0
# Busqueda_id del trabajador de reconocimientos.
RECONOCER_ID = 0

Ejecutor = Callable[[psycopg.Connection, recorrido.Objetivo, recorrido.EstadoBusqueda, Parametros], Any]
Reconocedor = Callable[[psycopg.Connection, reconocimientos.Reconocimiento, Parametros], Any]


@dataclass(frozen=True)
class Motivo:
    """Por qué no se consulta ahora. `clave`: solo se escribe cuando cambia."""

    clave: str
    texto: str


def _hora(instante: datetime) -> str:
    return instante.astimezone(MADRID).strftime("%H:%M:%S")


def describir_plan(conn: psycopg.Connection, motor: str | None = None) -> str:
    activas = [b for b in busquedas.listar(conn) if b.activa and (motor is None or b.motor == motor)]
    n = reconocimientos.en_cola(conn, motor)
    cola = f"; {n} reconocimiento(s) en cola" if n else ""
    if not activas:
        return "ninguna búsqueda activa" + cola
    partes = []
    for b in activas:
        if b.vigente:
            partes.append(f"{b.nombre} ({b.vigente.ventana()})")
        else:
            partes.append(f"{b.nombre} (sin horario vigente; programado desde {local(b.programado_desde)})")
    return f"{len(activas)} activa(s): " + "; ".join(partes) + " (ritmo: frecuencia.franjas)" + cola


def _headless() -> bool:
    return os.environ.get("CITA_HEADLESS", "").strip().lower() in ("1", "true", "si", "sí")




def gancho_reserva(
    pantalla: Pantalla,
    objetivo: recorrido.Objetivo,
    estado: recorrido.EstadoBusqueda,
    params: Parametros,
    conn: psycopg.Connection,
    notificar: recorrido.Notificar,
) -> recorrido.EnSegundoPlano | None:
    """El `en_segundo_plano` de recorrido.ejecutar: la reserva toma la pantalla y corre en el
    hilo del trabajador, que el coordinador deja de contar como consulta en curso. Con
    `reserva.vigilar_durante` apagado, None: la reserva ocupa el turno (antes de la 0028)."""
    if not params.reserva_vigilar_durante:
        return None

    def en_segundo_plano(tarea: recorrido.TareaReserva) -> bool:
        return pantalla.reservar(objetivo, estado, tarea, conn, notificar)

    return en_segundo_plano


class Coordinador:
    """Decide qué búsqueda consulta y cuándo, y se lo manda a su trabajador (fase 3b).

    Solo lee de cada trabajador su `Resumen`; lo suyo: qué búsquedas están en pausa hasta el
    próximo aviso, desde cuándo está cada sesión en manos de la persona y cuándo se mandó
    cada consulta."""

    def __init__(
        self,
        conn: psycopg.Connection,
        ejecutor: Ejecutor,
        *,
        notificar_de: Callable[[psycopg.Connection], recorrido.Notificar] = avisos.con_registro,
        reconocedor: Reconocedor | None = None,
        pantalla: Pantalla | None = None,
        conectar: Callable[[], psycopg.Connection] = db.conectar,
        motor: str | None = None,
    ) -> None:
        self.conn = conn
        self.motor = motor if motor is not None else config.motor()  # 0032
        self.ejecutor = ejecutor
        self.notificar_de = notificar_de
        self.reconocedor = reconocedor
        self.pantalla = pantalla or Pantalla()
        self.conectar = conectar
        self.resultados: queue.Queue[Hecho] = queue.Queue()
        self.trabajadores: dict[int, Trabajador] = {}
        self.reconocer: Trabajador | None = None
        self.pausadas: set[int] = set()
        self.en_manos_desde: dict[int, datetime] = {}
        self._despachado: dict[int, datetime] = {}
        self._parando: list[Trabajador] = []
        self._espera_s: float | None = None
        # Supervisión (3b-2): búsquedas sin trabajador hasta el próximo aviso (hilo muerto o
        # colgado), trabajadores colgados que se abandonan, la última consulta de cada
        # búsqueda al mandarle la orden, y avisos y resoluciones pendientes de enviar.
        self.caidas: dict[int, str] = {}
        self._abandonados: list[Trabajador] = []
        self._consulta_previa: dict[int, int] = {}
        self._fallos: list[tuple[int, str, str]] = []
        self._en_marcha: dict[int, str] = {}
        # Consultas solapadas (3c): la última orden que toca ICP y la última que abre
        # navegador. Mientras haya algo en curso cuentan como su recorrido, que el
        # trabajador quizá aún no ha registrado en icp_recorrido.
        self._ultimo_envio: datetime | None = None
        self._ultima_nueva_envio: datetime | None = None
        # Motor parado (4b): última revisión de los otros motores (monotónico).
        self._revision_motores: float | None = None
        self._purga_logs: float | None = None
        # Justificantes (4d, 0035): qué hacer con la copia local tras subirlo (falla al
        # arrancar si CITA_JUSTIFICANTE_LOCAL no es válida) y los que no tienen carpeta (no
        # se reintentan hasta reiniciar: solo se avisa).
        self.copia_justificantes = justificantes.copia_local()
        self._sin_carpeta: set[int] = set()

    # --- resultados ------------------------------------------------------------------

    def hay_resultados(self) -> bool:
        return not self.resultados.empty()

    def atender(self) -> None:
        """Lee los resultados de los trabajadores."""
        while True:
            try:
                h = self.resultados.get_nowait()
            except queue.Empty:
                return
            t = self.reconocer if h.busqueda_id == RECONOCER_ID else self.trabajadores.get(h.busqueda_id)
            if t is None or t.serie != h.serie:
                log.info("resultado de un trabajador abandonado o terminado (%s): se descarta", h.orden)
                continue
            if h.restante_s is not None:  # IntervaloNoCumplido: se espera lo que falta
                self._espera_s = max(h.restante_s, 1.0)
            elif h.pausar and h.busqueda_id in self.trabajadores:
                self.pausadas.add(h.busqueda_id)
            if h.no_previsto:
                self._fallos.append((
                    h.busqueda_id, t.nombre,
                    f"Fallo no previsto ({type(h.error).__name__}). En pausa hasta el próximo cambio, sin reintentos.",
                ))
            elif h.error is None and h.orden in TOCAN_ICP:
                self._en_marcha[h.busqueda_id] = t.nombre

    def avisado(self) -> None:
        """Llegó un aviso de cita_busquedas: las búsquedas en pausa se reintentan (también
        las que se quedaron sin trabajador: se crea uno nuevo)."""
        self.pausadas.clear()
        self.caidas.clear()

    def _reservando(self) -> int | None:
        en_curso = self.pantalla.en_curso()
        return en_curso[0] if en_curso else None

    def _ocupados(self) -> list[str]:
        """Órdenes en curso, sin contar la reserva que espera a la persona."""
        reservando = self._reservando()
        trabajadores = [t for bid, t in self.trabajadores.items() if bid != reservando]
        if self.reconocer is not None:
            trabajadores.append(self.reconocer)
        return [o for o in (t.ocupado for t in trabajadores) if o is not None]

    def asentar(self, timeout: float = 10.0) -> None:
        """Espera a que terminen las órdenes en curso (salvo una reserva) y lee sus
        resultados. Para los tests."""
        limite = time.monotonic() + timeout
        while self._ocupados():
            if time.monotonic() > limite:
                raise TimeoutError(f"órdenes sin terminar: {self._ocupados()}")
            time.sleep(0.01)
        self.atender()

    # --- supervisión (3b-2) ----------------------------------------------------------

    def _supervisar(self, params: Parametros, reservando: int | None) -> None:
        """Hilos muertos y consultas colgadas: la búsqueda se queda sin trabajador hasta el
        próximo aviso. Al colgado se le pide parar (cerrará su sesión si vuelve) y lo que
        devuelva se descarta."""
        ahora = time.monotonic()
        for bid, t in list(self.trabajadores.items()):
            if not t.vivo():
                self._caida(bid, t, "El hilo de la búsqueda terminó sin avisar. En pausa hasta el próximo cambio.")
            elif bid != reservando and self._colgado(t, params, ahora):
                self._abandonar(t)
                self._caida(bid, t, self._texto_colgado(params))
        r = self.reconocer
        if r is not None:
            if not r.vivo():
                self.reconocer = None
                self._fallos.append((RECONOCER_ID, r.nombre, "El hilo de los reconocimientos terminó sin avisar."))
            elif self._colgado(r, params, ahora):
                self._abandonar(r)
                self.reconocer = None
                self._fallos.append((RECONOCER_ID, r.nombre, self._texto_colgado(params)))
        self._abandonados = [t for t in self._abandonados if t.vivo()]

    def _colgado(self, t: Trabajador, params: Parametros, ahora: float) -> bool:
        desde = t.ocupado_desde
        if t.ocupado not in TOCAN_ICP or desde is None or ahora - desde <= params.motor_consulta_max_s:
            return False
        if t.ocupado == CONSULTAR:
            # Con `reserva.vigilar_durante` apagado, la reserva va dentro de la consulta: tras
            # un HAY_CITA registrado, la mandan sus propios plazos (CAPTCHA, persona).
            fila = self.conn.execute(
                "SELECT 1 FROM consulta WHERE busqueda_id = %s AND id > %s AND estado = 'HAY_CITA' LIMIT 1",
                (t.busqueda_id, self._consulta_previa.get(t.busqueda_id, 0)),
            ).fetchone()
            if fila is not None:
                return False
        return True

    def _texto_colgado(self, params: Parametros) -> str:
        return (
            f"La consulta lleva más de {params.motor_consulta_max_s:g} s sin terminar: la abandono "
            "(lo que devuelva se descarta). En pausa hasta el próximo cambio."
        )

    def _abandonar(self, t: Trabajador) -> None:
        log.error("%s: %s colgada; abandono el trabajador", t.nombre, t.ocupado)
        t.parar()  # si vuelve, cierra su sesión y termina
        self._abandonados.append(t)

    def _caida(self, bid: int, t: Trabajador, texto: str) -> None:
        if not t.vivo():
            log.error("%s: el hilo terminó sin avisar; en pausa hasta el próximo cambio", t.nombre)
        del self.trabajadores[bid]
        self.caidas[bid] = t.nombre
        self.pausadas.discard(bid)
        self.en_manos_desde.pop(bid, None)
        self._fallos.append((bid, t.nombre, texto))

    def _avisar(self, params: Parametros) -> None:
        """Avisos «Fallo interno» (deduplicados) y «de nuevo en marcha», con la conexión del
        coordinador. Sin datos personales: el nombre de la búsqueda y el tipo de error."""
        sin_sesion = recorrido.EstadoBusqueda()
        fallos, self._fallos = self._fallos, []
        en_marcha, self._en_marcha = self._en_marcha, {}
        if not fallos and not en_marcha:
            return
        notificar = self.notificar_de(self.conn)
        for bid, nombre, texto in fallos:
            clave = problemas.trabajador(bid)
            try:
                activo = problemas.activar(self.conn, clave, params.avisos_recordatorio_s, {"busqueda": nombre})
            except psycopg.Error as exc:
                log.error("no se pudo registrar el problema %s: %s", clave, type(exc).__name__)
                continue
            if activo.accion == problemas.NADA:
                continue
            titulo = f"Fallo interno · {nombre}" + (" (sigue)" if activo.accion == problemas.RECORDAR else "")
            if recorrido._notificar(notificar, sin_sesion, titulo, texto, 4, avisos.ESTADO):
                problemas.avisado(self.conn, activo.id)
        if en_marcha:
            try:
                resueltos = problemas.resolver(self.conn, *(problemas.trabajador(b) for b in en_marcha))
            except psycopg.Error as exc:
                log.error("no se pudieron cerrar los problemas de los trabajadores: %s", type(exc).__name__)
                return
            for p in resueltos:
                nombre = en_marcha[int(p.clave.split(":")[1])]
                log.info("problema resuelto: %s (desde %s)", p.clave, local(p.desde))
                if p.notificado:
                    recorrido._notificar(
                        notificar, sin_sesion, f"Búsqueda de nuevo en marcha · {nombre}",
                        f"Vuelve a consultar con normalidad (fallo interno desde {local(p.desde)}).", 2, avisos.ESTADO,
                    )

    def revisar_motores(self, params: Parametros) -> None:
        """Motor parado (fase 4b, 0033): solo si este es el vigía (el primer motor que late),
        avisa de los motores con búsquedas activas que no laten desde `motor.parado_aviso_s`
        y de los que vuelven. Sus búsquedas no se mueven. Un fallo se registra y no para la
        vigilancia. La purga de log_motor va aparte (`purgar_logs`, solo el NAS)."""
        try:
            if motores.vigia(self.conn) != self.motor:
                return
        except psycopg.Error as exc:
            log.error("no se pudo revisar los otros motores: %s", type(exc).__name__)
            return
        try:
            parados = motores.parados(self.conn, params.motor_parado_aviso_s)
            con_aviso = motores.con_aviso_de_parado(self.conn)
        except psycopg.Error as exc:
            log.error("no se pudo revisar los otros motores: %s", type(exc).__name__)
            return
        notificar = self.notificar_de(self.conn)
        sin_sesion = recorrido.EstadoBusqueda()
        for p in parados:
            try:
                activo = problemas.activar(
                    self.conn, problemas.PARADO, params.avisos_recordatorio_s,
                    {"latido": p.latido.isoformat() if p.latido else None, "activas": p.activas}, motor=p.nombre,
                )
            except psycopg.Error as exc:
                log.error("no se pudo registrar el motor parado %s: %s", p.nombre, type(exc).__name__)
                continue
            if activo.accion == problemas.NADA:
                continue
            desde = f"sin latido desde {local(p.latido)}" if p.latido else "no ha arrancado nunca"
            log.warning("motor %s parado (%s) con %d búsqueda(s) activa(s)", p.nombre, desde, p.activas)
            titulo = f"Motor parado · {p.nombre}" + (" (sigue)" if activo.accion == problemas.RECORDAR else "")
            cuerpo = (f"{desde[0].upper()}{desde[1:]}. Sus {p.activas} búsqueda(s) activa(s) no se vigilan "
                      "hasta que vuelva (no se pasan a otro motor).")
            if recorrido._notificar(notificar, sin_sesion, titulo, cuerpo, 4, avisos.ESTADO):
                problemas.avisado(self.conn, activo.id)
        siguen = {p.nombre for p in parados}
        for nombre in con_aviso:
            if nombre in siguen:
                continue
            try:
                resueltos = problemas.resolver(self.conn, problemas.PARADO, motor=nombre)
                vuelve = motores.late(self.conn, nombre)
            except psycopg.Error as exc:
                log.error("no se pudo cerrar el motor parado %s: %s", nombre, type(exc).__name__)
                continue
            for r in resueltos:
                log.info("motor %s: %s (parado desde %s)", nombre, "de vuelta" if vuelve else "sin búsquedas activas",
                         local(r.desde))
                if not r.notificado:
                    continue
                if vuelve:
                    titulo, cuerpo = f"Motor de vuelta · {nombre}", "Vuelve a latir: sus búsquedas siguen vigilándose."
                else:
                    titulo, cuerpo = (f"Motor parado sin búsquedas · {nombre}",
                                      "Sigue sin latir, pero ya no tiene búsquedas activas.")
                recorrido._notificar(notificar, sin_sesion, titulo, cuerpo, 2, avisos.ESTADO)

    def purgar_logs(self, params: Parametros) -> None:
        """Fase 4c (0034): borra de `log_motor` lo de más de `logs.retencion_dias` días, como
        mucho cada `PURGA_LOGS_S`. Solo el motor que puede borrar en ella, el del NAS (4e:
        decisión del usuario, 20/12/2026; los remotos no tienen DELETE), sea o no el vigía.
        Un fallo se registra y no para nada."""
        if self._purga_logs is not None and time.monotonic() - self._purga_logs < PURGA_LOGS_S:
            return
        self._purga_logs = time.monotonic()
        try:
            if not motores.puede_purgar(self.conn):
                return
            borradas = logs.purgar_base(self.conn, params.logs_retencion_dias)
        except psycopg.Error as exc:
            log.error("no se pudo purgar log_motor: %s", type(exc).__name__)
            return
        if borradas:
            log.info("log_motor: %d línea(s) de más de %d días borradas", borradas, params.logs_retencion_dias)

    def subir_justificantes(self, params: Parametros) -> None:
        """Fase 4d (0035): reintenta subir a la base los justificantes de este motor que se
        quedaron `pendiente` (la base falló al terminar la reserva). Cada `LATIDO_S`. Si
        alguno no se puede subir, aviso «Justificante sin subir» (deduplicado, por motor);
        cuando ya no queda ninguno, se resuelve. Un fallo se registra y no para nada."""
        try:
            pendientes = justificantes.pendientes(self.conn, self.motor)
        except psycopg.Error as exc:
            log.error("no se pudo mirar los justificantes pendientes: %s", type(exc).__name__)
            return
        sin_subir: list[int] = []
        base_caida = False
        for p in pendientes:
            if p.consulta_id in self._sin_carpeta or base_caida:
                sin_subir.append(p.consulta_id)
                continue
            try:
                justificantes.subir(
                    self.conn, p.consulta_id, p.carpeta, self.motor, recorrido.directorio_citas(),
                    self.copia_justificantes,
                )
            except justificantes.SinJustificante as exc:
                if self._ya_en_base(p.consulta_id):  # lo subió a la vez su trabajador
                    continue
                self._sin_carpeta.add(p.consulta_id)
                sin_subir.append(p.consulta_id)
                log.error("justificante de la consulta %d sin subir: %s", p.consulta_id, exc)
            except psycopg.Error as exc:
                base_caida = True
                sin_subir.append(p.consulta_id)
                log.warning("justificante de la consulta %d sin subir (%s)", p.consulta_id, type(exc).__name__)
        notificar = self.notificar_de(self.conn)
        sin_sesion = recorrido.EstadoBusqueda()
        try:
            if not sin_subir:
                for r in problemas.resolver(self.conn, problemas.JUSTIFICANTE, motor=self.motor):
                    log.info("justificantes de %s: todos en la base", self.motor)
                    if r.notificado:
                        recorrido._notificar(
                            notificar, sin_sesion, f"Justificantes en la base · {self.motor}",
                            "Ya no queda ningún justificante de este motor sin subir.", 2, avisos.ESTADO,
                        )
                return
            perdidos = sum(1 for c in sin_subir if c in self._sin_carpeta)
            activo = problemas.activar(
                self.conn, problemas.JUSTIFICANTE, params.avisos_recordatorio_s,
                {"consultas": sin_subir, "sin_carpeta": perdidos}, motor=self.motor,
            )
        except psycopg.Error as exc:
            log.error("no se pudo registrar los justificantes sin subir: %s", type(exc).__name__)
            return
        if activo.accion == problemas.NADA:
            return
        titulo = f"Justificante sin subir · {self.motor}" + (" (sigue)" if activo.accion == problemas.RECORDAR else "")
        cuerpo = (f"{len(sin_subir)} justificante(s) de reservas de este motor sin guardar en la base "
                  f"(consultas {', '.join(map(str, sin_subir[:10]))}). Siguen en su carpeta citas/.")
        if perdidos:
            cuerpo += f" De ellos, {perdidos} sin carpeta o sin ficheros: no se reintentan; revisa citas/."
        else:
            cuerpo += " Se reintenta cada minuto."
        if recorrido._notificar(notificar, sin_sesion, titulo, cuerpo, 4, avisos.ESTADO):
            problemas.avisado(self.conn, activo.id)

    def _ya_en_base(self, consulta_id: int) -> bool:
        try:
            fila = self.conn.execute(
                "SELECT justificante FROM sesion_reserva WHERE consulta_id = %s", (consulta_id,)
            ).fetchone()
        except psycopg.Error:
            return False
        return fila is not None and fila[0] == "en_base"

    def _navegadores(self, reservando: int | None) -> tuple[int, list[Trabajador]]:
        """(navegadores abiertos, los que se pueden cerrar del más viejo sin usar al más
        reciente: libres, ni de la persona ni reservando)."""
        abiertos = [(bid, t) for bid, t in self.trabajadores.items() if t.resumen.sesion_abierta]
        cerrables = [
            t for bid, t in abiertos
            if bid != reservando and t.ocupado is None and not t.resumen.en_manos_de_persona
        ]
        cerrables.sort(key=lambda t: t.resumen.ultimo_uso or 0.0)
        return len(abiertos), cerrables

    def _cerrar_por_navegadores(self, t: Trabajador, params: Parametros) -> None:
        log.info(
            "%s: cierro su navegador, el que más lleva sin usarse (motor.navegadores_max = %d)",
            t.nombre, params.motor_navegadores_max,
        )
        self._cerrar(t)

    # --- una vuelta ------------------------------------------------------------------

    def ciclo(self, params: Parametros, ahora: datetime) -> tuple[float, bool, Motivo | None]:
        """Una vuelta. Devuelve (segundos hasta la siguiente, si se mandó algo que toca ICP:
        una consulta o un reconocimiento, por qué se espera o None)."""
        self.atender()
        conn = self.conn
        motores.latir(conn, self.motor)
        objetivos = {o.busqueda_id: o for o in recorrido.objetivos(conn, motor=self.motor)}
        en_curso = self.pantalla.en_curso()
        reservando = en_curso[0] if en_curso else None
        self._supervisar(params, reservando)
        self._avisar(params)
        if self._revision_motores is None or time.monotonic() - self._revision_motores >= LATIDO_S:
            self._revision_motores = time.monotonic()
            self.subir_justificantes(params)
            self.purgar_logs(params)
            self.revisar_motores(params)
        if reservando is not None:  # el plazo de la persona cuenta desde el HAY_CITA
            self.en_manos_desde.setdefault(reservando, self._despachado.get(reservando, ahora))

        # Tras HAY_CITA la sesión queda para la persona, pero no para siempre (0014): agotado
        # el plazo, su trabajador la cierra y avisa. Si con ello se pausan búsquedas, se
        # empieza de nuevo la vuelta con la lista al día.
        liberadas = False
        for bid, t in self.trabajadores.items():
            if bid == reservando or t.ocupado:
                continue
            if not t.resumen.en_manos_de_persona:
                self.en_manos_desde.pop(bid, None)
                continue
            desde = self.en_manos_desde.setdefault(bid, self._despachado.get(bid, ahora))
            if bid in objetivos and (ahora - desde).total_seconds() >= params.reserva_relevo_max_s:
                obj, plazo = objetivos[bid], params.reserva_relevo_max_s
                t.enviar(LIBERAR, lambda c, e, o=obj, s=plazo: recorrido.liberar(c, o, e, s, self.notificar_de(c)))
                self.en_manos_desde.pop(bid, None)
                liberadas = True
        if liberadas:
            return TRAS_CONSULTA_S, False, None

        # Búsquedas pausadas o borradas: su trabajador cierra y termina. Fuera de su
        # ventana: se cierra la sesión. La que reserva no se toca (la reserva desactiva las
        # búsquedas del titular).
        for bid, t in list(self.trabajadores.items()):
            if bid == reservando:
                continue
            obj = objetivos.get(bid)
            if obj is None:
                t.parar()
                self._parando.append(t)
                del self.trabajadores[bid]
                self.pausadas.discard(bid)
                self.en_manos_desde.pop(bid, None)
            elif not t.resumen.en_manos_de_persona and not planificador.en_ventana(obj.horario, ahora):
                self._cerrar(t)
        for bid in list(self.caidas):
            if bid not in objetivos:
                del self.caidas[bid]
        for bid, obj in objetivos.items():
            if bid not in self.trabajadores and bid not in self.caidas:
                self.trabajadores[bid] = Trabajador(bid, obj.nombre, self.resultados, self.conectar)
        self._parando = [t for t in self._parando if t.vivo()]

        hasta = breaker.abierto_hasta(conn, self.motor)
        if hasta is not None:
            for bid, t in self.trabajadores.items():
                if bid != reservando and not t.resumen.en_manos_de_persona:
                    self._cerrar(t)
            motivo = Motivo("breaker", f"breaker abierto hasta las {_hora(hasta)} (Madrid)")
            return min(max((hasta - ahora).total_seconds(), 1.0), LATIDO_S), False, motivo

        # Hasta `motor.concurrencia_max` órdenes en curso (0031; con 1, como antes de la 3c:
        # nada más mientras haya una). La reserva que tiene la pantalla no cuenta.
        ocupados = self._ocupados()
        if len(ocupados) >= params.motor_concurrencia_max:
            return LATIDO_S, False, None
        if self._espera_s is not None:  # IntervaloNoCumplido en la última orden
            espera, self._espera_s = self._espera_s, None
            return min(espera, LATIDO_S), False, None

        # motor.navegadores_max (0030): si se bajó y sobran, se cierra uno por vuelta.
        abiertos, cerrables = self._navegadores(reservando)
        if abiertos > params.motor_navegadores_max and cerrables:
            self._cerrar_por_navegadores(cerrables[0], params)
            return TRAS_CONSULTA_S, False, None
        # Lleno y sin ninguno que cerrar: solo consultan las que ya tienen navegador.
        lleno = abiertos >= params.motor_navegadores_max and not cerrables

        # Las que tendrían que abrir navegador esperan al mínimo entre sesiones nuevas (0015).
        ultima_nueva = intervalo.ultima_sesion_nueva(conn, self.motor)
        no_antes = ultima_nueva + timedelta(seconds=params.sesion_nueva_min_s) if ultima_nueva else None
        ultima_global = intervalo.ultimo_inicio(conn, self.motor)
        if ocupados:  # lo mandado quizá aún no está en icp_recorrido
            ultima_global = _max(ultima_global, self._ultimo_envio)
            ultima_nueva = _max(ultima_nueva, self._ultima_nueva_envio)
            no_antes = ultima_nueva + timedelta(seconds=params.sesion_nueva_min_s) if ultima_nueva else None
        resumenes = {bid: t.resumen for bid, t in self.trabajadores.items()}
        libres = {bid for bid, t in self.trabajadores.items() if t.ocupado is None}

        # Reconocimiento pendiente (2f-3): primero en cuanto se pueda abrir navegador; nunca
        # con una sesión en manos de la persona.
        pendiente = None
        if (
            self.reconocedor is not None and reservando is None
            and not any(r.en_manos_de_persona for r in resumenes.values())
            and (self.reconocer is None or self.reconocer.ocupado is None)
        ):
            pendiente = reconocimientos.siguiente(conn, self.motor)
        cuando_rec = None
        if pendiente is not None:
            suelo = ultima_global + timedelta(seconds=params.intervalo_minimo_s) if ultima_global else ahora
            cuando_rec = max(ahora, suelo, no_antes or ahora)
            if cuando_rec <= ahora:
                self._reconocer(pendiente, params)
                self._ultimo_envio = self._ultima_nueva_envio = ahora
                return self._tras_envio(params), True, None

        candidatas = [
            planificador.Candidata(
                bid, obj.horario, consultas.ultima(conn, bid), resumenes[bid].u,
                no_antes=None if resumenes[bid].reutilizable else no_antes,
            )
            for bid, obj in objetivos.items()
            if bid in libres and bid != reservando and not resumenes[bid].en_manos_de_persona
            and bid not in self.pausadas
            # Con un reconocimiento esperando, el próximo navegador nuevo es suyo. Con una
            # reserva en curso, ninguno: su ventana taparía el CAPTCHA en Xvfb.
            and ((pendiente is None and reservando is None) or resumenes[bid].reutilizable)
            and (not lleno or resumenes[bid].sesion_abierta)
        ]
        franja = planificador.franja_actual(ahora, params.franjas, params.por_defecto)
        turno = planificador.siguiente(candidatas, franja, ahora, ultima_global, params.intervalo_minimo_s)
        tras = f"; reserva en curso de {en_curso[1]}" if en_curso else ""
        if cuando_rec is not None and pendiente is not None and (turno is None or turno[1] >= cuando_rec):
            motivo = Motivo(
                f"reconocimiento:{pendiente.id}",
                f"reconocimiento de {pendiente.perfil_id} delante, a las {_hora(cuando_rec)} (Madrid)",
            )
            return min(max((cuando_rec - ahora).total_seconds(), 1.0), LATIDO_S), False, motivo
        if turno is None:
            if en_curso:
                motivo = Motivo(f"reserva:{reservando}", f"reserva en curso de {en_curso[1]}; ninguna búsqueda con su navegador abierto")
            elif not objetivos:
                motivo = Motivo("ninguna", "ninguna búsqueda activa")
            elif lleno:
                motivo = Motivo(
                    "navegadores",
                    f"{abiertos} navegadores abiertos (motor.navegadores_max) y ninguno se puede cerrar; "
                    "solo consultan las búsquedas con su navegador abierto",
                )
            else:
                motivo = Motivo("ventana", "ninguna búsqueda puede consultar (fuera de su ventana, en pausa o en manos de la persona)")
            return LATIDO_S, False, motivo
        bid, cuando = turno
        falta = (cuando - ahora).total_seconds()
        if falta > 0:
            (candidata,) = (c for c in candidatas if c.busqueda_id == bid)
            porque = planificador.motivo(candidata, franja, ahora, ultima_global, params.intervalo_minimo_s)
            motivo = Motivo(
                f"{porque}:{bid}:{reservando}",
                f"próxima consulta de {objetivos[bid].nombre} a las {_hora(cuando)} (Madrid): {porque}{tras}",
            )
            return min(falta, LATIDO_S), False, motivo

        if not resumenes[bid].sesion_abierta and abiertos >= params.motor_navegadores_max and cerrables:
            # Abriría uno más de los permitidos: antes se cierra el que más lleva sin usarse.
            self._cerrar_por_navegadores(cerrables[0], params)
            return TRAS_CONSULTA_S, False, None

        obj = objetivos[bid]
        log.debug("franja %s: consulta de %s", franja.nombre, obj.nombre)
        self._despachado[bid] = ahora
        self._ultimo_envio = ahora
        if not resumenes[bid].sesion_abierta:
            self._ultima_nueva_envio = ahora
        self._consulta_previa[bid] = conn.execute(
            "SELECT coalesce(max(id), 0) FROM consulta WHERE busqueda_id = %s", (bid,)
        ).fetchone()[0]  # type: ignore[index]
        self.trabajadores[bid].enviar(CONSULTAR, lambda c, e, o=obj, p=params: self.ejecutor(c, o, e, p))
        return self._tras_envio(params), True, None

    def _tras_envio(self, params: Parametros) -> float:
        """Con plaza libre, se vuelve a planificar enseguida (3c); si no, hasta un resultado."""
        return TRAS_CONSULTA_S if len(self._ocupados()) < params.motor_concurrencia_max else LATIDO_S

    def _cerrar(self, t: Trabajador) -> None:
        if t.ocupado is None and t.resumen.sesion_abierta:
            t.enviar(CERRAR, lambda _c, e: recorrido.cerrar(e))

    def _reconocer(self, pendiente: reconocimientos.Reconocimiento, params: Parametros) -> None:
        if self.reconocer is None or not self.reconocer.vivo():
            self.reconocer = Trabajador(RECONOCER_ID, "reconocer", self.resultados, self.conectar)
        reconocedor = self.reconocedor
        assert reconocedor is not None
        self.reconocer.enviar(RECONOCER, lambda c, _e: reconocedor(c, pendiente, params))

    # --- parada ----------------------------------------------------------------------

    def parar(self, plazo_s: float = PARADA_S) -> None:
        """Pide `parar` a todos y los espera hasta `plazo_s`. La que reserva no se corta."""
        en_curso = self.pantalla.en_curso()
        reservando = en_curso[0] if en_curso else None
        todos = [t for bid, t in self.trabajadores.items() if bid != reservando] + self._parando
        if self.reconocer is not None:
            todos.append(self.reconocer)
        for t in todos:
            t.parar()
        if reservando is not None and reservando in self.trabajadores:
            # Se encola tras la reserva: no la corta, y el hilo acaba solo si ella termina antes.
            self.trabajadores[reservando].parar()
        limite = time.monotonic() + plazo_s
        pendientes = [t.nombre for t in todos if not t.esperar(max(limite - time.monotonic(), 0.0))]
        if pendientes:
            log.warning("parada: sin terminar en %.0f s: %s", plazo_s, ", ".join(pendientes))
        if en_curso is not None:
            log.warning("parada: la reserva de %s no se corta (muere con el proceso)", en_curso[1])


def _max(a: datetime | None, b: datetime | None) -> datetime | None:
    return b if a is None else a if b is None else max(a, b)


def _esperar(conn: psycopg.Connection, espera: float, coordinador: Coordinador, parar: threading.Event) -> bool:
    """Espera un aviso de cita_busquedas hasta `espera` s, a trozos de `TROZO_S` para ver la
    parada y los resultados de los trabajadores. True si llegó un aviso."""
    fin = time.monotonic() + max(espera, 0.05)
    while True:
        trozo = min(fin - time.monotonic(), TROZO_S)
        if trozo <= 0:
            if espera >= LATIDO_S:
                conn.execute("SELECT 1")  # latido de la conexión
            return False
        # Se consume el generador antes de usar la conexión para otra cosa.
        if list(conn.notifies(timeout=trozo, stop_after=1)):
            return True
        if parar.is_set() or coordinador.hay_resultados():
            return False


def ejecutar(
    conn: psycopg.Connection,
    max_avisos: int | None = None,
    *,
    ejecutor: Ejecutor | None = None,
    max_consultas: int | None = None,
    ahora: Callable[[], datetime] = lambda: datetime.now(UTC),
    notificar: recorrido.Notificar = avisos.enviar,
    reconocedor: Reconocedor | None = None,
    pantalla: Pantalla | None = None,
    conectar: Callable[[], psycopg.Connection] = db.conectar,
    parar: threading.Event | None = None,
    motor_icp: str | None = None,
) -> None:
    """Bucle de vigilancia. `max_avisos`, `max_consultas`, `ejecutor`, `reconocedor`,
    `pantalla` y `parar`: solo para los tests (con un ejecutor falso no se toca ni la red ni
    ICP; sin `reconocedor`, con un ejecutor falso no se atienden reconocimientos). Desde el
    hilo principal, SIGTERM pide la parada. `motor_icp`: el nombre del motor (por defecto,
    CITA_MOTOR); tiene que estar dado de alta (0032)."""
    db.comprobar_migraciones(conn)
    nombre = motor_icp if motor_icp is not None else config.motor()
    motores.arrancar(conn, nombre, __version__)  # sin alta, ErrorConfiguracion: no arranca
    conn.execute(f"LISTEN {CANAL_BUSQUEDAS}")
    reconocimientos.abandonar(conn, nombre)  # el que estaba en curso al pararse: fallo
    intervalo.abandonar(conn, nombre)  # recorridos que quedaron en curso al pararse (0031)
    params = parametros.cargar(conn)
    logs.fijar_retencion(params.logs_retencion_dias)  # 0022; sin CITA_LOGS_DIR no hace nada
    log.warning("vigilar: consultas a ICP según las franjas de la tabla parametro (motor %s)", nombre)
    log.info("plan inicial: %s", describir_plan(conn, nombre))

    # Cada trabajador avisa con el registro de su conexión (tabla aviso, 0021); los tests
    # pasan su `notificar`.
    if notificar is avisos.enviar:
        notificar_de: Callable[[psycopg.Connection], recorrido.Notificar] = avisos.con_registro
    else:
        propio = notificar

        def notificar_de(_c: psycopg.Connection) -> recorrido.Notificar:
            return propio

    pantalla = pantalla or Pantalla(respaldo=notificar)
    motor: sesion_icp.Motor | None = None
    if ejecutor is None:
        motor = sesion_icp.Motor(headless=_headless())
        abrir = motor.contexto

        def ejecutor(c: psycopg.Connection, o: recorrido.Objetivo, e: recorrido.EstadoBusqueda, p: Parametros) -> Any:
            n = notificar_de(c)
            return recorrido.ejecutar(
                c, o, e, p, abrir_contexto=abrir, notificar=n,
                en_segundo_plano=gancho_reserva(pantalla, o, e, p, c, n), motor=nombre,
            )

        if reconocedor is None:
            def reconocedor(c: psycopg.Connection, r: reconocimientos.Reconocimiento, p: Parametros) -> Any:
                with logs.en_busqueda(f"reconocer:{r.perfil_id}"):
                    return reconocer.atender(c, r, p, abrir_contexto=abrir, notificar=notificar_de(c), motor=nombre)

    parar = parar or threading.Event()
    previa = None
    if threading.current_thread() is threading.main_thread():
        def al_recibir_sigterm(_senal: int, _marco: Any) -> None:
            parar.set()

        previa = signal.signal(signal.SIGTERM, al_recibir_sigterm)

    coordinador = Coordinador(
        conn, ejecutor, notificar_de=notificar_de, reconocedor=reconocedor, pantalla=pantalla, conectar=conectar,
        motor=nombre,
    )
    recibidos = hechas = 0
    ultimo_motivo: str | None = None
    try:
        while (
            not parar.is_set()
            and (max_avisos is None or recibidos < max_avisos)
            and (max_consultas is None or hechas < max_consultas)
        ):
            espera, consulto, motivo = coordinador.ciclo(params, ahora())
            hechas += consulto
            if motivo is not None and motivo.clave != ultimo_motivo:
                log.info("en espera: %s", motivo.texto)
                ultimo_motivo = motivo.clave
            if max_consultas is not None and hechas >= max_consultas:
                break
            if _esperar(conn, espera, coordinador, parar):
                recibidos += 1
                params = parametros.cargar(conn)
                logs.fijar_retencion(params.logs_retencion_dias)
                coordinador.avisado()
                log.info("aviso %s recibido; plan: %s", CANAL_BUSQUEDAS, describir_plan(conn, nombre))
        if parar.is_set():
            log.warning("vigilar: parada pedida; cierro las sesiones")
    finally:
        coordinador.parar(PARADA_S)
        if motor is not None:
            motor.cerrar()
        if previa is not None:
            signal.signal(signal.SIGTERM, previa)
