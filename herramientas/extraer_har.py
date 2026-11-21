#!/usr/bin/env python3
"""Extrae de un HAR del recorrido manual por ICP solo lo que puede entrar en el repo.

    python3 -I herramientas/extraer_har.py [ruta.har]     (por defecto ~/icp-raw/recorrido.har)

El HAR tiene el NIE, el nombre y las cookies de F5: **se queda fuera del repo** (la
herramienta se niega a leerlo si está dentro). Genera solo:

  a) tests/fixtures/icp/js/<ruta original>: el cuerpo de los .js del mismo origen
     (sin /TSPD/ ni el agente ruxitagentjs, que los tests sirven vacíos).
  b) docs/icp-peticiones.md: la secuencia de peticiones (método, ruta sin query ni
     ;jsessionid, estado y tipo), sin cuerpos, cabeceras, cookies ni query strings; y la
     estructura de las peticiones en segundo plano de ICP (fuera de /TSPD/): nombres de
     los parámetros y esqueleto de la respuesta (etiquetas, id y class; los textos se
     sustituyen por su longitud).

Todo se escribe primero en un directorio temporal y se revisa: si algo tiene forma de
NIE o DNI, la herramienta falla sin escribir nada en el repo y sin mostrar el valor.
Solo biblioteca estándar: se ejecuta en el host, sin instalar el paquete.
"""

from __future__ import annotations

import argparse
import base64
import json
import re
import shutil
import sys
import tempfile
from html.parser import HTMLParser
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

RAIZ = Path(__file__).resolve().parents[1]
DESTINO_JS = RAIZ / "tests" / "fixtures" / "icp" / "js"
DESTINO_MD = RAIZ / "docs" / "icp-peticiones.md"
HAR_POR_DEFECTO = Path("~/icp-raw/recorrido.har").expanduser()

HOST = "icp.administracionelectronica.gob.es"
EXCLUIDOS_JS = ("/TSPD/",)
PATRON_EXCLUIDO_JS = re.compile(r"ruxitagentjs", re.IGNORECASE)
PATRON_JSESSIONID = re.compile(r";jsessionid=[^/?#]*", re.IGNORECASE)
ATRIBUTOS_VISIBLES = ("id", "class")

_B = r"(?<![0-9A-Za-z])"
_E = r"(?![0-9A-Za-z])"
PATRONES_DOCUMENTO = {
    "NIE": re.compile(_B + r"[XYZxyz][\s.\-]?\d{7}[\s.\-]?[A-Za-z]" + _E),
    "DNI": re.compile(_B + r"\d{8}[\s.\-]?[A-Za-z]" + _E),
}


class ErrorExtraccion(Exception):
    pass


def tipo(entrada: dict) -> str:
    """Tipo de recurso: el de Chrome (_resourceType) o, si falta, deducido del MIME."""
    if entrada.get("_resourceType"):
        return str(entrada["_resourceType"])
    mime = (entrada.get("response", {}).get("content", {}).get("mimeType") or "").split(";")[0]
    for clave, valor in (("html", "document"), ("javascript", "script"), ("css", "stylesheet"),
                         ("image", "image"), ("font", "font"), ("json", "xhr")):
        if clave in mime:
            return valor
    return mime or "?"


def ruta_visible(url: str) -> str:
    """Ruta sin query ni fragmento; con el host delante si no es ICP."""
    partes = urlsplit(url)
    ruta = PATRON_JSESSIONID.sub("", partes.path) or "/"
    # Los tokens hexadecimales de /TSPD/ no aportan nada: se acortan.
    ruta = re.sub(r"/TSPD/([0-9a-f]{12})[0-9a-f]{20,}", r"/TSPD/\1…", ruta)
    return ruta if partes.netloc == HOST else f"{partes.scheme}://{partes.netloc}{ruta}"


def es_js_propio(entrada: dict) -> bool:
    url = entrada["request"]["url"]
    partes = urlsplit(url)
    if partes.scheme != "https" or partes.netloc != HOST:
        return False
    ruta = PATRON_JSESSIONID.sub("", partes.path)
    if ruta.startswith(EXCLUIDOS_JS) or PATRON_EXCLUIDO_JS.search(ruta):
        return False
    return ruta.endswith(".js")


