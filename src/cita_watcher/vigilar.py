"""`vigilar`: el bucle de vigilancia (paso 1c).

- Comprueba que el esquema es el que espera la imagen (si no, termina con error).
- Escucha `LISTEN cita_busquedas`: altas, activaciones, pausas, horarios y parámetros se
  aplican en caliente, sin reiniciar.
- En cada vuelta: si el breaker está abierto, no toca ICP. Si no, el planificador elige
  qué búsqueda activa (dentro de su ventana de `busqueda_horario`) toca según la franja
  horaria de la tabla `parametro`, y recorrido.ejecutar hace la consulta reutilizando la
  sesión del navegador de esa búsqueda.
- Tras HAY_CITA, esa búsqueda deja de consultarse y su sesión se queda abierta para la
  persona (aviso y noVNC: paso 1d). Salvo en modo `detectar` (0029, fase 3d): avisa, cierra
  el navegador y sigue vigilándose (recorrido.py).
- Reconocimientos de perfiles pedidos desde el CMS o la CLI (fase 2f-3, 0027): con el
  breaker cerrado y sin ninguna sesión en manos de la persona (su navegador saldría en la
  misma pantalla de Xvfb que ve por noVNC), la petición pendiente más antigua pasa por
  delante de la siguiente consulta en cuanto lo permiten el suelo global y
  `sesion.nueva_min_s`. Mientras espera, solo consultan las búsquedas con su sesión
  abierta (no abren navegador). Al arrancar, la que quedó en curso pasa a fallo.
- Reserva en su propio hilo (fase 3a, 0028, `reserva.vigilar_durante`): tras HAY_CITA, la
  reserva corre en `Reservas` (una a la vez, con su conexión) y el bucle sigue. Mientras
  dura: su `EstadoBusqueda` es del hilo (aquí no se cierra, libera ni borra; solo
  `en_manos_desde`, que el hilo no toca), solo consultan las búsquedas con su navegador
  abierto (ninguna ventana nueva tapa el CAPTCHA en Xvfb) y no se atienden
  reconocimientos. Un segundo HAY_CITA no reserva: avisa (recorrido.py). Con
  `reserva.vigilar_durante` apagado, la reserva para el bucle como antes.
- Log de espera: una línea INFO cuando cambia el motivo por el que no se consulta
  (franja, suelo global, navegador nuevo, breaker, reconocimiento, reserva en curso).
"""

from __future__ import annotations

import functools
import logging
import os
import random
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg

from cita_watcher import avisos, breaker, db, logs, planificador, reconocer, recorrido
from cita_watcher.datos import CANAL_BUSQUEDAS, busquedas, consultas, parametros, reconocimientos
from cita_watcher.datos.parametros import Parametros
from cita_watcher.errores import ErrorConfiguracion, ErrorUsuario
from cita_watcher.icp import intervalo
from cita_watcher.icp import sesion as sesion_icp
from cita_watcher.tiempo import MADRID, local

log = logging.getLogger(__name__)

# Espera máxima sin hacer nada (y latido de la conexión mientras no llegan avisos).
LATIDO_S = 60.0
# Tras una consulta se vuelve a planificar enseguida.
TRAS_CONSULTA_S = 1.0

Ejecutor = Callable[[psycopg.Connection, recorrido.Objetivo, recorrido.EstadoBusqueda, Parametros], Any]
Reconocedor = Callable[[psycopg.Connection, reconocimientos.Reconocimiento, Parametros], Any]


@dataclass(frozen=True)
class Motivo:
    """Por qué no se consulta ahora. `clave`: solo se escribe cuando cambia."""

    clave: str
    texto: str


@dataclass(frozen=True)
class _Reserva:
    busqueda_id: int
    nombre: str
    hilo: threading.Thread


