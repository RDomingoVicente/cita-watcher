"""Barra de cookies de ICP (cookielawinfo.js): fija abajo, puede tapar botones.

«Acepto» hace preventDefault y guarda una cookie: no navega ni envía nada a ICP. Lo usan
la reserva (verificado contra ICP real, 27-28/11/2026) y, desde la 2e-2 (08/12/2026), el
flujo antes de «Enviar» en acEntrada (NO VERIFICADO contra ICP real en vigilancia: en el
certificado UE el botón queda bajo la barra en los tests).
"""

from __future__ import annotations

import logging

try:
    from invisible_playwright._pw.sync_api import Error as ErrorPlaywright
    from invisible_playwright._pw.sync_api import Page
except ImportError:
    from playwright.sync_api import Error as ErrorPlaywright  # type: ignore[assignment]
    from playwright.sync_api import Page  # type: ignore[assignment]

log = logging.getLogger(__name__)

SELECTOR_ACEPTO = "#cookie_action_close_header"


def aceptar(pagina: Page, contexto: str) -> None:
    """«Acepto» si la barra está visible. Si falla, se sigue: el clic siguiente dirá si algo
    queda tapado. `contexto` solo va al log («reserva», «acEntrada»)."""
    try:
        boton = pagina.locator(SELECTOR_ACEPTO)
        if boton.count() and boton.first.is_visible():
            boton.first.click(timeout=3_000)
            log.info("%s: barra de cookies aceptada", contexto)
    except ErrorPlaywright:
        log.info("%s: no se pudo cerrar la barra de cookies", contexto)
