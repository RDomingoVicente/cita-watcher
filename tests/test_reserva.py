"""Reserva automática (icp/reserva.py) contra fixtures, con navegador y sin red.

Pasos 1 a 4 con páginas REALES (06c/06d, 07 y 08 del 25/11/2026; 09 de la primera reserva
completa, 27/11/2026). Paso 5 (justificante) y la variante con código por SMS, SINTÉTICOS
(tests/fixtures/icp/reserva-sintetica/): el justificante real lleva datos personales.

En el paso 3 hay un CAPTCHA: el watcher marca el primer hueco y espera a la persona
(relevo). Aquí la «persona» es `Persona`, que el test engancha a cada lectura de la
página durante la espera: escribe un CAPTCHA inventado y, si se le pide, envía ella el
formulario. Si no, el watcher pulsa «Siguiente» y el «Sí» del diálogo jQuery real
(jquery-confirm de las fixtures) cuando el CAPTCHA lleva quieto `captcha_quieto_s`. El
watcher nunca escribe el CAPTCHA.
"""

from __future__ import annotations

import shutil
import stat
import tempfile
from collections.abc import Iterator
from contextlib import ExitStack
from datetime import UTC, date, datetime, time
from pathlib import Path

import pytest

invisible_pw = pytest.importorskip("invisible_playwright")
sync_api = pytest.importorskip("invisible_playwright._pw.sync_api")

from invisible_playwright import InvisiblePlaywright  # noqa: E402

from cita_watcher import perfiles  # noqa: E402
from cita_watcher.datos.nie import palabras_nombre  # noqa: E402
from cita_watcher.icp import clasificador as cl  # noqa: E402
from cita_watcher.icp import reserva  # noqa: E402
from cita_watcher.icp.cliente import ClienteICP  # noqa: E402
from cita_watcher.icp.flujo import DatosEntrada, recorrer  # noqa: E402
from cita_watcher.icp.intervalo import PermisoRecorrido  # noqa: E402
from cita_watcher.icp.navegador import plantilla_perfil  # noqa: E402
from cita_watcher.icp.ofuscar import Ofuscador  # noqa: E402

from .aislamiento import contexto_aislado  # noqa: E402
from .fixtures_icp import EMAIL, MOVIL, NIE, NOMBRE, con_titular, leer  # noqa: E402
from .servidor_icp import Servidor  # noqa: E402

PERFIL = perfiles.cargar_toml("burgos-huella-tie", Path(__file__).resolve().parents[1] / "perfiles")
DATOS = DatosEntrada(NIE, NOMBRE, "348", "MARRUECOS")
CONTACTO = reserva.Contacto("+34 " + MOVIL, EMAIL)
_ids = iter(range(4_000_000, 5_000_000))

RECORRIDO = [
    ("GET", "/icpplus/index.html"),
    ("GET", "/icpplus/citar"),
    ("POST", "/icpplus/acInfo"),
    ("POST", "/icpplus/acEntrada"),
    ("POST", "/icpplus/acValidarEntrada"),
    ("POST", "/icpplus/acCitar"),
]
RESERVA = [
    ("POST", "/icpplus/acVerFormulario"),
    ("POST", "/icpplus/acOfertarCita"),
    ("POST", "/icpplus/acVerificarCita"),
    ("POST", "/icpplus/acGrabarCita"),
]


def _abrir_navegador(humanize: bool) -> Iterator[sync_api.Browser]:
    """humanize=False en casi todos los tests: con él activado (el valor por defecto de
    InvisiblePlaywright y el de producción, icp/navegador.py) cada clic, cada campo y cada
    diálogo esperan como una persona y cada test pasa de ~10 s a ~60 s (medido el
    29/11/2026). Solo `navegador_humano` lo deja como en producción."""
    plantilla = plantilla_perfil()
    directorio = Path(tempfile.mkdtemp(prefix="cita-test-firefox-"))
    try:
        shutil.copytree(plantilla, directorio, dirs_exist_ok=True)
        with open(directorio / "user.js", "a", encoding="utf-8") as f:
            f.write('\nuser_pref("network.websocket.max-connections", 0);\n')
        # Sin try/except: un fallo al arrancar Firefox hace fallar el test. Antes se
        # convertía en skip y escondía errores reales (29/11/2026: 24 tests saltados en
        # verde). Sin binario, InvisiblePlaywright intenta descargarlo, no lanza Error.
        with InvisiblePlaywright(headless=True, profile_dir=str(directorio), humanize=humanize) as b:
            yield b
    finally:
        shutil.rmtree(directorio, ignore_errors=True)


