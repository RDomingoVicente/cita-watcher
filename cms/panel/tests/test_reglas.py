"""Reglas estáticas del CMS (principios 1–4 de docs/tareas/etapa-2-cms.md)."""

from __future__ import annotations

import re
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase

PANEL = Path(__file__).resolve().parents[1]
CMS = PANEL.parent
CODIGO = [p for p in CMS.rglob("*.py") if "tests" not in p.parts]
PLANTILLAS = list((PANEL / "templates").rglob("*.html"))


class Reglas(SimpleTestCase):
    def test_el_cms_nunca_habla_con_icp(self) -> None:
        prohibido = re.compile(r"cita_watcher\.(icp|recorrido|vigilar|salida|avisos)\b|playwright|import (requests|urllib\.request|httpx)")
        for fichero in CODIGO:
            with self.subTest(fichero=fichero.name):
                self.assertIsNone(prohibido.search(fichero.read_text(encoding="utf-8")))

    def test_sin_sql_de_escritura_propio(self) -> None:
        """Toda escritura va por cita_watcher.datos (panel/servicios.py)."""
        escritura = re.compile(r"\b(INSERT\s+INTO|UPDATE\s+\w+\s+SET|DELETE\s+FROM|TRUNCATE|ALTER\s+|DROP\s+)", re.I)
        for fichero in CODIGO:
            with self.subTest(fichero=fichero.name):
                self.assertIsNone(escritura.search(fichero.read_text(encoding="utf-8")))

    def test_plantillas_sin_recursos_externos_ni_estilos_ni_scripts_en_linea(self) -> None:
        """CSP default-src 'self': nada de fuera, ningún style= ni script en línea. Desde la
        2d-3b (logs en directo) se admite `<script src>` a un .js de estatico/, vacío."""
        externo = re.compile(r"""<script src="\{% url 'estatico' '[\w-]+\.js' %\}\?v=\{\{ version_estaticos \}\}" defer></script>""")
        for plantilla in PLANTILLAS:
            texto = plantilla.read_text(encoding="utf-8")
            with self.subTest(plantilla=plantilla.name):
                self.assertNotRegex(texto, r"(src|href)=\"(https?:)?//")
                self.assertNotRegex(texto, r"\sstyle=")
                self.assertNotRegex(externo.sub("", texto), r"<script|<style|\son[a-z]+=")

    def test_scripts_sin_recursos_externos_ni_html_ni_eval(self) -> None:
        """Los .js de estatico/: nada de fuera y nada que convierta texto en HTML o código."""
        for js in (PANEL / "estatico").glob("*.js"):
            with self.subTest(js=js.name):
                self.assertNotRegex(js.read_text(encoding="utf-8"),
                                    r"https?://|innerHTML|outerHTML|insertAdjacentHTML|document\.write|eval\(|new Function")

    def test_hojas_de_estilo_sin_recursos_externos(self) -> None:
        for hoja in (PANEL / "estatico").glob("*.css"):
            with self.subTest(hoja=hoja.name):
                self.assertNotRegex(hoja.read_text(encoding="utf-8"), r"url\(|@import")

    def test_configuracion(self) -> None:
        self.assertFalse(settings.DEBUG)
        self.assertEqual(settings.ADMINS, [])
        self.assertNotIn("django.contrib.admin", settings.INSTALLED_APPS)  # el admin, visor de la 2d
        self.assertTrue(settings.SESSION_COOKIE_HTTPONLY)
        self.assertTrue(settings.SESSION_COOKIE_SECURE)
        self.assertTrue(settings.CSRF_COOKIE_SECURE)
        self.assertEqual(settings.DATABASES["default"]["USER"], "cita_cms")
