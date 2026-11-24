"""Validación y enmascarado del móvil y el email del titular.

Datos personales (como el NIE y el nombre): los mensajes de error nunca repiten el
valor introducido.
"""

from __future__ import annotations

import re

from cita_watcher.errores import ErrorUsuario

# Móvil español: 9 dígitos que empiezan por 6 o 7. Se admite el prefijo +34 / 0034.
PATRON_MOVIL_ES = re.compile(r"^[67]\d{8}$")
# Formato básico de email (no se comprueba que exista): algo@dominio.ext.
PATRON_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
LONGITUD_MAXIMA_EMAIL = 254


def normalizar_movil(texto: str) -> str:
    """Sin espacios, guiones ni puntos; quita el prefijo español +34 / 0034."""
    numero = re.sub(r"[\s.\-]", "", texto)
    numero = re.sub(r"^\+34", "", numero)
    numero = re.sub(r"^0034", "", numero)
    return numero


def validar_movil(texto: str) -> str:
    """Devuelve el móvil normalizado (9 cifras) o lanza ErrorUsuario (sin repetir el valor)."""
    movil = normalizar_movil(texto)
    if not PATRON_MOVIL_ES.match(movil):
        raise ErrorUsuario(
            "móvil no válido: debe ser un móvil español de 9 cifras que empieza por 6 o 7"
        )
    return movil


def validar_email(texto: str) -> str:
    """Devuelve el email normalizado o lanza ErrorUsuario (sin repetir el valor)."""
    email = texto.strip()
    if len(email) > LONGITUD_MAXIMA_EMAIL or not PATRON_EMAIL.match(email):
        raise ErrorUsuario("email no válido: el formato es algo@dominio.ext")
    return email


def enmascarar_movil(movil: str) -> str:
    """612345678 -> ******678 (últimas 3 cifras)."""
    if len(movil) < 4:
        return "*" * len(movil)
    return "*" * (len(movil) - 3) + movil[-3:]


def enmascarar_email(email: str) -> str:
    """nombre@dominio.com -> n***@dominio.com."""
    usuario, sep, dominio = email.partition("@")
    if not sep:
        return "*" * len(email)
    cabeza = usuario[0] if usuario else ""
    return f"{cabeza}***@{dominio}"
