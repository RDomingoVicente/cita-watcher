"""`vigilar`: el bucle de vigilancia (paso 1c).

- Comprueba que el esquema es el que espera la imagen (si no, termina con error).
- Escucha `LISTEN cita_busquedas`: altas, activaciones, pausas, horarios y parámetros se
  aplican en caliente, sin reiniciar.
- En cada vuelta: si el breaker está abierto, no toca ICP. Si no, el planificador elige
  qué búsqueda activa (dentro de su ventana de `busqueda_horario`) toca según la franja
  horaria de la tabla `parametro`, y recorrido.ejecutar hace la consulta reutilizando la
  sesión del navegador de esa búsqueda.
- Tras HAY_CITA, esa búsqueda deja de consultarse y su sesión se queda abierta para la
  persona (aviso y noVNC: paso 1d).
- Reconocimientos de perfiles pedidos desde el CMS o la CLI (fase 2f-3, 0027): con el
  breaker cerrado y sin ninguna sesión en manos de la persona (su navegador saldría en la
  misma pantalla de Xvfb que ve por noVNC), la petición pendiente más antigua pasa por
  delante de la siguiente consulta en cuanto lo permiten el suelo global y
  `sesion.nueva_min_s`. Mientras espera, solo consultan las búsquedas con su sesión
  abierta (no abren navegador). Al arrancar, la que quedó en curso pasa a fallo.
"""

from __future__ import annotations

import logging
import os
import random
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg

from cita_watcher import avisos, breaker, db, logs, planificador, reconocer, recorrido
from cita_watcher.datos import CANAL_BUSQUEDAS, busquedas, consultas, parametros, reconocimientos
from cita_watcher.datos.parametros import Parametros
from cita_watcher.errores import ErrorConfiguracion, ErrorUsuario
from cita_watcher.icp import intervalo
from cita_watcher.icp import sesion as sesion_icp
from cita_watcher.tiempo import local

log = logging.getLogger(__name__)

# Espera máxima sin hacer nada (y latido de la conexión mientras no llegan avisos).
LATIDO_S = 60.0
# Tras una consulta se vuelve a planificar enseguida.
TRAS_CONSULTA_S = 1.0

