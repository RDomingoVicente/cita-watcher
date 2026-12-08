import pytest

from cita_watcher.icp import clasificador as c
from cita_watcher.icp.pagina import analizar

from .fixtures_icp import FIXTURES, NIE, NOMBRE, con_titular, leer

PAGINAS = ["index.html", "citar", "acInfo", "acEntrada", "acValidarEntrada"]


@pytest.mark.parametrize("pagina", [*PAGINAS, "acCitar"])
def test_identifica_cada_fixture(pagina: str) -> None:
    assert c.identificar(analizar(leer(pagina))) == pagina


@pytest.mark.parametrize("pagina", PAGINAS)
def test_pagina_esperada_continua(pagina: str) -> None:
    r = c.clasificar(analizar(leer(pagina)), pagina)
    assert (r.estado, r.pagina) == (None, pagina)


def test_sin_cita() -> None:
    r = c.clasificar(analizar(leer("acCitar")), "acCitar")
    assert r.estado == c.SIN_CITA
    assert r.mensaje is not None and r.mensaje.startswith("En este momento no hay citas disponibles")
    assert "CL@VE" in r.mensaje  # la línea «sí hay con Cl@ve» se guarda para análisis
    assert "NOMBRE PRUEBA" not in r.mensaje and "Z0000000M" not in r.mensaje


def test_sin_cita_pagina_informacion_real() -> None:
    # Página real de ICP (23/11/2026): título «Información», aviso en .mf-msg__info,
    # sin «Paso 1 de 5» ni la línea de Cl@ve del fixture 06 sintético.
    p = analizar((FIXTURES / "06b-acCitar-informacion.html").read_text(encoding="utf-8"))
    assert c.identificar(p) == "acCitar"
    r = c.clasificar(p, "acCitar")
    assert r.estado == c.SIN_CITA
    assert r.mensaje is not None and r.mensaje.startswith("En este momento no hay citas disponibles")


def test_error_sistema_icp() -> None:
    # Página real de ICP (24/11/2026) en citar -> acInfo: título vacío, aviso en mf-msg__error.
    html = (
        '<html><head><title></title></head><body>'
        '<div class="mf-msg__error"><span>Se ha producido un error en el sistema, '
        'por favor inténtelo de nuevo.</span></div></body></html>'
    )
    r = c.clasificar(analizar(html), "acInfo")
    assert r.estado == c.ERROR_ICP
    assert r.detalle.get("tipo") == "error_sistema"
    assert r.mensaje is not None and "error en el sistema" in r.mensaje.lower()


def test_error_500_es_error_icp() -> None:
    html = (
        "<html><head><title>500 Internal Server Error</title></head>"
        "<body><h1>Internal Server Error</h1></body></html>"
    )
    assert c.clasificar(analizar(html), "acInfo").estado == c.ERROR_ICP


def test_challenge_f5_persistente_es_waf_rechazo() -> None:
    r = c.clasificar(analizar(leer("challenge_f5")), "index.html")
    assert (r.estado, r.detalle["tipo"], r.support_id) == (c.WAF_RECHAZO, "challenge_f5", "14541277773678967931")


@pytest.mark.parametrize("esperada", ["index.html", "citar", "acCitar"])
def test_limite_de_peticiones_es_waf_rechazo(esperada: str) -> None:
    # SINTÉTICA: texto del log del crawler (29/11/2026); el HTML real no se guardó.
    html = (
        "<html><head><title>429 Too Many Requests</title></head><body><h1>Too Many Requests</h1>"
        "<p>The user has sent too many requests in a given amount of time.</p></body></html>"
    )
    r = c.clasificar(analizar(html), esperada)
    assert (r.estado, r.detalle["tipo"]) == (c.WAF_RECHAZO, "limite_peticiones")
    assert r.mensaje and "too many requests" in r.mensaje.lower()


def test_rechazo_waf() -> None:
    html = (
        "<html><head><title>Request Rejected</title></head><body>The requested URL was rejected. "
        "Please consult with your administrator.<br><br>Your support ID is: 1234567890123456789"
        "<br><br><a href='javascript:history.back();'>[Go Back]</a></body></html>"
    )
    r = c.clasificar(analizar(html), "acCitar")
    assert (r.estado, r.detalle["tipo"], r.support_id) == (c.WAF_RECHAZO, "rechazo", "1234567890123456789")


@pytest.mark.parametrize("pagina", [*PAGINAS, "acCitar"])
def test_alert_captcha_oculto_no_es_captcha(pagina: str) -> None:
    html = leer(pagina)
    assert "alert_captcha" in html
    assert c.clasificar(analizar(html), pagina).estado != c.CAPTCHA


