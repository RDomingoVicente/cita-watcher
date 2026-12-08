import pytest

from cita_watcher.icp.ofuscar import MARCA, ErrorOfuscacion, Ofuscador
from cita_watcher.icp.pagina import analizar

from .fixtures_icp import FICHEROS, NIE, NOMBRE, con_titular, leer


def limpio(html: str) -> None:
    assert NIE not in html and NIE.lower() not in html and "7654321" not in html
    for palabra in ("ZACARÍAS", "ZACARIAS", "QUINTANILLA", "ÉBANO", "EBANO", "&Eacute;BANO", "Zacar&iacute;as"):
        assert palabra.lower() not in html.lower(), palabra


@pytest.mark.parametrize("pagina", list(FICHEROS))
def test_fixtures_quedan_limpias_e_idempotente(pagina: str) -> None:
    o = Ofuscador(NIE, NOMBRE)
    una = o.html(leer(pagina))
    assert una.startswith(MARCA)
    assert o.html(una) == una
    o.comprobar(una)
    Ofuscador().comprobar(una)


@pytest.mark.parametrize(
    "identidad",
    [
        f"{NOMBRE.upper()} - {NIE}",
        f"{NOMBRE} - {NIE.lower()}",
        "ZACAR&Iacute;AS QUINTANILLA &Eacute;BANO - Y-7654321-G",
        "ZACAR&#205;AS QUINTANILLA &#xC9;BANO - Y 7654321 G",
        "ZACARIAS QUINTANILLA EBANO - Y7654321G",
    ],
)
@pytest.mark.parametrize("pagina", ["acValidarEntrada", "acCitar"])
def test_titular_inyectado_desaparece(pagina: str, identidad: str) -> None:
    html = con_titular(pagina, identidad)
    o = Ofuscador(NIE, NOMBRE)
    with pytest.raises(ErrorOfuscacion) as exc:
        o.comprobar(html)
    assert NIE not in str(exc.value) and "QUINTANILLA" not in str(exc.value).upper()
    resultado = o.html(html)
    limpio(resultado)
    o.comprobar(resultado)
    assert "NOMBRE PRUEBA - Z0000000M" in resultado
    # La página sigue siendo la misma para el clasificador.
    assert analizar(resultado).titulo == "Opciones de la cita"


def test_nombre_fuera_de_la_linea_de_identidad_y_palabras_sueltas() -> None:
    html = leer("acCitar").replace(
        "</body>", "<p>Hola Quintanilla, tu cita (zacarías) para y7654321g</p></body>"
    )
    resultado = Ofuscador(NIE, NOMBRE).html(html)
    limpio(resultado)
    assert "Hola XXXX" in resultado


def test_campos_de_acentrada_vacios() -> None:
    html = leer("acEntrada")
    html = html.replace('id="txtIdCitado"', f'id="txtIdCitado" value="{NIE}"', 1)
    html = html.replace('id="txtDesCitado"', 'id="txtDesCitado" value="Persona Desconocida Otra"', 1)
    resultado = Ofuscador().html(html)  # sin datos del titular: se vacían igual
    assert NIE not in resultado and "Persona Desconocida Otra" not in resultado
    assert analizar(resultado).valor("txtIdCitado") == ""
    assert analizar(resultado).valor("txtDesCitado") == ""


@pytest.mark.parametrize("documento", ["X1234567L", "x-1234567-l", "12345678Z", "12345678-z"])
def test_formas_genericas_de_nie_y_dni(documento: str) -> None:
    o = Ofuscador()
    texto = f"Documento {documento}."
    assert o.restos(texto)
    assert not o.restos(o.texto(texto))
    assert documento not in o.texto(texto)


@pytest.mark.parametrize("texto", ["support ID is: 14541277773678967931", "a1234567890bf", "Ley 14/2013", "TSPD/083a28b6"])
def test_sin_falsos_positivos(texto: str) -> None:
    assert Ofuscador(NIE, NOMBRE).restos(texto) == []
    assert Ofuscador(NIE, NOMBRE).texto(texto) == texto


def test_particulas_no_se_sustituyen() -> None:
    o = Ofuscador("X1234567L", "Ana de los Ríos del Campo")
    resultado = o.texto("Identidad del usuario de los Ríos y ANA DEL CAMPO")
    assert resultado.startswith("Identidad del usuario de los XXXX")
    assert "Ríos" not in resultado and "CAMPO" not in resultado and "ANA" not in resultado


def test_anno_de_nacimiento_y_caducidad() -> None:
    """0024 (08/12/2026): el año suelto y la fecha en sus formatos; el año dentro de una
    fecha (la de un aviso) no se toca."""
    from datetime import date

    o = Ofuscador(NIE, NOMBRE, 1961, date(2031, 7, 19))
    texto = "nacido en 1961; caduca el 19/07/2031 (2031-07-19, 19/7/2031); aviso del 08/12/1961 a las 14:02"
    limpio = o.texto(texto)
    for dato in ("en 1961;", "19/07/2031", "2031-07-19", "19/7/2031"):
        assert dato not in limpio
    assert "08/12/1961" in limpio  # no es el año suelto
    assert o.restos(texto) and not o.restos(limpio)
    html = o.html('<input id="txtAnnoCitado" name="txtAnnoCitado" value="1961">'
                  '<input id="txtFecha" name="txtFecha" value="19/07/2031">')
    assert "1961" not in html and "2031" not in html
    o.comprobar(html)
    # Sin esos datos, nada cambia: otros años siguen como estaban.
    assert Ofuscador(NIE, NOMBRE).texto("en 1961") == "en 1961"
