"""Comprobación de salud (healthcheck del contenedor).

Paso 1a: base de datos accesible y esquema igual al que espera la imagen. La
comprobación del último ciclo dentro de lo previsto llega en el paso 1c.
"""

from __future__ import annotations

import psycopg

from cita_watcher import db
from cita_watcher.errores import ErrorMigracion


def comprobar() -> tuple[bool, str]:
    try:
        with db.conectar(connect_timeout=5) as conn:
            db.comprobar_migraciones(conn)
    except psycopg.Error as exc:
        return False, f"base de datos no accesible ({type(exc).__name__})"
    except ErrorMigracion as exc:
        return False, str(exc)
    return True, "base de datos accesible y esquema al día"
