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


    def test_clave_de_datos_obligatoria_y_la_del_motor(self) -> None:
        """Fase 2c: el CMS da de alta y enmascara clientes con CITA_CLAVE_DATOS."""
        base = {"CMS_SECRET_KEY": "clave-de-test", "CMS_USUARIO": "admin", "CMS_PASSWORD": "ocho-car"}
        with self.assertRaisesMessage(CommandError, "falta CITA_CLAVE_DATOS"):
            preparar(**base, CITA_CLAVE_DATOS="")
        with self.assertRaisesMessage(CommandError, "no descifra"):
            preparar(**base, CITA_CLAVE_DATOS="otra-clave-distinta-0000")


class DosListasDeMigraciones(TransactionTestCase):
    """El CMS exige exactas la lista del motor y la suya (db/migrations-cms, 02/12/2026)."""

    def setUp(self) -> None:
        import tempfile
        from pathlib import Path

        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def lista(self, nombre: str, *ficheros: str) -> str:
        directorio = self.dir / nombre
        directorio.mkdir()
        for f in ficheros:
            (directorio / f).write_text("SELECT 1;\n", encoding="utf-8")
        return str(directorio)

    def test_al_dia(self) -> None:
        self.assertEqual(self.client.get("/salud").status_code, 200)
        call_command("salud", stdout=io.StringIO())

    def test_falta_una_migracion_del_cms(self) -> None:
        with mock.patch.dict(os.environ, {"MIGRATIONS_CMS_DIR": self.lista("cms", "0001_nueva.sql")}):
            self.assertEqual(self.client.get("/salud").status_code, 503)
            with self.assertRaisesMessage(CommandError, "esquema del CMS"):
                preparar(CMS_SECRET_KEY="clave-de-test", CMS_USUARIO="admin", CMS_PASSWORD="ocho-car")

    def test_el_motor_no_es_el_que_espera_este_cms(self) -> None:
        from pathlib import Path

        motor = Path(self.lista("motor"))
        for f in Path(os.environ.get("MIGRATIONS_DIR", "/app/db/migrations")).glob("*.sql"):
            (motor / f.name).write_bytes(f.read_bytes())
        (motor / "9999_futura.sql").write_text("SELECT 1;\n", encoding="utf-8")
        with mock.patch.dict(os.environ, {"MIGRATIONS_DIR": str(motor)}):
            self.assertEqual(self.client.get("/salud").status_code, 503)
            with self.assertRaisesMessage(CommandError, "actualiza los dos"):
                call_command("salud", stdout=io.StringIO())
