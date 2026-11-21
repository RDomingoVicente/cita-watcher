"""Configuración por variables de entorno (los secretos nunca van en git)."""

from __future__ import annotations

import os
from pathlib import Path

from cita_watcher.errores import ErrorConfiguracion

LONGITUD_MINIMA_CLAVE = 16


def clave_datos() -> str:
    """Clave simétrica de pgcrypto para los datos de los titulares."""
    clave = os.environ.get("CITA_CLAVE_DATOS", "")
    if not clave:
        raise ErrorConfiguracion("falta CITA_CLAVE_DATOS en el entorno (.env)")
    if len(clave) < LONGITUD_MINIMA_CLAVE:
        raise ErrorConfiguracion(
            f"CITA_CLAVE_DATOS demasiado corta (mínimo {LONGITUD_MINIMA_CLAVE} caracteres)"
        )
    return clave


def directorio_perfiles() -> Path:
    return Path(os.environ.get("CITA_PERFILES_DIR", "perfiles"))
