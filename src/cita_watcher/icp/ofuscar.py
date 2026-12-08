"""Ofuscación del HTML y de los textos que se guardan fuera de una sesión de reserva.

Se sustituyen:

1. El contenido del bloque «Identidad del usuario de cita» por `NOMBRE PRUEBA - Z0000000M`
   (la misma convención que las fixtures).
2. Los valores de los campos txtIdCitado y txtDesCitado de acEntrada.
3. El NIE y el nombre del titular en todas sus variantes: mayúsculas, sin acentos,
   entidades HTML (&Eacute;, &#201;, &#xC9;) y el NIE con separadores. Cada palabra del
   nombre de 3 o más letras (salvo partículas) se sustituye también suelta.
4. Cualquier cosa con forma de NIE o DNI.
5. El año de nacimiento y la caducidad de la tarjeta del titular (0024, 08/12/2026), si los
   tiene: los campos txtAnnoCitado y txtFecha se vacían; el año se sustituye suelto (no
   dentro de una fecha, para no confundirlo con las fechas de los avisos) y la fecha en
   dd/mm/aaaa (con o sin ceros) y AAAA-MM-DD.

`comprobar` vuelve a buscar todo lo anterior y lanza ErrorOfuscacion si queda algo: se
llama antes de escribir cualquier fichero. Ofuscar dos veces da el mismo resultado.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from datetime import date
from typing import Any
from html.entities import codepoint2name

from cita_watcher.datos.nie import palabras_nombre, sin_acentos

MARCA = "<!-- ofuscado -->"
IDENTIDAD_FICTICIA = "NOMBRE PRUEBA - Z0000000M"
NIE_FICTICIO = "Z0000000M"
DNI_FICTICIO = "00000000T"
NOMBRE_FICTICIO = "NOMBRE PRUEBA"
PALABRA_FICTICIA = "XXXX"
CAMPOS_PERSONALES = ("txtIdCitado", "txtDesCitado", "txtAnnoCitado", "txtFecha")
ANNO_FICTICIO = "0000"
FECHA_FICTICIA = "00/00/0000"
# Año suelto: ni letra, cifra ni separador de fecha u hora alrededor.
_B_ANNO = r"(?<![0-9A-Za-z/\-.:])"
_E_ANNO = r"(?![0-9A-Za-z/\-.:])"

_B = r"(?<![0-9A-Za-z])"  # límite: ni letra ni cifra ASCII alrededor
_E = r"(?![0-9A-Za-z])"
PATRON_NIE = re.compile(_B + r"[XYZxyz][\s.\-]?\d{7}[\s.\-]?[A-Za-z]" + _E)
PATRON_DNI = re.compile(_B + r"\d{8}[\s.\-]?[A-Za-z]" + _E)
PATRON_IDENTIDAD = re.compile(
    r"(Identidad\s+del\s+usuario\s+de\s+cita\s*</legend>\s*<span[^>]*>)(.*?)(</span>)",
    re.IGNORECASE | re.DOTALL,
)
PATRON_INPUT = re.compile(r"<input\b[^>]*>", re.IGNORECASE)
PATRON_VALUE = re.compile(r"""(\bvalue\s*=\s*)("[^"]*"|'[^']*'|[^\s>]+)""", re.IGNORECASE)


class ErrorOfuscacion(Exception):
    """Queda un dato personal tras ofuscar. No se escribe nada. El mensaje no lo repite."""


def _variantes_letra(c: str) -> str:
    """Expresión que casa una letra con o sin acento, en cualquier caja o como entidad."""
    base = sin_acentos(c)
    if not base.isalpha():
        return re.escape(c)
    candidatas = {base, base.upper(), c, c.lower(), c.upper()}
    # Formas acentuadas habituales de la misma letra base.
    for cp in range(0xC0, 0x250):
        ch = chr(cp)
        if sin_acentos(ch) == base:
            candidatas.update({ch, ch.upper(), ch.lower()})
    alternativas: list[str] = []
    for ch in sorted(x for x in candidatas if len(x) == 1):  # «ß».upper() == «SS»
        alternativas.append(re.escape(ch))
        if ord(ch) > 127:
            alternativas.append(f"&#0*{ord(ch)};")
            alternativas.append(f"&#[xX]0*{ord(ch):x};")
            nombre = codepoint2name.get(ord(ch))
            if nombre:
                alternativas.append(f"&{nombre};")
    return "(?:" + "|".join(alternativas) + ")"


def _patron_palabra(palabra: str) -> str:
    return "".join(_variantes_letra(c) for c in palabra)


def _patron_nombre(nombre: str) -> re.Pattern[str] | None:
    palabras = [p for p in re.split(r"\s+", unicodedata.normalize("NFC", nombre.strip())) if p]
    if not palabras:
        return None
    separador = r"(?:\s|&nbsp;|&#160;)+"
    return re.compile(_B + separador.join(_patron_palabra(p) for p in palabras) + _E, re.IGNORECASE)


