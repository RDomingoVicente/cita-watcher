"""Conexión psycopg a la base del motor con el rol del CMS.

Es la misma base y el mismo rol que usa Django (settings.DATABASES), pero en autocommit,
como la CLI: las funciones de cita_watcher.datos abren sus propias transacciones. Las
lecturas del CMS también van por aquí, para reutilizar las funciones del motor.
"""

from __future__ import annotations

import psycopg
from django.db import connections


def conectar() -> psycopg.Connection:
    s = connections["default"].settings_dict
    return psycopg.connect(
        dbname=s["NAME"], host=s["HOST"] or None, port=s["PORT"] or None, user=s["USER"],
        password=s["PASSWORD"] or None, autocommit=True, application_name="cita-cms",
    )