def cuerpo(entrada: dict) -> bytes:
    contenido = entrada.get("response", {}).get("content", {})
    texto = contenido.get("text")
    if texto is None:
        raise ErrorExtraccion(f"el HAR no tiene el cuerpo de {ruta_visible(entrada['request']['url'])} "
                              "(exportar con contenido)")
    if contenido.get("encoding") == "base64":
        return base64.b64decode(texto)
    return texto.encode("utf-8")


def destino_js(base: Path, url: str) -> Path:
    ruta = PurePosixPath(PATRON_JSESSIONID.sub("", urlsplit(url).path))
    if ".." in ruta.parts or not ruta.is_absolute():
        raise ErrorExtraccion("ruta de script no válida en el HAR")
    return base.joinpath(*ruta.parts[1:])


def navegador(datos: dict) -> str:
    creador = datos.get("log", {}).get("creator", {}).get("name") or "un navegador"
    return re.sub(r"[^A-Za-z0-9 ._-]", "", str(creador))[:40]


def tabla(entradas: list[dict], origen_har: str) -> str:
    lineas = [
        "# Secuencia de peticiones del recorrido manual por ICP",
        "",
        f"Generado por `herramientas/extraer_har.py` a partir de un HAR de {origen_har}",
        "(fuera del repo). Solo método, ruta sin query, estado y tipo: sin cuerpos,",
        "cabeceras, cookies, query strings ni `;jsessionid`. Las rutas de otros hosts llevan el host delante;",
        "los tokens de `/TSPD/` van acortados. Las navegaciones (`document`) van en negrita.",
        "",
        "| # | Método | Ruta | Estado | Tipo |",
        "|---:|---|---|---:|---|",
    ]
    for n, e in enumerate(entradas, 1):
        t = tipo(e)
        ruta = ruta_visible(e["request"]["url"]).replace("|", "\\|")
        if t == "document":
            ruta = f"**{ruta}**"
        estado = e.get("response", {}).get("status", "")
        lineas.append(f"| {n} | {e['request'].get('method', '?')} | {ruta} | {estado} | {t} |")
    return "\n".join(lineas) + "\n"


