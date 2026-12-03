"""Antes de arrancar el CMS: comprobar el esquema, migrar las tablas de Django (en `cms`)
y fijar el único usuario (CMS_USUARIO, CMS_PASSWORD).

Las tablas del motor no se tocan: las migra `python -m cita_watcher migrar` (con copia
previa). Si el esquema no es el de esta imagen, el CMS no arranca.
"""

from __future__ import annotations

import os

from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError

from cita_watcher import config, db
from cita_watcher.datos import titulares
from cita_watcher.errores import ErrorConfiguracion, ErrorMigracion
from panel.bd import conectar


class Command(BaseCommand):
    help = "comprueba el esquema, migra las tablas de Django y fija el usuario del CMS"

    def handle(self, *args: object, **opciones: object) -> None:
        # Sin clave, Django arranca y `salud` responde, pero cada página da error 500.
        if not os.environ.get("CMS_SECRET_KEY", "").strip():
            raise CommandError("CMS_SECRET_KEY vacía: genérala con `openssl rand -base64 48` y ponla en .env")
        try:
            with conectar() as conn:
                db.comprobar_cms(conn)  # las dos listas: motor y CMS
        except ErrorMigracion as exc:
            raise CommandError(str(exc)) from None
        # Fase 2c: el CMS da de alta y lista clientes con la misma clave que el motor.
        try:
            clave = config.clave_datos()
            with conectar() as conn:
                titulares.comprobar_clave(conn, clave)
        except ErrorConfiguracion as exc:
            raise CommandError(f"{exc} (la misma CITA_CLAVE_DATOS que el motor)") from None
        call_command("migrate", interactive=False, verbosity=0)
        usuario = os.environ.get("CMS_USUARIO", "admin")
        password = os.environ.get("CMS_PASSWORD", "")
        if not password:
            raise CommandError("CMS_PASSWORD vacía: define la contraseña del usuario del CMS en .env")
        try:
            validate_password(password)
        except ValidationError as exc:
            raise CommandError("CMS_PASSWORD no válida: " + " ".join(exc.messages)) from None
        modelo = get_user_model()
        # Un solo usuario (29/11/2026): cualquier otro se borra.
        modelo.objects.exclude(username=usuario).delete()
        u, creado = modelo.objects.get_or_create(username=usuario)
        u.is_active, u.is_staff, u.is_superuser = True, True, True
        u.set_password(password)  # siempre la de CMS_PASSWORD
        u.save()
        self.stdout.write(f"CMS preparado: usuario {usuario} {'creado' if creado else 'actualizado'}")
