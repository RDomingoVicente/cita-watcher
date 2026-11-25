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
from cita_watcher.icp.reserva import PATRON_LOCALIZADOR, PATRON_MENSAJE_PARADA, Contacto, movil_icp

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
    }
    base.update(cambios)
    return base


def test_parametros_de_reserva() -> None:
    p = Parametros.desde(valores())
    assert p.reserva_automatica is True and p.reserva_max_s == 300
    assert Parametros.desde(valores(**{"reserva.automatica": False})).reserva_automatica is False


@pytest.mark.parametrize(
    ("nombre", "valor", "mensaje"),
    [
        ("reserva.automatica", 1, "true o false"),
        ("reserva.automatica", "si", "true o false"),
        ("reserva.max_s", 10, "≥ 30"),
        ("reserva.max_s", True, "número"),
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