@pytest.mark.parametrize(
    "widget",
    [
        '<img id="imgCaptcha" src="/icpplus/captcha.jpg">',
        '<input type="text" name="txtCaptcha">',
        '<div class="g-recaptcha" data-sitekey="x"></div>',
        '<iframe src="https://www.google.com/recaptcha/api2/anchor"></iframe>',
    ],
)
def test_captcha_visible(widget: str) -> None:
    html = leer("acEntrada").replace("</form>", widget + "</form>", 1)
    assert c.clasificar(analizar(html), "acEntrada").estado == c.CAPTCHA


def test_acinfo_sin_clave() -> None:
    """Variante real sin Cl@ve (recogida de TIE, 08/12/2026): solo «Entrar»."""
    p = analizar(leer("acInfo_sin_clave"))
    assert "btnAccesoClave" not in p.elementos and p.elementos["btnEntrar"]["_tag"] == "input"
    assert c.identificar(p) == "acInfo"
    assert c.clasificar(p, "acInfo").estado is None
    # Un «btnEntrar» suelto con otro título no basta.
    otra = analizar(leer("acInfo_sin_clave").replace(c.TITULO_INFO, "Otra cosa"))
    assert c.identificar(otra) is None


def test_caducado_en_acinfo_no_es_sesion_caducada() -> None:
    html = leer("acInfo")
    assert "caducado" in html
    assert c.clasificar(analizar(html), "acInfo").estado is None


def test_aviso_de_sesion_caducada() -> None:
    html = leer("acCitar").replace("En este momento no hay citas disponibles", "Su sesión ha caducado")
    assert c.clasificar(analizar(html), "acCitar").estado == c.SESION_CADUCADA


def test_vuelta_a_index_es_sesion_caducada() -> None:
    r = c.clasificar(analizar(leer("index.html")), "acEntrada")
    assert (r.estado, r.detalle["tipo"]) == (c.SESION_CADUCADA, "vuelta_a_index")


def test_pagina_inesperada_es_desconocido() -> None:
    r = c.clasificar(analizar(leer("acInfo")), "acEntrada")
    assert r.estado == c.DESCONOCIDO
    assert r.detalle == {"motivo": "página inesperada", "esperada": "acEntrada", "identificada": "acInfo"}
    assert c.clasificar(analizar("<html><body>Error 500</body></html>"), "citar").estado == c.DESCONOCIDO


def test_hay_cita_variante_sintetica_con_opcion_vacia() -> None:
    """Variante sintética (la real está en test_reserva_reglas.py con 06c y 06d): la
    opción vacía «Selecciona» no cuenta como oficina."""
    selector = (
        '<select id="idSede"><option value="">Selecciona</option>'
        '<option value="4">CNP COMISARIA BURGOS, Avenida Castilla y León, 3, BURGOS</option></select>'
    )
    html = leer("acCitar").replace(
        '<p class="mf-msg__info">En este momento no hay citas disponibles para la reserva sin cl@ve.',
        selector + "<p>",
    )
    r = c.clasificar(analizar(html), "acCitar")
    assert r.estado == c.HAY_CITA
    assert r.ofertas == ["CNP COMISARIA BURGOS, Avenida Castilla y León, 3, BURGOS"]
    assert r.detalle == {"oficinas": ["4"]}


def test_accitar_sin_senal_es_desconocido() -> None:
    html = leer("acCitar").replace("En este momento no hay citas disponibles", "Mensaje nuevo de ICP")
    assert c.clasificar(analizar(html), "acCitar").estado == c.DESCONOCIDO


@pytest.mark.parametrize("pagina", ["acValidarEntrada", "acCitar"])
def test_identidad_nunca_en_texto_ni_mensaje(pagina: str) -> None:
    p = analizar(con_titular(pagina))
    assert p.identidad
    for texto in (p.texto, c.clasificar(p, "acCitar").mensaje or "", c.clasificar(p, "citar").mensaje or ""):
        assert NIE not in texto and "QUINTANILLA" not in texto.upper()
    assert NOMBRE  # usado


def test_mensaje_de_pagina_desconocida_sin_identidad() -> None:
    html = con_titular("acValidarEntrada").replace("Solicitar Cita", "Otra cosa")
    r = c.clasificar(analizar(html), "acValidarEntrada")
    assert r.estado == c.DESCONOCIDO
    assert NIE not in (r.mensaje or "") and "QUINTANILLA" not in (r.mensaje or "")


def test_cargador_f5_es_challenge_y_persistente_es_waf_rechazo() -> None:
    p = analizar(leer("challenge_f5_cargador"))
    assert p.challenge_f5 and c.identificar(p) is None
    r = c.clasificar(p, "index.html")
    assert (r.estado, r.detalle["tipo"]) == (c.WAF_RECHAZO, "challenge_f5")


def test_loaderconfig_en_una_pagina_de_icp_no_es_challenge() -> None:
    # acCitar también define loaderConfig: tiene texto y elementos, así que no cuenta.
    p = analizar(leer("acCitar"))
    assert 'window["loaderConfig"]' in leer("acCitar")
    assert not p.challenge_f5 and c.identificar(p) == "acCitar"
