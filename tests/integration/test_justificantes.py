"""Fase 4d de la etapa 4: justificantes en la base (0035, `datos/justificantes.py`).

La reserva sube el justificante al terminar; si la base falla queda `pendiente` y
`vigilar` lo reintenta con aviso; la copia local solo se borra (con
`CITA_JUSTIFICANTE_LOCAL=borrar`) después de confirmar; cada motor solo reintenta lo suyo.
Los permisos (cita_ro sin acceso, cita_cms solo SELECT) van en test_migraciones*.py."""

from __future__ import annotations

from pathlib import Path

import psycopg
import pytest

from cita_watcher import motores
from cita_watcher.datos import citas, justificantes
from cita_watcher.errores import ErrorConfiguracion
from cita_watcher.icp import reserva

from .coordinacion import coordinador
from .test_reserva import Banco, resultado_reserva

PNG = b"\x89PNG\r\n\x1a\n" + b"png-de-prueba"
HTML = "<html><p>Justificante de cita de X1234567L</p></html>"  # NIE ficticio: en claro, a propósito


@pytest.fixture(autouse=True)
def directorios(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CITA_CAPTURAS_DIR", str(tmp_path / "capturas"))
    monkeypatch.setenv("CITA_CITAS_DIR", str(tmp_path / "citas"))
    monkeypatch.delenv("CITA_JUSTIFICANTE_LOCAL", raising=False)


def _carpeta(tmp_path: Path, nombre: str = "20261220-101500-b1", png: bool = True) -> Path:
    destino = tmp_path / "citas" / nombre
    destino.mkdir(parents=True)
    if png:
        (destino / "justificante.png").write_bytes(PNG)
    (destino / "justificante.html").write_text(HTML, encoding="utf-8")
    return destino


def _reservar(conn: psycopg.Connection, carpeta: Path) -> Banco:
    b = Banco(conn, resultado_reserva(reserva.RESERVADA, justificante=str(carpeta)))
    b.consulta()
    return b


def _sesion(conn: psycopg.Connection) -> tuple[str | None, str | None]:
    fila = conn.execute("SELECT motor, justificante FROM sesion_reserva").fetchone()
    assert fila is not None
    return fila[0], fila[1]


def _filas(conn: psycopg.Connection) -> list[tuple[str, bytes | None, bytes | None]]:
    return [(m, bytes(p) if p is not None else None, bytes(h) if h is not None else None)
            for m, p, h in conn.execute("SELECT motor, png, html FROM justificante")]


def test_la_reserva_sube_el_justificante_y_conserva_la_copia(conn: psycopg.Connection, tmp_path: Path) -> None:
    carpeta = _carpeta(tmp_path)
    _reservar(conn, carpeta)
    assert _sesion(conn) == ("NAS", "en_base")
    assert _filas(conn) == [("NAS", PNG, HTML.encode())]
    assert (carpeta / "justificante.png").is_file()  # conservar: el NAS no cambia nada


def test_con_borrar_la_copia_local_se_borra_tras_subir(
    conn: psycopg.Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CITA_JUSTIFICANTE_LOCAL", "borrar")
    carpeta = _carpeta(tmp_path)
    _reservar(conn, carpeta)
    assert _sesion(conn) == ("NAS", "en_base")
    assert len(_filas(conn)) == 1
    assert not carpeta.exists()


def test_sin_png_se_sube_el_html(conn: psycopg.Connection, tmp_path: Path) -> None:
    _reservar(conn, _carpeta(tmp_path, png=False))
    assert _filas(conn) == [("NAS", None, HTML.encode())]


def test_base_caida_queda_pendiente_y_vigilar_reintenta_con_aviso(
    conn: psycopg.Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CITA_JUSTIFICANTE_LOCAL", "borrar")
    carpeta = _carpeta(tmp_path)
    subir = justificantes.subir
    intentos: list[int] = []

    def caida(*a: object, **k: object) -> None:
        intentos.append(1)
        raise psycopg.OperationalError("sin base")

    monkeypatch.setattr(justificantes, "subir", caida)
    b = _reservar(conn, carpeta)
    assert intentos == [1]
    assert _sesion(conn) == ("NAS", "pendiente")
    assert carpeta.is_dir()  # sin confirmar, nunca se borra
    b.avisos.clear()
    with coordinador(conn, lambda *_a: None, b.notificar) as c:
        c.subir_justificantes(b.params)
        c.subir_justificantes(b.params)  # sigue: sin aviso nuevo (deduplicado)
        assert [a["titulo"] for a in b.avisos] == ["Justificante sin subir · NAS"]
        assert "Se reintenta" in b.avisos[0]["cuerpo"]
        monkeypatch.setattr(justificantes, "subir", subir)
        c.subir_justificantes(b.params)
    assert _sesion(conn) == ("NAS", "en_base")
    assert len(_filas(conn)) == 1
    assert not carpeta.exists()
    assert [a["titulo"] for a in b.avisos] == ["Justificante sin subir · NAS", "Justificantes en la base · NAS"]
    assert conn.execute(
        "SELECT motor, resuelto IS NOT NULL FROM aviso_problema WHERE clave = 'justificante'"
    ).fetchall() == [("NAS", True)]


def test_sin_carpeta_avisa_y_no_se_reintenta(
    conn: psycopg.Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    b = _reservar(conn, tmp_path / "citas" / "20261220-101500-b1")  # no existe
    assert _sesion(conn) == ("NAS", "pendiente")
    b.avisos.clear()
    with coordinador(conn, lambda *_a: None, b.notificar) as c:
        c.subir_justificantes(b.params)
        assert [a["titulo"] for a in b.avisos] == ["Justificante sin subir · NAS"]
        assert "sin carpeta" in b.avisos[0]["cuerpo"]
        llamadas: list[int] = []
        monkeypatch.setattr(justificantes, "subir", lambda *a, **k: llamadas.append(1))
        c.subir_justificantes(b.params)
        assert llamadas == []
    assert _sesion(conn) == ("NAS", "pendiente")


def test_repetir_la_subida_no_duplica(conn: psycopg.Connection, tmp_path: Path) -> None:
    carpeta = _carpeta(tmp_path)
    _reservar(conn, carpeta)
    [(cid,)] = conn.execute("SELECT consulta_id FROM sesion_reserva").fetchall()
    justificantes.subir(conn, cid, str(carpeta), "NAS", tmp_path / "citas")
    assert len(_filas(conn)) == 1


def test_cada_motor_solo_reintenta_lo_suyo(conn: psycopg.Connection, tmp_path: Path) -> None:
    b = Banco(conn, resultado_reserva(reserva.RESERVADA))
    motores.alta(conn, "B", "pruebas")
    [(cid,)] = conn.execute(
        "INSERT INTO consulta (busqueda_id, inicio, fin, estado) SELECT id, now(), now(), 'HAY_CITA' "
        "FROM busqueda WHERE nombre = 'b1' RETURNING id"
    ).fetchall()
    citas.abrir_sesion(conn, cid)
    carpeta = _carpeta(tmp_path)
    conn.execute(
        "UPDATE sesion_reserva SET motor = 'B', justificante = 'pendiente', dir_capturas = %s", (str(carpeta),)
    )
    assert justificantes.pendientes(conn, "NAS") == []
    assert justificantes.pendientes(conn, "B") == [justificantes.Pendiente(cid, str(carpeta))]
    with coordinador(conn, lambda *_a: None, b.notificar) as c:
        c.subir_justificantes(b.params)
    assert _filas(conn) == []
    assert _sesion(conn) == ("B", "pendiente")


def test_solo_se_lee_dentro_de_citas(tmp_path: Path, conn: psycopg.Connection) -> None:
    fuera = tmp_path / "otra" / "20261220-101500-b1"
    fuera.mkdir(parents=True)
    (fuera / "justificante.png").write_bytes(PNG)
    for carpeta in ("../otra/20261220-101500-b1", "/etc", None, "20261220-101500-B1"):
        with pytest.raises(justificantes.SinJustificante):
            justificantes.subir(conn, 1, carpeta, "NAS", tmp_path / "citas")
    assert _filas(conn) == []


def test_la_tabla_exige_algo_y_un_motor_valido(conn: psycopg.Connection, tmp_path: Path) -> None:
    _reservar(conn, _carpeta(tmp_path))
    conn.execute("DELETE FROM justificante")
    [(cid,)] = conn.execute("SELECT consulta_id FROM sesion_reserva").fetchall()
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute("INSERT INTO justificante (consulta_id, motor) VALUES (%s, 'NAS')", (cid,))
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute("INSERT INTO justificante (consulta_id, motor, png) VALUES (%s, 'nas', 'x')", (cid,))
    with pytest.raises(psycopg.errors.CheckViolation):  # pendiente exige saber qué motor lo tiene
        conn.execute("UPDATE sesion_reserva SET motor = NULL")


def test_copia_local_valida(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CITA_JUSTIFICANTE_LOCAL", raising=False)
    assert justificantes.copia_local() == "conservar"
    monkeypatch.setenv("CITA_JUSTIFICANTE_LOCAL", "BORRAR")
    assert justificantes.copia_local() == "borrar"
    monkeypatch.setenv("CITA_JUSTIFICANTE_LOCAL", "tirar")
    with pytest.raises(ErrorConfiguracion, match="conservar o borrar"):
        justificantes.copia_local()
