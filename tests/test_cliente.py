"""Cliente de ICP con Firefox headless contra las fixtures (sin red: todo con route).

El route del test se registra antes que el del cliente: el filtro del cliente se
ejecuta primero y solo cede (fallback) lo permitido. Cualquier petición que llegue
al servidor de fixtures fuera de lo esperado queda registrada y el test lo comprueba.
"""

from __future__ import annotations

import random
from collections.abc import Iterator
from datetime import UTC, datetime
from urllib.parse import urlsplit

import pytest

sync_api = pytest.importorskip("playwright.sync_api")

from cita_watcher.icp import cliente as cliente_mod  # noqa: E402
from cita_watcher.icp import urls  # noqa: E402
from cita_watcher.icp.cliente import ClienteICP, ErrorListaCerrada  # noqa: E402
from cita_watcher.icp.intervalo import PermisoRecorrido  # noqa: E402

from .fixtures_icp import FIXTURES, leer  # noqa: E402

PAGINAS = {f"/icpplus/{p}": p for p in urls.PAGINAS}
JS = FIXTURES / "js"
_ids = iter(range(1_000_000, 2_000_000))


def permiso() -> PermisoRecorrido:
    return PermisoRecorrido(next(_ids), datetime.now(UTC), "probar")


class Servidor:
    """Sirve fixtures. `vistas`: (método, ruta, tipo) de todo lo que le llega."""

    def __init__(self) -> None:
        self.vistas: list[tuple[str, str, str]] = []

    def __call__(self, route: sync_api.Route) -> None:
        peticion = route.request
        partes = urlsplit(peticion.url)
        self.vistas.append((peticion.method, f"{partes.netloc}{partes.path}", peticion.resource_type))
        ruta = urls.PATRON_JSESSIONID.sub("", partes.path)
        if partes.netloc != urls.HOST:
            route.abort()
        elif ruta in PAGINAS:
            route.fulfill(status=200, content_type="text/html; charset=utf-8", body=leer(PAGINAS[ruta]))
        elif ruta == "/icpplus/muestraMensajesTramite":
            route.fulfill(status=200, content_type="text/html", body='<div id="divMensajesTramite"></div>')
        elif ruta.startswith("/TSPD/") or "ruxitagentjs" in ruta:
            route.fulfill(status=200, content_type="application/javascript", body="")
        elif (JS / ruta.lstrip("/")).is_file():
            route.fulfill(status=200, content_type="application/javascript", body=(JS / ruta.lstrip("/")).read_bytes())
        else:
            route.fulfill(status=404, body="")

    def hosts(self) -> set[str]:
        return {r.split("/")[0] for _, r, _ in self.vistas}


@pytest.fixture(scope="module")
def navegador() -> Iterator[sync_api.Browser]:
    with sync_api.sync_playwright() as p:
        try:
            b = p.firefox.launch(headless=True)
        except sync_api.Error as exc:
            pytest.skip(f"Firefox de Playwright no disponible: {exc.message.splitlines()[0]}")
        yield b
        b.close()


@pytest.fixture
def entorno(navegador: sync_api.Browser) -> Iterator[tuple[sync_api.BrowserContext, Servidor]]:
    contexto = navegador.new_context(**cliente_mod.OPCIONES_CONTEXTO)
    servidor = Servidor()
    contexto.route("**/*", servidor)  # antes que el cliente
    yield contexto, servidor
    contexto.close()


def nuevo(contexto: sync_api.BrowserContext) -> ClienteICP:
    return ClienteICP(contexto, permiso(), pausa_s=(0, 0))


def test_abre_index_y_bloquea_terceros(entorno: tuple[sync_api.BrowserContext, Servidor]) -> None:
    contexto, servidor = entorno
    c = nuevo(contexto)
    pagina = c.abrir()
    assert pagina.title() == "Proceso automático para la solicitud de cita previa"
    assert not c.violaciones
    assert servidor.hosts() == {urls.HOST}  # nada de terceros llegó a salir
    assert any("google-analytics" in b for b in c.bloqueadas)
    assert any("jsdelivr" in b for b in c.bloqueadas)
    assert ("GET", f"{urls.HOST}/icpplus/index.html", "document") in servidor.vistas
    c.cerrar()


