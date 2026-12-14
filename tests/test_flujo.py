"""Recorrido completo con Firefox headless, botones reales y los .js de ICP (sin red).

Incluye el test de «sin datos personales»: con un titular ficticio, su NIE y su nombre
solo viajan en el POST de acEntrada; no aparecen en logs, mensajes, detalle ni HTML.
"""

from __future__ import annotations

import dataclasses
import logging
import shutil
import tempfile
import re
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from datetime import UTC, date, datetime
from pathlib import Path
from urllib.parse import parse_qs

import pytest

invisible_pw = pytest.importorskip("invisible_playwright")
sync_api = pytest.importorskip("invisible_playwright._pw.sync_api")

from invisible_playwright import InvisiblePlaywright  # noqa: E402

from cita_watcher import perfiles  # noqa: E402
from cita_watcher.datos.nie import palabras_nombre  # noqa: E402
from cita_watcher.icp import clasificador as cl  # noqa: E402
from cita_watcher.icp import urls  # noqa: E402
from cita_watcher.icp.cliente import ClienteICP  # noqa: E402
from cita_watcher.icp.flujo import DatosEntrada, Resultado, recorrer, repetir  # noqa: E402
from cita_watcher.icp.intervalo import PermisoRecorrido  # noqa: E402
from cita_watcher.icp.navegador import plantilla_perfil  # noqa: E402
from cita_watcher.icp.sesion import Sesion  # noqa: E402

from .aislamiento import contexto_aislado  # noqa: E402
from .fixtures_icp import NIE, NOMBRE, leer  # noqa: E402
from .servidor_icp import Servidor  # noqa: E402

PERFIL = perfiles.cargar_toml("burgos-huella-tie", Path(__file__).resolve().parents[1] / "perfiles")
DATOS = DatosEntrada(NIE, NOMBRE, "348", "MARRUECOS")
_ids = iter(range(2_000_000, 3_000_000))

SECUENCIA = [
    ("GET", "/icpplus/index.html"),
    ("GET", "/icpplus/citar"),
    ("POST", "/icpplus/acInfo"),
    ("POST", "/icpplus/acEntrada"),
    ("POST", "/icpplus/acValidarEntrada"),
    ("POST", "/icpplus/acCitar"),
]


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


class Banco:
    def __init__(self, navegador: sync_api.Browser) -> None:
        self.navegador = navegador
        self.pila = ExitStack()  # contextos aislados del test (tests/aislamiento.py)

    def recorrer(self, servidor: Servidor, datos: DatosEntrada | None = DATOS, hasta: str = "acCitar",
                 perfil: perfiles.Perfil = PERFIL, **opciones: object) -> tuple[Resultado, ClienteICP]:
        contexto = self.pila.enter_context(contexto_aislado(self.navegador))
        contexto.route("**/*", servidor)
        c = ClienteICP(contexto, PermisoRecorrido(next(_ids), datetime.now(UTC), "probar"), pausa_s=(0, 0))
        return recorrer(c, perfil, datos, hasta, **opciones), c


@pytest.fixture
def banco(navegador: sync_api.Browser) -> Iterator[Banco]:
    b = Banco(navegador)
    with b.pila:
        yield b


def cuerpo(servidor: Servidor, ruta: str) -> dict[str, list[str]]:
    [v] = [v for v in servidor.vistas if v.tipo == "document" and v.ruta.endswith(ruta)]
    raw = v.cuerpo or ""
    if "Content-Disposition: form-data;" in raw:
        campos: dict[str, list[str]] = {}
        for nombre, valor in re.findall(
            r'Content-Disposition: form-data; name="([^"]+)"\r?\n\r?\n(.*?)(?=\r?\n--)',
            raw,
            re.S,
        ):
            campos.setdefault(nombre, []).append(valor)
        return campos
    return parse_qs(raw)


def prohibidos() -> list[str]:
    return [NIE, NIE.lower(), NIE[1:8], *palabras_nombre(NOMBRE), "Quintanilla", "QUINTANILLA", "ÉBANO", "Zacarías"]


def sin_datos(texto: str, donde: str) -> None:
    for p in prohibidos():
        assert p.lower() not in texto.lower(), f"dato personal en {donde}"


# --- recorridos ---------------------------------------------------------------


def test_hasta_acinfo_no_envia_datos_personales(banco: Banco) -> None:
    servidor = Servidor()
    r, c = banco.recorrer(servidor, datos=None, hasta="acInfo")
    assert (r.estado, r.paso_alcanzado) == (None, "acInfo")
    assert servidor.documentos() == SECUENCIA[:3]
    assert [(v.metodo, v.cuerpo) for v in servidor.vistas if v.ruta.endswith("muestraMensajesTramite")] == [
        ("POST", "tramite=4010")
    ]
    formulario = cuerpo(servidor, "/acInfo")
    assert formulario["sede"] == ["99"] and formulario["tramiteGrupo[1]"] == ["4010"]
    assert not any(v.ruta.endswith(("/acEntrada", "/acValidarEntrada", "/acCitar")) for v in servidor.vistas)
    assert servidor.hosts() == {"icp.administracionelectronica.gob.es"}
    assert not c.violaciones and r.html.keys() == {"acInfo"}


