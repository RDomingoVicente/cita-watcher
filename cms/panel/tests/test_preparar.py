"""`manage.py preparar`: lo que impide arrancar el CMS y la contraseña del único usuario."""

from __future__ import annotations

import io
import os
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TransactionTestCase


def preparar(**entorno: str) -> str:
    salida = io.StringIO()
    with mock.patch.dict(os.environ, entorno):
        call_command("preparar", stdout=salida)
    return salida.getvalue()


class Preparar(TransactionTestCase):
    def test_sin_secret_key_no_arranca(self) -> None:
        """Sin clave, Django arrancaría y cada página daría error 500."""
        for clave in ("", "   "):
            with self.subTest(clave=repr(clave)), self.assertRaisesMessage(CommandError, "CMS_SECRET_KEY"):
                preparar(CMS_SECRET_KEY=clave, CMS_USUARIO="admin", CMS_PASSWORD="ocho-car")

    def test_contrasena_minimo_8_caracteres(self) -> None:
        with self.assertRaisesMessage(CommandError, "CMS_PASSWORD no válida"):
            preparar(CMS_SECRET_KEY="clave-de-test", CMS_USUARIO="admin", CMS_PASSWORD="siete-c")
        self.assertIn("creado", preparar(CMS_SECRET_KEY="clave-de-test", CMS_USUARIO="admin", CMS_PASSWORD="ocho-car"))
        self.assertTrue(get_user_model().objects.get(username="admin").check_password("ocho-car"))
