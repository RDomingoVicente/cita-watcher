"""Validación y enmascarado del NIE y del nombre del titular.

Los mensajes de error nunca repiten el valor introducido.
"""

from __future__ import annotations

import re
import unicodedata

from cita_watcher.errores import ErrorUsuario

LETRAS_CONTROL = "TRWAGMYFPDXBNJZSQVHLCKE"
PREFIJO = {"X": "0", "Y": "1", "Z": "2"}
PATRON_NIE = re.compile(r"^[XYZ]\d{7}[A-Z]$")
# Cualquier cosa con aspecto de NIE o de número de documento: no vale como alias.
PATRON_PARECE_DOCUMENTO = re.compile(r"[xyz]?\d{7,}", re.IGNORECASE)


def normalizar_nie(texto: str) -> str:
    """Mayúsculas y sin espacios, guiones ni puntos."""
    return re.sub(r"[\s.\-]", "", texto).upper()


def letra_control(nie: str) -> str:
    """Letra de control de un NIE ya normalizado (los 8 primeros caracteres bastan)."""
    numero = int(PREFIJO[nie[0]] + nie[1:8])
    return LETRAS_CONTROL[numero % 23]


def validar_nie(texto: str) -> str:
    """Devuelve el NIE normalizado o lanza ErrorUsuario (sin repetir el valor)."""
    nie = normalizar_nie(texto)
    if not PATRON_NIE.match(nie):
        raise ErrorUsuario("NIE no válido: el formato es X, Y o Z, siete cifras y una letra")
    if nie[-1] != letra_control(nie):
        raise ErrorUsuario("NIE no válido: la letra de control no corresponde")
    return nie


def enmascarar_nie(nie: str) -> str:
    """Z1234567X → Z12*****X."""
    if len(nie) < 5:
        return "*" * len(nie)
    return nie[:3] + "*" * (len(nie) - 4) + nie[-1]


def sin_acentos(texto: str) -> str:
    descompuesto = unicodedata.normalize("NFKD", texto)
    return "".join(c for c in descompuesto if not unicodedata.combining(c)).lower()


PARTICULAS = {"del", "las", "los", "san", "santa", "van", "von", "der", "bin", "ben"}


def palabras_nombre(nombre: str) -> list[str]:
    """Palabras del nombre de 3 o más letras (sin partículas), en minúsculas y sin acentos."""
    return [
        p for p in re.split(r"[^a-z]+", sin_acentos(nombre)) if len(p) >= 3 and p not in PARTICULAS
    ]


def alias_revela_datos(alias: str, nie: str | None = None, nombre: str | None = None) -> bool:
    """True si el alias contiene algo con aspecto de documento o parte del nombre."""
    if PATRON_PARECE_DOCUMENTO.search(alias):
        return True
    if nie and nie.lower()[1:8] in alias:
        return True
    if nombre:
        compacto = alias.replace("-", "")
        return any(p in compacto for p in palabras_nombre(nombre))
    return False
