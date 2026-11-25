"""Reserva automática (icp/reserva.py) contra fixtures, con navegador y sin red.

El paso 1 usa la página real con cita (06c/06d). Los pasos 2 a 5 usan páginas
SINTÉTICAS (tests/fixtures/icp/reserva-sintetica/): prueban la mecánica (comprobaciones,
paradas, justificante y ofuscación), no el HTML real de ICP, que nadie ha visto aún.
"""

from __future__ import annotations

import shutil
import stat
import tempfile
from collections.abc import Iterator
from datetime import UTC, date, datetime, time
from pathlib import Path

import pytest

invisible_pw = pytest.importorskip("invisible_playwright")
sync_api = pytest.importorskip("invisible_playwright._pw.sync_api")

from invisible_playwright import InvisiblePlaywright  # noqa: E402

from cita_watcher import perfiles  # noqa: E402
from cita_watcher.datos.nie import palabras_nombre  # noqa: E402
from cita_watcher.icp import clasificador as cl  # noqa: E402
from cita_watcher.icp import cliente as cliente_mod  # noqa: E402
from cita_watcher.icp import reserva  # noqa: E402
from cita_watcher.icp.cliente import ClienteICP  # noqa: E402
from cita_watcher.icp.flujo import DatosEntrada, recorrer  # noqa: E402
from cita_watcher.icp.intervalo import PermisoRecorrido  # noqa: E402
from cita_watcher.icp.navegador import plantilla_perfil  # noqa: E402
from cita_watcher.icp.ofuscar import Ofuscador  # noqa: E402

from .fixtures_icp import EMAIL, MOVIL, NIE, NOMBRE  # noqa: E402
from .servidor_icp import Servidor  # noqa: E402

PERFIL = perfiles.cargar("burgos-huella-tie", Path(__file__).resolve().parents[1] / "perfiles")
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


@pytest.fixture(scope="module")
def navegador() -> Iterator[sync_api.Browser]:
    plantilla = plantilla_perfil()
    directorio = Path(tempfile.mkdtemp(prefix="cita-test-firefox-"))
    try:
        shutil.copytree(plantilla, directorio, dirs_exist_ok=True)
        with open(directorio / "user.js", "a", encoding="utf-8") as f:
            f.write('\nuser_pref("network.websocket.max-connections", 0);\n')
        try:
            with InvisiblePlaywright(headless=True, profile_dir=str(directorio)) as b:
                yield b
        except sync_api.Error as exc:
            pytest.skip(f"Firefox de InvisiblePlaywright no disponible: {exc.message.splitlines()[0]}")
    finally:
        shutil.rmtree(directorio, ignore_errors=True)


class Banco:
    def __init__(self, navegador: sync_api.Browser, dir_citas: Path) -> None:
        self.navegador = navegador
        self.dir_citas = dir_citas
        self.contextos: list[sync_api.BrowserContext] = []

    def hasta_hay_cita(self, servidor: Servidor) -> ClienteICP:
        if hasattr(self.navegador, "new_context"):
            contexto = self.navegador.new_context(**cliente_mod.OPCIONES_CONTEXTO)
            self.contextos.append(contexto)
        else:
            contexto = self.navegador  # type: ignore[assignment]
        contexto.route("**/*", servidor)
        c = ClienteICP(contexto, PermisoRecorrido(next(_ids), datetime.now(UTC), "probar"), pausa_s=(0, 0))
        r = recorrer(c, PERFIL, DATOS)
        assert r.estado == cl.HAY_CITA, r.detalle
        return c

    def reservar(self, servidor: Servidor, oficina: str | None = "5", **opciones: object) -> tuple[
        reserva.ResultadoReserva, ClienteICP
    ]:
        c = self.hasta_hay_cita(servidor)
        r = reserva.reservar(
            c, CONTACTO, Ofuscador(NIE, NOMBRE), self.dir_citas, oficina,
            nombre="b1", max_s=opciones.pop("max_s", 120), **opciones,  # type: ignore[arg-type]
        )
        return r, c


