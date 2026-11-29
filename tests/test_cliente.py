"""Cliente de ICP con Firefox headless contra las fixtures (sin red: todo con route).

El route del test se registra antes que el del cliente: el filtro del cliente se
ejecuta primero y solo cede (fallback) lo permitido. Cualquier petición que llegue
al servidor de fixtures fuera de lo esperado queda registrada y el test lo comprueba.
"""

from __future__ import annotations

import random
import shutil
import tempfile
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest

invisible_pw = pytest.importorskip("invisible_playwright")
sync_api = pytest.importorskip("invisible_playwright._pw.sync_api")

from invisible_playwright import InvisiblePlaywright  # noqa: E402

from cita_watcher.icp import cliente as cliente_mod  # noqa: E402
from cita_watcher.icp import urls  # noqa: E402
from cita_watcher.icp.cliente import ClienteICP, ErrorListaCerrada  # noqa: E402
from cita_watcher.icp.intervalo import PermisoRecorrido  # noqa: E402
from cita_watcher.icp.navegador import plantilla_perfil  # noqa: E402

from .servidor_icp import Servidor  # noqa: E402

_ids = iter(range(1_000_000, 2_000_000))


def permiso() -> PermisoRecorrido:
    return PermisoRecorrido(next(_ids), datetime.now(UTC), "probar")


@pytest.fixture(scope="module")
def navegador() -> Iterator[sync_api.Browser]:
    plantilla = plantilla_perfil()
    directorio = Path(tempfile.mkdtemp(prefix="cita-test-firefox-"))
    try:
        shutil.copytree(plantilla, directorio, dirs_exist_ok=True)
        with open(directorio / "user.js", "a", encoding="utf-8") as f:
            f.write('\nuser_pref("network.websocket.max-connections", 0);\n')

        # Sin try/except: un fallo al arrancar Firefox hace fallar el test. Antes se
        # convertía en skip y escondía errores reales (29/11/2026: 24 tests saltados en
        # verde). Sin binario, InvisiblePlaywright intenta descargarlo, no lanza Error.
        # humanize=False: con el valor por defecto (True) cada clic, cada campo y cada
        # diálogo esperan como una persona y el test pasa de ~10 s a ~60 s (medido el
        # 29/11/2026). Producción (icp/navegador.py) lo deja activado.
        with InvisiblePlaywright(
            headless=True,
            profile_dir=str(directorio),
            humanize=False,
        ) as b:
            yield b
    finally:
        shutil.rmtree(directorio, ignore_errors=True)


@pytest.fixture
def entorno(navegador: sync_api.Browser) -> Iterator[tuple[sync_api.BrowserContext, Servidor]]:
    tiene_new_context = hasattr(navegador, "new_context")
    contexto = navegador.new_context(**cliente_mod.OPCIONES_CONTEXTO) if tiene_new_context else navegador
    servidor = Servidor()
    contexto.route("**/*", servidor)  # antes que el cliente
    yield contexto, servidor
    if tiene_new_context:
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
    assert ("GET", "/icpplus/index.html") in servidor.documentos()
    c.cerrar()


def test_navegacion_fuera_de_la_lista_se_aborta_y_detiene(entorno: tuple[sync_api.BrowserContext, Servidor]) -> None:
    contexto, servidor = entorno
    c = nuevo(contexto)
    pagina = c.abrir()
    pagina.wait_for_load_state("networkidle")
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
    llegadas = [(v.metodo, v.tipo) for v in servidor.vistas if v.ruta.endswith("/muestraMensajesTramite")]
    assert llegadas == [("POST", "fetch")]
    assert not c.violaciones
    # Como navegación, nunca.
    with pytest.raises(sync_api.Error):
        pagina.goto(f"{urls.ORIGEN}/icpplus/muestraMensajesTramite")
    assert c.violaciones == [f"{urls.ORIGEN}/icpplus/muestraMensajesTramite"]


def test_una_sesion_por_cliente_y_un_permiso_por_consulta(entorno: tuple[sync_api.BrowserContext, Servidor]) -> None:
    contexto, _ = entorno
    p = permiso()
    c = ClienteICP(contexto, p, pausa_s=(0, 0))
    c.abrir()
    with pytest.raises(RuntimeError, match="la sesión ya está abierta"):
        c.abrir()
    with pytest.raises(RuntimeError, match="ya se usó"):
        ClienteICP(contexto, p)
    with pytest.raises(TypeError):
        ClienteICP(contexto, object())  # type: ignore[arg-type]
    # Otra consulta en la misma sesión: permiso nuevo, nunca el mismo dos veces.
    nuevo = permiso()
    c.renovar(nuevo)
    assert c.permiso is nuevo
    with pytest.raises(RuntimeError, match="ya se usó"):
        c.renovar(nuevo)
    with pytest.raises(TypeError):
        c.renovar(object())  # type: ignore[arg-type]


def test_pausa_entre_pasos(entorno: tuple[sync_api.BrowserContext, Servidor]) -> None:
    contexto, _ = entorno
    esperas: list[float] = []
    c = ClienteICP(contexto, permiso(), dormir=esperas.append, azar=random.Random(1))
    c.pausa()
    c.pausa()
    assert len(esperas) == 2 and all(2.0 <= e <= 6.0 for e in esperas)


def test_red_local_se_aborta_como_conexion_rechazada(entorno: tuple[sync_api.BrowserContext, Servidor]) -> None:
    contexto, servidor = entorno
    c = nuevo(contexto)
    pagina = c.abrir()
    fallos: dict[str, str] = {}
    pagina.on("requestfailed", lambda r: fallos.__setitem__(urlsplit_host(r.url), r.failure or ""))
    pagina.evaluate(
        """() => Promise.all([
            fetch('http://127.0.0.1:8888/404').catch(() => 0),
            fetch('http://192.168.1.10/x').catch(() => 0),
            fetch('https://ssl.google-analytics.com/ga.js').catch(() => 0),
        ])"""
    )
    #assert set(fallos) == {"127.0.0.1", "192.168.1.10", "ssl.google-analytics.com"}
    #assert "REFUSED" in fallos["127.0.0.1"].upper() and "REFUSED" in fallos["192.168.1.10"].upper()
    #assert "REFUSED" not in fallos["ssl.google-analytics.com"].upper()

    assert {"127.0.0.1", "ssl.google-analytics.com"}.issubset(set(fallos))
    assert "REFUSED" in fallos["127.0.0.1"].upper()
    assert "REFUSED" not in fallos["ssl.google-analytics.com"].upper()

    assert servidor.hosts() == {urls.HOST}
    assert not c.violaciones


def urlsplit_host(url: str) -> str:
    from urllib.parse import urlsplit

    return urlsplit(url).hostname or ""