@pytest.fixture(scope="module")
def navegador() -> Iterator[sync_api.Browser]:
    yield from _abrir_navegador(humanize=False)


@pytest.fixture
def navegador_humano() -> Iterator[sync_api.Browser]:
    """Como en producción (humanize activado); solo para la reserva completa. De ámbito
    función: Playwright síncrono no admite dos navegadores abiertos a la vez en el mismo
    hilo, así que se cierra al acabar su test y su test va antes que los que usan
    `navegador` (si no, se saltarían con «Sync API inside the asyncio loop»)."""
    yield from _abrir_navegador(humanize=True)


class Persona:
    """La persona por noVNC: en las lecturas `escribe` (1 = la primera) escribe el CAPTCHA
    `texto`; con `envia`, también envía ella el formulario (como «Siguiente» + «Sí»)."""

    def __init__(self, escribe: tuple[int, ...] = (1,), envia: bool = False, texto: str = "ABCD") -> None:
        self.escribe, self.envia, self.texto = escribe, envia, texto
        self.lecturas = 0

    def __call__(self, pagina: sync_api.Page) -> None:
        self.lecturas += 1
        if self.lecturas in self.escribe:
            pagina.fill("#captcha", self.texto)
            if self.envia:
                pagina.evaluate("document.procedimientos.submit()")


class Banco:
    def __init__(self, navegador: sync_api.Browser, dir_citas: Path) -> None:
        self.navegador = navegador
        self.dir_citas = dir_citas
        self.pila = ExitStack()  # contextos aislados del test (tests/aislamiento.py)

    def hasta_hay_cita(self, servidor: Servidor) -> ClienteICP:
        contexto = self.pila.enter_context(contexto_aislado(self.navegador))
        contexto.route("**/*", servidor)
        c = ClienteICP(contexto, PermisoRecorrido(next(_ids), datetime.now(UTC), "probar"), pausa_s=(0, 0))
        r = recorrer(c, PERFIL, DATOS)
        assert r.estado == cl.HAY_CITA, r.detalle
        return c

    def reservar(self, servidor: Servidor, oficina: str | None = "5", **opciones: object) -> tuple[
        reserva.ResultadoReserva, ClienteICP
    ]:
        c = self.hasta_hay_cita(servidor)
        opciones.setdefault("al_sondear", Persona())
        opciones.setdefault("espera_persona_s", 30)
        opciones.setdefault("captcha_quieto_s", 1)
        r = reserva.reservar(
            c, CONTACTO, Ofuscador(NIE, NOMBRE), self.dir_citas, oficina,
            nombre="b1", max_s=opciones.pop("max_s", 120), **opciones,  # type: ignore[arg-type]
        )
        return r, c


@pytest.fixture
def banco(navegador: sync_api.Browser, tmp_path: Path) -> Iterator[Banco]:
    b = Banco(navegador, tmp_path / "citas")
    with b.pila:
        yield b


@pytest.fixture
def banco_humano(navegador_humano: sync_api.Browser, tmp_path: Path) -> Iterator[Banco]:
    b = Banco(navegador_humano, tmp_path / "citas")
    with b.pila:
        yield b


def prohibidos() -> list[str]:
    return [NIE, NIE[1:8], *palabras_nombre(NOMBRE), "Quintanilla", "Zacarías", MOVIL, EMAIL]


def sin_datos(texto: str, donde: str) -> None:
    for p in prohibidos():
        assert p.lower() not in texto.lower(), f"dato personal en {donde}"


