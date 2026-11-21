"""herramientas/extraer_har.py con un HAR sintético (titular ficticio, nunca uno real)."""

from __future__ import annotations

import base64
import importlib.util
import json
from pathlib import Path

import pytest

RAIZ = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("extraer_har", RAIZ / "herramientas" / "extraer_har.py")
assert _spec and _spec.loader
extraer_har = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(extraer_har)

O = "https://icp.administracionelectronica.gob.es"
NIE = "Y7654321G"
NOMBRE = "ZACARIAS QUINTANILLA EBANO"


def entrada(url: str, tipo: str, metodo: str = "GET", texto: str = "", mime: str = "text/html", **extra: object) -> dict:
    return {
        "startedDateTime": f"2026-11-21T19:00:{len(extra):02d}Z",
        "_resourceType": tipo,
        "request": {"method": metodo, "url": url, "headers": [{"name": "Cookie", "value": "TS01=secreto"}], **extra},
        "response": {"status": 200, "headers": [{"name": "Set-Cookie", "value": "JSESSIONID=sesion"}],
                     "content": {"mimeType": mime, "text": texto}},
    }


def har(tmp_path: Path, entradas: list[dict]) -> Path:
    for n, e in enumerate(entradas):
        e["startedDateTime"] = f"2026-11-21T19:{n // 60:02d}:{n % 60:02d}Z"
    ruta = tmp_path / "fuera" / "recorrido.har"
    ruta.parent.mkdir()
    ruta.write_text(json.dumps({"log": {"creator": {"name": "WebInspector"}, "entries": entradas}}), encoding="utf-8")
    return ruta


def normal() -> list[dict]:
    return [
        entrada(f"{O}/icpplus/index.html", "document"),
        entrada(f"{O}/icpplus/resources/js/icp-7.37.min.js;jsessionid=ABCDEF.n1?v=V%207.53", "script",
                texto="function envia(){}", mime="application/javascript"),
        entrada(f"{O}/icpplus/resources/js/b.js", "script", mime="application/javascript",
                texto="", **{}),
        entrada(f"{O}/TSPD/083a28b6b8ab2000aaaaaaaaaaaaaaaaaaaaaaaaaaaaaa?type=17", "script", texto="tspd()"),
        entrada(f"{O}/icpplus/ruxitagentjs_X_1.js", "script", texto="ruxit()"),
        entrada("https://ssl.google-analytics.com/ga.js", "script", texto="ga()"),
        entrada(f"{O}/icpplus/citar?p=9&locale=es", "document"),
        entrada(f"{O}/icpplus/muestraMensajesTramite", "xhr", "POST",
                texto='<div id="divMensajesTramite" class="mf-layout--row"><p>Aviso largo</p></div>',
                postData={"mimeType": "application/x-www-form-urlencoded", "params": [{"name": "tramite", "value": "4010"}]}),
        entrada(f"{O}/icpplus/acEntrada", "document", "POST", texto=f"<span>{NOMBRE} - {NIE}</span>",
                postData={"params": [{"name": "txtIdCitado", "value": NIE}, {"name": "txtDesCitado", "value": NOMBRE}]}),
    ]


def test_extrae_solo_js_propios_y_secuencia_sin_datos(tmp_path: Path) -> None:
    entradas = normal()
    entradas[2]["response"]["content"] = {"mimeType": "application/javascript", "encoding": "base64",
                                          "text": base64.b64encode(b"var b=1;").decode()}
    js, md = tmp_path / "js", tmp_path / "icp-peticiones.md"
    generados = extraer_har.extraer(har(tmp_path, entradas), js, md)
    assert sorted(p.relative_to(tmp_path).as_posix() for p in generados) == [
        "icp-peticiones.md",
        "js/icpplus/resources/js/b.js",
        "js/icpplus/resources/js/icp-7.37.min.js",
    ]
    assert (js / "icpplus/resources/js/icp-7.37.min.js").read_text() == "function envia(){}"
    assert (js / "icpplus/resources/js/b.js").read_text() == "var b=1;"
    texto = md.read_text(encoding="utf-8")
    for prohibido in (NIE, "QUINTANILLA", "jsessionid=", "ABCDEF", "locale", "p=9", "secreto", "sesion", "4010",
                      "Aviso largo", "aaaaaaaaaaaa"):
        assert prohibido not in texto, prohibido
    assert "| POST | **/icpplus/acEntrada** | 200 | document |" in texto
    assert "| GET | **/icpplus/citar** | 200 | document |" in texto
    assert "https://ssl.google-analytics.com/ga.js" in texto
    assert '<div id="divMensajesTramite" class="mf-layout--row"> <p> texto(11) </p> </div>' in texto
    assert "Parámetros: `tramite`" in texto


@pytest.mark.parametrize("contenido", [f"var x='{NIE}';", "var d='12345678Z';", "var n='x-1234567-l';"])
def test_falla_si_la_salida_tiene_forma_de_documento(tmp_path: Path, contenido: str) -> None:
    entradas = normal()
    entradas[1]["response"]["content"]["text"] = contenido
    js, md = tmp_path / "js", tmp_path / "icp-peticiones.md"
    with pytest.raises(extraer_har.ErrorExtraccion, match="forma de") as exc:
        extraer_har.extraer(har(tmp_path, entradas), js, md)
    # No se escribe nada y el error no repite el valor.
    assert not js.exists() and not md.exists()
    assert NIE not in str(exc.value) and "12345678" not in str(exc.value) and "1234567" not in str(exc.value)


def test_falla_sin_navegaciones(tmp_path: Path) -> None:
    solo_xhr = [entrada(f"{O}/TSPD/", "xhr")]
    with pytest.raises(extraer_har.ErrorExtraccion, match="Fetch/XHR"):
        extraer_har.extraer(har(tmp_path, solo_xhr), tmp_path / "js", tmp_path / "x.md")


def test_se_niega_a_leer_un_har_dentro_del_repo() -> None:
    with pytest.raises(extraer_har.ErrorExtraccion, match="dentro del repo"):
        extraer_har.extraer(RAIZ / "tests" / "recorrido.har", RAIZ / "no-escribir", RAIZ / "no-escribir.md")
