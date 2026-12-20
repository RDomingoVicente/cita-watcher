"""Reserva automática sin navegador ni base: clasificador con las páginas reales de
HAY_CITA, lista cerrada en modo reserva, parámetros y utilidades de icp/reserva.py."""

from __future__ import annotations

from typing import Any

import pytest

from cita_watcher.datos.parametros import Parametros
from cita_watcher.errores import ErrorConfiguracion
from cita_watcher.icp import clasificador as cl
from cita_watcher.icp import urls
from cita_watcher.icp.pagina import analizar
from cita_watcher.icp.reserva import (
    CAMPOS_CONOCIDOS,
    PATRON_HUECO,
    PATRON_LOCALIZADOR,
    PATRON_MENSAJE_PARADA,
    PATRON_RADIO_CITA,
    Contacto,
    movil_icp,
)

from .fixtures_icp import EMAIL, MOVIL, leer

ICP = f"{urls.ORIGEN}{urls.PREFIJO}"


# --- clasificador con las páginas reales de HAY_CITA ------------------------------


@pytest.mark.parametrize(
    ("fixture", "valor", "oficina"),
    [
        ("acCitar_hay_cita", "5", "CNP COMISARIA POLICÍA UD. DOCUMENTACIÓN, Avenida Castilla y León, 3, BURGOS"),
        ("acCitar_hay_cita_badajoz", "2", "CNP BADAJOZ CITA PREVIA POLICÍA TARJETAS, LA BOMBA, 9, BADAJOZ"),
    ],
)
def test_hay_cita_real(fixture: str, valor: str, oficina: str) -> None:
    p = analizar(leer(fixture))
    assert cl.identificar(p) == "acCitar"
    r = cl.clasificar(p, "acCitar")
    assert r.estado == cl.HAY_CITA
    assert r.ofertas == [oficina]
    assert r.detalle == {"oficinas": [valor]}
    assert cl.oficinas(p) == [(valor, oficina)]
    assert "Paso 1 de 5" in p.texto and "btnSiguiente" in p.elementos


def test_sin_cita_no_tiene_oficinas() -> None:
    p = analizar(leer("acCitar"))
    assert cl.clasificar(p, "acCitar").estado == cl.SIN_CITA
    assert cl.oficinas(p) == []


# --- lista cerrada en modo reserva -------------------------------------------------


@pytest.mark.parametrize("pagina", urls.PAGINAS_RESERVA)
def test_paginas_de_reserva_solo_en_modo_reserva(pagina: str) -> None:
    url = ICP + pagina
    assert urls.pagina(url) is None
    assert urls.pagina(url, reserva=True) == pagina
    assert urls.decidir(url, "document") is urls.Decision.VIOLACION
    assert urls.decidir(url, "document", reserva=True) is urls.Decision.PERMITIR


def test_modo_reserva_no_abre_nada_mas() -> None:
    for url in (ICP + "acOtraPagina", ICP + "acCitarClave", "https://otro.example/acVerFormulario"):
        assert urls.decidir(url, "document", reserva=True) is urls.Decision.VIOLACION
    # Cl@ve sigue prohibido también en modo reserva.
    assert urls.decidir(ICP + "acVerFormulario?clave=1", "document", reserva=True) is urls.Decision.VIOLACION


def test_las_paginas_del_recorrido_siguen_en_modo_reserva() -> None:
    for pagina in urls.PAGINAS:
        assert urls.decidir(ICP + pagina, "document", reserva=True) is urls.Decision.PERMITIR


# --- parámetros -------------------------------------------------------------------


