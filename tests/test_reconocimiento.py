"""Modo reconocimiento del crawler (fase 2e-2), sin red: resumen de los campos de
acEntrada y HTML guardado por pasos. El recorrido hasta acEntrada, en test_flujo.py."""

from __future__ import annotations

import importlib.util
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("catalogo_tramites", RAIZ / "herramientas" / "catalogo_tramites.py")
assert _spec and _spec.loader
crawler = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(crawler)

from .fixtures_icp import leer  # noqa: E402


def test_campos_de_acentrada() -> None:
    campos = {c["id"]: c for c in crawler.campos_formulario(leer("acEntrada"))}
    assert campos["txtIdCitado"]["tag"] == "input" and campos["txtIdCitado"]["maxlength"] == "9"
    assert "value" not in campos["txtIdCitado"]  # campo de texto: nunca su valor
    assert campos["rdbTipoDocNie"]["value"] == "N.I.E."
    assert campos["txtPaisNac"]["tag"] == "select" and campos["txtPaisNac"]["opciones"] > 100
    assert len(campos["txtPaisNac"]["primeras"]) == 3
    assert "txtDesCitado" in campos and "btnEnviar" in campos
    assert not any(i.startswith(("lit_", "alert_")) for i in campos)
    assert not any("value" in c for c in campos.values() if c.get("type") == "hidden")


def test_guardar_por_pasos_en_orden(tmp_path: Path) -> None:
    html = {"index.html": "<p>1</p>", "citar": "<p>2</p>", "acInfo": "<p>3</p>", "acEntrada": "<p>4</p>"}
    escritos = crawler.guardar_reconocimiento(tmp_path / "madrid-huellas", html)
    assert [f.name for f in escritos] == ["01-index.html", "02-citar.html", "03-acInfo.html", "04-acEntrada.html"]
    assert (tmp_path / "madrid-huellas" / "04-acEntrada.html").read_text(encoding="utf-8") == "<p>4</p>"


def test_slug_de_provincia() -> None:
    assert crawler._slug("Santa Cruz de Tenerife") == "santa-cruz-de-tenerife"
    assert crawler._slug("Málaga") == "malaga"
    assert crawler._slug("A Coruña") == "a-coruna"