def campos(servidor: Servidor, ruta: str) -> str:
    [v] = [v for v in servidor.vistas if v.tipo == "document" and v.ruta.endswith(ruta)]
    return v.cuerpo or ""


def modo(ruta: Path) -> int:
    return stat.S_IMODE(ruta.stat().st_mode)


# --- reserva completa -----------------------------------------------------------


def test_reserva_completa_con_relevo_en_el_captcha(banco_humano: Banco) -> None:
    # Con humanize activado, como en producción (cursor, teclado y diálogos con ritmo humano).
    servidor = Servidor(hay_cita="burgos")
    avisos: list[reserva.ResultadoReserva] = []
    r, c = banco_humano.reservar(servidor, avisar=avisos.append)
    assert r.estado == reserva.RESERVADA, (r.motivo, r.detalle)
    assert r.paso == "acGrabarCita" and r.confirmada and r.relevo
    assert r.envios_paso3 == 1  # «Siguiente» + «Sí» los pulsó el watcher
    assert r.espera_persona_s is not None and r.espera_persona_s >= 0
    assert servidor.documentos() == RECORRIDO + RESERVA
    assert not c.violaciones
    # Lo enviado: oficina 5, móvil sin prefijo, correo dos veces (nombres reales de ICP),
    # primer hueco y el CAPTCHA de la persona, conformidad.
    assert "idSede=5" in campos(servidor, "/acVerFormulario")
    ofertar = campos(servidor, "/acOfertarCita")
    assert f"txtTelefonoCitado={MOVIL}" in ofertar and "txtMailCitado=ficticio%40ejemplo.test" in ofertar
    assert "emailDOS=ficticio%40ejemplo.test" in ofertar
    verificar = campos(servidor, "/acVerificarCita")
    assert "rdbCita=1" in verificar and "txtCaptcha=ABCD" in verificar
    grabar = campos(servidor, "/acGrabarCita")
    assert "chkTotal=1" in grabar and "enviarCorreo=on" in grabar  # la casilla real no tiene value
    # Lo extraído: el hueco 1 de la página real del paso 3.
    assert (r.fecha, r.hora, r.localizador) == (date(2027, 1, 8), time(11, 45), "2W7XK9QZ")
    assert r.hueco == "08/01/2027 11:45"
    assert r.oficina and "BURGOS" in r.oficina
    # Un aviso a la persona, con el hueco ya leído.
    assert len(avisos) == 1 and avisos[0].hueco == "08/01/2027 11:45"
    # El paso 4 real envía sin diálogo (solo alert() si falta la conformidad).
    assert "dialogos" not in r.detalle


def test_paginas_guardadas_ofuscadas_y_justificante_sin_ofuscar(banco: Banco) -> None:
    servidor = Servidor(hay_cita="burgos")
    r, _ = banco.reservar(servidor)
    assert r.estado == reserva.RESERVADA
    assert set(r.html) == {"acCitar", "acVerFormulario", "acOfertarCita", "acVerificarCita"}
    for paso, html in r.html.items():
        sin_datos(html, paso)
    assert r.justificante is not None
    destino = Path(r.justificante)
    html = (destino / "justificante.html").read_text(encoding="utf-8")
    assert NIE in html and MOVIL in html  # el justificante es el único fichero con datos personales
    assert modo(destino) == 0o700 and modo(banco.dir_citas) == 0o700
    assert modo(destino / "justificante.html") == 0o600
    assert (destino / "justificante.png").is_file() and modo(destino / "justificante.png") == 0o600


def test_oficina_de_badajoz(banco: Banco) -> None:
    servidor = Servidor(hay_cita="badajoz")
    r, _ = banco.reservar(servidor, oficina="2")
    assert "idSede=2" in campos(servidor, "/acVerFormulario")
    assert r.oficina and "BADAJOZ" in r.oficina


def test_oficina_desconocida_coge_la_primera(banco: Banco) -> None:
    servidor = Servidor(hay_cita="burgos")
    banco.reservar(servidor, oficina="999")
    assert "idSede=5" in campos(servidor, "/acVerFormulario")


