"""Datos personales (principio 4 de docs/tareas/etapa-2-cms.md): ninguna pantalla ni log
del CMS lleva el NIE, el nombre, el móvil ni el correo de un cliente, ni siquiera en los
errores. Como el test del motor, con titulares ficticios."""

from __future__ import annotations

from django.urls import reverse

from panel.tests import datos
from panel.tests.base import ConSesion, logs_capturados

PANTALLAS = [
    "/",
    "/?periodo=hoy", "/?periodo=30d", "/?periodo=rango&desde=2026-11-01&hasta=2026-12-01",
    f"/?busqueda={datos.ACTIVA}&c_estado=inc", f"/?busqueda={datos.SIN_HORARIO}", "/?estado=sin_horario",
    f"/busquedas/{datos.ACTIVA}/consultas", f"/busquedas/{datos.PAUSADA}/consultas?periodo=30d",
    "/busquedas/nueva", f"/busquedas/nueva?cliente={datos.ALIAS}",
    "/busquedas/no-existe/consultas", "/no-existe", "/salud",
    f"/busquedas/{datos.ACTIVA}/horario", f"/busquedas/{datos.SIN_HORARIO}/horario", "/busquedas/no-existe/horario",
]
POSTS = [
    ("/busquedas/nueva", {"cliente": datos.ALIAS, "perfil": "burgos-huella-tie", "nombre": "Mal Nombre"}),
    ("/busquedas/nueva", {"cliente": datos.NIE, "perfil": datos.NOMBRE, "nombre": datos.ACTIVA}),
    (f"/busquedas/{datos.SIN_HORARIO}/activar", {}),
    ("/busquedas/no-existe/pausar", {}),
    (f"/busquedas/{datos.ACTIVA}/horario", {"dias": [datos.NIE], "desde": datos.NOMBRE, "hasta": datos.MOVIL,
                                            "efectiva": "programar", "cuando": datos.EMAIL}),
    (f"/busquedas/{datos.SIN_HORARIO}/horario/cancelar", {}),
]


class SinDatosPersonales(ConSesion):
    def comprobar(self, texto: str, donde: str) -> None:
        for dato in datos.PROHIBIDOS:
            self.assertNotIn(dato.lower(), texto.lower(), f"{dato!r} aparece en {donde}")

    def test_pantallas_y_logs(self) -> None:
        with logs_capturados() as logs:
            for ruta in PANTALLAS:
                r = self.client.get(ruta)
                self.assertIn(r.status_code, (200, 404), ruta)
                self.comprobar(r.content.decode(), ruta)
            for ruta, cuerpo in POSTS:
                r = self.client.post(ruta, cuerpo, follow=True)
                self.comprobar(r.content.decode(), f"POST {ruta}")
        self.comprobar("\n".join(logs.textos), "los logs")

    def test_los_datos_del_formulario_no_vuelven_si_son_de_otro_campo(self) -> None:
        # Un NIE escrito por error en «cliente» no se repite en la página de error.
        r = self.client.post(reverse("panel:nueva"), {"cliente": datos.NIE, "perfil": "burgos-huella-tie"})
        self.assertEqual(r.status_code, 422)
        self.assertNotContains(r, datos.NIE, status_code=422)
