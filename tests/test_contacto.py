import pytest

from cita_watcher.datos.contacto import (
    enmascarar_email,
    enmascarar_movil,
    validar_email,
    validar_movil,
)
from cita_watcher.errores import ErrorUsuario


@pytest.mark.parametrize(
    ("entrada", "esperado"),
    [
        ("612345678", "612345678"),
        ("712345678", "712345678"),
        ("+34 612 345 678", "612345678"),
        ("0034612345678", "612345678"),
        ("612-345-678", "612345678"),
        (" 612.345.678 ", "612345678"),
    ],
)
def test_validar_movil_normaliza(entrada: str, esperado: str) -> None:
    assert validar_movil(entrada) == esperado


@pytest.mark.parametrize(
    "entrada",
    ["912345678", "812345678", "12345678", "6123456789", "61234567", "", "6a2345678", "+99612345678"],
)
def test_validar_movil_rechaza(entrada: str) -> None:
    with pytest.raises(ErrorUsuario):
        validar_movil(entrada)


def test_validar_movil_no_repite_el_valor() -> None:
    with pytest.raises(ErrorUsuario) as exc:
        validar_movil("912345678")
    assert "912345678" not in str(exc.value)


@pytest.mark.parametrize("entrada", ["a@b.co", "ana.lopez@correo.es", " Ana@Correo.ES "])
def test_validar_email_acepta(entrada: str) -> None:
    assert validar_email(entrada) == entrada.strip()


@pytest.mark.parametrize("entrada", ["", "mal", "a@b", "a@@b.c", "a b@c.d", "@dominio.com", "sinarroba.com"])
def test_validar_email_rechaza(entrada: str) -> None:
    with pytest.raises(ErrorUsuario):
        validar_email(entrada)


def test_enmascarar_movil() -> None:
    assert enmascarar_movil("612345678") == "******678"


def test_enmascarar_email() -> None:
    assert enmascarar_email("ana.lopez@correo.es") == "a***@correo.es"
