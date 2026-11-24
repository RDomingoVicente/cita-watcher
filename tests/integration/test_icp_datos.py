"""Migración 0002: catálogo pais_icp e intervalo mínimo global entre recorridos."""

from __future__ import annotations

import threading
from datetime import timedelta
from pathlib import Path

import psycopg
import pytest

from cita_watcher.datos import busquedas, parametros
from cita_watcher.icp import intervalo
from cita_watcher.icp.pagina import analizar

from .conftest import alta_titular

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "icp"


def test_pais_icp_coincide_con_el_desplegable_de_acentrada(conn: psycopg.Connection) -> None:
    pagina = analizar((FIXTURES / "04-acEntrada.html").read_text(encoding="utf-8"))
    desplegable = {(o.valor, o.texto) for o in pagina.desplegables["txtPaisNac"] if o.valor != "0"}
    catalogo = set(conn.execute("SELECT codigo, nombre FROM pais_icp").fetchall())
    assert len(catalogo) == 205
    assert catalogo == desplegable


def test_primer_recorrido_permitido_y_segundo_rechazado(conn: psycopg.Connection) -> None:
    permiso = intervalo.reservar(conn, "probar")
    assert permiso.origen == "probar"
    with pytest.raises(intervalo.IntervaloNoCumplido, match="faltan") as exc:
        intervalo.reservar(conn, "vigilar")
    # Suelo sembrado en la 0004: intervalo.minimo_s = 20.
    assert timedelta(seconds=15) < exc.value.restante <= timedelta(seconds=20)
    # El rechazo no registra nada.
    assert conn.execute("SELECT count(*) FROM icp_recorrido").fetchone() == (1,)


def test_permitido_al_cumplirse_el_suelo(conn: psycopg.Connection) -> None:
    alta_titular(conn)
    busquedas.alta(conn, "b1", "burgos-huella-tie", "tf")
    conn.execute(
        "INSERT INTO icp_recorrido (inicio, origen) VALUES (clock_timestamp() - interval '21 seconds', 'vigilar')"
    )
    busqueda_id = conn.execute("SELECT id FROM busqueda").fetchone()[0]  # type: ignore[index]
    permiso = intervalo.reservar(conn, "vigilar", busqueda_id)
    assert conn.execute("SELECT busqueda_id FROM icp_recorrido WHERE id = %s", (permiso.id,)).fetchone() == (
        busqueda_id,
    )
    assert intervalo.restante(conn) > timedelta(seconds=15)


def test_el_suelo_sigue_al_parametro(conn: psycopg.Connection) -> None:
    with conn.transaction(force_rollback=True):
        parametros.fijar(conn, "intervalo.minimo_s", "60")
        intervalo.reservar(conn, "probar")
        with pytest.raises(intervalo.IntervaloNoCumplido) as exc:
            intervalo.reservar(conn, "vigilar")
        assert timedelta(seconds=55) < exc.value.restante <= timedelta(seconds=60)


def test_registro_con_fecha_futura_tambien_bloquea(conn: psycopg.Connection) -> None:
    conn.execute("INSERT INTO icp_recorrido (inicio, origen) VALUES (clock_timestamp() + interval '1 hour', 'vigilar')")
    with pytest.raises(intervalo.IntervaloNoCumplido):
        intervalo.reservar(conn, "probar")


def test_origen_no_valido(conn: psycopg.Connection) -> None:
    with pytest.raises(ValueError):
        intervalo.reservar(conn, "manual")


def test_dos_procesos_a_la_vez_solo_uno_obtiene_permiso(conn: psycopg.Connection, entorno: str) -> None:
    resultados: list[str] = []
    barrera = threading.Barrier(4)

    def intentar() -> None:
        with psycopg.connect(dbname=entorno, autocommit=True) as c:
            barrera.wait()
            try:
                intervalo.reservar(c, "vigilar")
                resultados.append("permiso")
            except intervalo.IntervaloNoCumplido:
                resultados.append("rechazo")

    hilos = [threading.Thread(target=intentar) for _ in range(4)]
    for h in hilos:
        h.start()
    for h in hilos:
        h.join(timeout=10)
    assert sorted(resultados) == ["permiso", "rechazo", "rechazo", "rechazo"]
