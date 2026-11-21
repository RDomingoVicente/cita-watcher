import pytest

from cita_watcher.datos.nie import (
    alias_revela_datos,
    enmascarar_nie,
    letra_control,
    normalizar_nie,
    palabras_nombre,
    validar_nie,
)
from cita_watcher.errores import ErrorUsuario


def nie_valido(prefijo: str, cifras: str) -> str:
    base = prefijo + cifras
    return base + letra_control(base)


@pytest.mark.parametrize(
    ("nie", "letra"),
    [
        # X → 0, Y → 1, Z → 2; letra = TRWAGMYFPDXBNJZSQVHLCKE[número % 23]
        ("X0000000", "T"),  # 0 % 23 = 0
        ("X0000023", "T"),  # 23 % 23 = 0
        ("X0000001", "R"),
        ("Y0000000", "Z"),  # 10000000 % 23 = 14 → Z
        ("Z0000000", "M"),  # 20000000 % 23 = 5 → M
        ("X1234567", "L"),  # 1234567 % 23 = 19 → L
    ],
)
def test_letra_control(nie: str, letra: str) -> None:
    assert letra_control(nie) == letra


def test_validar_normaliza() -> None:
    assert validar_nie(" x-1234567-l ") == "X1234567L"
    assert normalizar_nie("y.0000000.z") == "Y0000000Z"


@pytest.mark.parametrize("texto", ["", "X123456L", "X12345678L", "A1234567L", "X1234567", "12345678Z", "X123456LL"])
def test_formato_invalido(texto: str) -> None:
    with pytest.raises(ErrorUsuario, match="formato"):
        validar_nie(texto)


def test_letra_incorrecta_no_repite_el_valor() -> None:
    with pytest.raises(ErrorUsuario) as exc:
        validar_nie("X1234567A")
    assert "letra de control" in str(exc.value)
    assert "1234567" not in str(exc.value)


def test_todas_las_letras_validas_y_las_demas_no() -> None:
    base = "Z7654321"
    buena = letra_control(base)
    assert validar_nie(base + buena) == base + buena
    for letra in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
        if letra != buena:
            with pytest.raises(ErrorUsuario):
                validar_nie(base + letra)


def test_enmascarar_nie() -> None:
    assert enmascarar_nie("Z1234567X") == "Z12*****X"
    assert "34567" not in enmascarar_nie(nie_valido("Y", "1234567"))


def test_palabras_nombre_sin_acentos_ni_particulas() -> None:
    assert palabras_nombre("María José de las Heras Núñez") == ["maria", "jose", "heras", "nunez"]


@pytest.mark.parametrize(
    ("alias", "revela"),
    [
        ("db-huella", False),
        ("x1234567", True),
        ("titular-1234567", True),
        ("heras-burgos", True),
        ("nunez", True),
        ("mj-burgos", False),
    ],
)
def test_alias_revela_datos(alias: str, revela: bool) -> None:
    assert alias_revela_datos(alias, "X1234567L", "María José de las Heras Núñez") is revela
