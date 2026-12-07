"""Registro de los avisos de ntfy en la tabla `aviso` (0021, fase 2d-3): sin red."""

from __future__ import annotations

import urllib.error
from typing import Any

import psycopg

from cita_watcher import avisos
from cita_watcher.icp.ofuscar import Ofuscador

from .conftest import NIE_FICTICIO, NOMBRE_FICTICIO

CFG = avisos.Config(url="https://ntfy.example.test", tema="cita-0123456789abcdef")


def _abridor(estado: int = 200, error: Exception | None = None) -> Any:
    class Respuesta:
        status = estado

        def __enter__(self) -> Respuesta:
            return self

        def __exit__(self, *_: object) -> None:
            pass

    def abrir(_peticion: object, timeout: float) -> Respuesta:
        if error is not None:
            raise error
        return Respuesta()

    return abrir


def _filas(conn: psycopg.Connection) -> list[tuple[Any, ...]]:
    return conn.execute("SELECT canal, prioridad, titulo, entregado, error FROM aviso ORDER BY id").fetchall()


def test_cada_intento_queda_en_la_tabla(conn: psycopg.Connection) -> None:
    enviar = avisos.con_registro(conn)
    assert enviar("CITA · b1", "08/01 11:45", 5, avisos.CITA, cfg=CFG, urlopen=_abridor())
    assert not enviar("ICP bloqueado", "c", 4, avisos.ESTADO, cfg=CFG,
                      urlopen=_abridor(error=urllib.error.URLError("sin red")))
    assert not enviar("t", "c", 3, avisos.ESTADO, cfg=CFG, urlopen=_abridor(503))
    assert _filas(conn) == [
        ("cita", 5, "CITA · b1", True, None),
        ("estado", 4, "ICP bloqueado", False, "URLError"),
        ("estado", 3, "t", False, "HTTP 503"),
    ]


def test_con_datos_personales_no_se_guarda_ni_el_titulo(conn: psycopg.Connection) -> None:
    enviar = avisos.con_registro(conn)
    assert not enviar(f"CITA · {NOMBRE_FICTICIO}", f"para {NIE_FICTICIO}", 5, avisos.CITA, cfg=CFG,
                      ofuscador=Ofuscador(NIE_FICTICIO, NOMBRE_FICTICIO), urlopen=_abridor())
    assert _filas(conn) == [("cita", 5, avisos.RETENIDO, False, "datos personales")]
    texto = str(conn.execute("SELECT row_to_json(a) FROM aviso a").fetchall())
    assert NIE_FICTICIO not in texto and NOMBRE_FICTICIO not in texto


def test_un_fallo_al_registrar_no_estropea_la_transaccion(conn: psycopg.Connection) -> None:
    """Dentro de una transacción ajena, el INSERT va en un savepoint."""
    registrar = avisos.registrador(conn)
    with conn.transaction():
        conn.execute("SELECT 1")
        registrar(avisos.Intento("otro-canal", 3, "t", None))  # viola el CHECK del canal
        assert conn.execute("SELECT 1").fetchone() == (1,)
    assert _filas(conn) == []