@pytest.fixture
def banco(navegador: sync_api.Browser, tmp_path: Path) -> Iterator[Banco]:
    b = Banco(navegador, tmp_path / "citas")
    yield b
    for c in b.contextos:
        c.close()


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


def test_reserva_completa_con_paginas_sinteticas(banco: Banco) -> None:
    servidor = Servidor(hay_cita="burgos")
    r, c = banco.reservar(servidor)
    assert r.estado == reserva.RESERVADA, (r.motivo, r.detalle)
    assert r.paso == "acGrabarCita" and r.confirmada
    assert servidor.documentos() == RECORRIDO + RESERVA
    assert not c.violaciones
    # Lo enviado: oficina 5, móvil sin prefijo, correo dos veces, primer hueco, conformidad.
    assert "idSede=5" in campos(servidor, "/acVerFormulario")
    ofertar = campos(servidor, "/acOfertarCita")
    assert f"txtTelefonoCitado={MOVIL}" in ofertar and "emailUNO=ficticio%40ejemplo.test" in ofertar
    assert "emailDOS=ficticio%40ejemplo.test" in ofertar
    assert "rdbCita=1" in campos(servidor, "/acVerificarCita")
    grabar = campos(servidor, "/acGrabarCita")
    assert "chkTotal=1" in grabar and "enviarCorreo=1" in grabar
    # Lo extraído.
    assert (r.fecha, r.hora, r.localizador) == (date(2026, 12, 2), time(9, 30), "2W7XK9QZ")
    assert r.oficina and "BURGOS" in r.oficina
    # Los confirm() se aceptaron y quedaron registrados.
    assert len(r.detalle["dialogos"]) == 2 and all(d.startswith("confirm") for d in r.detalle["dialogos"])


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
    sin_email = (Path(__file__).parent / "fixtures/icp/reserva-sintetica/07-acVerFormulario.html").read_text(
        encoding="utf-8"
    ).replace('id="emailDOS"', 'id="otroCampo"').replace("{{IDENTIDAD}}", "NOMBRE PRUEBA - Z0000000M")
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
    con_error = (Path(__file__).parent / "fixtures/icp/reserva-sintetica/08-acOfertarCita.html").read_text(
        encoding="utf-8"
    ).replace("Selecciona una de las citas ofertadas.", "La cita seleccionada ya no está disponible.")
    con_error = con_error.replace("{{IDENTIDAD}}", "NOMBRE PRUEBA - Z0000000M")
    servidor = Servidor(hay_cita="burgos", reserva={"acOfertarCita": con_error})
    r, _ = banco.reservar(servidor)
    assert r.estado == reserva.PARADA and r.motivo == "mensaje en la página"
    assert servidor.documentos() == RECORRIDO + RESERVA[:2]


def test_destino_fuera_de_la_lista_cerrada_para(banco: Banco) -> None:
    otro_destino = (Path(__file__).parent / "fixtures/icp/reserva-sintetica/07-acVerFormulario.html").read_text(
        encoding="utf-8"
    ).replace('action="acOfertarCita"', 'action="acOtraPagina"').replace("{{IDENTIDAD}}", "NOMBRE PRUEBA - Z0000000M")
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
    try:
        with pagina.expect_navigation(timeout=5_000):
            pagina.click("#btnSiguiente")
    except sync_api.Error:
        pass
    assert c.violaciones and "acVerFormulario" in c.violaciones[0]
    assert ("POST", "/icpplus/acVerFormulario") not in servidor.documentos()


def test_en_modo_reserva_no_se_vuelve_a_consultar(banco: Banco) -> None:
    servidor = Servidor(hay_cita="burgos")
    _, c = banco.reservar(servidor)
    with pytest.raises(RuntimeError, match="modo reserva"):
        c.renovar(PermisoRecorrido(next(_ids), datetime.now(UTC), "vigilar"))