class Reservas:
    """Reservas en segundo plano (fase 3a, 0028): como mucho una a la vez.

    Cada una en su hilo, con su conexión a la base (el bloqueo del titular va por conexión
    y la de vigilar está en LISTEN) y su `notificar` (`notificar_de(conexión)`: el registro
    de avisos de esa conexión). Si la tarea falla sin controlar, la sesión queda para la
    persona y se avisa con `respaldo` (sin pasar por la base, que puede ser la que falla)."""

    def __init__(
        self,
        conectar: Callable[[], psycopg.Connection] = db.conectar,
        notificar_de: Callable[[psycopg.Connection], recorrido.Notificar] = avisos.con_registro,
        respaldo: recorrido.Notificar = avisos.enviar,
    ) -> None:
        self._conectar = conectar
        self._notificar_de = notificar_de
        self._respaldo = respaldo
        self._actual: _Reserva | None = None
        self._cerrojo = threading.Lock()

    def _viva(self) -> _Reserva | None:
        actual = self._actual
        if actual is not None and not actual.hilo.is_alive():
            actual.hilo.join()
            self._actual = actual = None
        return actual

    def en_curso(self) -> tuple[int, str] | None:
        """(búsqueda, nombre) de la reserva que sigue en marcha, o None."""
        with self._cerrojo:
            actual = self._viva()
            return (actual.busqueda_id, actual.nombre) if actual else None

    def lanzar(self, objetivo: recorrido.Objetivo, estado: recorrido.EstadoBusqueda, tarea: recorrido.TareaReserva) -> bool:
        """Arranca la tarea en su hilo; False si ya hay otra en marcha."""
        with self._cerrojo:
            if self._viva() is not None:
                return False
            # Sin `args=`: tests/test_reglas_icp.py lo veta en todo el código (opciones de
            # lanzamiento del navegador).
            hilo = threading.Thread(
                target=functools.partial(self._correr, objetivo, estado, tarea),
                name=f"reserva-{objetivo.nombre}", daemon=True,
            )
            self._actual = _Reserva(objetivo.busqueda_id, objetivo.nombre, hilo)
            hilo.start()
        log.info("%s: reserva en segundo plano; sigo vigilando las demás", objetivo.nombre)
        return True

    def _correr(self, objetivo: recorrido.Objetivo, estado: recorrido.EstadoBusqueda, tarea: recorrido.TareaReserva) -> None:
        # Los ContextVar no pasan a otro hilo: el contexto de log se pone aquí.
        with logs.en_busqueda(objetivo.nombre):
            try:
                with self._conectar() as conn:
                    tarea(conn, self._notificar_de(conn))
            except Exception as exc:  # noqa: BLE001 (sin reintentos: la sesión queda para la persona)
                # Solo el tipo: el mensaje podría llevar datos del titular.
                log.error("%s: la reserva falló (%s); la sesión queda para la persona", objetivo.nombre, type(exc).__name__)
                recorrido._notificar(
                    self._respaldo, estado, f"HAY CITA · {objetivo.nombre}",
                    f"La reserva falló ({type(exc).__name__}). Sesión abierta: termina tú.", 5, avisos.CITA, abrir=True,
                )
            else:
                log.info("%s: reserva en segundo plano terminada", objetivo.nombre)

    def esperar(self, timeout: float | None = None) -> None:
        """Espera a que termine la reserva en marcha (tests)."""
        actual = self._actual
        if actual is not None:
            actual.hilo.join(timeout)


def gancho_reserva(
    reservas: Reservas, objetivo: recorrido.Objetivo, estado: recorrido.EstadoBusqueda, params: Parametros
) -> recorrido.EnSegundoPlano | None:
    """El `en_segundo_plano` de recorrido.ejecutar: con `reserva.vigilar_durante` apagado,
    None (la reserva para el bucle, como antes de la 0028)."""
    if not params.reserva_vigilar_durante:
        return None

    def en_segundo_plano(tarea: recorrido.TareaReserva) -> bool:
        return reservas.lanzar(objetivo, estado, tarea)

    return en_segundo_plano


def _hora(instante: datetime) -> str:
    return instante.astimezone(MADRID).strftime("%H:%M:%S")


def describir_plan(conn: psycopg.Connection) -> str:
    activas = [b for b in busquedas.listar(conn) if b.activa]
    n = reconocimientos.en_cola(conn)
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


def _sesion_reutilizable(est: recorrido.EstadoBusqueda) -> bool:
    """La próxima consulta irá en el navegador ya abierto (no cuenta como sesión nueva)."""
    s = est.sesion
    return s is not None and getattr(s, "abierta", False) and not s.agotada()