def test_navegacion_fuera_de_la_lista_se_aborta_y_detiene(entorno: tuple[sync_api.BrowserContext, Servidor]) -> None:
    contexto, servidor = entorno
    c = nuevo(contexto)
    pagina = c.abrir()
    antes = len(servidor.vistas)
    with pytest.raises(sync_api.Error):
        pagina.goto(f"{urls.ORIGEN}/icpplus/acVerFormulario")
    assert c.violaciones == [f"{urls.ORIGEN}/icpplus/acVerFormulario"]
    assert c.detenido
    with pytest.raises(ErrorListaCerrada):
        c.comprobar()
    # Detenido: ni siquiera lo permitido sale ya.
    with pytest.raises(sync_api.Error):
        pagina.goto(f"{urls.ORIGEN}/icpplus/citar?p=9&locale=es")
    assert len(servidor.vistas) == antes


def test_clave_nunca(entorno: tuple[sync_api.BrowserContext, Servidor]) -> None:
    contexto, servidor = entorno
    c = nuevo(contexto)
    pagina = c.abrir()
    with pytest.raises(sync_api.Error):
        pagina.goto("https://pasarela.clave.gob.es/Proxy2/ServiceProvider")
    assert c.detenido
    assert "pasarela.clave.gob.es" not in servidor.hosts()


def test_muestra_mensajes_tramite_solo_desde_citar(entorno: tuple[sync_api.BrowserContext, Servidor]) -> None:
    contexto, servidor = entorno
    c = nuevo(contexto)
    pagina = c.abrir()
    js = "() => fetch('/icpplus/muestraMensajesTramite', {method: 'POST', body: 'tramite=4010'}).then(r => r.status, () => 'error')"
    assert pagina.evaluate(js) == "error"  # desde index: bloqueada
    pagina.goto(f"{urls.ORIGEN}/icpplus/citar?p=9&locale=es")
    assert pagina.evaluate(js) == 200
    assert pagina.evaluate(js.replace("'POST'", "'GET'").replace(", body: 'tramite=4010'", "")) == "error"
    llegadas = [v for v in servidor.vistas if v[1].endswith("/muestraMensajesTramite")]
    assert llegadas == [("POST", f"{urls.HOST}/icpplus/muestraMensajesTramite", "fetch")]
    assert not c.violaciones
    # Como navegación, nunca.
    with pytest.raises(sync_api.Error):
        pagina.goto(f"{urls.ORIGEN}/icpplus/muestraMensajesTramite")
    assert c.violaciones == [f"{urls.ORIGEN}/icpplus/muestraMensajesTramite"]


def test_un_recorrido_por_permiso(entorno: tuple[sync_api.BrowserContext, Servidor]) -> None:
    contexto, _ = entorno
    p = permiso()
    c = ClienteICP(contexto, p, pausa_s=(0, 0))
    c.abrir()
    with pytest.raises(RuntimeError, match="un recorrido por permiso"):
        c.abrir()
    with pytest.raises(RuntimeError, match="ya se usó"):
        ClienteICP(contexto, p)
    with pytest.raises(TypeError):
        ClienteICP(contexto, object())  # type: ignore[arg-type]


def test_pausa_entre_pasos(entorno: tuple[sync_api.BrowserContext, Servidor]) -> None:
    contexto, _ = entorno
    esperas: list[float] = []
    c = ClienteICP(contexto, permiso(), dormir=esperas.append, azar=random.Random(1))
    c.pausa()
    c.pausa()
    assert len(esperas) == 2 and all(2.0 <= e <= 6.0 for e in esperas)
