"""Registro de consultas: una fila por consulta, ofertas en HAY_CITA, ERROR_ICP admitido
(migración 0004) y rachas para el umbral de ERROR_ICP."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import psycopg
import pytest

from cita_watcher.datos import busquedas, consultas

from .conftest import alta_titular

T0 = datetime(2026, 11, 23, 7, 0, tzinfo=UTC)


def busqueda(conn: psycopg.Connection) -> int:
    alta_titular(conn)
    busquedas.alta(conn, "b1", "burgos-huella-tie", "tf")
    return conn.execute("SELECT id FROM busqueda WHERE nombre = 'b1'").fetchone()[0]  # type: ignore[index]


def registrar(conn: psycopg.Connection, b: int, estado: str, segundos: int, **extra: object) -> int:
    inicio = T0 + timedelta(seconds=segundos)
    return consultas.registrar(
        conn, busqueda_id=b, estado=estado, inicio=inicio, fin=inicio + timedelta(seconds=40), **extra
    )


def test_registrar_sin_cita_y_relacion_con_el_alias(conn: psycopg.Connection) -> None:
    b = busqueda(conn)
    cid = registrar(
        conn, b, "SIN_CITA", 0, paso="acCitar", ip="83.58.51.9", asn=3352,
        mensaje="En este momento no hay citas disponibles.", detalle={"challenge_f5_resuelto": True},
    )
    fila = conn.execute(
        "SELECT estado, paso_alcanzado, host(ip_salida), asn, detalle FROM consulta WHERE id = %s", (cid,)
    ).fetchone()
    assert fila == ("SIN_CITA", "acCitar", "83.58.51.9", 3352, {"challenge_f5_resuelto": True})
    assert conn.execute("SELECT ultima_consulta FROM busqueda WHERE id = %s", (b,)).fetchone() == (
        T0 + timedelta(seconds=40),
    )
    assert conn.execute("SELECT busqueda, titular, estado FROM v_consulta").fetchall() == [("b1", "tf", "SIN_CITA")]


def test_error_icp_lo_admite_la_base(conn: psycopg.Connection) -> None:
    b = busqueda(conn)
    registrar(conn, b, "ERROR_ICP", 0, paso="citar", mensaje="Se ha producido un error en el sistema")
    assert conn.execute("SELECT estado FROM consulta").fetchone() == ("ERROR_ICP",)


def test_estado_no_valido_lo_rechaza_la_base(conn: psycopg.Connection) -> None:
    b = busqueda(conn)
    with pytest.raises(psycopg.errors.CheckViolation):
        registrar(conn, b, "INVENTADO", 0)
    assert conn.execute("SELECT count(*) FROM consulta").fetchone() == (0,)


def test_hay_cita_guarda_las_ofertas(conn: psycopg.Connection) -> None:
    b = busqueda(conn)
    cid = registrar(conn, b, "HAY_CITA", 0, ofertas=("CNP Burgos", "CNP Miranda"))
    assert conn.execute(
        "SELECT oficina, texto FROM cita_ofertada WHERE consulta_id = %s ORDER BY id", (cid,)
    ).fetchall() == [("CNP Burgos", "CNP Burgos"), ("CNP Miranda", "CNP Miranda")]


def test_racha_y_ultima(conn: psycopg.Connection) -> None:
    b = busqueda(conn)
    assert consultas.racha(conn, b) == (None, 0)
    assert consultas.ultima(conn, b) is None
    registrar(conn, b, "SIN_CITA", 0)
    for i in range(1, 4):
        registrar(conn, b, "ERROR_ICP", i * 30)
    assert consultas.racha(conn, b) == ("ERROR_ICP", 3)
    assert consultas.ultima(conn, b) == T0 + timedelta(seconds=90)
    assert consultas.ultima(conn) == T0 + timedelta(seconds=90)
    registrar(conn, b, "SIN_CITA", 120)
    assert consultas.racha(conn, b) == ("SIN_CITA", 1)
