"""Breaker: espera base, escalado si se vuelve a fallar, máximo y cierre tras un éxito."""

from __future__ import annotations

from datetime import timedelta

import psycopg

from cita_watcher import breaker

BASE, FACTOR, MAXIMO = 900, 2, 7200


def esperas(conn: psycopg.Connection) -> list[float]:
    return [f[0].total_seconds() for f in conn.execute("SELECT espera FROM breaker_evento ORDER BY id")]


def test_abre_con_la_espera_base(conn: psycopg.Connection) -> None:
    assert breaker.abierto_hasta(conn) is None
    hasta = breaker.abrir(conn, "WAF_RECHAZO", BASE, FACTOR, MAXIMO)
    assert breaker.abierto_hasta(conn) == hasta
    assert esperas(conn) == [900]


def test_escala_si_vuelve_a_fallar_y_respeta_el_maximo(conn: psycopg.Connection) -> None:
    for _ in range(5):
        breaker.abrir(conn, "WAF_RECHAZO", BASE, FACTOR, MAXIMO)
    assert esperas(conn) == [900, 1800, 3600, 7200, 7200]
    assert conn.execute("SELECT count(*) FROM breaker_evento WHERE cerrado IS NULL").fetchone() == (1,)


def test_un_exito_cierra_y_reinicia_la_espera(conn: psycopg.Connection) -> None:
    breaker.abrir(conn, "WAF_RECHAZO", BASE, FACTOR, MAXIMO)
    breaker.abrir(conn, "WAF_RECHAZO", BASE, FACTOR, MAXIMO)
    assert breaker.cerrar(conn)
    assert breaker.abierto_hasta(conn) is None
    assert not breaker.cerrar(conn)  # ya no había ninguno abierto
    breaker.abrir(conn, "WAF_RECHAZO", BASE, FACTOR, MAXIMO)
    assert esperas(conn) == [900, 1800, 900]


def test_otra_causa_empieza_en_su_propia_base(conn: psycopg.Connection) -> None:
    breaker.abrir(conn, "WAF_RECHAZO", BASE, FACTOR, MAXIMO)
    breaker.abrir(conn, "WAF_RECHAZO", BASE, FACTOR, MAXIMO)
    breaker.abrir(conn, "DESCONOCIDO", 600)
    assert esperas(conn) == [900, 1800, 600]


def test_pausa_vencida_no_bloquea_pero_escala_si_se_vuelve_a_fallar(conn: psycopg.Connection) -> None:
    conn.execute(
        """
        INSERT INTO breaker_evento (abierto, causa, espera)
        VALUES (clock_timestamp() - interval '2 hours', 'WAF_RECHAZO', interval '15 minutes')
        """
    )
    assert breaker.abierto_hasta(conn) is None
    breaker.abrir(conn, "WAF_RECHAZO", BASE, FACTOR, MAXIMO)
    assert esperas(conn) == [900, 1800]
    assert breaker.abierto_hasta(conn) is not None
    assert esperas(conn)[-1] == timedelta(minutes=30).total_seconds()
