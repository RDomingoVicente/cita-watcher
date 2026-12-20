"""Fase 4c de la etapa 4: logs de los motores en `log_motor` (0034). El manejador con una
conexión real a la base de test, la purga por retención y que solo purga el vigía."""

from __future__ import annotations

import dataclasses
import logging

import psycopg
import pytest

from cita_watcher import logs, motores, vigilar
from cita_watcher.datos import parametros

from .coordinacion import coordinador


def _linea(mensaje: str, nombre: str = "cita_watcher.vigilar", nivel: int = logging.INFO) -> logging.LogRecord:
    return logging.LogRecord(nombre, nivel, __file__, 1, mensaje, None, None)


def _insertar(conn: psycopg.Connection, motor: str, dias: int, mensaje: str) -> None:
    conn.execute(
        "INSERT INTO log_motor (motor, instante, nivel, componente, mensaje) "
        "VALUES (%s, clock_timestamp() - make_interval(days => %s), 'INFO', 'vigilar', %s)",
        (motor, dias, mensaje),
    )


def _mensajes(conn: psycopg.Connection) -> list[str]:
    return [f[0] for f in conn.execute("SELECT mensaje FROM log_motor ORDER BY id")]


def test_el_manejador_escribe_en_la_base(conn: psycopg.Connection, entorno: str) -> None:
    h = logs.BaseDatos("NAS", orden="vigilar",
                       conectar=lambda: psycopg.connect(dbname=entorno, autocommit=True))
    try:
        with logs.en_busqueda("burgos-huella"):
            h.emit(_linea("SIN_CITA en acCitar", "cita_watcher.recorrido"))
        h.emit(_linea("x" * 5000, nivel=logging.ERROR))  # el mensaje se recorta a 4000
        assert h.vaciar(10)
    finally:
        h.close()
    filas = conn.execute(
        "SELECT motor, nivel, componente, orden, busqueda, length(mensaje), recibido >= instante "
        "FROM log_motor ORDER BY id"
    ).fetchall()
    assert filas == [("NAS", "INFO", "recorrido", "vigilar", "burgos-huella", 19, True),
                     ("NAS", "ERROR", "vigilar", "vigilar", None, 4000, True)]
    assert h.descartadas == 0


def test_el_motor_tiene_que_ser_un_nombre_valido(conn: psycopg.Connection) -> None:
    with pytest.raises(psycopg.errors.CheckViolation):
        _insertar(conn, "nas", 0, "minúsculas")


def test_purgar_respeta_la_retencion(conn: psycopg.Connection) -> None:
    _insertar(conn, "NAS", 31, "vieja")
    _insertar(conn, "OTRO", 40, "vieja de otro motor")
    _insertar(conn, "NAS", 29, "dentro")
    _insertar(conn, "NAS", 0, "de hoy")
    assert logs.purgar_base(conn, 30) == 2
    assert _mensajes(conn) == ["dentro", "de hoy"]


def test_purga_por_trozos(conn: psycopg.Connection, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(logs, "PURGA_LOTE", 2)
    for n in range(5):
        _insertar(conn, "NAS", 35, f"vieja {n}")
    assert logs.purgar_base(conn, 30) == 5
    assert _mensajes(conn) == []


def test_solo_purga_el_vigia_y_como_mucho_cada_hora(conn: psycopg.Connection) -> None:
    params = parametros.cargar(conn)
    motores.alta(conn, "B", "pruebas")
    conn.execute("UPDATE motor SET latido = clock_timestamp() WHERE nombre IN ('NAS', 'B')")
    _insertar(conn, "NAS", 31, "vieja")
    # B late y va antes que NAS: el vigía es B; NAS no purga.
    with coordinador(conn, lambda *_a: None) as nas:
        nas.revisar_motores(params)
    assert _mensajes(conn) == ["vieja"]
    with coordinador(conn, lambda *_a: None, motor="B") as b:
        b.revisar_motores(params)
        assert _mensajes(conn) == []
        _insertar(conn, "NAS", 31, "otra vieja")
        b.revisar_motores(params)  # dentro de PURGA_LOGS_S: no vuelve a purgar
        assert _mensajes(conn) == ["otra vieja"]
        b._purga_logs = b._purga_logs - vigilar.PURGA_LOGS_S - 1  # type: ignore[operator]
        b.revisar_motores(params)
        assert _mensajes(conn) == []


def test_la_retencion_es_la_del_parametro(conn: psycopg.Connection) -> None:
    params = dataclasses.replace(parametros.cargar(conn), logs_retencion_dias=5)
    conn.execute("UPDATE motor SET latido = clock_timestamp() WHERE nombre = 'NAS'")
    _insertar(conn, "NAS", 6, "de hace seis días")
    _insertar(conn, "NAS", 4, "de hace cuatro días")
    with coordinador(conn, lambda *_a: None) as nas:
        nas.revisar_motores(params)
    assert _mensajes(conn) == ["de hace cuatro días"]