def test_hasta_acentrada_carga_el_formulario_sin_escribir_nada(banco: Banco) -> None:
    """Reconocimiento (2e-2): llega a acEntrada y para; no se envía ese formulario."""
    servidor = Servidor()
    r, c = banco.recorrer(servidor, datos=None, hasta="acEntrada", guardar_html=True)
    assert (r.estado, r.paso_alcanzado) == (None, "acEntrada")
    assert servidor.documentos() == SECUENCIA[:4]
    assert not any(v.ruta.endswith(("/acValidarEntrada", "/acCitar")) for v in servidor.vistas)
    assert r.html.keys() == {"index.html", "citar", "acInfo", "acEntrada"} and not c.violaciones
    assert "txtIdCitado" in r.html["acEntrada"]


def test_acinfo_sin_clave_llega_a_acentrada(banco: Banco) -> None:
    """Recogida de TIE y asignación de NIE (08/12/2026): acInfo solo con «Entrar»."""
    servidor = Servidor()
    servidor.paginas["acInfo"] = lambda: leer("acInfo_sin_clave")
    r, c = banco.recorrer(servidor, datos=None, hasta="acEntrada")
    assert (r.estado, r.paso_alcanzado) == (None, "acEntrada")
    assert servidor.documentos() == SECUENCIA[:4] and not c.violaciones


MADRID = perfiles.cargar_toml("madrid-huella-tie", Path(__file__).resolve().parents[1] / "perfiles")
BARCELONA = perfiles.cargar_toml("barcelona-huella-tie", Path(__file__).resolve().parents[1] / "perfiles")

DOCUMENTOS_MADRID = [
    ("GET", "/icpplus/index.html"),
    ("GET", "/icpplustiem/citar"),
    ("POST", "/icpplustiem/acInfo"),
    ("POST", "/icpplustiem/acEntrada"),
]


def servidor_madrid() -> Servidor:
    """El citar real de Madrid (10/12/2026); acInfo y acEntrada, las de Burgos (iguales)."""
    servidor = Servidor()
    servidor.paginas["citar"] = lambda: leer("citar_madrid")
    return servidor


def test_madrid_verificada_llega_a_acentrada_por_defecto(banco: Banco) -> None:
    """Madrid en PREFIJOS_VIGILANCIA (10/12/2026): vigilar y probar van a su citar."""
    servidor = servidor_madrid()
    r, c = banco.recorrer(servidor, datos=None, hasta="acEntrada", perfil=MADRID)
    assert (r.estado, r.paso_alcanzado) == (None, "acEntrada")
    assert servidor.documentos() == DOCUMENTOS_MADRID
    assert not c.violaciones


def test_madrid_con_los_prefijos_del_crawler_llega_a_acentrada(banco: Banco) -> None:
    servidor = servidor_madrid()
    r, c = banco.recorrer(servidor, datos=None, hasta="acEntrada", perfil=MADRID,
                          prefijos=urls.PREFIJOS_ADMITIDOS)
    assert (r.estado, r.paso_alcanzado) == (None, "acEntrada")
    assert servidor.documentos() == DOCUMENTOS_MADRID
    assert not c.violaciones


def test_madrid_recorrido_completo_sin_cita(banco: Banco) -> None:
    """Con el titular ficticio hasta acCitar. De acValidarEntrada en adelante, las páginas
    de Burgos, iguales a las de Madrid en el probar del 11/12/2026 (SIN_CITA)."""
    servidor_titular = Servidor(titular=True)
    servidor_titular.paginas["citar"] = lambda: leer("citar_madrid")
    r, c = banco.recorrer(servidor_titular, perfil=MADRID)
    assert r.estado == cl.SIN_CITA, r.detalle
    assert servidor_titular.documentos() == DOCUMENTOS_MADRID + [
        ("POST", "/icpplustiem/acValidarEntrada"),
        ("POST", "/icpplustiem/acCitar"),
    ]
    assert not c.violaciones


def test_barcelona_verificada_llega_a_acentrada_por_defecto(banco: Banco) -> None:
    """Barcelona en PREFIJOS_VIGILANCIA (10/12/2026), con su citar real."""
    servidor = Servidor()
    servidor.paginas["citar"] = lambda: leer("citar_barcelona")
    r, c = banco.recorrer(servidor, datos=None, hasta="acEntrada", perfil=BARCELONA)
    assert (r.estado, r.paso_alcanzado) == (None, "acEntrada")
    assert servidor.documentos() == [
        ("GET", "/icpplus/index.html"),
        ("GET", "/icpplustieb/citar"),
        ("POST", "/icpplustieb/acInfo"),
        ("POST", "/icpplustieb/acEntrada"),
    ]
    assert not c.violaciones


def test_aplicacion_sin_verificar_para_en_index_sin_ir_a_su_citar(banco: Banco) -> None:
    """Con unos prefijos que no la incluyen (como Madrid antes del 10/12/2026), para antes
    de su citar."""
    servidor = servidor_madrid()
    r, c = banco.recorrer(servidor, datos=None, hasta="acInfo", perfil=MADRID, prefijos=("/icpplus/",))
    assert (r.estado, r.paso_alcanzado) == (cl.DESCONOCIDO, "index.html")
    assert r.detalle["motivo"] == "provincia de una aplicación sin verificar"
    assert r.detalle["prefijo"] == "/icpplustiem/"
    assert servidor.documentos() == SECUENCIA[:1] and not c.violaciones