def valores(**cambios: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "asn.esperado": 3352,
        "intervalo.minimo_s": 20,
        "frecuencia.franjas": [],
        "frecuencia.por_defecto": {"nombre": "templada", "min_s": 120, "max_s": 300},
        "sesion.max_consultas": 50,
        "sesion.max_s": 1800,
        "salida.revalidar_s": 900,
        "breaker.espera_s": 900,
        "breaker.factor": 2,
        "breaker.max_s": 7200,
        "breaker.desconocido_s": 600,
        "error_icp.umbral": 3,
        "reserva.automatica": True,
        "reserva.max_s": 300,
        "reserva.espera_persona_s": 300,
        "reserva.captcha_quieto_s": 3,
        "reserva.captcha_min_caracteres": 4,
        "catalogo.espera_s": 180,
        "catalogo.pausa_rechazo_s": 43200,
        "avisos.recordatorio_s": 86400,
        "icp.espera_challenge_s": 30,
        "breaker.memoria_s": 21600,
        "sesion.repetir_sin_aceptar": False,
        "reserva.relevo_max_s": 1800,
        "sesion.nueva_min_s": 600,
        "logs.retencion_dias": 30,
        "reserva.vigilar_durante": True,
        "motor.navegadores_max": 5,
        "motor.consulta_max_s": 180,
        "motor.concurrencia_max": 1,
        "motor.parado_aviso_s": 600,
    }
    base.update(cambios)
    return base


def test_parametros_de_reserva() -> None:
    p = Parametros.desde(valores())
    assert p.reserva_automatica is True and p.reserva_max_s == 300
    assert p.reserva_espera_persona_s == 300
    assert p.reserva_relevo_max_s == 1800  # 0014
    assert p.reserva_vigilar_durante is True  # 0028
    assert (p.motor_navegadores_max, p.motor_consulta_max_s) == (5, 180)  # 0030
    assert p.motor_concurrencia_max == 1  # 0031
    assert Parametros.desde(valores(**{"asn.esperado": 0})).asn_esperado == 0  # cualquiera (19/12/2026)
    assert Parametros.desde(valores(**{"motor.concurrencia_max": 5})).motor_concurrencia_max == 5
    assert (p.reserva_captcha_quieto_s, p.reserva_captcha_min_caracteres) == (3, 4)
    assert Parametros.desde(valores(**{"reserva.automatica": False})).reserva_automatica is False


@pytest.mark.parametrize(
    ("nombre", "valor", "mensaje"),
    [
        ("reserva.automatica", 1, "true o false"),
        ("reserva.automatica", "si", "true o false"),
        ("reserva.vigilar_durante", 1, "true o false"),
        ("reserva.max_s", 10, "≥ 30"),
        ("reserva.max_s", True, "número"),
        ("reserva.espera_persona_s", 30, "≥ 60"),
        ("reserva.espera_persona_s", "900", "número"),
        ("reserva.captcha_quieto_s", 0, "≥ 1"),
        ("reserva.captcha_min_caracteres", 2.5, "entero"),
        ("reserva.relevo_max_s", 30, "≥ 60"),  # 0014
        ("sesion.nueva_min_s", 59, "≥ 60"),  # 0015
        ("logs.retencion_dias", 0, "≥ 1"),  # 0022
        ("logs.retencion_dias", 7.5, "entero"),
        ("motor.navegadores_max", 0, "≥ 1"),  # 0030
        ("motor.navegadores_max", 2.5, "entero"),
        ("motor.consulta_max_s", 59, "≥ 60"),
        ("motor.concurrencia_max", 0, "≥ 1"),  # 0031
        ("motor.concurrencia_max", 6, "≤ 5"),
        ("motor.concurrencia_max", 1.5, "entero"),
        ("motor.parado_aviso_s", 179, "≥ 180"),  # 0033
        ("motor.parado_aviso_s", 3601, "≤ 3600"),
        ("intervalo.minimo_s", 19, "≥ 20"),  # suelo duro, también al cargar (01/12/2026)
        ("asn.esperado", -1, "≥ 0"),  # 0: cualquiera (19/12/2026)
    ],
)
def test_parametros_de_reserva_no_validos(nombre: str, valor: Any, mensaje: str) -> None:
    with pytest.raises(ErrorConfiguracion, match=mensaje):
        Parametros.desde(valores(**{nombre: valor}))


def test_falta_un_parametro_de_reserva() -> None:
    v = valores()
    del v["reserva.max_s"]
    with pytest.raises(ErrorConfiguracion, match="falta el parámetro reserva.max_s"):
        Parametros.desde(v)


# --- utilidades de reserva.py ---------------------------------------------------------