# --- paradas --------------------------------------------------------------------


def test_pagina_inesperada_para_sin_hacer_clic(banco: Banco) -> None:
    servidor = Servidor(hay_cita="burgos", reserva={"acVerFormulario": "<html><body><p>Otra cosa</p></body></html>"})
    r, _ = banco.reservar(servidor)
    assert (r.estado, r.paso, r.motivo) == (reserva.PARADA, "acCitar", "sin «Paso 2 de 5»")
    assert servidor.documentos() == RECORRIDO + RESERVA[:1]  # no se envió nada más
    assert not r.confirmada and r.justificante is None
    assert "acVerFormulario" in r.html  # la página que no cuadró queda guardada


def test_falta_un_campo_para(banco: Banco) -> None:
    sin_email = con_titular("acVerFormulario").replace('id="emailDOS"', 'id="otroCampo"')
    servidor = Servidor(hay_cita="burgos", reserva={"acVerFormulario": sin_email})
    r, _ = banco.reservar(servidor)
    assert r.estado == reserva.PARADA and r.motivo == "faltan elementos esperados"
    assert r.detalle["faltan"] == ["emailDOS"]
    assert servidor.documentos() == RECORRIDO + RESERVA[:1]


def test_codigo_por_sms_para_antes_de_confirmar(banco: Banco) -> None:
    servidor = Servidor(hay_cita="burgos", reserva={"acVerificarCita": "09b-acVerificarCita-codigo-sms.html"})
    r, _ = banco.reservar(servidor)
    assert r.estado == reserva.PARADA and r.paso == "acVerificarCita"
    assert r.motivo == "campo de texto desconocido (¿código por SMS?)"
    assert r.detalle["campos"] == ["txtCodigoVerificacion"]
    assert servidor.documentos() == RECORRIDO + RESERVA[:3]  # nunca acGrabarCita
    assert not r.confirmada
    sin_datos(r.html["acVerificarCita"], "página del SMS")


def test_mensaje_de_error_para(banco: Banco) -> None:
    con_error = leer("acOfertarCita").replace(
        '<input id="captcha"',
        '<div class="mf-msg__error"><p>La cita seleccionada ya no está disponible.</p></div><input id="captcha"',
        1,
    )
    servidor = Servidor(hay_cita="burgos", reserva={"acOfertarCita": con_error})
    r, _ = banco.reservar(servidor)
    assert r.estado == reserva.PARADA and r.motivo == "mensaje en la página"
    assert servidor.documentos() == RECORRIDO + RESERVA[:2]


def test_destino_fuera_de_la_lista_cerrada_para(banco: Banco) -> None:
    otro_destino = con_titular("acVerFormulario").replace(
        'document.procedimientos.action = "acOfertarCita"', 'document.procedimientos.action = "acOtraPagina"'
    )
    assert "acOtraPagina" in otro_destino
    servidor = Servidor(hay_cita="burgos", reserva={"acVerFormulario": otro_destino})
    r, c = banco.reservar(servidor)
    assert r.estado == reserva.PARADA and "lista cerrada" in (r.motivo or "")
    assert c.violaciones and "acOtraPagina" in c.violaciones[0]
    assert ("POST", "/icpplus/acOtraPagina") not in servidor.documentos()


def test_tiempo_agotado_para_antes_del_primer_clic(banco: Banco) -> None:
    servidor = Servidor(hay_cita="burgos")
    instantes = iter([0.0, 1_000.0, 1_000.0, 1_000.0])
    r, _ = banco.reservar(servidor, max_s=60, reloj=lambda: next(instantes))
    assert r.estado == reserva.PARADA and r.motivo == "tiempo máximo de la reserva agotado"
    assert servidor.documentos() == RECORRIDO


