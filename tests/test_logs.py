"""Logs JSON por líneas del motor (fase 2d-3b): formato, búsqueda por contextvar, un
fichero por día de Madrid y retención. Sin red ni base."""

from __future__ import annotations

import json
import logging
import sys
import threading
import time
from datetime import UTC, date, datetime
from pathlib import Path
from unittest import mock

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


# --- Fase 4c: logs en la base (log_motor), sin base real: conexión falsa ---------------


class CopiaFalsa:
    def __init__(self, filas: list) -> None:
        self.filas = filas

    def __enter__(self) -> "CopiaFalsa":
        return self

    def __exit__(self, *_: object) -> None:
        return None

    def write_row(self, fila: tuple) -> None:
        self.filas.append(fila)


class ConexionFalsa:
    def __init__(self, filas: list, falla: bool = False) -> None:
        self.filas = filas
        self.falla = falla
        self.closed = False

    def cursor(self) -> "ConexionFalsa":
        return self

    def __enter__(self) -> "ConexionFalsa":
        return self

    def __exit__(self, *_: object) -> None:
        return None

    def copy(self, sql: str) -> CopiaFalsa:
        assert sql.startswith("COPY log_motor (motor, instante, nivel, componente, orden, busqueda, mensaje, traza)")
        if self.falla:
            raise OSError("base caída")
        return CopiaFalsa(self.filas)

    def close(self) -> None:
        self.closed = True


def test_base_escribe_las_columnas_por_lotes() -> None:
    filas: list = []
    conexiones: list = []

    def conectar() -> ConexionFalsa:
        conexiones.append(ConexionFalsa(filas))
        return conexiones[-1]

    h = logs.BaseDatos("NAS", orden="vigilar", conectar=conectar)
    instante = datetime(2026, 12, 20, 10, 0, 1, tzinfo=UTC)
    with logs.en_busqueda("burgos-huella"):
        h.emit(registro("consulta", nombre="cita_watcher.recorrido", nivel=logging.WARNING, creado=instante))
    h.emit(registro("falló\x00", exc=True, creado=instante))
    assert h.vaciar(5)
    h.close()
    a, b = filas
    assert a == ("NAS", instante, "WARNING", "recorrido", "vigilar", "burgos-huella", "consulta", None)
    assert b[2] == "INFO" and b[5] is None and b[6] == "falló\ufffd" and "ValueError: fallo de prueba" in b[7]
    assert len(conexiones) == 1 and conexiones[0].closed  # una sola conexión, cerrada al salir
    assert h.descartadas == 0


def test_base_caida_descarta_sin_bloquear(capsys: pytest.CaptureFixture[str]) -> None:
    intentos: list = []

    def conectar() -> ConexionFalsa:
        intentos.append(1)
        return ConexionFalsa([], falla=True)

    reloj = [100.0]
    h = logs.BaseDatos("NAS", conectar=conectar, reloj=lambda: reloj[0])
    inicio = time.monotonic()
    for n in range(3):
        h.emit(registro(f"línea {n}"))
        assert h.vaciar(5)
    assert time.monotonic() - inicio < 4  # emit nunca espera a la base
    assert h.descartadas == 3
    assert len(intentos) == 1  # dentro de REINTENTO_S no se vuelve a conectar
    reloj[0] += logs.BaseDatos.REINTENTO_S + 1
    h.emit(registro("otra"))
    assert h.vaciar(5)
    h.close()
    assert len(intentos) == 2 and h.descartadas == 4
    err = capsys.readouterr().err
    assert "sin guardar en la base" in err
    assert err.count("sin guardar en la base") <= 2  # como mucho uno por REINTENTO_S


def test_base_cola_llena_descarta(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(logs.BaseDatos, "MAX_COLA", 2)
    puede = threading.Event()
    filas: list = []

    def conectar() -> ConexionFalsa:
        puede.wait(5)  # el hilo se queda aquí: la cola se llena
        return ConexionFalsa(filas)

    h = logs.BaseDatos("NAS", conectar=conectar)
    h.emit(registro("primera"))
    time.sleep(0.2)  # el hilo la toma y espera en conectar
    for n in range(5):
        h.emit(registro(f"más {n}"))
    assert h.descartadas == 3  # caben 2 en la cola
    puede.set()
    assert h.vaciar(5)
    h.close()
    assert [f[6] for f in filas] == ["primera", "más 0", "más 1"]


def test_base_ignora_su_propio_hilo() -> None:
    filas: list = []
    h = logs.BaseDatos("NAS", conectar=lambda: ConexionFalsa(filas))
    hilo_propio = h._hilo
    with mock.patch.object(threading, "current_thread", return_value=hilo_propio):
        h.emit(registro("desde el hilo de los logs"))
    h.emit(registro("normal"))
    assert h.vaciar(5)
    h.close()
    assert [f[6] for f in filas] == ["normal"]


def test_configurar_con_base(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.delenv("CITA_LOGS_DIR", raising=False)
    monkeypatch.setenv("CITA_LOGS_BASE", "1")
    monkeypatch.setenv("CITA_MOTOR", "tpv-bar")
    monkeypatch.setattr(logs, "_conectar_por_defecto", lambda: ConexionFalsa([]))
    try:
        logs.configurar(orden="vigilar")
        (h,) = [h for h in logging.getLogger().handlers if isinstance(h, logs.BaseDatos)]
        assert (h.motor, h.orden) == ("TPV-BAR", "vigilar")
        logs.configurar(orden="probar")  # la segunda llamada cierra el hilo de la primera
        assert not h._hilo.is_alive()
        assert len([x for x in logging.getLogger().handlers if isinstance(x, logs.BaseDatos)]) == 1
        logs.configurar(orden="migrar")  # migrar no escribe en la base
        assert not any(isinstance(x, logs.BaseDatos) for x in logging.getLogger().handlers)
        monkeypatch.delenv("CITA_MOTOR")
        logs.configurar(orden="vigilar")  # sin motor, solo stderr (y se dice)
        assert not any(isinstance(x, logs.BaseDatos) for x in logging.getLogger().handlers)
        assert "sin logs en la base" in capsys.readouterr().err
    finally:
        monkeypatch.delenv("CITA_LOGS_BASE")
        logs.configurar(logging.WARNING)


def test_sin_variable_no_hay_base(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CITA_LOGS_BASE", raising=False)
    monkeypatch.setenv("CITA_MOTOR", "NAS")
    logs.configurar()
    assert not any(isinstance(h, logs.BaseDatos) for h in logging.getLogger().handlers)
