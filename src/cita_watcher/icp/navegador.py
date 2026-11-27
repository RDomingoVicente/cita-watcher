"""Navegador de cada recorrido: Firefox parcheado (invisible_playwright) con un perfil nuevo.

El servidor de ICP solo envía su certificado, sin el intermedio «RapidSSL TLS RSA CA G1»
(DigiCert). Un Firefox normal lo completa con la precarga de intermedios de Mozilla; el
de Playwright la tiene desactivada (sus remote settings apuntan a un servidor ficticio)
y daría SEC_ERROR_UNKNOWN_ISSUER. La imagen trae una plantilla de perfil
(CITA_PERFIL_FIREFOX) cuya base de certificados contiene ese intermedio, **sin confianza
de raíz** (",,"): la verificación TLS sigue llegando hasta DigiCert Global Root G2.

Cada recorrido copia la plantilla en un directorio temporal nuevo (sesión limpia, sin
cookies previas) y lo borra al cerrar. Desde el paso 1b (24/11/2026, decisión del
usuario) el navegador es el Firefox de invisible_playwright, parcheado en el motor para
que la automatización no se note (docs/contexto.md, «Decisiones tomadas»). Nuestro
código no añade opciones de lanzamiento ni scripts de inicio (tests/test_reglas_icp.py).

Verificado contra ICP real el 22/11/2026 (fase 1 de herramientas/prueba_icp_real.py,
hasta acInfo).
"""

from __future__ import annotations

import os
import re
import shutil
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from playwright.sync_api import BrowserContext, Playwright

from cita_watcher.errores import ErrorConfiguracion
from cita_watcher.icp.cliente import OPCIONES_CONTEXTO

PERFIL_POR_DEFECTO = "/app/firefox-perfil"
# Pantalla de Xvfb (vigilar.sh / arranque-poc.sh) y de la huella del navegador.
PATRON_PANTALLA = re.compile(r"^\s*(\d{3,5})\s*[xX]\s*(\d{3,5})\s*$")


def pantalla() -> tuple[int, int] | None:
    """`CITA_PANTALLA` («1920x1080»): el tamaño de la pantalla de Xvfb.

    invisible_playwright sortea un tamaño de pantalla por sesión y abre la ventana a ese
    tamaño; si es mayor que Xvfb, lo que queda fuera no se ve en noVNC (27/11/2026: el
    diálogo «¿Estás seguro?» del paso 3). Con este valor se fija (`pin`) la pantalla de
    la huella a la de Xvfb. Sin la variable, se deja al sorteo."""
    texto = os.environ.get("CITA_PANTALLA", "").strip()
    if not texto:
        return None
    m = PATRON_PANTALLA.match(texto)
    if not m:
        raise ErrorConfiguracion(f"CITA_PANTALLA no válida: {texto!r} (se espera p. ej. 1920x1080)")
    return int(m.group(1)), int(m.group(2))

def plantilla_perfil() -> Path:
    plantilla = Path(os.environ.get("CITA_PERFIL_FIREFOX", PERFIL_POR_DEFECTO))
    if not (plantilla / "cert9.db").is_file():
        raise ErrorConfiguracion(
            f"falta la plantilla de perfil de Firefox en {plantilla} (cert9.db): se crea en la imagen"
        )
    return plantilla


from invisible_playwright import InvisiblePlaywright

@contextmanager
#def contexto_recorrido(playwright: Playwright, *, headless: bool = True) -> Iterator[BrowserContext]:
def contexto_recorrido(
    playwright: Playwright | None = None,
    *,
    headless: bool = True,
    tamano_pantalla: tuple[int, int] | None = None,
    zona_horaria: str = "",
) -> Iterator[BrowserContext]:
    """Contexto de recorrido con Firefox parcheado a nivel de motor (invisible_playwright).

    `playwright` se mantiene en la firma por compatibilidad, pero no se usa:
    InvisiblePlaywright gestiona su propia instancia y su binario parcheado.
    `tamano_pantalla`: por defecto, `CITA_PANTALLA` (ver `pantalla`).
    `zona_horaria`: vacía = la decide invisible_playwright por la IP de salida (consulta
    servicios de eco de IP al arrancar); `herramientas/medir_ventana.py`, sin red, la fija.
    """
    tamano = tamano_pantalla or pantalla()
    pin = {"screen.width": tamano[0], "screen.height": tamano[1]} if tamano else None
    plantilla = plantilla_perfil()
    directorio = Path(tempfile.mkdtemp(prefix="cita-firefox-"))
    try:
        shutil.copytree(plantilla, directorio, dirs_exist_ok=True)
        with open(directorio / "user.js", "a", encoding="utf-8") as f:
            f.write('\nuser_pref("network.websocket.max-connections", 0);\n')        

        with InvisiblePlaywright(
            headless=headless,
            profile_dir=str(directorio),
            pin=pin,
            timezone=zona_horaria,
            # locale="es-ES",  # opcional: forzar locale español
        ) as obj:
            # InvisiblePlaywright devuelve un Browser; ClienteICP espera un BrowserContext
            contexto = obj.new_context() if hasattr(obj, "new_context") else obj

            try:
                # Hooks de trazabilidad (opcionales, para depurar)
                # contexto.add_init_script("""
                #    (() => {
                #        const origSetAttr = Element.prototype.setAttribute;
                #        Element.prototype.setAttribute = function (name, value) {
                #            if (name === 'action' && this instanceof HTMLFormElement) {
                #                console.log('[ACTION SET] ' + (this.name || this.id) + ' -> ' + value + ' | webdriver=' + navigator.webdriver);
                #            }
                #            return origSetAttr.call(this, name, value);
                #        };
                #        const origSubmit = HTMLFormElement.prototype.submit;
                #        HTMLFormElement.prototype.submit = function () {
                #            console.log('[SUBMIT] ' + (this.name || this.id) + ' -> ' + this.getAttribute('action'));
                #            return origSubmit.call(this);
                #        };
                #    })();
                # """)

                yield contexto
            finally:
                if hasattr(obj, "new_context"):
                    contexto.close()
    finally:
        shutil.rmtree(directorio, ignore_errors=True)