def test_recorrido_completo_sin_cita_y_sin_datos_personales(
    banco: Banco, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    servidor = Servidor(titular=True)
    r, c = banco.recorrer(servidor, guardar_html=True)
    assert r.estado == cl.SIN_CITA, r.detalle
    assert r.paso_alcanzado == "acCitar"
    assert servidor.documentos() == SECUENCIA
    assert not c.violaciones

    # Lo que se envía en acEntrada: NIE y nombre en mayúsculas y país por código.
    entrada = cuerpo(servidor, "/acValidarEntrada")
    assert entrada["txtIdCitado"] == [NIE.upper()]
    #assert "txtIdCitado" in entrada, f"Cuerpo recibido en /acValidarEntrada: {entrada!r}"
    assert entrada["txtIdCitado"] == [NIE.upper()]

    assert entrada["txtDesCitado"] == [NOMBRE.upper()]
    assert entrada["txtPaisNac"] == ["348"]
    assert entrada["rdbTipoDoc"] == ["N.I.E."]

    # El NIE y el nombre solo viajan en ese POST.
    for v in servidor.vistas:
        if not v.ruta.endswith("/acValidarEntrada"):
            sin_datos(v.ruta + (v.cuerpo or ""), f"petición {v.metodo} {v.ruta}")

    # Nada de lo que devuelve o registra el recorrido los contiene.
    assert r.html.keys() == {"index.html", "citar", "acInfo", "acEntrada", "acValidarEntrada", "acCitar"}
    for paso, html in r.html.items():
        sin_datos(html, f"HTML de {paso}")
        assert "NOMBRE PRUEBA - Z0000000M" in html or paso not in ("acValidarEntrada", "acCitar")
    sin_datos(r.mensaje or "", "mensaje")
    sin_datos(repr(r.detalle) + repr(r.ofertas) + repr(DATOS), "detalle/ofertas/repr")
    sin_datos(caplog.text, "logs")
    assert r.mensaje and r.mensaje.startswith("En este momento no hay citas disponibles")


def test_challenge_que_se_resuelve_solo_no_es_un_estado(banco: Banco) -> None:
    servidor = Servidor(challenge="resuelve")
    r, _ = banco.recorrer(servidor, datos=None, hasta="citar")
    #assert (r.estado, r.paso_alcanzado) == (None, "citar")
    assert (r.estado, r.paso_alcanzado) == (None, "citar"), f"detalle={r.detalle!r} docs={servidor.documentos()!r}"
    assert r.detalle["challenge_f5_resuelto"] is True
    assert set(r.detalle) == {"challenge_f5_resuelto", "challenge_f5_s", "tiempos"}
    t = r.detalle["tiempos"]  # v0.3.2: dónde se va el tiempo
    assert set(t) == {"index_s", "challenge_s", "challenge_paginas"}
    assert t["index_s"] >= 0 and t["challenge_s"] == r.detalle["challenge_f5_s"] and t["challenge_paginas"] >= 1
    assert 0 <= r.detalle["challenge_f5_s"] < 15  # lo que tardó, en segundos (30/11/2026)
    assert servidor.documentos()[:2] == [("GET", "/icpplus/index.html"), ("GET", "/icpplus/index.html")]


def test_challenge_en_dos_fases_como_en_icp_real(banco: Banco) -> None:
    # Lo visto el 22/11/2026: challenge clásico, después el cargador y, en un navegador
    # normal, el index real. Que se resuelva solo con Playwright está sin verificar.
    servidor = Servidor(challenge="resuelve", variantes=("challenge_f5", "challenge_f5_cargador"))
    r, _ = banco.recorrer(servidor, datos=None, hasta="citar")
    assert (r.estado, r.paso_alcanzado) == (None, "citar")
    assert r.detalle["challenge_f5_resuelto"] is True
    assert set(r.detalle) == {"challenge_f5_resuelto", "challenge_f5_s", "tiempos"}
    t = r.detalle["tiempos"]  # v0.3.2: dónde se va el tiempo
    assert set(t) == {"index_s", "challenge_s", "challenge_paginas"}
    assert t["index_s"] >= 0 and t["challenge_s"] == r.detalle["challenge_f5_s"] and t["challenge_paginas"] >= 1
    assert 0 <= r.detalle["challenge_f5_s"] < 15  # lo que tardó, en segundos (30/11/2026)
    assert servidor.documentos()[:3] == [("GET", "/icpplus/index.html")] * 3


def test_cargador_que_persiste_es_waf_rechazo_sin_seguir(banco: Banco) -> None:
    servidor = Servidor(challenge="persiste", variantes=("challenge_f5_cargador",))
    r, _ = banco.recorrer(servidor, espera_challenge_s=1.0)
    # paso_alcanzado: index.html, no None («WAF_RECHAZO en None» en el log, v0.3.5)
    assert (r.estado, r.paso_alcanzado, r.detalle["tipo"]) == (cl.WAF_RECHAZO, "index.html", "challenge_f5")
    assert r.detalle["challenge_f5_resuelto"] is False
    assert servidor.documentos() == [("GET", "/icpplus/index.html")]


def test_challenge_que_persiste_es_waf_rechazo_sin_seguir(banco: Banco, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="cita_watcher.icp.flujo")
    servidor = Servidor(challenge="persiste")
    r, _ = banco.recorrer(servidor, espera_challenge_s=1.0)
    assert r.paso_alcanzado == "index.html"
    assert "WAF_RECHAZO en index.html" in caplog.text  # antes «en None» (v0.3.5)
    assert "challenge de F5 SIN resolver" in caplog.text  # v0.3.4: y el tipo, claro
    assert "challenge que no se resuelve" in caplog.text
    assert (r.estado, r.detalle["tipo"], r.support_id) == (cl.WAF_RECHAZO, "challenge_f5", "14541277773678967931")
    assert r.detalle["challenge_f5_resuelto"] is False
    assert 1.0 <= r.detalle["challenge_f5_s"] < 5  # esperó hasta el máximo y paró
    assert r.detalle["tiempos"]["challenge_paginas"] >= 1 and r.detalle["tiempos"]["index_s"] >= 0
    assert servidor.documentos() == [("GET", "/icpplus/index.html")]
    assert "index.html" in r.html


def test_tramite_con_otro_texto_para_antes_de_enviar(banco: Banco) -> None:
    servidor = Servidor()
    servidor.paginas["citar"] = lambda: leer("citar").replace("POLICÍA-TOMA DE HUELLAS", "POLICÍA-TOMA DE HUELLA", 1)
    r, _ = banco.recorrer(servidor)
    assert (r.estado, r.paso_alcanzado, r.detalle["motivo"]) == (
        cl.DESCONOCIDO, "citar", "trámite no encontrado o con otro texto"
    )
    assert servidor.documentos() == SECUENCIA[:2]


def test_nacionalidad_ausente_para_sin_escribir_datos(banco: Banco) -> None:
    servidor = Servidor()
    r, _ = banco.recorrer(servidor, datos=DatosEntrada(NIE, NOMBRE, "999", "ATLANTIDA"))
    assert (r.estado, r.paso_alcanzado) == (cl.DESCONOCIDO, "acEntrada")
    assert r.detalle["motivo"] == "nacionalidad no encontrada en el desplegable"
    assert servidor.documentos() == SECUENCIA[:4]
    for v in servidor.vistas:
        sin_datos(v.ruta + (v.cuerpo or ""), "peticiones")


RECOGIDA = perfiles.cargar_toml("burgos-recogida-tie", Path(__file__).resolve().parents[1] / "perfiles")


def servidor_recogida() -> Servidor:
    servidor = Servidor(titular=True)
    servidor.paginas["acInfo"] = lambda: leer("acInfo_sin_clave")
    servidor.paginas["acEntrada"] = lambda: leer("acEntrada_sin_nacionalidad")
    return servidor


def test_recogida_tie_sin_nacionalidad_y_sin_datos_personales(
    banco: Banco, caplog: pytest.LogCaptureFixture
) -> None:
    """Recogida de TIE (fixtures reales hasta acEntrada; acValidarEntrada y acCitar son las
    de huellas: lo de después de acEntrada NO está verificado para este trámite)."""
    caplog.set_level(logging.DEBUG)
    servidor = servidor_recogida()
    r, c = banco.recorrer(servidor, perfil=RECOGIDA, guardar_html=True)
    assert r.estado == cl.SIN_CITA, r.detalle
    assert servidor.documentos() == SECUENCIA and not c.violaciones
    assert cuerpo(servidor, "/acInfo")["tramiteGrupo[1]"] == ["4036"]
    entrada = cuerpo(servidor, "/acValidarEntrada")
    assert entrada["txtIdCitado"] == [NIE.upper()] and entrada["txtDesCitado"] == [NOMBRE.upper()]
    assert entrada["rdbTipoDoc"] == ["N.I.E."]
    assert "txtPaisNac" not in entrada
    for v in servidor.vistas:
        if not v.ruta.endswith("/acValidarEntrada"):
            sin_datos(v.ruta + (v.cuerpo or ""), f"petición {v.metodo} {v.ruta}")
    for paso, html in r.html.items():
        sin_datos(html, f"HTML de {paso}")
    sin_datos(caplog.text + (r.mensaje or "") + repr(r.detalle), "logs, mensaje y detalle")


def test_perfil_sin_nacionalidad_en_pagina_que_la_pide_para_sin_escribir(banco: Banco) -> None:
    servidor = Servidor()
    r, _ = banco.recorrer(servidor, perfil=dataclasses.replace(PERFIL, campos=("nie", "nombre")))
    assert (r.estado, r.paso_alcanzado) == (cl.DESCONOCIDO, "acEntrada")
    assert r.detalle["motivo"] == "la página pide nacionalidad y el perfil no"
    assert servidor.documentos() == SECUENCIA[:4]
    for v in servidor.vistas:
        sin_datos(v.ruta + (v.cuerpo or ""), "peticiones")


def test_perfil_con_nacionalidad_en_pagina_sin_ella_para_sin_escribir(banco: Banco) -> None:
    servidor = servidor_recogida()
    r, _ = banco.recorrer(servidor, perfil=dataclasses.replace(RECOGIDA, campos=("nie", "nombre", "nacionalidad")))
    assert (r.estado, r.paso_alcanzado) == (cl.DESCONOCIDO, "acEntrada")
    assert r.detalle["motivo"] == "el perfil pide nacionalidad y la página no la tiene"
    assert servidor.documentos() == SECUENCIA[:4]
    for v in servidor.vistas:
        sin_datos(v.ruta + (v.cuerpo or ""), "peticiones")



CERTIFICADO_UE = perfiles.cargar_toml("burgos-certificado-ue", Path(__file__).resolve().parents[1] / "perfiles")


def test_certificado_ue_solo_con_nie_y_sin_datos_personales(
    banco: Banco, caplog: pytest.LogCaptureFixture
) -> None:
    """Certificado UE (acEntrada real con N.I.E., D.N.I. y pasaporte): se envía N.I.E. y sin
    nacionalidad. acValidarEntrada y acCitar son las de huellas: NO verificado después de
    acEntrada para este trámite."""
    caplog.set_level(logging.DEBUG)
    servidor = Servidor(titular=True)
    entrada_html = leer("acEntrada_nie_dni_pasaporte")
    assert 'value="D.N.I."' in entrada_html and 'value="PASAPORTE"' in entrada_html
    servidor.paginas["acEntrada"] = lambda: entrada_html
    r, c = banco.recorrer(servidor, perfil=CERTIFICADO_UE, guardar_html=True)
    assert r.estado == cl.SIN_CITA, r.detalle
    assert servidor.documentos() == SECUENCIA and not c.violaciones
    assert cuerpo(servidor, "/acInfo")["tramiteGrupo[1]"] == ["4038"]
    entrada = cuerpo(servidor, "/acValidarEntrada")
    assert entrada["txtIdCitado"] == [NIE.upper()] and entrada["txtDesCitado"] == [NOMBRE.upper()]
    assert entrada["rdbTipoDoc"] == ["N.I.E."]
    assert "txtPaisNac" not in entrada
    for v in servidor.vistas:
        if not v.ruta.endswith("/acValidarEntrada"):
            sin_datos(v.ruta + (v.cuerpo or ""), f"petición {v.metodo} {v.ruta}")
    for paso, html in r.html.items():
        sin_datos(html, f"HTML de {paso}")
    sin_datos(caplog.text + (r.mensaje or "") + repr(r.detalle), "logs, mensaje y detalle")


# --- Asignación de NIE y regreso (paso 3b, 08/12/2026) ---------------------------------------

DIR_PERFILES = Path(__file__).resolve().parents[1] / "perfiles"
ASIGNACION = perfiles.cargar_toml("burgos-asignacion-nie", DIR_PERFILES)
REGRESO = perfiles.cargar_toml("burgos-regreso", DIR_PERFILES)
PASAPORTE = "AB1234567"
ANNO = 1961
CADUCIDAD = date(2031, 7, 19)


def _sin_datos_nuevos(servidor: Servidor, r: Resultado, logs: str) -> None:
    """Ni el documento, ni el nombre, ni el año ni la caducidad fuera del POST de acEntrada."""
    extra = [PASAPORTE, str(ANNO), "19/07/2031", "2031-07-19"]
    for v in servidor.vistas:
        if not v.ruta.endswith("/acValidarEntrada"):
            texto = v.ruta + (v.cuerpo or "")
            sin_datos(texto, f"petición {v.metodo} {v.ruta}")
            assert not any(d in texto for d in extra), f"dato nuevo en {v.ruta}"
    for paso, html in r.html.items():
        sin_datos(html, f"HTML de {paso}")
        assert not any(d in html for d in extra), f"dato nuevo en el HTML de {paso}"
    sin_datos(logs, "logs, mensaje y detalle")
    assert not any(d in logs for d in extra), "dato nuevo en logs"


def test_asignacion_nie_con_pasaporte_y_anno(banco: Banco, caplog: pytest.LogCaptureFixture) -> None:
    """acEntrada real (D.N.I. marcado por defecto): marca Pasaporte, nacionalidad y año. Lo
    de después de acEntrada (y el JS que corre al marcar Pasaporte) NO verificado."""
    caplog.set_level(logging.DEBUG)
    servidor = Servidor(titular=True)
    servidor.paginas["acEntrada"] = lambda: leer("acEntrada_asignacion_nie")
    datos = DatosEntrada(PASAPORTE, NOMBRE, "348", "MARRUECOS", anno_nacimiento=ANNO)
    r, c = banco.recorrer(servidor, datos=datos, perfil=ASIGNACION, guardar_html=True)
    assert r.estado == cl.SIN_CITA, r.detalle
    assert servidor.documentos() == SECUENCIA and not c.violaciones
    assert cuerpo(servidor, "/acInfo")["tramiteGrupo[1]"] == ["4031"]
    entrada = cuerpo(servidor, "/acValidarEntrada")
    assert entrada["rdbTipoDoc"] == ["PASAPORTE"]
    assert entrada["txtIdCitado"] == [PASAPORTE] and entrada["txtDesCitado"] == [NOMBRE.upper()]
    assert entrada["txtPaisNac"] == ["348"] and entrada["txtAnnoCitado"] == [str(ANNO)]
    _sin_datos_nuevos(servidor, r, caplog.text + (r.mensaje or "") + repr(r.detalle))


# La barra de cookies (fija abajo) estirada a toda la ventana: tapa «Pasaporte» siempre, sea
# cual sea el tamaño de pantalla que sortea el navegador. En el CI del 09/12/2026 la tapaba
# solo con algunos tamaños y el test anterior fallaba a veces.
BARRA_QUE_TAPA = "<style>#cookie-law-info-bar{top:0!important;bottom:0!important}</style></head>"


def test_acentrada_acepta_las_cookies_antes_de_marcar_el_documento(
    banco: Banco, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    servidor = Servidor(titular=True)
    servidor.paginas["acEntrada"] = lambda: leer("acEntrada_asignacion_nie").replace("</head>", BARRA_QUE_TAPA, 1)
    datos = DatosEntrada(PASAPORTE, NOMBRE, "348", "MARRUECOS", anno_nacimiento=ANNO)
    r, _ = banco.recorrer(servidor, datos=datos, perfil=ASIGNACION)
    assert r.estado == cl.SIN_CITA, r.detalle
    assert "acEntrada: barra de cookies aceptada" in caplog.text
    assert cuerpo(servidor, "/acValidarEntrada")["rdbTipoDoc"] == ["PASAPORTE"]


def test_regreso_con_anno_y_caducidad(banco: Banco, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    servidor = Servidor(titular=True)
    servidor.paginas["acEntrada"] = lambda: leer("acEntrada_regreso")
    datos = DatosEntrada(NIE, NOMBRE, "348", "MARRUECOS", ANNO, CADUCIDAD)
    r, c = banco.recorrer(servidor, datos=datos, perfil=REGRESO, guardar_html=True)
    assert r.estado == cl.SIN_CITA, r.detalle
    assert servidor.documentos() == SECUENCIA and not c.violaciones
    assert cuerpo(servidor, "/acInfo")["tramiteGrupo[1]"] == ["20"]
    entrada = cuerpo(servidor, "/acValidarEntrada")
    assert entrada["rdbTipoDoc"] == ["N.I.E."] and entrada["txtIdCitado"] == [NIE.upper()]
    assert entrada["txtAnnoCitado"] == [str(ANNO)] and entrada["txtFecha"] == ["19/07/2031"]
    assert "txtPaisNac" not in entrada
    _sin_datos_nuevos(servidor, r, caplog.text + (r.mensaje or "") + repr(r.detalle))


@pytest.mark.parametrize(
    ("pagina", "perfil", "datos", "motivo"),
    [
        # El perfil pide el año y la página (huellas) no lo tiene.
        ("acEntrada", dataclasses.replace(PERFIL, campos=(*PERFIL.campos, "anno_nacimiento")),
         DatosEntrada(NIE, NOMBRE, "348", "MARRUECOS", ANNO), "el perfil pide año de nacimiento y la página no lo tiene"),
        # La página (regreso) pide la caducidad y el perfil no.
        ("acEntrada_regreso", dataclasses.replace(REGRESO, campos=("nie", "nombre", "anno_nacimiento")),
         DatosEntrada(NIE, NOMBRE, "348", "MARRUECOS", ANNO), "la página pide caducidad de la tarjeta y el perfil no"),
        # El titular no tiene el año (vigilar ya lo para antes, con titulares.faltan_para).
        ("acEntrada_regreso", REGRESO, DatosEntrada(NIE, NOMBRE, "348", "MARRUECOS", None, CADUCIDAD),
         "el titular no tiene año de nacimiento"),
        # Perfil con pasaporte en una página que solo ofrece N.I.E. (recogida de TIE).
        ("acEntrada_sin_nacionalidad", dataclasses.replace(RECOGIDA, documento="pasaporte"),
         DatosEntrada(PASAPORTE, NOMBRE, "348", "MARRUECOS"), "sin opción PASAPORTE"),
    ],
    ids=["anno-de-mas", "caducidad-de-menos", "titular-sin-anno", "sin-pasaporte"],
)
def test_perfil_y_pagina_no_coinciden_para_sin_escribir(
    banco: Banco, pagina: str, perfil: perfiles.Perfil, datos: DatosEntrada, motivo: str
) -> None:
    servidor = Servidor()
    servidor.paginas["acEntrada"] = lambda: leer(pagina)
    if pagina == "acEntrada_sin_nacionalidad":
        servidor.paginas["acInfo"] = lambda: leer("acInfo_sin_clave")
    r, _ = banco.recorrer(servidor, datos=datos, perfil=perfil)
    assert (r.estado, r.paso_alcanzado) == (cl.DESCONOCIDO, "acEntrada")
    assert r.detalle["motivo"] == motivo
    assert servidor.documentos() == SECUENCIA[:4]
    for v in servidor.vistas:
        texto = v.ruta + (v.cuerpo or "")
        sin_datos(texto, "peticiones")
        assert PASAPORTE not in texto and str(ANNO) not in texto

def test_vuelta_a_index_es_sesion_caducada(banco: Banco) -> None:
    servidor = Servidor()
    servidor.paginas["acEntrada"] = lambda: leer("index.html")
    r, _ = banco.recorrer(servidor)
    assert (r.estado, r.detalle["tipo"]) == (cl.SESION_CADUCADA, "vuelta_a_index")
    assert servidor.documentos() == SECUENCIA[:4]


RECHAZO_F5 = (
    "<html><head><title>Request Rejected</title></head><body>The requested URL was rejected. "
    "Please consult with your administrator.<br><br>Your support ID is: 9876543210987654321</body></html>"
)


def test_rechazo_del_waf_a_mitad_para_el_recorrido(banco: Banco, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="cita_watcher.icp.flujo")
    servidor = Servidor()
    servidor.paginas["acValidarEntrada"] = lambda: RECHAZO_F5
    r, _ = banco.recorrer(servidor)
    assert (r.estado, r.support_id, r.detalle["tipo"]) == (cl.WAF_RECHAZO, "9876543210987654321", "rechazo")
    assert servidor.documentos() == SECUENCIA[:5]
    assert "F5 rechazó la petición (support ID 9876543210987654321)" in caplog.text


def test_rechazo_durante_el_challenge_no_se_anota_como_challenge_lento(
    banco: Banco, caplog: pytest.LogCaptureFixture
) -> None:
    """NAS, 01/12/2026 13:21: tras el challenge, F5 devolvió la página de rechazo y el log
    decía «challenge de F5 SIN resolver en 1.4 s (máximo 30 s)»."""
    caplog.set_level(logging.INFO, logger="cita_watcher.icp.flujo")
    servidor = Servidor(challenge="resuelve")
    servidor.paginas["index.html"] = lambda: RECHAZO_F5  # lo que llega tras el challenge
    r, _ = banco.recorrer(servidor, datos=None, hasta="citar")
    assert (r.estado, r.detalle["tipo"]) == (cl.WAF_RECHAZO, "rechazo")
    assert r.detalle["challenge_f5_resuelto"] is False
    assert "SIN resolver" not in caplog.text
    assert "challenge de F5 cortado" in caplog.text
    assert "F5 rechazó la petición (support ID 9876543210987654321)" in caplog.text


def test_sin_datos_no_se_pasa_de_acentrada() -> None:
    with pytest.raises(ValueError, match="hasta acEntrada"):
        recorrer(None, PERFIL, None, "acValidarEntrada")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="lista cerrada"):
        recorrer(None, PERFIL, None, "acInfo", prefijos=("/icpco/",))  # type: ignore[arg-type]


# --- sesión reutilizada (paso 1c) ----------------------------------------------------

REPETICION = [("POST", "/icpplus/index.html"), *SECUENCIA[1:]]


def permiso_nuevo() -> PermisoRecorrido:
    return PermisoRecorrido(next(_ids), datetime.now(UTC), "vigilar")


def test_repetir_en_la_misma_sesion(banco: Banco) -> None:
    servidor = Servidor(accitar_real=True)
    r1, c = banco.recorrer(servidor)
    assert r1.estado == cl.SIN_CITA, r1.detalle
    c.renovar(permiso_nuevo())
    assert r1.detalle["repetible"] is True  # variante con «Aceptar» (06b)
    r2 = repetir(c, PERFIL, DATOS)
    assert r2.estado == cl.SIN_CITA, r2.detalle
    assert r2.paso_alcanzado == "acCitar"
    assert r2.detalle["repetible"] is True
    assert r2.detalle["vuelta"] == "aceptar" and "vuelta" not in r1.detalle
    # «Aceptar» → POST index.html y el recorrido otra vez, en la misma pestaña.
    assert servidor.documentos() == SECUENCIA + REPETICION
    assert not c.violaciones


def test_repetir_sin_estar_en_accitar_es_desconocido(banco: Banco) -> None:
    servidor = Servidor(accitar_real=True)
    _, c = banco.recorrer(servidor, None, "acInfo")
    c.renovar(permiso_nuevo())
    r = repetir(c, PERFIL, DATOS)
    assert (r.estado, r.detalle["motivo"]) == (cl.DESCONOCIDO, "repetir sin estar en acCitar")
    assert servidor.documentos() == SECUENCIA[:3]  # no se envió nada más


def test_repetir_en_accitar_sin_boton_aceptar_es_desconocido(banco: Banco) -> None:
    servidor = Servidor()  # acCitar (06, «sin cl@ve»): solo «Salir», sin #btnSubmit
    r1, c = banco.recorrer(servidor)
    assert r1.estado == cl.SIN_CITA
    assert r1.detalle["repetible"] is False  # Sesion no repite: abre otra (01/12/2026)
    c.renovar(permiso_nuevo())
    r = repetir(c, PERFIL, DATOS)
    assert (r.estado, r.detalle["motivo"]) == (cl.DESCONOCIDO, "acCitar sin botón Aceptar")
    assert r.paso_alcanzado == "acCitar"  # antes quedaba vacío
    assert servidor.documentos() == SECUENCIA


VUELTA_POR_INDEX = [("GET", "/icpplus/index.html"), *SECUENCIA[1:]]


def test_repetir_sin_aceptar_vuelve_a_index_en_la_misma_pestana(banco: Banco) -> None:
    """v0.3.5 (sesion.repetir_sin_aceptar): en la variante 06 («sin cl@ve», solo
    «Salir») se carga index.html en la misma pestaña, sin navegador nuevo."""
    servidor = Servidor()  # 06: sin «Aceptar»
    r1, c = banco.recorrer(servidor)
    assert r1.estado == cl.SIN_CITA and r1.detalle["repetible"] is False
    pestana = c.pagina
    c.renovar(permiso_nuevo())
    r2 = repetir(c, PERFIL, DATOS, volver_por_index=True)
    assert (r2.estado, r2.paso_alcanzado) == (cl.SIN_CITA, "acCitar"), r2.detalle
    assert r2.detalle["vuelta"] == "index"
    assert c.pagina is pestana and not c.violaciones
    assert servidor.documentos() == SECUENCIA + VUELTA_POR_INDEX


def test_repetir_sin_aceptar_con_challenge_que_se_resuelve(banco: Banco) -> None:
    """Como en el NAS el 01/12/2026: F5 sirve un challenge también dentro de la sesión
    (resuelto en 1,4 s). Volviendo por index se espera igual que al abrir."""
    servidor = Servidor()
    r1, c = banco.recorrer(servidor)
    assert r1.estado == cl.SIN_CITA
    servidor.challenge = "resuelve"  # la vuelta a index.html encuentra un challenge
    c.renovar(permiso_nuevo())
    r2 = repetir(c, PERFIL, DATOS, volver_por_index=True)
    assert r2.estado == cl.SIN_CITA, r2.detalle
    assert r2.detalle["vuelta"] == "index" and r2.detalle["challenge_f5_resuelto"] is True
    assert r2.detalle["tiempos"]["challenge_paginas"] >= 1


def test_repetir_sin_aceptar_si_index_no_vuelve_para_sin_reintentar(banco: Banco) -> None:
    """Si al volver por index ICP sirve otra cosa (aquí, el rechazo de F5), se clasifica y
    se para: ni otro intento ni otro camino."""
    servidor = Servidor()
    r1, c = banco.recorrer(servidor)
    assert r1.estado == cl.SIN_CITA
    servidor.paginas["index.html"] = lambda: RECHAZO_F5
    c.renovar(permiso_nuevo())
    r2 = repetir(c, PERFIL, DATOS, volver_por_index=True)
    assert (r2.estado, r2.detalle["tipo"], r2.paso_alcanzado) == (cl.WAF_RECHAZO, "rechazo", "acCitar")
    assert r2.detalle["vuelta"] == "index"
    assert servidor.documentos() == SECUENCIA + [("GET", "/icpplus/index.html")]


def test_sesion_con_repetir_sin_aceptar_no_se_agota_en_la_variante_06(navegador: sync_api.Browser) -> None:
    servidor = Servidor()  # 06: sin «Aceptar»

    @contextmanager
    def abrir() -> Iterator[sync_api.BrowserContext]:
        with contexto_aislado(navegador) as ctx:
            ctx.route("**/*", servidor)
            yield ctx

    s = Sesion(abrir, PERFIL, DATOS, max_consultas=50, max_s=3600, pausa_s=(0, 0), repetir_sin_aceptar=True)
    r = s.consultar(permiso_nuevo())
    assert r.estado == cl.SIN_CITA and r.detalle["repetible"] is False
    assert s.abierta and s.repetible and not s.agotada()
    r = s.consultar(permiso_nuevo())  # misma sesión: vuelta por index.html
    assert r.estado == cl.SIN_CITA and r.detalle["vuelta"] == "index"
    assert s.consultas == 2 and not s.agotada()
    assert servidor.documentos() == SECUENCIA + VUELTA_POR_INDEX
    s.cerrar()


def test_sin_cita_sin_aceptar_cierra_y_abre_otra_sesion(navegador: sync_api.Browser) -> None:
    """NAS, 01/12/2026: Burgos sirvió la variante 06 y la segunda consulta acabó en
    DESCONOCIDO. Ahora la sesión queda agotada y la siguiente hace el recorrido completo."""
    servidor = Servidor()  # 06: sin «Aceptar»

    @contextmanager
    def abrir() -> Iterator[sync_api.BrowserContext]:
        with contexto_aislado(navegador) as ctx:
            ctx.route("**/*", servidor)
            yield ctx

    s = Sesion(abrir, PERFIL, DATOS, max_consultas=50, max_s=3600, pausa_s=(0, 0))
    r = s.consultar(permiso_nuevo())
    assert r.estado == cl.SIN_CITA and r.detalle["repetible"] is False
    assert s.abierta and not s.repetible and s.agotada()  # pese a max_consultas = 50
    s.cerrar()
    r = s.consultar(permiso_nuevo())  # sesión nueva: recorrido completo, no repetir
    assert r.estado == cl.SIN_CITA and s.agotada()
    assert servidor.documentos() == SECUENCIA + SECUENCIA
    s.cerrar()


def test_sesion_abre_repite_y_se_agota(navegador: sync_api.Browser) -> None:
    servidor = Servidor(accitar_real=True)

    @contextmanager
    def abrir() -> Iterator[sync_api.BrowserContext]:
        with contexto_aislado(navegador) as ctx:
            ctx.route("**/*", servidor)  # antes que el cliente
            yield ctx

    s = Sesion(abrir, PERFIL, DATOS, max_consultas=2, max_s=3600, pausa_s=(0, 0))
    assert not s.abierta and not s.agotada()
    assert s.consultar(permiso_nuevo()).estado == cl.SIN_CITA  # abre: recorrido completo
    assert s.abierta and s.repetible and not s.agotada()
    assert s.consultar(permiso_nuevo()).estado == cl.SIN_CITA  # repite en la misma pestaña
    assert s.agotada()  # max_consultas = 2
    assert servidor.documentos() == SECUENCIA + REPETICION
    s.cerrar()
    assert not s.abierta