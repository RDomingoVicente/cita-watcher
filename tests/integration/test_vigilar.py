"""vigilar con un ejecutor falso (sin red ni ICP): a quién consulta, breaker y ventana."""

from __future__ import annotations

import threading
import time
from datetime import datetime
from datetime import time as hora

import psycopg

from cita_watcher import breaker, vigilar
from cita_watcher.datos import busquedas, horarios
from cita_watcher.tiempo import MADRID

from .conftest import alta_titular


def activa(conn: psycopg.Connection, dias: tuple[int, ...] = (1, 2, 3, 4, 5, 6, 7)) -> None:
    alta_titular(conn)
    busquedas.alta(conn, "b1", "burgos-huella-tie", "tf")
    horarios.establecer(conn, "b1", horarios.Horario(dias, hora(0), hora(23, 59), 5, 0))
    busquedas.activar(conn, "b1")


def test_consulta_la_busqueda_activa_en_su_ventana(conn: psycopg.Connection, entorno: str) -> None:
    activa(conn)
    llamadas: list[str] = []
    with psycopg.connect(dbname=entorno, autocommit=True) as cv:
        vigilar.ejecutar(cv, ejecutor=lambda c, o, e, p: llamadas.append(o.nombre), max_consultas=1)
    assert llamadas == ["b1"]


def _sin_consultas(entorno: str, conn: psycopg.Connection) -> list[str]:
    """Arranca vigilar en un hilo, le da un segundo y lo para con un aviso."""
    llamadas: list[str] = []

    def correr() -> None:
        with psycopg.connect(dbname=entorno, autocommit=True) as cv:
            vigilar.ejecutar(cv, max_avisos=1, ejecutor=lambda c, o, e, p: llamadas.append(o.nombre))

    hilo = threading.Thread(target=correr)
    hilo.start()
    time.sleep(1.5)
    conn.execute("NOTIFY cita_busquedas")
    hilo.join(timeout=10)
    assert not hilo.is_alive(), "vigilar no terminó con el aviso"
    return llamadas


def test_con_el_breaker_abierto_no_consulta(conn: psycopg.Connection, entorno: str) -> None:
    activa(conn)
    breaker.abrir(conn, "WAF_RECHAZO", 900)
    assert _sin_consultas(entorno, conn) == []


def test_fuera_de_la_ventana_no_consulta(conn: psycopg.Connection, entorno: str) -> None:
    otro_dia = datetime.now(MADRID).isoweekday() % 7 + 1  # mañana: hoy queda fuera
    activa(conn, dias=(otro_dia,))
    assert _sin_consultas(entorno, conn) == []