def test_pagina_final_no_reconocida_es_sin_confirmacion(banco: Banco) -> None:
    servidor = Servidor(hay_cita="burgos", reserva={"acGrabarCita": f"<html><body><p>{NIE} gracias</p></body></html>"})
    r, _ = banco.reservar(servidor)
    assert r.estado == reserva.SIN_CONFIRMACION and r.confirmada
    assert r.motivo == "página final no reconocida"
    assert r.justificante is not None  # se guarda igual: la cita puede existir
    assert NIE in (Path(r.justificante) / "justificante.html").read_text(encoding="utf-8")


def test_sin_modo_reserva_acverformulario_es_violacion(banco: Banco) -> None:
    servidor = Servidor(hay_cita="burgos")
    c = banco.hasta_hay_cita(servidor)
    pagina = c.pagina
    # Como la reserva (_aceptar_cookies): la barra de cookies, fija abajo, puede tapar el
    # botón. Cada test empieza sin cookies (tests/aislamiento.py), así que siempre sale.
    # Sin esto, el clic esperaba 30 s, el except se lo tragaba y no había navegación
    # (fallo intermitente en el CI, 29/11/2026).
    acepto = pagina.locator("#cookie_action_close_header")
    if acepto.count() and acepto.first.is_visible():
        acepto.first.click(timeout=3_000)
    try:
        with pagina.expect_navigation(timeout=5_000):
            pagina.click("#btnSiguiente", timeout=5_000)  # si algo lo tapa, el assert de abajo falla en 5 s, no en 30
    except sync_api.Error:
        pass  # la navegación se aborta (violación): es lo esperado
    assert c.violaciones and "acVerFormulario" in c.violaciones[0]
    assert ("POST", "/icpplus/acVerFormulario") not in servidor.documentos()


def test_en_modo_reserva_no_se_vuelve_a_consultar(banco: Banco) -> None:
    servidor = Servidor(hay_cita="burgos")
    _, c = banco.reservar(servidor)
    with pytest.raises(RuntimeError, match="modo reserva"):
        c.renovar(PermisoRecorrido(next(_ids), datetime.now(UTC), "vigilar"))


# --- relevo en el paso 3 (CAPTCHA) ------------------------------------------------


def test_paso3_marca_el_primer_hueco_y_espera_sin_pulsar_nada(banco: Banco) -> None:
    """Nadie escribe el CAPTCHA: el watcher no envía el paso 3 y para al agotar la espera."""
    servidor = Servidor(hay_cita="burgos")
    avisos: list[reserva.ResultadoReserva] = []
    r, c = banco.reservar(servidor, al_sondear=Persona(escribe=()), espera_persona_s=1.5, avisar=avisos.append)
    assert (r.estado, r.motivo) == (reserva.PARADA, reserva.MOTIVO_SIN_CAPTCHA)
    assert r.paso == "acOfertarCita" and r.relevo and not r.confirmada
    assert r.detalle["parada_en"].startswith("acOfertarCita")
    assert servidor.documentos() == RECORRIDO + RESERVA[:2]  # nunca el POST a acVerificarCita
    assert c.pagina.is_checked("#cita1") and not c.pagina.is_checked("#cita2")
    assert c.pagina.evaluate("document.activeElement && document.activeElement.id") == "captcha"
    assert c.pagina.input_value("#captcha") == ""  # el CAPTCHA no lo toca el watcher
    assert len(avisos) == 1
    # Zona del CAPTCHA para la página del móvil: solo números, medida antes de avisar.
    zona = r.zona_captcha
    assert zona is not None and set(zona) == {"x", "y", "ancho", "alto"}
    assert all(isinstance(v, int) for v in zona.values()) and zona["ancho"] > 0 and zona["alto"] > 0
    assert avisos[0].zona_captcha == zona
    sin_datos(r.html["acOfertarCita"], "paso 3")


