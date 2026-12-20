"""Acceso: todo exige sesión salvo entrar, /salud y los estáticos; cookies y CSRF."""

from __future__ import annotations

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import TransactionTestCase
from django.urls import reverse

from panel.tests import datos
from panel.tests.base import PASSWORD, USUARIO, busqueda

PRIVADAS = [
    ("get", "/"),
    ("get", "/busquedas/nueva"),
    ("post", "/busquedas/nueva"),
    ("get", f"/busquedas/{datos.ACTIVA}/consultas"),
    ("post", f"/busquedas/{datos.ACTIVA}/pausar"),
    ("post", f"/busquedas/{datos.ACTIVA}/activar"),
    ("post", f"/busquedas/{datos.ACTIVA}/accion"),
    ("post", f"/busquedas/{datos.ACTIVA}/motor"),  # 4b
    ("get", "/motores"),
]


class SinSesion(TransactionTestCase):
    def test_todo_lo_privado_lleva_a_entrar(self) -> None:
        for metodo, ruta in PRIVADAS:
            with self.subTest(ruta=ruta, metodo=metodo):
                r = getattr(self.client, metodo)(ruta)
                self.assertEqual(r.status_code, 302)
                self.assertTrue(r["Location"].startswith(reverse("login")))
        self.assertEqual(busqueda(datos.ACTIVA)[0], True)

    def test_publico(self) -> None:
        self.assertEqual(self.client.get(reverse("login")).status_code, 200)
        self.assertEqual(self.client.get("/estatico/estilo.css").status_code, 200)
        self.assertEqual(self.client.get("/estatico/cita.css").status_code, 200)
        r = self.client.get("/salud")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "esquema al día")

    def test_ruta_inexistente_da_404_sin_detalles(self) -> None:
        r = self.client.get("/no-existe")
        self.assertEqual(r.status_code, 404)
        self.assertContains(r, "No existe esa página", status_code=404)

    def test_estaticos_sin_salir_del_directorio(self) -> None:
        for ruta in ("/estatico/../settings.py", "/estatico/%2e%2e%2fvistas.py", "/estatico/no-existe.css"):
            with self.subTest(ruta=ruta):
                self.assertEqual(self.client.get(ruta).status_code, 404)

    def test_entrar_y_cookies_seguras(self) -> None:
        get_user_model().objects.create_user(USUARIO, password=PASSWORD)
        r = self.client.post(reverse("login"), {"username": USUARIO, "password": PASSWORD})
        self.assertEqual(r.status_code, 302)
        cookie = r.cookies[settings.SESSION_COOKIE_NAME]
        self.assertTrue(cookie["secure"])
        self.assertTrue(cookie["httponly"])
        self.assertEqual(cookie["samesite"], "Strict")
        self.assertEqual(cookie["max-age"], "")  # caduca al cerrar el navegador
        self.assertEqual(self.client.get("/").status_code, 200)
        self.assertTrue(settings.CSRF_COOKIE_SECURE)
        self.assertGreater(settings.SESSION_COOKIE_AGE, 0)

    def test_contrasena_mala(self) -> None:
        get_user_model().objects.create_user(USUARIO, password=PASSWORD)
        r = self.client.post(reverse("login"), {"username": USUARIO, "password": "no"})
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "incorrectos")

    def test_post_sin_csrf_se_rechaza(self) -> None:
        get_user_model().objects.create_user(USUARIO, password=PASSWORD)
        cliente = self.client_class(enforce_csrf_checks=True)
        cliente.login(username=USUARIO, password=PASSWORD)
        r = cliente.post(reverse("panel:pausar", args=[datos.ACTIVA]))
        self.assertEqual(r.status_code, 403)
        self.assertEqual(busqueda(datos.ACTIVA)[0], True)

    def test_salir(self) -> None:
        get_user_model().objects.create_user(USUARIO, password=PASSWORD)
        self.client.login(username=USUARIO, password=PASSWORD)
        self.client.post(reverse("logout"))
        self.assertEqual(self.client.get("/").status_code, 302)
