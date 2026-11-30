"""salud (paso 1c): vigilancia al día, breaker como aviso y HAY_CITA pendiente."""

from __future__ import annotations

from datetime import UTC, datetime, time, timedelta

import psycopg

from cita_watcher import breaker, problemas, salud
from cita_watcher.datos import busquedas, consultas, horarios

from .conftest import alta_titular


def busqueda_activa(conn: psycopg.Connection) -> int:
    alta_titular(conn)
    busquedas.alta(conn, "b1", "burgos-huella-tie", "tf")
    horarios.establecer(conn, "b1", horarios.Horario((1, 2, 3, 4, 5, 6, 7), time(0), time(23, 59), 5, 0))
    busquedas.activar(conn, "b1")
    return conn.execute("SELECT id FROM busqueda").fetchone()[0]  # type: ignore[index]


def consulta_hace(conn: psycopg.Connection, b: int, estado: str, antes: timedelta) -> None:
    inicio = datetime.now(UTC) - antes
    consultas.registrar(conn, busqueda_id=b, estado=estado, inicio=inicio, fin=inicio + timedelta(seconds=40))


def test_activa_sin_consultas_aun_esta_sana(conn: psycopg.Connection) -> None:
    busqueda_activa(conn)
    assert salud.comprobar()[0]


def test_consulta_reciente_esta_sana(conn: psycopg.Connection) -> None:
    b = busqueda_activa(conn)
    consulta_hace(conn, b, "SIN_CITA", timedelta(seconds=30))
    assert salud.comprobar() == (True, "base de datos accesible y esquema al día")


def test_ultima_consulta_demasiado_antigua_no_esta_sana(conn: psycopg.Connection) -> None:
    b = busqueda_activa(conn)
    consulta_hace(conn, b, "SIN_CITA", timedelta(hours=3))  # > 2 × 900 s + margen
    sano, motivo = salud.comprobar()
    assert not sano and "b1" in motivo


def test_hay_cita_pendiente_no_cuenta_como_atasco(conn: psycopg.Connection) -> None:
    b = busqueda_activa(conn)
    consulta_hace(conn, b, "HAY_CITA", timedelta(hours=3))
    assert salud.comprobar()[0]


def test_breaker_abierto_es_aviso_no_fallo(conn: psycopg.Connection) -> None:
    b = busqueda_activa(conn)
    consulta_hace(conn, b, "WAF_RECHAZO", timedelta(hours=3))
    breaker.abrir(conn, "WAF_RECHAZO", 900)
    sano, motivo = salud.comprobar()
    assert sano and "breaker abierto" in motivo


def test_problemas_abiertos_son_aviso_y_no_fallo(conn: psycopg.Connection) -> None:
    b = busqueda_activa(conn)
    consulta_hace(conn, b, "SIN_CITA", timedelta(seconds=30))
    problemas.activar(conn, problemas.SALIDA, 86400)
    ok, texto = salud.comprobar()
    assert ok and "problemas abiertos: salida desde" in texto
