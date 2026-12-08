"""Logs JSON por líneas del motor (fase 2d-3b): formato, búsqueda por contextvar, un
fichero por día de Madrid y retención. Sin red ni base."""

from __future__ import annotations

import json
import logging
import sys
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from cita_watcher import logs


def registro(mensaje: str, nombre: str = "cita_watcher.vigilar", nivel: int = logging.INFO,
             creado: datetime | None = None, exc: bool = False) -> logging.LogRecord:
    info = None
    if exc:
        try:
            raise ValueError("fallo de prueba")
        except ValueError:
            info = sys.exc_info()
    r = logging.LogRecord(nombre, nivel, __file__, 1, mensaje, None, info)
    if creado is not None:
        r.created = creado.timestamp()
    return r


def lineas(f: Path) -> list[dict]:
    return [json.loads(x) for x in f.read_text(encoding="utf-8").splitlines()]


def test_formato_de_la_linea(tmp_path: Path) -> None:
    h = logs.ArchivoJson(tmp_path, orden="vigilar")
    instante = datetime(2026, 12, 7, 10, 15, 3, 123000, tzinfo=UTC)
    h.emit(registro("plan inicial: ninguna", creado=instante))
    with logs.en_busqueda("burgos-huella"):
        h.emit(registro("consulta", nombre="cita_watcher.recorrido", nivel=logging.WARNING, creado=instante))
    h.emit(registro("orden", nombre="cita_watcher", creado=instante))
    h.close()
    a, b, c = lineas(tmp_path / "2026-12-07.jsonl")
    assert a == {"t": "2026-12-07T10:15:03.123Z", "nivel": "INFO", "componente": "vigilar",
                 "orden": "vigilar", "mensaje": "plan inicial: ninguna"}
    assert (b["componente"], b["busqueda"], b["nivel"]) == ("recorrido", "burgos-huella", "WARNING")
    assert "busqueda" not in c and c["componente"] == "cli"  # fuera del with ya no hay búsqueda


def test_traza_de_una_excepcion(tmp_path: Path) -> None:
    h = logs.ArchivoJson(tmp_path)
    h.emit(registro("falló", exc=True, creado=datetime(2026, 12, 7, 12, tzinfo=UTC)))
    h.close()
    (linea,) = lineas(tmp_path / "2026-12-07.jsonl")
    assert "ValueError: fallo de prueba" in linea["traza"] and "orden" not in linea


def test_un_fichero_por_dia_de_madrid(tmp_path: Path) -> None:
    h = logs.ArchivoJson(tmp_path)
    # 23:30 UTC del 7 = 00:30 del 8 en Madrid (invierno, UTC+1).
    h.emit(registro("antes", creado=datetime(2026, 12, 7, 22, 59, tzinfo=UTC)))
    h.emit(registro("después", creado=datetime(2026, 12, 7, 23, 30, tzinfo=UTC)))
    h.close()
    assert [x["mensaje"] for x in lineas(tmp_path / "2026-12-07.jsonl")] == ["antes"]
    assert [x["mensaje"] for x in lineas(tmp_path / "2026-12-08.jsonl")] == ["después"]


def test_purgar_respeta_la_retencion_y_los_ficheros_ajenos(tmp_path: Path) -> None:
    for n in ("2026-11-06.jsonl", "2026-11-07.jsonl", "2026-12-07.jsonl", "notas.txt", "2026-13-01.jsonl"):
        (tmp_path / n).write_text("")
    assert logs.purgar(tmp_path, date(2026, 12, 7), 30) == ["2026-11-06.jsonl"]
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "2026-11-07.jsonl", "2026-12-07.jsonl", "2026-13-01.jsonl", "notas.txt"]


def test_al_cambiar_de_dia_se_purga(tmp_path: Path) -> None:
    (tmp_path / "2026-11-01.jsonl").write_text("")
    h = logs.ArchivoJson(tmp_path)
    h.emit(registro("uno", creado=datetime(2026, 12, 6, 12, tzinfo=UTC)))
    h.retencion_dias = 30  # sin purgar aún (fijar_retencion purgaría ya)
    assert (tmp_path / "2026-11-01.jsonl").exists()
    h.emit(registro("dos", creado=datetime(2026, 12, 7, 12, tzinfo=UTC)))
    h.close()
    assert not (tmp_path / "2026-11-01.jsonl").exists()


def test_fijar_retencion_purga_ya(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CITA_LOGS_DIR", str(tmp_path))
    (tmp_path / "2000-01-01.jsonl").write_text("")
    logs.configurar(logging.INFO, orden="vigilar")
    try:
        logs.fijar_retencion(30)
        assert not (tmp_path / "2000-01-01.jsonl").exists()
        logging.getLogger("cita_watcher.vigilar").info("hola")
        hoy = datetime.now(logs.MADRID).date()
        assert lineas(logs.fichero_del_dia(tmp_path, hoy))[-1]["mensaje"] == "hola"
    finally:
        monkeypatch.delenv("CITA_LOGS_DIR")
        logs.configurar(logging.WARNING)  # quita el manejador del fichero


def test_sin_directorio_solo_stderr(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CITA_LOGS_DIR", raising=False)
    logs.configurar()
    assert not any(isinstance(h, logs.ArchivoJson) for h in logging.getLogger().handlers)
    logs.fijar_retencion(30)  # no hace nada


def test_un_fallo_al_escribir_no_para_nada(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    h = logs.ArchivoJson(tmp_path / "sub")
    (tmp_path / "sub").rmdir()
    (tmp_path / "sub").write_text("ahora es un fichero")  # el directorio ya no sirve
    h.emit(registro("uno"))
    h.emit(registro("dos"))
    h.close()
    err = capsys.readouterr().err
    assert err.count("sigo solo por stderr") == 1