def test_captcha_mal_escrito_sigue_esperando(banco: Banco) -> None:
    """ICP vuelve a pintar el paso 3 (CAPTCHA erróneo): se sigue esperando a la persona,
    que esta vez pulsa ella «Siguiente» y «Sí»."""
    servidor = Servidor(hay_cita="burgos")
    respuestas = iter([leer("acOfertarCita"), leer("acVerificarCita")])
    servidor.paginas["acVerificarCita"] = lambda: next(respuestas)
    r, _ = banco.reservar(servidor, al_sondear=Persona(escribe=(1, 3), envia=True))
    assert r.estado == reserva.RESERVADA, (r.motivo, r.detalle)
    assert r.captchas_rechazados == 1  # también cuando envía la persona
    assert servidor.documentos() == RECORRIDO + RESERVA[:3] + [("POST", "/icpplus/acVerificarCita")] + RESERVA[3:]


def test_aviso_que_falla_no_para_la_reserva(banco: Banco) -> None:
    def avisar_roto(_: reserva.ResultadoReserva) -> None:
        raise RuntimeError("ntfy caído")

    r, _ = banco.reservar(Servidor(hay_cita="burgos"), avisar=avisar_roto)
    assert r.estado == reserva.RESERVADA, (r.motivo, r.detalle)


