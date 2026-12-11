import pytest

from cita_watcher.icp import urls
from cita_watcher.icp.urls import Decision

O = urls.ORIGEN


@pytest.mark.parametrize(
    "url",
    [
        f"{O}/icpplus/index.html",
        f"{O}/icpplus/citar?p=9&locale=es",
        f"{O}/icpplus/acInfo",
        f"{O}/icpplus/acEntrada",
        f"{O}/icpplus/acValidarEntrada",
        f"{O}/icpplus/acCitar",
        # Madrid y Barcelona (2e-2): mismas páginas con otro sufijo.
        f"{O}/icpplustiem/citar?p=28&locale=es",
        f"{O}/icpplustiem/acEntrada",
        f"{O}/icpplustieb/citar?p=8&locale=es",
        f"{O}/icpplustieb/acInfo",
    ],
)
def test_navegaciones_permitidas(url: str) -> None:
    assert urls.decidir(url, "document") is Decision.PERMITIR


@pytest.mark.parametrize(
    "url",
    [
        f"{O}/icpplus/acVerFormulario",  # siguiente paso: solo en sesión de reserva (1d)
        f"{O}/icpplus/acOfertarCita",
        f"{O}/icpplus/salirInicio",
        f"{O}/icpplus/politicaCookies",
        f"{O}/icpplus/",
        f"{O}/icpplus/acInfo/../acClave",
        f"{O}/icpplus/acEntradaClave",
        f"{O}/icpplus/citar?p=9&cl%40ve=1",
        f"{O}/icpplus/acCertificado",
        f"{O}/icpco/citar?p=8&locale=es",  # otra aplicación: prefijo no admitido aún
        f"{O}/icpplustie/acEntrada",
        f"{O}/icpplustiem/acVerFormulario",  # reserva: tampoco con otro sufijo
        f"{O}/icpplustiemx/citar",
        f"{O}/icpplustieb",
        f"http://{urls.HOST}/icpplus/index.html",
        f"https://{urls.HOST}:8443/icpplus/index.html",
        "https://pasarela.clave.gob.es/Proxy2/ServiceProvider",
        "https://otro.example/icpplus/index.html",
        "https://mptmd.sede.gob.es/",
    ],
)
def test_navegaciones_fuera_de_la_lista(url: str) -> None:
    assert urls.decidir(url, "document") is Decision.VIOLACION


@pytest.mark.parametrize(
    ("url", "tipo", "decision"),
    [
        (f"{O}/icpplus/resources/js/icp-7.37.min.js?v=V%207.53", "script", Decision.PERMITIR),
        (f"{O}/icpplus/resources/css/estilos.css", "stylesheet", Decision.PERMITIR),
        (f"{O}/icpplus/ruxitagentjs_ICANVfghqru_10349261020121938.js", "script", Decision.PERMITIR),
        (f"{O}/TSPD/083a28b6?type=17", "script", Decision.PERMITIR),
        (f"{O}/TSPD/?type=25", "stylesheet", Decision.PERMITIR),
        (f"{O}/TSPD/08a3", "xhr", Decision.PERMITIR),
        (f"{O}/icpplus/acInfo", "xhr", Decision.BLOQUEAR),
        (f"{O}/icpplus/cargaTramites", "xhr", Decision.BLOQUEAR),
        ("http://127.0.0.1:8888/404", "script", Decision.BLOQUEAR),  # sondeo local del script de F5
        (f"{O}/icpplus/resources/js/a.js;jsessionid=ABC.x_1", "script", Decision.PERMITIR),
        (f"{O}/icpplus/rb_bf123", "fetch", Decision.BLOQUEAR),
        (f"{O}/icpplus/acClave", "xhr", Decision.BLOQUEAR),
        (f"{O}/otra/cosa.js", "script", Decision.BLOQUEAR),
        ("https://cdn.jsdelivr.net/npm/bootstrap-icons@1.5.0/font/bootstrap-icons.css", "stylesheet", Decision.BLOQUEAR),
        ("https://ssl.google-analytics.com/ga.js", "script", Decision.BLOQUEAR),
        ("https://otro.example/x.png", "image", Decision.BLOQUEAR),
        (f"http://{urls.HOST}/icpplus/resources/js/a.js", "script", Decision.BLOQUEAR),
    ],
)
def test_recursos(url: str, tipo: str, decision: Decision) -> None:
    assert urls.decidir(url, tipo) is decision


