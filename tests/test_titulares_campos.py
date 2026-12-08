"""Validación de los datos del titular de la 0024 (tipo de documento, pasaporte, año de
nacimiento y caducidad de la tarjeta), sin base."""

from __future__ import annotations

from datetime import date

import pytest

from cita_watcher.datos import titulares
from cita_watcher.errores import ErrorUsuario

HOY = date(2026, 12, 8)


def test_tipo_de_documento() -> None:
    assert titulares.validar_tipo_documento("") == "nie"
    assert titulares.validar_tipo_documento(" Pasaporte ") == "pasaporte"
    with pytest.raises(ErrorUsuario, match="NIE o pasaporte"):
        titulares.validar_tipo_documento("dni")


@pytest.mark.parametrize(("texto", "esperado"), [("ab 123-456", "AB123456"), ("123456789", "123456789"),
                                                 ("x1234", "X1234")])
def test_pasaporte_valido(texto: str, esperado: str) -> None:
    assert titulares.validar_documento("pasaporte", texto) == esperado


@pytest.mark.parametrize("texto", ["", "AB12", "ABC1234567", "AB.12345", "ÑA12345"])
def test_pasaporte_no_valido_sin_repetir_el_valor(texto: str) -> None:
    with pytest.raises(ErrorUsuario) as exc:
        titulares.validar_documento("pasaporte", texto)
    assert not texto or texto not in str(exc.value)


def test_el_nie_se_sigue_validando_con_su_letra() -> None:
    assert titulares.validar_documento("nie", "x1234567-l") == "X1234567L"
    with pytest.raises(ErrorUsuario):
        titulares.validar_documento("nie", "X1234567A")


def test_anno_de_nacimiento() -> None:
    assert titulares.validar_anno_nacimiento("", HOY) is None
    assert titulares.validar_anno_nacimiento(" 1985 ", HOY) == 1985
    assert titulares.validar_anno_nacimiento("2026", HOY) == 2026
    for malo, mensaje in (("85", "cuatro cifras"), ("19a5", "cuatro cifras"), ("1899", "fuera de rango"),
                          ("2027", "fuera de rango")):
        with pytest.raises(ErrorUsuario, match=mensaje):
            titulares.validar_anno_nacimiento(malo, HOY)


def test_caducidad_de_la_tarjeta() -> None:
    assert titulares.validar_caducidad_tarjeta("") is None
    assert titulares.validar_caducidad_tarjeta("31/03/2027") == date(2027, 3, 31)
    assert titulares.validar_caducidad_tarjeta("1/3/2027") == date(2027, 3, 1)
    assert titulares.validar_caducidad_tarjeta("2027-03-31") == date(2027, 3, 31)  # <input type=date>
    for malo, mensaje in (("31/02/2027", "no válida"), ("2027/03/31", "no válida"), ("mañana", "no válida"),
                          ("01/01/1980", "fuera de rango")):
        with pytest.raises(ErrorUsuario, match=mensaje):
            titulares.validar_caducidad_tarjeta(malo)


def test_el_repr_no_muestra_los_datos_nuevos() -> None:
    datos = titulares.DatosTitular("tf", "AB123456", "Zacarías Quintanilla", "MARRUECOS",
                                   tipo_documento="pasaporte", anno_nacimiento=1961,
                                   caducidad_tarjeta=date(2031, 7, 19))
    texto = repr(datos)
    assert "1961" not in texto and "2031" not in texto and "AB123456" not in texto
