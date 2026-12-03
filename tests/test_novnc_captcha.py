"""Página del relevo en el CAPTCHA para el móvil (herramientas/novnc-captcha.html).

No se puede probar en un móvil desde aquí: se comprueba lo que no puede fallar en ella.
"""

from __future__ import annotations

import re
from html.parser import HTMLParser
from pathlib import Path

PAGINA = Path(__file__).resolve().parents[1] / "herramientas" / "novnc-captcha.html"
ARRANQUE = Path(__file__).resolve().parents[1] / "herramientas" / "arranque-poc.sh"


class _Elementos(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.por_id: dict[str, dict[str, str | None]] = {}
        self.fuentes: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = dict(attrs)
        if a.get("id"):
            self.por_id[str(a["id"])] = {"tag": tag, **a}
        for clave in ("src", "href"):
            if a.get(clave):
                self.fuentes.append(str(a[clave]))


def _leer() -> tuple[str, _Elementos]:
    texto = PAGINA.read_text(encoding="utf-8")
    p = _Elementos()
    p.feed(texto)
    return texto, p


def test_no_carga_nada_de_fuera() -> None:
    texto, p = _leer()
    # ni scripts, ni estilos, ni imágenes externas: solo el icono, dentro de la página (data:)
    assert all(f.startswith("data:") for f in p.fuentes), p.fuentes
    assert not re.search(r"https?://", texto)
    importaciones = re.findall(r"""^\s*import\s+.*?from\s+['"]([^'"]+)['"]""", texto, re.M)
    assert importaciones and all(i.startswith("./core/") for i in importaciones), importaciones
    # Solo pide al propio servidor: zona.json («Ampliar» y el aviso de CAPTCHA nuevo) y el
    # websocket de websockify.
    pedidos = re.findall(r"fetch\(\s*'([^']+)'", texto)
    assert pedidos and set(pedidos) == {"zona.json"}, pedidos


def test_la_caja_no_cambia_lo_que_se_escribe() -> None:
    _, p = _leer()
    caja = p.por_id["caja"]
    assert caja["tag"] == "input" and caja.get("type") == "text"
    assert (caja.get("autocomplete"), caja.get("autocorrect"), caja.get("autocapitalize"), caja.get("spellcheck")) == (
        "off", "off", "off", "false",
    )


def test_botones_y_contrasena() -> None:
    _, p = _leer()
    for boton in ("borrar", "ampliar", "todo"):
        assert p.por_id[boton]["tag"] == "button"
    assert p.por_id["clave"].get("type") == "password"


def test_la_pagina_solo_manda_teclas_y_clics() -> None:
    """Lo que llega a Firefox: pulsaciones (sendKey) y clics; nada de portapapeles."""
    texto, _ = _leer()
    assert "rfb.sendKey(" in texto
    assert "clipboardPasteFrom" not in texto and "sendCtrlAltDel" not in texto


def test_arranque_sirve_la_pagina_y_la_carpeta_de_la_zona() -> None:
    texto = ARRANQUE.read_text(encoding="utf-8")
    assert "novnc-captcha.html" in texto and "captcha.html" in texto
    assert 'export CITA_NOVNC_WEB="$WEB"' in texto
    assert 'websockify --web "$WEB"' in texto


def test_icono_propio_en_la_pagina() -> None:
    # Sin él, Chrome enseña un instante el icono de energia-monitor (mismo nombre, 30/11/2026).
    texto, p = _leer()
    assert re.search(r'<link rel="icon" href="data:image/svg\+xml,', texto)
