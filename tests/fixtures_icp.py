"""Acceso a las fixtures de ICP y variantes con un titular ficticio inyectado."""

from __future__ import annotations

import re
from pathlib import Path

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "icp"
FICHEROS = {
    "index.html": "01-index.html",
    "citar": "02-citar.html",
    "acInfo": "03-acInfo.html",
    "acEntrada": "04-acEntrada.html",
    "acValidarEntrada": "05-acValidarEntrada.html",
    "acCitar": "06-acCitar-sin-cita.html",
    # acCitar real «sin cita» (23/11/2026): título «Información» y botón «Aceptar» (enviar()
    # → POST index.html), que es lo que usa flujo.repetir. Sin línea de identidad.
    "acCitar_informacion": "06b-acCitar-informacion.html",
    "acCitar_informacion": "06b-acCitar-informacion.html",
    "challenge_f5": "f5-challenge-tspd.html",
    # Cargador de F5 visto en ICP real (fase 1 de prueba_icp_real.py, 22/11/2026): DOM
    # tras ejecutar los scripts, ya ofuscado y sin datos personales.
    "challenge_f5_cargador": "f5-challenge-loader.html",
}

# Titular ficticio (el mismo que en los tests de integración).
NIE = "Y7654321G"
NOMBRE = "Zacarías Quintanilla Ébano"


def leer(pagina: str) -> str:
    return (FIXTURES / FICHEROS[pagina]).read_text(encoding="utf-8")


def con_titular(pagina: str, identidad: str | None = None) -> str:
    """La fixture con el titular ficticio en la línea de identidad (como la vería ICP)."""
    identidad = identidad or f"{NOMBRE.upper()} - {NIE}"
    html, n = re.subn(
        r"(Identidad del usuario de cita</legend>\s*<span>)[^<]*(</span>)",
        lambda m: m.group(1) + identidad + m.group(2),
        leer(pagina),
    )
    assert n == 1, "la fixture no tiene la línea de identidad"
    return html