Ejecutor = Callable[[psycopg.Connection, recorrido.Objetivo, recorrido.EstadoBusqueda, Parametros], Any]
Reconocedor = Callable[[psycopg.Connection, reconocimientos.Reconocimiento, Parametros], Any]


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
) -> tuple[float, bool]:
    """Una vuelta. Devuelve (segundos hasta la siguiente, si se tocó ICP: una consulta o
    un reconocimiento)."""
    objetivos = {o.busqueda_id: o for o in recorrido.objetivos(conn)}

    # Tras HAY_CITA la sesión queda para la persona, pero no para siempre (0014): agotado
    # el plazo, se cierra y se avisa. Si con ello se pausan búsquedas, se empieza de nuevo
    # la vuelta con la lista al día.
    liberadas = False
    for bid, est in estados.items():
        if not est.en_manos_de_persona:
            est.en_manos_desde = None
        elif est.en_manos_desde is None:
            est.en_manos_desde = ahora
        elif bid in objetivos and (ahora - est.en_manos_desde).total_seconds() >= params.reserva_relevo_max_s:
            with logs.en_busqueda(objetivos[bid].nombre):
                recorrido.liberar(conn, objetivos[bid], est, params.reserva_relevo_max_s, notificar)
            liberadas = True
    if liberadas:
        return TRAS_CONSULTA_S, False

    # Sesiones de búsquedas pausadas o fuera de su ventana: se cierran.
    for bid, est in list(estados.items()):
        obj = objetivos.get(bid)
        if obj is None:
            recorrido.cerrar(est)
            del estados[bid]
        elif not est.en_manos_de_persona and not planificador.en_ventana(obj.horario, ahora):
            recorrido.cerrar(est)
    for bid in objetivos:
        estados.setdefault(bid, recorrido.EstadoBusqueda(u=random.random()))

    hasta = breaker.abierto_hasta(conn)
    if hasta is not None:
        for est in estados.values():
            if not est.en_manos_de_persona:
                recorrido.cerrar(est)
        return min(max((hasta - ahora).total_seconds(), 1.0), LATIDO_S), False

    # Las que tendrían que abrir navegador esperan al mínimo entre sesiones nuevas (0015).
    ultima_nueva = intervalo.ultima_sesion_nueva(conn)
    no_antes = ultima_nueva + timedelta(seconds=params.sesion_nueva_min_s) if ultima_nueva else None
    ultima_global = conn.execute("SELECT max(inicio) FROM icp_recorrido").fetchone()[0]  # type: ignore[index]

    # Reconocimiento pendiente (2f-3): primero en cuanto se pueda abrir navegador; nunca
    # con una sesión en manos de la persona.
    pendiente = None
    if reconocedor is not None and not any(e.en_manos_de_persona for e in estados.values()):
        pendiente = reconocimientos.siguiente(conn)
    cuando_rec = None
    if pendiente is not None:
        suelo = ultima_global + timedelta(seconds=params.intervalo_minimo_s) if ultima_global else ahora
        cuando_rec = max(ahora, suelo, no_antes or ahora)
        if cuando_rec <= ahora:
            try:
                reconocedor(conn, pendiente, params)  # type: ignore[misc]
            except intervalo.IntervaloNoCumplido as exc:
                return min(max(exc.restante.total_seconds(), 1.0), LATIDO_S), False
            return TRAS_CONSULTA_S, True

    candidatas = [
        planificador.Candidata(
            bid, obj.horario, consultas.ultima(conn, bid), estados[bid].u,
            no_antes=None if _sesion_reutilizable(estados[bid]) else no_antes,
        )
        for bid, obj in objetivos.items()
        if not estados[bid].en_manos_de_persona and not estados[bid].pausada
        # Con un reconocimiento esperando, el próximo navegador nuevo es suyo.
        and (pendiente is None or _sesion_reutilizable(estados[bid]))
    ]
    franja = planificador.franja_actual(ahora, params.franjas, params.por_defecto)
    turno = planificador.siguiente(candidatas, franja, ahora, ultima_global, params.intervalo_minimo_s)
    if cuando_rec is not None and (turno is None or turno[1] >= cuando_rec):
        return min(max((cuando_rec - ahora).total_seconds(), 1.0), LATIDO_S), False
    if turno is None:
        return LATIDO_S, False
    bid, cuando = turno
    falta = (cuando - ahora).total_seconds()
    if falta > 0:
        return min(falta, LATIDO_S), False

    log.debug("franja %s: consulta de %s", franja.nombre, objetivos[bid].nombre)
    try:
        with logs.en_busqueda(objetivos[bid].nombre):
            ejecutor(conn, objetivos[bid], estados[bid], params)
    except intervalo.IntervaloNoCumplido as exc:
        return min(max(exc.restante.total_seconds(), 1.0), LATIDO_S), False
    except (ErrorUsuario, ErrorConfiguracion) as exc:
        # Perfil, titular o nacionalidad mal configurados: no se toca ICP y la búsqueda
        # queda en pausa hasta el próximo aviso (que suele ser la corrección).
        recorrido.cerrar(estados[bid])
        estados[bid].pausada = True
        log.error("%s en pausa hasta el próximo cambio: %s", objetivos[bid].nombre, exc)
        return TRAS_CONSULTA_S, False
    if estados[bid].en_manos_de_persona and estados[bid].en_manos_desde is None:
        estados[bid].en_manos_desde = ahora  # el plazo cuenta desde el HAY_CITA
    return TRAS_CONSULTA_S, True


def ejecutar(
    conn: psycopg.Connection,
    max_avisos: int | None = None,
    *,
    ejecutor: Ejecutor | None = None,
    max_consultas: int | None = None,
    ahora: Callable[[], datetime] = lambda: datetime.now(UTC),
    notificar: recorrido.Notificar = avisos.enviar,
    reconocedor: Reconocedor | None = None,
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

    if notificar is avisos.enviar:  # los tests pasan el suyo
        notificar = avisos.con_registro(conn)  # cada intento, en la tabla aviso (0021)
    aviso = notificar
    motor: sesion_icp.Motor | None = None
    if ejecutor is None:
        motor = sesion_icp.Motor(headless=_headless())
        abrir = motor.contexto

        def ejecutor(c: psycopg.Connection, o: recorrido.Objetivo, e: recorrido.EstadoBusqueda, p: Parametros) -> Any:
            return recorrido.ejecutar(c, o, e, p, abrir_contexto=abrir, notificar=aviso)

        if reconocedor is None:
            def reconocedor(c: psycopg.Connection, r: reconocimientos.Reconocimiento, p: Parametros) -> Any:
                with logs.en_busqueda(f"reconocer:{r.perfil_id}"):
                    return reconocer.atender(c, r, p, abrir_contexto=abrir, notificar=aviso)

    estados: dict[int, recorrido.EstadoBusqueda] = {}
    recibidos = hechas = 0
    try:
        while (max_avisos is None or recibidos < max_avisos) and (max_consultas is None or hechas < max_consultas):
            espera, consulto = _ciclo(conn, params, estados, ejecutor, ahora(), notificar, reconocedor)
            hechas += consulto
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
        for est in estados.values():
            recorrido.cerrar(est)
        if motor is not None:
            motor.cerrar()
