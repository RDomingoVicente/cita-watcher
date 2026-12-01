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


# --- memoria (0011, v0.3.4) ------------------------------------------------------------

MEMORIA = 21600  # 6 h


def waf_pasado(conn: psycopg.Connection, hace: str, espera: str, cerrado: bool = True) -> None:
    """Un WAF_RECHAZO de hace `hace`, cerrado (por un éxito) o no."""
    conn.execute(
        f"""
        INSERT INTO breaker_evento (abierto, causa, espera, cerrado)
        VALUES (clock_timestamp() - interval '{hace}', 'WAF_RECHAZO', interval '{espera}',
                {"clock_timestamp() - interval '1 second'" if cerrado else "NULL"})
        """
    )


def test_con_memoria_un_exito_no_borra_la_escalada(conn: psycopg.Connection) -> None:
    """NAS, 01/12/2026: WAF 13:21 (15 min), éxito 13:36, WAF 13:39 → ahora 30 min."""
    breaker.abrir(conn, "WAF_RECHAZO", BASE, FACTOR, MAXIMO, memoria_s=MEMORIA)
    assert breaker.cerrar(conn)
    assert breaker.abierto_hasta(conn) is None  # el éxito sí reabre el paso
    breaker.abrir(conn, "WAF_RECHAZO", BASE, FACTOR, MAXIMO, memoria_s=MEMORIA)
    assert breaker.cerrar(conn)
    breaker.abrir(conn, "WAF_RECHAZO", BASE, FACTOR, MAXIMO, memoria_s=MEMORIA)
    assert esperas(conn) == [900, 1800, 3600]


def test_con_memoria_respeta_el_maximo(conn: psycopg.Connection) -> None:
    for _ in range(5):
        breaker.abrir(conn, "WAF_RECHAZO", BASE, FACTOR, MAXIMO, memoria_s=MEMORIA)
        breaker.cerrar(conn)
    assert esperas(conn) == [900, 1800, 3600, 7200, 7200]


def test_pasada_la_memoria_vuelve_a_la_base(conn: psycopg.Connection) -> None:
    waf_pasado(conn, "7 hours", "2 hours")
    breaker.abrir(conn, "WAF_RECHAZO", BASE, FACTOR, MAXIMO, memoria_s=MEMORIA)
    assert esperas(conn) == [7200, 900]


def test_dentro_de_la_memoria_escala_desde_el_ultimo(conn: psycopg.Connection) -> None:
    waf_pasado(conn, "5 hours", "15 minutes")
    waf_pasado(conn, "3 hours", "1 hour")
    breaker.abrir(conn, "WAF_RECHAZO", BASE, FACTOR, MAXIMO, memoria_s=MEMORIA)
    assert esperas(conn)[-1] == 7200


def test_sin_memoria_un_exito_reinicia_como_antes(conn: psycopg.Connection) -> None:
    breaker.abrir(conn, "WAF_RECHAZO", BASE, FACTOR, MAXIMO, memoria_s=0)
    breaker.cerrar(conn)
    breaker.abrir(conn, "WAF_RECHAZO", BASE, FACTOR, MAXIMO, memoria_s=0)
    assert esperas(conn) == [900, 900]


def test_la_memoria_es_por_causa(conn: psycopg.Connection) -> None:
    breaker.abrir(conn, "DESCONOCIDO", 600)
    breaker.cerrar(conn)
    breaker.abrir(conn, "WAF_RECHAZO", BASE, FACTOR, MAXIMO, memoria_s=MEMORIA)
    assert esperas(conn) == [600, 900]


def test_un_desconocido_abierto_no_hace_olvidar_un_waf_reciente(conn: psycopg.Connection) -> None:
    breaker.abrir(conn, "WAF_RECHAZO", BASE, FACTOR, MAXIMO, memoria_s=MEMORIA)
    breaker.cerrar(conn)
    breaker.abrir(conn, "DESCONOCIDO", 600)  # abierto, de otra causa
    breaker.abrir(conn, "WAF_RECHAZO", BASE, FACTOR, MAXIMO, memoria_s=MEMORIA)
    assert esperas(conn) == [900, 600, 1800]
