"""Runner de los tests del CMS: base temporal con el esquema del motor.

El runner normal de Django crea la base de test solo con sus tablas; las del motor no
existirían. Este:

1. crea `test_<base>` con el usuario de libpq (PGUSER, que debe poder crear bases y roles);
2. le aplica las migraciones SQL del motor (incluida la 0013: rol cita_cms y esquema cms)
   y las del CMS (db/migrations-cms), da login a cita_cms y carga los datos ficticios
   (panel/tests/datos.py);
3. conecta Django como **cita_cms**, con sus permisos reales, y migra las tablas de Django
   en `cms`. Así un permiso que falte en la 0013 rompe los tests.

Entre tests, TransactionTestCase vacía solo las tablas de Django; las del motor conservan
lo que haga cada test, así que cada test usa nombres propios o deja el estado como estaba.
Nada de esto toca ICP.
"""

from __future__ import annotations

import os
from typing import Any

import psycopg
from django.conf import settings
from django.core.management import call_command
from django.db import connections
from django.test.runner import DiscoverRunner

from cita_watcher import db
from panel.tests import datos

PASSWORD_CMS = "cms-de-pruebas-0123"


def conectar_admin(nombre: str) -> psycopg.Connection:
    """Conexión con el usuario de libpq (PGUSER/PGPASSWORD), no con cita_cms."""
    return psycopg.connect(dbname=nombre, autocommit=True)


class RunnerCita(DiscoverRunner):
    def setup_databases(self, **kwargs: Any) -> Any:
        base = settings.DATABASES["default"]["NAME"]
        self.base_test = f"test_{base}"
        with conectar_admin("postgres") as c:
            c.execute(f'DROP DATABASE IF EXISTS "{self.base_test}" WITH (FORCE)')
            c.execute(f'CREATE DATABASE "{self.base_test}"')
        with conectar_admin(self.base_test) as c:
            db.migrar(c)
            db.migrar(c, pista=db.CMS)
            db.configurar_rol(c, db.ROL_CMS, PASSWORD_CMS)
            datos.crear(c)
        os.environ["CMS_BASE_TEST"] = self.base_test
        os.environ["CITA_CLAVE_DATOS"] = datos.CLAVE  # fase 2c: el CMS cifra y enmascara clientes
        connections["default"].close()
        for ajustes in (settings.DATABASES["default"], connections["default"].settings_dict):
            ajustes.update(NAME=self.base_test, USER=db.ROL_CMS, PASSWORD=PASSWORD_CMS)
        call_command("migrate", interactive=False, verbosity=0)
        return None

    def teardown_databases(self, old_config: Any, **kwargs: Any) -> None:
        connections["default"].close()
        with conectar_admin("postgres") as c:
            c.execute(f'DROP DATABASE IF EXISTS "{self.base_test}" WITH (FORCE)')
