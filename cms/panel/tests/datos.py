"""Datos ficticios de los tests del CMS. Nada de la PoC ni del NAS.

Clientes y búsquedas se crean con las funciones de la CLI (cita_watcher.datos), como en
un uso real. Las consultas y el breaker se insertan con SQL: los escribe el motor y en
los tests no hay motor (nada llega a ICP).

Búsquedas:
- burgos-ficticia: activa, con horario y consultas de varios estados en los últimos días.
- badajoz-ficticia: sin horario (SIN HORARIO), nunca consultada.
- pausada-ficticia: con horario, pausada, con una consulta de hace 3 días.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import time

import psycopg

from cita_watcher.datos import busquedas, horarios, titulares
from cita_watcher.datos.nie import letra_control, palabras_nombre

CLAVE = "clave-ficticia-tests-cms-0123456789"

ALIAS = "ficticio"
NIE = "Y7654321" + letra_control("Y7654321")
NOMBRE = "Zacarías Quintanilla Ébano"
NACIONALIDAD = "MARRUECOS"
MOVIL = "612345678"
EMAIL = "ficticio@ejemplo.test"
# Un segundo cliente, sin búsquedas (primero en «Nueva búsqueda»).
ALIAS_2 = "otro-ficticio"
NIE_2 = "X1234567" + letra_control("X1234567")
NOMBRE_2 = "Eulalia Bermejo Quiñones"
MOVIL_2 = "712345678"
EMAIL_2 = "otra@ejemplo.test"

# Lo que nunca puede aparecer en los logs del CMS (sin acentos ni mayúsculas).
PROHIBIDOS = [
    NIE, NIE[1:8], *palabras_nombre(NOMBRE), MOVIL, EMAIL,
    NIE_2, NIE_2[1:8], *palabras_nombre(NOMBRE_2), MOVIL_2, EMAIL_2,
]
# Ni en el HTML, salvo el nombre de pila: el CMS lo enseña para reconocer al cliente
# (decisión del 03/12/2026); los apellidos van en inicial.
NOMBRES_DE_PILA = [palabras_nombre(NOMBRE)[0], palabras_nombre(NOMBRE_2)[0]]
PROHIBIDOS_EN_PANTALLA = [d for d in PROHIBIDOS if d not in NOMBRES_DE_PILA]

ACTIVA = "burgos-ficticia"
SIN_HORARIO = "badajoz-ficticia"
PAUSADA = "pausada-ficticia"
ORIGEN = "tests-cms"

# (hace, estado, paso, mensaje) de burgos-ficticia: 9 consultas en 3 días.
CONSULTAS = [
    ("20 minutes", "SIN_CITA", "acCitar", "En este momento no hay citas disponibles."),
    ("1 hour", "ERROR_RED", "citar", None),
    ("2 hours", "SIN_CITA", "acCitar", "En este momento no hay citas disponibles."),
    ("1 day", "SIN_CITA", "acCitar", "En este momento no hay citas disponibles."),
    ("1 day 1 hour", "WAF_RECHAZO", "index", "The requested URL was rejected"),
    ("1 day 2 hours", "ERROR_ICP", "acInfo", "Se ha producido un error en el sistema"),
    ("2 days", "SIN_CITA", "acCitar", "En este momento no hay citas disponibles."),
    ("2 days 1 hour", "HAY_CITA", "acCitar", "Paso 1 de 5"),
    ("2 days 2 hours", "SIN_CITA", "acCitar", "En este momento no hay citas disponibles."),
]


def _respuestas(*valores: str) -> Callable[[str], str]:
    pendientes = list(valores)
    return lambda _: pendientes.pop(0)


def crear(conn: psycopg.Connection) -> None:
    for alias, nie, nombre, movil, email in (
        (ALIAS, NIE, NOMBRE, MOVIL, EMAIL), (ALIAS_2, NIE_2, NOMBRE_2, MOVIL_2, EMAIL_2),
    ):
        titulares.alta_interactiva(
            conn, CLAVE, _respuestas(alias, "", nie, nombre, NACIONALIDAD, "", "", movil, email, "2026-11-30", "si"), escribir=lambda _: None
        )
    for nombre, perfil in ((ACTIVA, "burgos-huella-tie"), (SIN_HORARIO, "badajoz-huella-tie"),
                           (PAUSADA, "burgos-huella-tie")):
        busquedas.alta(conn, nombre, perfil, ALIAS, origen=ORIGEN)
    todos = (1, 2, 3, 4, 5, 6, 7)
    for nombre in (ACTIVA, PAUSADA):
        horarios.establecer(conn, nombre, horarios.Horario(todos, time(0, 0), time(23, 59), 15, 5))
    busquedas.activar(conn, ACTIVA, origen=ORIGEN)
    for hace, estado, paso, mensaje in CONSULTAS:
        _consulta(conn, ACTIVA, hace, estado, paso, mensaje)
    _consulta(conn, PAUSADA, "3 days", "SIN_CITA", "acCitar", "En este momento no hay citas disponibles.")
    conn.execute(
        "INSERT INTO breaker_evento (abierto, cerrado, causa, espera) "
        "VALUES (now() - interval '1 day 1 hour', now() - interval '1 day 45 minutes', 'WAF_RECHAZO', interval '15 minutes')"
    )
    conn.execute("INSERT INTO icp_recorrido (inicio, origen, busqueda_id) "
                 "SELECT now() - interval '20 minutes', 'vigilar', id FROM busqueda WHERE nombre = %s", (ACTIVA,))
    crear_actividad(conn)


# Avisos de ntfy (tabla aviso, 0021) y un problema resuelto, para «Actividad del sistema»
# (2d-3a). El no entregado es de hace más de 24 h: no «pide atención» en los tests que no
# lo buscan. (hace, canal, prioridad, título, error)
AVISOS = [
    ("1 day 1 hour", "estado", 4, "ICP bloqueado", None),
    ("1 day 50 minutes", "estado", 2, "ICP de nuevo accesible", None),
    ("2 days 1 hour", "cita", 5, f"HAY CITA · {ACTIVA}", None),
    ("2 days 3 hours", "estado", 4, "Página inesperada · " + ACTIVA, "URLError"),
]


def crear_actividad(conn: psycopg.Connection) -> bool:
    """Idempotente: no hace nada si ya hay avisos (herramientas/cms.sh ejemplos)."""
    if conn.execute("SELECT 1 FROM aviso LIMIT 1").fetchone():
        return False
    for hace, canal, prioridad, titulo, error in AVISOS:
        conn.execute(
            "INSERT INTO aviso (instante, canal, prioridad, titulo, entregado, error) "
            "VALUES (now() - %s::interval, %s, %s, %s, %s, %s)",
            (hace, canal, prioridad, titulo, error is None, error),
        )
    conn.execute(
        "INSERT INTO aviso_problema (clave, desde, notificado, ultimo_aviso, avisos, resuelto) VALUES "
        "('waf', now() - interval '1 day 1 hour', now() - interval '1 day 1 hour', "
        "now() - interval '1 day 1 hour', 1, now() - interval '1 day 50 minutes')"
    )
    return True


def _consulta(conn: psycopg.Connection, busqueda: str, hace: str, estado: str, paso: str, mensaje: str | None) -> None:
    conn.execute(
        """
        INSERT INTO consulta (busqueda_id, horario_id, inicio, fin, estado, paso_alcanzado, mensaje, asn)
        SELECT b.id, h.id, now() - %(hace)s::interval, now() - %(hace)s::interval + interval '25 seconds',
               %(estado)s, %(paso)s, %(mensaje)s, 3352
        FROM busqueda b
        -- La ventana vigente (en los datos ficticios nace ahora, después de sus consultas).
        LEFT JOIN busqueda_horario h ON h.busqueda_id = b.id AND upper_inf(h.vigencia)
        WHERE b.nombre = %(b)s
        """,
        {"hace": hace, "estado": estado, "paso": paso, "mensaje": mensaje, "b": busqueda},
    )
    conn.execute(
        "UPDATE busqueda SET ultima_consulta = (SELECT max(inicio) FROM consulta c WHERE c.busqueda_id = busqueda.id) "
        "WHERE nombre = %s", (busqueda,),
    )


# --- Citas de ejemplo (fase 2d-1), solo para ver la pantalla en local ----------------------
# `herramientas/cms.sh ejemplos`; los tests no las usan. Una búsqueda por estado, todas
# inactivas (como las deja el motor tras reservar). `ejemplo-reservada` apunta a la carpeta
# CARPETA_EJEMPLO: con `CMS_CITAS=<dir> herramientas/cms.sh arrancar`, el CMS local enseña
# <dir>/CARPETA_EJEMPLO/justificante.png si existe (nunca en el repositorio).
CARPETA_EJEMPLO = "20261203-090000-ejemplo-reservada"
# (búsqueda, cliente, hace, sesión: (cerrada, resultado, paso, detalle) o None, cita: días o None, anular)
EJEMPLOS_CITAS = [
    ("ejemplo-reservada", ALIAS_2, "3 hours", (True, "confirmada", "acReservar", None), 4, False),
    ("ejemplo-pasada", ALIAS, "12 days", (True, "confirmada", "acReservar", None), -2, False),
    ("ejemplo-anulada", ALIAS, "6 days", (True, "confirmada", "acReservar", None), 9, True),
    ("ejemplo-perdida", ALIAS, "1 day", (True, "cancelada", "acVerFormulario",
                                         {"hueco": "Día 05/12/2026 a las 10:20", "motivo": "nadie escribió el CAPTCHA"}),
     None, False),
    ("ejemplo-parada", ALIAS, "5 hours", (False, None, "acOfertarCita",
                                          {"motivo": "la página no cuadra con lo esperado"}), None, False),
    ("ejemplo-sin-cerrar", ALIAS_2, "2 hours", (False, None, None, None), None, False),
]


def crear_citas(conn: psycopg.Connection) -> list[str]:
    from psycopg.types.json import Jsonb

    from cita_watcher.datos import citas

    hechas = []
    for nombre, alias, hace, sesion, dias, anular in EJEMPLOS_CITAS:
        if conn.execute("SELECT 1 FROM busqueda WHERE nombre = %s", (nombre,)).fetchone():
            continue
        busquedas.alta(conn, nombre, "burgos-huella-tie", alias, origen=ORIGEN)
        consulta = conn.execute(
            "INSERT INTO consulta (busqueda_id, inicio, fin, estado, paso_alcanzado, mensaje, asn) "
            "SELECT id, now() - %s::interval, now() - %s::interval + interval '20 seconds', 'HAY_CITA', "
            "'acCitar', 'Paso 1 de 5', 3352 FROM busqueda WHERE nombre = %s RETURNING id",
            (hace, hace, nombre),
        ).fetchone()[0]
        cerrada, resultado, paso, detalle = sesion
        conn.execute(
            "INSERT INTO sesion_reserva (consulta_id, abierta, cerrada, resultado, modo, paso, detalle) "
            "VALUES (%s, now() - %s::interval, CASE WHEN %s THEN now() - %s::interval + interval '4 minutes' END, "
            "%s, 'automatica', %s, %s)",
            (consulta, hace, cerrada, hace, resultado, paso, Jsonb(detalle) if detalle else None),
        )
        if dias is not None:
            cita = conn.execute(
                "INSERT INTO cita_reservada (consulta_id, localizador, fecha_cita, hora_cita, oficina, origen, reservada) "
                "VALUES (%s, %s, current_date + %s, '09:40', 'CNP BURGOS FICTICIA', 'automatica', "
                "now() - %s::interval + interval '4 minutes') RETURNING id",
                (consulta, f"EJ{consulta:05d}", dias, hace),
            ).fetchone()[0]
            if anular:
                citas.anular(conn, cita, "otra_via", origen="cms")
        hechas.append(nombre)
    # También en una base con los ejemplos de antes de existir la carpeta.
    conn.execute(
        "UPDATE sesion_reserva SET dir_capturas = %s WHERE consulta_id IN "
        "(SELECT c.id FROM consulta c JOIN busqueda b ON b.id = c.busqueda_id WHERE b.nombre = 'ejemplo-reservada')",
        (f"/citas/{CARPETA_EJEMPLO}",),
    )
    return hechas