def _patrones_palabras(nombre: str) -> list[re.Pattern[str]]:
    # Sin acentos y sin partículas («del», «los»...): las variantes acentuadas, en
    # mayúsculas y como entidad las cubre _patron_palabra.
    sueltas = set(palabras_nombre(nombre))
    return [
        re.compile(_B + _patron_palabra(p) + _E, re.IGNORECASE)
        for p in sorted(sueltas, key=len, reverse=True)
    ]


def _patron_nie_titular(nie: str) -> re.Pattern[str]:
    sep = r"[\s.\-]?"
    return re.compile(_B + sep.join(re.escape(c) for c in nie) + _E, re.IGNORECASE)


def _patron_fecha(fecha: date) -> re.Pattern[str]:
    dia, mes = f"0?{fecha.day}", f"0?{fecha.month}"
    return re.compile(
        _B + rf"(?:{dia}/{mes}/{fecha.year}|{fecha.year}-{fecha.month:02d}-{fecha.day:02d})" + _E
    )


class Ofuscador:
    """Ofusca con los datos de un titular concreto (o solo los patrones genéricos)."""

    def __init__(
        self, nie: str | None = None, nombre: str | None = None,
        anno_nacimiento: int | None = None, caducidad_tarjeta: date | None = None,
    ) -> None:
        self._nombre = _patron_nombre(nombre) if nombre else None
        self._palabras = _patrones_palabras(nombre) if nombre else []
        self._nie = _patron_nie_titular(nie) if nie else None
        self._cifras = re.compile(_B + re.escape(nie[1:8]) + r"(?!\d)") if nie else None
        self._fecha = _patron_fecha(caducidad_tarjeta) if caducidad_tarjeta else None
        self._anno = re.compile(_B_ANNO + str(anno_nacimiento) + _E_ANNO) if anno_nacimiento else None

    @classmethod
    def de(cls, datos: Any) -> Ofuscador:
        """Con los datos de un titular (DatosEntrada o DatosTitular), o genérico si no hay."""
        if not datos:
            return cls()
        return cls(datos.nie, datos.nombre, getattr(datos, "anno_nacimiento", None),
                   getattr(datos, "caducidad_tarjeta", None))

    def texto(self, texto: str) -> str:
        if self._nie:
            texto = self._nie.sub(NIE_FICTICIO, texto)
        if self._cifras:
            texto = self._cifras.sub("0000000", texto)
        if self._fecha:
            texto = self._fecha.sub(FECHA_FICTICIA, texto)
        if self._anno:
            texto = self._anno.sub(ANNO_FICTICIO, texto)
        texto = PATRON_NIE.sub(NIE_FICTICIO, texto)
        texto = PATRON_DNI.sub(DNI_FICTICIO, texto)
        if self._nombre:
            texto = self._nombre.sub(NOMBRE_FICTICIO, texto)
        for patron in self._palabras:
            texto = patron.sub(PALABRA_FICTICIA, texto)
        return texto

    def html(self, html: str) -> str:
        html = PATRON_IDENTIDAD.sub(lambda m: m.group(1) + IDENTIDAD_FICTICIA + m.group(3), html)
        html = PATRON_INPUT.sub(self._vaciar_campo, html)
        html = self.texto(html)
        if not html.startswith(MARCA):
            html = MARCA + "\n" + html
        return html

    @staticmethod
    def _vaciar_campo(m: re.Match[str]) -> str:
        etiqueta = m.group(0)
        if not any(re.search(rf"""\b(id|name)\s*=\s*["']?{c}\b""", etiqueta) for c in CAMPOS_PERSONALES):
            return etiqueta
        return PATRON_VALUE.sub(lambda v: v.group(1) + '""', etiqueta)

    def restos(self, texto: str) -> list[str]:
        """Qué tipo de dato queda (nunca el dato): lista vacía si está limpio."""
        hallados: list[str] = []
        comprobaciones: Iterable[tuple[str, re.Pattern[str] | None]] = [
            ("nie del titular", self._nie),
            ("cifras del nie del titular", self._cifras),
            ("caducidad de la tarjeta del titular", self._fecha),
            ("año de nacimiento del titular", self._anno),
            ("nombre del titular", self._nombre),
            *(("palabra del nombre del titular", p) for p in self._palabras),
        ]
        for tipo, patron in comprobaciones:
            if patron is not None and patron.search(texto):
                hallados.append(tipo)
        for tipo, patron in (("forma de NIE", PATRON_NIE), ("forma de DNI", PATRON_DNI)):
            if any(m.group(0).upper() not in (NIE_FICTICIO, DNI_FICTICIO) for m in patron.finditer(texto)):
                hallados.append(tipo)
        return hallados

    def comprobar(self, texto: str) -> None:
        hallados = self.restos(texto)
        if hallados:
            raise ErrorOfuscacion("quedan datos personales tras ofuscar: " + ", ".join(sorted(set(hallados))))