def _ciclo(
    conn: psycopg.Connection,
    params: Parametros,
    estados: dict[int, recorrido.EstadoBusqueda],
    ejecutor: Ejecutor,
    ahora: datetime,
    notificar: recorrido.Notificar = avisos.enviar,
    reconocedor: Reconocedor | None = None,
    reservas: Reservas | None = None,
) -> tuple[float, bool, Motivo | None]:
    """Una vuelta. Devuelve (segundos hasta la siguiente, si se tocó ICP: una consulta o
    un reconocimiento, por qué se espera o None)."""
    objetivos = {o.busqueda_id: o for o in recorrido.objetivos(conn)}
    # Reserva en segundo plano (3a): su estado es del hilo de la reserva.
    en_curso = reservas.en_curso() if reservas is not None else None
    reservando = en_curso[0] if en_curso else None

    # Tras HAY_CITA la sesión queda para la persona, pero no para siempre (0014): agotado
    # el plazo, se cierra y se avisa. Si con ello se pausan búsquedas, se empieza de nuevo
    # la vuelta con la lista al día.
    liberadas = False
    for bid, est in estados.items():
        if bid == reservando:
            continue
        if not est.en_manos_de_persona:
            est.en_manos_desde = None
        elif est.en_manos_desde is None:
            est.en_manos_desde = ahora
        elif bid in objetivos and (ahora - est.en_manos_desde).total_seconds() >= params.reserva_relevo_max_s:
            with logs.en_busqueda(objetivos[bid].nombre):
                recorrido.liberar(conn, objetivos[bid], est, params.reserva_relevo_max_s, notificar)
            liberadas = True
    if liberadas:
        return TRAS_CONSULTA_S, False, None

    # Sesiones de búsquedas pausadas o fuera de su ventana: se cierran.
    for bid, est in list(estados.items()):
        obj = objetivos.get(bid)
        if bid == reservando:
            continue  # la reserva desactiva las búsquedas del titular: no se le corta
        if obj is None:
            recorrido.cerrar(est)
            del estados[bid]
        elif not est.en_manos_de_persona and not planificador.en_ventana(obj.horario, ahora):
            recorrido.cerrar(est)
    for bid in objetivos:
        estados.setdefault(bid, recorrido.EstadoBusqueda(u=random.random()))

    hasta = breaker.abierto_hasta(conn)
    if hasta is not None:
        for bid, est in estados.items():
            if not est.en_manos_de_persona and bid != reservando:
                recorrido.cerrar(est)
        motivo = Motivo("breaker", f"breaker abierto hasta las {_hora(hasta)} (Madrid)")
        return min(max((hasta - ahora).total_seconds(), 1.0), LATIDO_S), False, motivo

    # Las que tendrían que abrir navegador esperan al mínimo entre sesiones nuevas (0015).
    ultima_nueva = intervalo.ultima_sesion_nueva(conn)
    no_antes = ultima_nueva + timedelta(seconds=params.sesion_nueva_min_s) if ultima_nueva else None
    ultima_global = conn.execute("SELECT max(inicio) FROM icp_recorrido").fetchone()[0]  # type: ignore[index]

    # Reconocimiento pendiente (2f-3): primero en cuanto se pueda abrir navegador; nunca
    # con una sesión en manos de la persona.
    pendiente = None
    if reconocedor is not None and reservando is None and not any(e.en_manos_de_persona for e in estados.values()):
        pendiente = reconocimientos.siguiente(conn)
    cuando_rec = None
    if pendiente is not None:
        suelo = ultima_global + timedelta(seconds=params.intervalo_minimo_s) if ultima_global else ahora
        cuando_rec = max(ahora, suelo, no_antes or ahora)
        if cuando_rec <= ahora:
            try:
                reconocedor(conn, pendiente, params)  # type: ignore[misc]
            except intervalo.IntervaloNoCumplido as exc:
                return min(max(exc.restante.total_seconds(), 1.0), LATIDO_S), False, None
            return TRAS_CONSULTA_S, True, None

    candidatas = [
        planificador.Candidata(
            bid, obj.horario, consultas.ultima(conn, bid), estados[bid].u,
            no_antes=None if _sesion_reutilizable(estados[bid]) else no_antes,
        )
        for bid, obj in objetivos.items()
        if bid != reservando and not estados[bid].en_manos_de_persona and not estados[bid].pausada
        # Con un reconocimiento esperando, el próximo navegador nuevo es suyo. Con una
        # reserva en curso, ninguno: su ventana taparía el CAPTCHA en Xvfb.
        and ((pendiente is None and reservando is None) or _sesion_reutilizable(estados[bid]))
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

    log.debug("franja %s: consulta de %s", franja.nombre, objetivos[bid].nombre)
    try:
        with logs.en_busqueda(objetivos[bid].nombre):
            ejecutor(conn, objetivos[bid], estados[bid], params)
    except intervalo.IntervaloNoCumplido as exc:
        return min(max(exc.restante.total_seconds(), 1.0), LATIDO_S), False, None
    except (ErrorUsuario, ErrorConfiguracion) as exc:
        # Perfil, titular o nacionalidad mal configurados: no se toca ICP y la búsqueda
        # queda en pausa hasta el próximo aviso (que suele ser la corrección).
        recorrido.cerrar(estados[bid])
        estados[bid].pausada = True
        log.error("%s en pausa hasta el próximo cambio: %s", objetivos[bid].nombre, exc)
        return TRAS_CONSULTA_S, False, None
    # El plazo cuenta desde el HAY_CITA. `en_manos_desde` es solo de vigilar: el hilo de una
    # reserva en segundo plano no lo toca.
    if estados[bid].en_manos_de_persona and estados[bid].en_manos_desde is None:
        estados[bid].en_manos_desde = ahora
    return TRAS_CONSULTA_S, True, None


def ejecutar(
    conn: psycopg.Connection,
    max_avisos: int | None = None,
    *,
    ejecutor: Ejecutor | None = None,
    max_consultas: int | None = None,
    ahora: Callable[[], datetime] = lambda: datetime.now(UTC),
    notificar: recorrido.Notificar = avisos.enviar,
    reconocedor: Reconocedor | None = None,
    reservas: Reservas | None = None,
) -> None:
    """Bucle de vigilancia. `max_avisos`, `max_consultas`, `ejecutor` y `reconocedor`: solo
    para los tests (con un ejecutor falso no se toca ni la red ni ICP; sin `reconocedor`,
    con un ejecutor falso no se atienden reconocimientos)."""
    db.comprobar_migraciones(conn)
    conn.execute(f"LISTEN {CANAL_BUSQUEDAS}")
    reconocimientos.abandonar(conn)  # el que estaba en curso al pararse: fallo
    params = parametros.cargar(conn)
    logs.fijar_retencion(params.logs_retencion_dias)  # 0022; sin CITA_LOGS_DIR no hace nada
    log.warning("vigilar: consultas a ICP según las franjas de la tabla parametro")
    log.info("plan inicial: %s", describir_plan(conn))

    if reservas is None:  # los tests pueden pasar el suyo
        if notificar is avisos.enviar:
            reservas = Reservas()
        else:
            propio = notificar
            reservas = Reservas(notificar_de=lambda _c: propio, respaldo=propio)
    if notificar is avisos.enviar:  # los tests pasan el suyo
        notificar = avisos.con_registro(conn)  # cada intento, en la tabla aviso (0021)
    aviso = notificar
    tareas = reservas
    motor: sesion_icp.Motor | None = None
    if ejecutor is None:
        motor = sesion_icp.Motor(headless=_headless())
        abrir = motor.contexto

        def ejecutor(c: psycopg.Connection, o: recorrido.Objetivo, e: recorrido.EstadoBusqueda, p: Parametros) -> Any:
            return recorrido.ejecutar(
                c, o, e, p, abrir_contexto=abrir, notificar=aviso, en_segundo_plano=gancho_reserva(tareas, o, e, p)
            )

        if reconocedor is None:
            def reconocedor(c: psycopg.Connection, r: reconocimientos.Reconocimiento, p: Parametros) -> Any:
                with logs.en_busqueda(f"reconocer:{r.perfil_id}"):
                    return reconocer.atender(c, r, p, abrir_contexto=abrir, notificar=aviso)

    estados: dict[int, recorrido.EstadoBusqueda] = {}
    recibidos = hechas = 0
    ultimo_motivo: str | None = None
    try:
        while (max_avisos is None or recibidos < max_avisos) and (max_consultas is None or hechas < max_consultas):
            espera, consulto, motivo = _ciclo(conn, params, estados, ejecutor, ahora(), notificar, reconocedor, reservas)
            hechas += consulto
            if motivo is not None and motivo.clave != ultimo_motivo:
                log.info("en espera: %s", motivo.texto)
                ultimo_motivo = motivo.clave
            if max_consultas is not None and hechas >= max_consultas:
                break
            # Se consume el generador antes de usar la conexión para otra cosa.
            recibido = list(conn.notifies(timeout=max(espera, 0.05), stop_after=1))
            if recibido:
                recibidos += 1
                params = parametros.cargar(conn)
                logs.fijar_retencion(params.logs_retencion_dias)
                for est in estados.values():
                    est.pausada = False
                log.info("aviso %s recibido; plan: %s", CANAL_BUSQUEDAS, describir_plan(conn))
            elif espera >= LATIDO_S:
                conn.execute("SELECT 1")
    finally:
        # La sesión que está reservando no se corta: muere con el proceso (su hilo es daemon).
        en_curso = reservas.en_curso()
        for bid, est in estados.items():
            if en_curso is None or bid != en_curso[0]:
                recorrido.cerrar(est)
        if motor is not None:
            motor.cerrar()
