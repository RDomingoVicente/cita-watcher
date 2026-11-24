"""Análisis del HTML de una página de ICP con html.parser (sin dependencias).

Extrae lo que necesitan el flujo y el clasificador: título, texto visible, desplegables
con sus opciones, etiquetas, elementos por id, mensajes (`mf-msg__*`) y señales del WAF.

El texto visible excluye script, style y noscript (todas las páginas de ICP llevan un
noscript «JavaScript desactivado») y **el contenido del bloque «Identidad del usuario de
cita»**, que muestra el nombre y el NIE del titular en acValidarEntrada y acCitar.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from html.parser import HTMLParser

LEYENDA_IDENTIDAD = "Identidad del usuario de cita"
OCULTOS = {"script", "style", "noscript", "template"}
VACIOS = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
PATRON_CAPTCHA = re.compile(r"captcha", re.IGNORECASE)
CLASES_CAPTCHA = re.compile(r"g-recaptcha|h-captcha|cf-turnstile", re.IGNORECASE)
MARCA_CHALLENGE_F5 = 'window["bobcmn"]'
# Segunda variante, vista en ICP real el 22/11/2026 (f5-challenge-loader.html): solo
# scripts, con window["loaderConfig"] = "/TSPD/?type=21". acCitar también define
# loaderConfig, así que solo cuenta si la página no tiene texto visible ni elementos.
PATRON_CARGADOR_F5 = re.compile(r'window\["loaderConfig"\]\s*=\s*"/TSPD/')


def normalizar(texto: str) -> str:
    return " ".join(texto.split())


@dataclass(frozen=True)
class Opcion:
    valor: str
    texto: str


@dataclass
class Pagina:
    titulo: str = ""
    texto: str = ""
    noscript: str = ""
    desplegables: dict[str, list[Opcion]] = field(default_factory=dict)  # por id (o name)
    etiquetas: dict[str, str] = field(default_factory=dict)  # <label for=...> → texto
    elementos: dict[str, dict[str, str]] = field(default_factory=dict)  # id → atributos (+ "_tag")
    mensajes: list[str] = field(default_factory=list)  # texto de los .mf-msg__*
    identidad: bool = False  # hay bloque «Identidad del usuario de cita»
    captcha_visible: bool = False
    challenge_f5: bool = False

    def valor(self, id_: str) -> str | None:
        elemento = self.elementos.get(id_)
        return None if elemento is None else elemento.get("value")


class _Analizador(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.p = Pagina()
        self._ocultos = 0
        self._en_noscript = 0
        self._en_titulo = False
        self._titulo_visto = False
        self._titulo: list[str] = []
        self._texto: list[str] = []
        self._noscript: list[str] = []
        self._script: list[str] = []
        self._en_script = False
        self._select: str | None = None
        self._opcion: tuple[str, list[str]] | None = None
        self._label: tuple[str, list[str]] | None = None
        self._en_leyenda = False
        self._leyenda: list[str] = []
        self._en_identidad = False
        self._msg: tuple[str, int, list[str]] | None = None  # (tag, profundidad, texto)

    # -- etiquetas -------------------------------------------------------------
    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {k: (v or "") for k, v in attrs}
        if a.get("id"):
            self.p.elementos.setdefault(a["id"], {**a, "_tag": tag})
        self._captcha(tag, a)
        if tag in OCULTOS:
            self._ocultos += 1
            if tag == "noscript":
                self._en_noscript += 1
            if tag == "script":
                self._en_script = True
            return
        if tag == "title" and not self._titulo_visto:
            self._en_titulo = True
        elif tag == "select":
            self._select = a.get("id") or a.get("name") or ""
            self.p.desplegables.setdefault(self._select, [])
        elif tag == "option" and self._select is not None:
            self._cerrar_opcion()
            self._opcion = (a.get("value", ""), [])
        elif tag == "label" and a.get("for"):
            self._label = (a["for"], [])
        elif tag == "legend":
            self._en_leyenda, self._leyenda = True, []
        if self._msg is not None and tag == self._msg[0]:
            self._msg = (self._msg[0], self._msg[1] + 1, self._msg[2])
        elif self._msg is None and "mf-msg__" in a.get("class", "") and tag not in VACIOS:
            self._msg = (tag, 1, [])

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {k: (v or "") for k, v in attrs}
        if a.get("id"):
            self.p.elementos.setdefault(a["id"], {**a, "_tag": tag})
        self._captcha(tag, a)

    def handle_endtag(self, tag: str) -> None:
        if tag in OCULTOS:
            self._ocultos = max(0, self._ocultos - 1)
            if tag == "noscript":
                self._en_noscript = max(0, self._en_noscript - 1)
            if tag == "script":
                self._en_script = False
            return
        if tag == "title" and self._en_titulo:
            self._en_titulo, self._titulo_visto = False, True
            self.p.titulo = normalizar("".join(self._titulo))
        elif tag == "option":
            self._cerrar_opcion()
        elif tag == "select":
            self._cerrar_opcion()
            self._select = None
        elif tag == "label" and self._label:
            self.p.etiquetas.setdefault(self._label[0], normalizar("".join(self._label[1])))
            self._label = None
        elif tag == "legend" and self._en_leyenda:
            self._en_leyenda = False
            if normalizar("".join(self._leyenda)) == LEYENDA_IDENTIDAD:
                self.p.identidad = True
                self._en_identidad = True
                self._texto.append(LEYENDA_IDENTIDAD)
        elif tag == "fieldset":
            self._en_identidad = False
        if self._msg is not None and tag == self._msg[0]:
            etiqueta, profundidad, partes = self._msg
            if profundidad <= 1:
                texto = normalizar(" ".join(partes))
                if texto:
                    self.p.mensajes.append(texto)
                self._msg = None
            else:
                self._msg = (etiqueta, profundidad - 1, partes)

    def handle_data(self, data: str) -> None:
        if self._en_script:
            self._script.append(data)
            return
        if self._en_noscript:
            self._noscript.append(data)
        if self._ocultos:
            return
        if self._en_titulo:
            self._titulo.append(data)
            return
        if self._en_leyenda:
            self._leyenda.append(data)
            return
        if self._en_identidad:
            return  # nombre y NIE del titular: nunca al texto
        if self._opcion is not None:
            self._opcion[1].append(data)
            return
        if self._label is not None:
            self._label[1].append(data)
        if self._msg is not None:
            self._msg[2].append(data)
        if data.strip():
            self._texto.append(data)

    # -- auxiliares ------------------------------------------------------------
    def _cerrar_opcion(self) -> None:
        if self._opcion is not None and self._select is not None:
            valor, partes = self._opcion
            self.p.desplegables[self._select].append(Opcion(valor, normalizar("".join(partes))))
        self._opcion = None

    def _captcha(self, tag: str, a: dict[str, str]) -> None:
        """Widget de captcha visible. El campo oculto alert_captcha de todas las páginas no cuenta."""
        if CLASES_CAPTCHA.search(a.get("class", "")):
            self.p.captcha_visible = True
        elif tag == "img" and any(PATRON_CAPTCHA.search(a.get(k, "")) for k in ("src", "id", "alt", "name")):
            self.p.captcha_visible = True
        elif tag == "iframe" and PATRON_CAPTCHA.search(a.get("src", "")):
            self.p.captcha_visible = True
        elif tag == "input" and a.get("type", "text").lower() != "hidden" and any(
            PATRON_CAPTCHA.search(a.get(k, "")) for k in ("id", "name")
        ):
            self.p.captcha_visible = True

    def resultado(self) -> Pagina:
        self._cerrar_opcion()
        self.p.texto = normalizar(" ".join(self._texto))
        self.p.noscript = normalizar(" ".join(self._noscript))
        script = "".join(self._script)
        cargador = bool(PATRON_CARGADOR_F5.search(script)) and not self.p.texto and not self.p.elementos
        self.p.challenge_f5 = (
            MARCA_CHALLENGE_F5 in script
            or "Please enable JavaScript to view the page content" in self.p.noscript
            or cargador
        )
        return self.p


def analizar(html: str) -> Pagina:
    analizador = _Analizador()
    analizador.feed(html)
    analizador.close()
    return analizador.resultado()
