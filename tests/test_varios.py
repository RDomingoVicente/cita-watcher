"""Ficheros de migración, repr seguro y validación de argumentos sin base."""

from pathlib import Path

import pytest

from cita_watcher import cli, db
from cita_watcher.datos.titulares import DatosTitular
from cita_watcher.errores import ErrorMigracion

RAIZ = Path(__file__).resolve().parents[1]
MIGRACIONES = RAIZ / "db" / "migrations"


def test_migraciones_nombres_y_hash(tmp_path: Path) -> None:
    ficheros = db.ficheros_migracion(MIGRACIONES)
    assert ficheros[0].name == "0001_inicial.sql"
    lf = tmp_path / "lf.sql"
    crlf = tmp_path / "crlf.sql"
    lf.write_bytes(b"SELECT 1;\nSELECT 2;\n")
    crlf.write_bytes(b"SELECT 1;\r\nSELECT 2;\r\n")
    assert db.hash_migracion(lf) == db.hash_migracion(crlf)


def test_migraciones_duplicadas(tmp_path: Path) -> None:
    (tmp_path / "0001_a.sql").write_text("")
    (tmp_path / "0001_b.sql").write_text("")
    with pytest.raises(ErrorMigracion):
        db.ficheros_migracion(tmp_path)


def test_repr_de_datos_titular_no_muestra_datos() -> None:
    datos = DatosTitular("tf", "X1234567L", "Zacarías Quintanilla", "MARRUECOS")
    for texto in (repr(datos), str(datos), f"{datos}"):
        assert "1234567" not in texto
        assert "Zacarías" not in texto and "Quintanilla" not in texto


@pytest.mark.parametrize(
    "argv",
    [
        ["busqueda", "horario", "b", "--dias", "1-5", "--desde", "08:00"],
        ["busqueda", "horario", "b", "--cancelar-programado", "--dias", "1-5"],
        ["busqueda", "horario", "b", "--cancelar-programado", "--intervalo", "10"],
        ["busqueda", "horario", "b", "--dias", "9", "--desde", "08:00", "--hasta", "14:00",
         "--intervalo", "10", "--jitter", "2"],
        ["busqueda", "horario", "b", "--dias", "1", "--desde", "08:00", "--hasta", "14:00",
         "--intervalo", "4", "--jitter", "0"],
    ],
)
def test_horario_argumentos_invalidos_sin_tocar_la_base(argv: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
    def no_conectar(*_: object, **__: object) -> None:
        raise AssertionError("no debe conectar")

    monkeypatch.setattr(db, "conectar", no_conectar)
    assert cli.main(argv) == 1


def test_titular_alta_no_admite_datos_como_argumentos() -> None:
    with pytest.raises(SystemExit):
        cli.main(["titular", "alta", "X1234567L"])