def test_pagina_y_resumen() -> None:
    assert urls.pagina(f"{O}/icpplus/citar?p=9&locale=es") == "citar"
    assert urls.pagina(f"{O}/icpplus/acVerFormulario") is None
    assert urls.resumen(f"{O}/icpplus/citar?p=9&locale=es#x") == f"{O}/icpplus/citar"


MENSAJES = f"{O}/icpplus/muestraMensajesTramite"


@pytest.mark.parametrize(
    ("tipo", "metodo", "desde", "decision"),
    [
        ("xhr", "POST", "citar", Decision.PERMITIR),
        ("fetch", "post", "citar", Decision.PERMITIR),
        ("xhr", "GET", "citar", Decision.BLOQUEAR),
        ("xhr", "POST", "acInfo", Decision.BLOQUEAR),
        ("xhr", "POST", None, Decision.BLOQUEAR),
        ("document", "POST", "citar", Decision.VIOLACION),  # nunca como navegación
        ("document", "GET", "citar", Decision.VIOLACION),
    ],
)
def test_muestra_mensajes_tramite_solo_en_segundo_plano_desde_citar(
    tipo: str, metodo: str, desde: str | None, decision: Decision
) -> None:
    assert urls.decidir(MENSAJES, tipo, metodo, desde) is decision
    assert urls.decidir(MENSAJES, tipo, metodo, desde, marco_principal=False) is decision


def test_otro_prefijo_no_admite_muestra_mensajes() -> None:
    assert urls.decidir(f"{O}/icpco/muestraMensajesTramite", "xhr", "POST", "citar") is Decision.BLOQUEAR


def test_prefijos_de_madrid_y_barcelona() -> None:
    assert urls.prefijo(f"{O}/icpplustiem/citar?p=28") == "/icpplustiem/"
    assert urls.prefijo(f"{O}/icpplustieb/acInfo;jsessionid=A.n1") == "/icpplustieb/"
    assert urls.prefijo(f"{O}/icpplus/citar") == "/icpplus/"
    assert urls.prefijo(f"{O}/icpco/citar") is None
    assert urls.prefijo(f"https://otro.example/icpplus/citar") is None
    # Vigilar, solo lo verificado (Madrid y Barcelona, desde el 10/12/2026); y siempre
    # dentro de la lista cerrada.
    assert urls.PREFIJOS_VIGILANCIA == ("/icpplus/", "/icpplustiem/", "/icpplustieb/")
    assert set(urls.PREFIJOS_VIGILANCIA) <= set(urls.PREFIJOS_ADMITIDOS)
    assert urls.decidir(f"{O}/icpplustiem/muestraMensajesTramite", "xhr", "POST", "citar") is Decision.PERMITIR
    assert urls.decidir(f"{O}/icpplustiem/resources/js/a.js", "script") is Decision.PERMITIR


def test_tspd_como_documento_solo_en_iframe() -> None:
    assert urls.decidir(f"{O}/TSPD/?type=25", "document", marco_principal=False) is Decision.PERMITIR
    assert urls.decidir(f"{O}/TSPD/?type=25", "document", marco_principal=True) is Decision.VIOLACION
    assert urls.decidir("https://otro.example/TSPD/", "document", marco_principal=False) is Decision.VIOLACION
    # Un iframe a cualquier otra cosa fuera de la lista sigue siendo violación.
    assert urls.decidir(f"{O}/icpplus/acVerFormulario", "document", marco_principal=False) is Decision.VIOLACION


def test_jsessionid_en_la_ruta() -> None:
    assert urls.pagina(f"{O}/icpplus/citar;jsessionid=ABC.n1?p=9") == "citar"
    assert urls.resumen(f"{O}/icpplus/a.js;jsessionid=ABC.n1?v=1") == f"{O}/icpplus/a.js"


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:8888/404",
        "http://localhost:8080/x",
        "https://api.localhost/x",
        "http://[::1]:8888/x",
        "http://192.168.1.10/x",
        "http://10.0.0.1/x",
        "http://172.16.5.4/x",
        "http://169.254.1.1/x",
        "http://0.0.0.0/x",
    ],
)
def test_red_local(url: str) -> None:
    assert urls.red_local(url)
    assert urls.decidir(url, "script") is Decision.BLOQUEAR
    assert urls.decidir(url, "xhr") is Decision.BLOQUEAR
    assert urls.decidir(url, "document") is Decision.VIOLACION


@pytest.mark.parametrize("url", [f"{O}/icpplus/index.html", "https://ssl.google-analytics.com/ga.js", "https://8.8.8.8/"])
def test_no_es_red_local(url: str) -> None:
    assert not urls.red_local(url)