class _Esqueleto(HTMLParser):
    """Etiquetas con sus atributos id y class; el resto de atributos solo por nombre."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.partes: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        trozos = [tag]
        for k, v in attrs:
            if k in ATRIBUTOS_VISIBLES and v and re.fullmatch(r"[A-Za-z0-9_\- ]{1,60}", v):
                trozos.append(f'{k}="{v}"')
            else:
                trozos.append(k)
        self.partes.append("<" + " ".join(trozos) + ">")

    def handle_endtag(self, tag: str) -> None:
        self.partes.append(f"</{tag}>")

    def handle_data(self, data: str) -> None:
        if data.strip():
            self.partes.append(f"texto({len(data.strip())})")


def estructura(valor: object) -> object:
    """Forma de un JSON: claves y tipos, sin valores."""
    if isinstance(valor, dict):
        return {k: estructura(v) for k, v in valor.items()}
    if isinstance(valor, list):
        return [estructura(valor[0]), f"…{len(valor)}"] if valor else []
    return type(valor).__name__


def es_segundo_plano_icp(entrada: dict) -> bool:
    partes = urlsplit(entrada["request"]["url"])
    return (
        partes.netloc == HOST
        and tipo(entrada) in ("xhr", "fetch")
        and not partes.path.startswith(EXCLUIDOS_JS)
    )


def describir_segundo_plano(entradas: list[dict]) -> str:
    lineas = [
        "",
        "## Peticiones en segundo plano de ICP (fuera de /TSPD/)",
        "",
        "Nombres de los parámetros enviados y estructura de la respuesta: etiquetas con su",
        "`id` y `class`, otros atributos solo por nombre y los textos como `texto(longitud)`.",
        "",
    ]
    vistas = [(n, e) for n, e in enumerate(entradas, 1) if es_segundo_plano_icp(e)]
    if not vistas:
        lineas.append("Ninguna.")
    for n, e in vistas:
        peticion, respuesta = e["request"], e.get("response", {})
        datos = peticion.get("postData") or {}
        nombres = [p.get("name", "?") for p in datos.get("params", [])]
        if not nombres and datos.get("text"):
            nombres = [k.split("=")[0] for k in datos["text"].split("&")]
        contenido = respuesta.get("content", {})
        mime = (contenido.get("mimeType") or "?").split(";")[0]
        texto = contenido.get("text") or ""
        if contenido.get("encoding") == "base64":
            texto = base64.b64decode(texto).decode("utf-8", errors="replace")
        if "json" in mime:
            try:
                forma = json.dumps(estructura(json.loads(texto)), ensure_ascii=False)
            except ValueError:
                forma = "(JSON no válido)"
        elif "html" in mime or texto.lstrip().startswith("<"):
            esqueleto = _Esqueleto()
            esqueleto.feed(texto)
            forma = " ".join(esqueleto.partes) or "(vacía)"
        else:
            forma = f"({len(texto)} caracteres)"
        lineas += [
            f"- **#{n} {peticion.get('method', '?')} {ruta_visible(peticion['url'])}** → "
            f"{respuesta.get('status', '')}, `{mime}`, {len(texto)} caracteres",
            f"  - Parámetros: {', '.join(f'`{x}`' for x in nombres) or 'ninguno'}",
            f"  - Respuesta: `{forma}`",
        ]
    return "\n".join(lineas) + "\n"


def revisar(directorio: Path) -> None:
    """Falla si algún fichero generado contiene algo con forma de NIE o DNI (sin mostrarlo)."""
    hallados: list[str] = []
    for fichero in sorted(p for p in directorio.rglob("*") if p.is_file()):
        texto = fichero.read_text(encoding="utf-8", errors="replace")
        for nombre, patron in PATRONES_DOCUMENTO.items():
            for m in patron.finditer(texto):
                linea = texto.count("\n", 0, m.start()) + 1
                hallados.append(f"{fichero.relative_to(directorio)}: forma de {nombre} en la línea {linea}")
    if hallados:
        raise ErrorExtraccion("posibles datos personales en la salida; no se escribe nada:\n  "
                              + "\n  ".join(hallados))


def extraer(har: Path, destino_js_dir: Path = DESTINO_JS, destino_md: Path = DESTINO_MD) -> list[Path]:
    har = har.expanduser().resolve()
    if har.is_relative_to(RAIZ):
        raise ErrorExtraccion("el HAR está dentro del repo: muévelo fuera (contiene datos personales)")
    try:
        datos = json.loads(har.read_text(encoding="utf-8"))
        entradas = datos["log"]["entries"]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ErrorExtraccion(f"no se puede leer el HAR: {type(exc).__name__}") from None
    if not entradas:
        raise ErrorExtraccion("el HAR no tiene peticiones")
    entradas = sorted(entradas, key=lambda e: e.get("startedDateTime", ""))
    tipos = {tipo(e) for e in entradas}
    if "document" not in tipos or "script" not in tipos:
        raise ErrorExtraccion(
            "el HAR no tiene navegaciones o scripts (tipos: " + ", ".join(sorted(tipos)) + "). "
            "¿Filtro del panel Red activo (Fetch/XHR)? Exportar con el filtro «All» y caché deshabilitada"
        )

    with tempfile.TemporaryDirectory(prefix="extraer_har-") as tmp:
        tmp_dir = Path(tmp)
        js_tmp = tmp_dir / "js"
        generados: dict[Path, Path] = {}
        for e in entradas:
            if not es_js_propio(e) or e.get("response", {}).get("status") != 200:
                continue
            fichero = destino_js(js_tmp, e["request"]["url"])
            fichero.parent.mkdir(parents=True, exist_ok=True)
            fichero.write_bytes(cuerpo(e))
            generados[fichero] = destino_js(destino_js_dir, e["request"]["url"])
        md_tmp = tmp_dir / "icp-peticiones.md"
        md_tmp.write_text(tabla(entradas, navegador(datos)) + describir_segundo_plano(entradas), encoding="utf-8")
        generados[md_tmp] = destino_md

        revisar(tmp_dir)

        for origen, final in generados.items():
            final.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(origen, final)
    return sorted(generados.values())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("har", nargs="?", type=Path, default=HAR_POR_DEFECTO)
    args = parser.parse_args(argv)
    try:
        ficheros = extraer(args.har)
    except ErrorExtraccion as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    for f in ficheros:
        print(f.relative_to(RAIZ))
    return 0


if __name__ == "__main__":
    sys.exit(main())
