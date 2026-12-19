"""Configuración por variables de entorno (los secretos nunca van en git)."""

from __future__ import annotations

import os
import re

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



# Nombre del motor (etapa 4, 0032): mayúsculas, cifras y guiones, como en la tabla `motor`.
PATRON_MOTOR = re.compile(r"^[A-Z][A-Z0-9-]{0,39}$")


def motor() -> str:
    """Nombre de este motor (`CITA_MOTOR`, obligatorio desde la 4a). Se pasa a mayúsculas:
    `tpv-bar-restaurante` y `TPV-BAR-RESTAURANTE` son el mismo. Los límites frente a F5
    (suelo, sesión nueva, breaker, concurrencia) se cuentan por motor."""
    valor = os.environ.get("CITA_MOTOR", "").strip().upper()
    if not valor:
        raise ErrorConfiguracion("falta CITA_MOTOR en el entorno (.env): el nombre de este motor, p. ej. NAS")
    if not PATRON_MOTOR.match(valor):
        raise ErrorConfiguracion(
            f"CITA_MOTOR no válido ({valor}): letras, cifras y guiones, empezando por letra, hasta 40"
        )
    return valor
