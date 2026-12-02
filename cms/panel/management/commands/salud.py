"""Healthcheck del contenedor: base accesible y esquema igual al de la imagen."""

from __future__ import annotations

import psycopg
from django.core.management.base import BaseCommand, CommandError

from cita_watcher import db
from cita_watcher.errores import ErrorMigracion
from panel.bd import conectar


class Command(BaseCommand):
    help = "comprueba que la base responde y que su esquema es el de esta imagen"

    def handle(self, *args: object, **opciones: object) -> None:
        try:
            with conectar() as conn:
                db.comprobar_cms(conn)  # las dos listas: motor y CMS
        except ErrorMigracion as exc:
            raise CommandError(str(exc)) from None
        except psycopg.Error as exc:
            raise CommandError(f"base de datos no accesible ({type(exc).__name__})") from None
        self.stdout.write("ok: base de datos accesible y esquema al día")