@pytest.mark.parametrize(
    ("entrada", "salida"),
    [
        ("612345678", "612345678"),
        ("+34 612 345 678", "612345678"),
        ("0034612345678", "612345678"),
        ("34612345678", "612345678"),
        ("612-34-56-78", "612345678"),
        ("+33612345678", "33612345678"),  # otro país: se deja tal cual (ICP lo rechazará)
    ],
)
def test_movil_icp(entrada: str, salida: str) -> None:
    assert movil_icp(entrada) == salida


def test_contacto_no_muestra_datos() -> None:
    c = Contacto(MOVIL, EMAIL)
    for texto in (repr(c), str(c), f"{c}"):
        assert MOVIL not in texto and EMAIL not in texto


@pytest.mark.parametrize(
    ("texto", "localizador"),
    [
        ("Número de justificante de cita: 2W7XK9QZ Día: 02/12/2026", "2W7XK9QZ"),
        ("Localizador: 12AB34", "12AB34"),
        ("Justificante: ABCDEF", None),  # sin cifras: no se toma por localizador
        ("Descarga el justificante", None),
    ],
)
def test_localizador(texto: str, localizador: str | None) -> None:
    m = PATRON_LOCALIZADOR.search(texto)
    assert (m.group(1) if m else None) == localizador


@pytest.mark.parametrize(
    ("mensaje", "para"),
    [
        ("Selecciona una de las citas ofertadas.", False),
        ("Debes seleccionar la oficina donde quieres solicitar la cita.", False),
        ("La cita seleccionada ya no está disponible.", True),
        ("El teléfono introducido no es válido", True),
        ("Es un dato obligatorio", True),
        ("En este momento no hay citas disponibles.", True),
    ],
)
def test_mensajes_que_paran(mensaje: str, para: bool) -> None:
    assert bool(PATRON_MENSAJE_PARADA.search(mensaje)) is para


# --- paso 3 real (acOfertarCita, 25/11/2026) ----------------------------------------


def test_paso3_real_huecos_y_campos() -> None:
    p = analizar(leer("acOfertarCita"))
    assert "Paso 3 de 5" in p.texto and p.captcha_visible
    radios = [i for i, a in p.elementos.items() if PATRON_RADIO_CITA.match(i) and a.get("name") == "rdbCita"]
    assert radios == ["cita1", "cita2", "cita3"]
    huecos = [(m.group(1), m.group(2), m.group(5)) for m in PATRON_HUECO.finditer(p.texto)]
    assert huecos == [("1", "08", "11"), ("2", "15", "12"), ("3", "18", "09")]
    # Los únicos campos de texto visibles son los que se dejan como están.
    texto = {i for i, a in p.elementos.items() if a.get("_tag") == "input" and a.get("type") == "text"}
    assert texto <= CAMPOS_CONOCIDOS and {"captcha", "fechaSeleccionada"} <= texto
    assert not p.mensajes


def test_paso2_real_campos() -> None:
    p = analizar(leer("acVerFormulario"))
    assert "Paso 2 de 5" in p.texto and not p.captcha_visible
    for i in ("txtTelefonoCitado", "emailUNO", "emailDOS", "btnSiguiente"):
        assert i in p.elementos, i
    visibles = {
        i for i, a in p.elementos.items()
        if a.get("_tag") == "input" and a.get("type", "") not in ("hidden", "button", "radio", "checkbox")
    }
    assert visibles <= CAMPOS_CONOCIDOS


def test_paso4_real_campos() -> None:
    """acVerificarCita real (27/11/2026): lo que usa _paso4, sin campos de texto (el código
    por SMS existe en su JS, desactivado)."""
    p = analizar(leer("acVerificarCita"))
    assert "Paso 4 de 5" in p.texto and not p.captcha_visible
    for i in ("chkTotal", "enviarCorreo", "btnConfirmar"):
        assert i in p.elementos, i
    texto = {
        i for i, a in p.elementos.items()
        if a.get("_tag") == "input" and a.get("type", "") not in ("hidden", "button", "radio", "checkbox")
    }
    assert texto <= CAMPOS_CONOCIDOS
    assert not [m for m in p.mensajes if PATRON_MENSAJE_PARADA.search(m)]