def test_zona_del_captcha_que_no_se_puede_medir_no_para_la_reserva(
    banco: Banco, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(reserva, "JS_ZONA_CAPTCHA", "() => { throw new Error('sin zona'); }")
    r, _ = banco.reservar(Servidor(hay_cita="burgos"))
    assert r.estado == reserva.RESERVADA, (r.motivo, r.detalle)
    assert r.zona_captcha is None


def test_pagina_inesperada_durante_la_espera_para(banco: Banco) -> None:
    servidor = Servidor(hay_cita="burgos")

    def a_otra_pagina(pagina: sync_api.Page) -> None:
        pagina.evaluate("document.procedimientos.action = 'acOtraPagina'; document.procedimientos.submit()")

    r, c = banco.reservar(servidor, al_sondear=a_otra_pagina)
    assert r.estado == reserva.PARADA and not r.confirmada
    assert r.motivo == "navegación fuera de la lista cerrada"
    assert c.violaciones and "acOtraPagina" in c.violaciones[0]
    assert ("POST", "/icpplus/acOtraPagina") not in servidor.documentos()


def test_la_espera_no_cuenta_para_max_s(banco: Banco) -> None:
    """Con max_s de 60 s y una persona que tarda «10 minutos» (reloj falso), se reserva."""
    ahora = [0.0]

    def reloj() -> float:
        return ahora[0]

    class PersonaLenta(Persona):  # escribe en la 1.ª lectura; el watcher envía en la 2.ª
        def __call__(self, pagina: sync_api.Page) -> None:
            ahora[0] += 600.0  # cada lectura «dura» 10 min
            super().__call__(pagina)

    r, _ = banco.reservar(
        Servidor(hay_cita="burgos"), max_s=60, espera_persona_s=3600, reloj=reloj, al_sondear=PersonaLenta()
    )
    assert r.estado == reserva.RESERVADA, (r.motivo, r.detalle)
    assert r.espera_persona_s is not None and r.espera_persona_s >= 600


def test_captcha_mal_escrito_el_watcher_vuelve_a_enviar(banco: Banco) -> None:
    """El watcher envía, ICP repinta el paso 3 con el campo vacío, la persona escribe otro
    CAPTCHA y el watcher vuelve a enviar."""
    servidor = Servidor(hay_cita="burgos")
    respuestas = iter([leer("acOfertarCita"), leer("acVerificarCita")])
    servidor.paginas["acVerificarCita"] = lambda: next(respuestas)
    persona = Persona(escribe=(1, 4))
    r, _ = banco.reservar(servidor, al_sondear=persona)
    assert r.estado == reserva.RESERVADA, (r.motivo, r.detalle)
    assert r.envios_paso3 == 2
    assert servidor.documentos().count(("POST", "/icpplus/acVerificarCita")) == 2


def test_la_persona_abre_el_dialogo_y_el_watcher_pulsa_si(banco: Banco) -> None:
    """Cita real del 03/12/2026 en el NAS: la persona escribió el CAPTCHA y tocó «Siguiente»
    por noVNC; el diálogo tapaba el botón y el watcher se rendía. Ahora pulsa solo el «Sí»."""

    class PersonaPulsaSiguiente(Persona):
        def __call__(self, pagina: sync_api.Page) -> None:
            self.lecturas += 1
            if self.lecturas == 1:
                pagina.fill("#captcha", self.texto)
                pagina.click("#btnSiguiente", timeout=5_000)
                pagina.locator(reserva.SELECTOR_BOTONES_DIALOGO).first.wait_for(state="visible", timeout=5_000)

    servidor = Servidor(hay_cita="burgos")
    r, _ = banco.reservar(servidor, al_sondear=PersonaPulsaSiguiente(), espera_persona_s=8)
    assert r.estado == reserva.RESERVADA, (r.motivo, r.detalle)
    assert r.envios_paso3 == 1
    assert servidor.documentos().count(("POST", "/icpplus/acVerificarCita")) == 1


def test_captcha_rechazado_mide_la_zona_y_avisa_otra_vez(banco: Banco) -> None:
    """ICP repinta el paso 3 (CAPTCHA erróneo): se cuenta, el foco vuelve al campo, se mide
    otra vez la zona y se avisa una sola vez por repintado; el watcher no escribe nada."""
    servidor = Servidor(hay_cita="burgos")
    respuestas = iter([leer("acOfertarCita"), leer("acVerificarCita")])
    servidor.paginas["acVerificarCita"] = lambda: next(respuestas)
    vistos: list[tuple[int, dict[str, int] | None]] = []
    r, _ = banco.reservar(
        servidor, al_sondear=Persona(escribe=(1, 6)),
        avisar=lambda p: vistos.append((p.captchas_rechazados, p.zona_captcha)),
    )
    assert r.estado == reserva.RESERVADA, (r.motivo, r.detalle)
    assert r.captchas_rechazados == 1 and r.envios_paso3 == 2
    assert [n for n, _ in vistos] == [0, 1]
    assert all(z is not None and z["ancho"] > 0 and z["alto"] > 0 for _, z in vistos)


def test_sin_repintado_no_hay_captcha_rechazado(banco: Banco) -> None:
    vistos: list[int] = []
    r, _ = banco.reservar(Servidor(hay_cita="burgos"), avisar=lambda p: vistos.append(p.captchas_rechazados))
    assert r.estado == reserva.RESERVADA, (r.motivo, r.detalle)
    assert r.captchas_rechazados == 0 and vistos == [0]


class PersonaQueNoAcaba(Persona):
    """Sigue escribiendo: cada lectura cambia el campo."""

    def __call__(self, pagina: sync_api.Page) -> None:
        self.lecturas += 1
        pagina.fill("#captcha", "ABCD" + "x" * self.lecturas)


def test_captcha_a_medio_escribir_no_se_envia(banco: Banco) -> None:
    servidor = Servidor(hay_cita="burgos")
    r, _ = banco.reservar(servidor, al_sondear=PersonaQueNoAcaba(), espera_persona_s=3.5)
    assert (r.estado, r.motivo) == (reserva.PARADA, reserva.MOTIVO_SIN_CAPTCHA)
    assert r.envios_paso3 == 0
    assert servidor.documentos() == RECORRIDO + RESERVA[:2]


def test_captcha_corto_no_se_envia(banco: Banco) -> None:
    servidor = Servidor(hay_cita="burgos")
    r, c = banco.reservar(servidor, al_sondear=Persona(texto="AB"), espera_persona_s=3.5)
    assert r.estado == reserva.PARADA and r.envios_paso3 == 0
    assert servidor.documentos() == RECORRIDO + RESERVA[:2]
    assert c.pagina.input_value("#captcha") == "AB"  # lo de la persona, sin tocar


def test_el_watcher_envia_lo_que_escribio_la_persona(banco: Banco) -> None:
    servidor = Servidor(hay_cita="burgos")
    r, _ = banco.reservar(servidor, al_sondear=Persona(texto="x7Kp2"))
    assert r.estado == reserva.RESERVADA, (r.motivo, r.detalle)
    assert "txtCaptcha=x7Kp2" in campos(servidor, "/acVerificarCita")
