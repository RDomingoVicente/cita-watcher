"""Datos personales (principio 4 de docs/tareas/etapa-2-cms.md): ninguna pantalla ni log
del CMS lleva el NIE, el nombre, el móvil ni el correo de un cliente, ni siquiera en los
errores. Como el test del motor, con titulares ficticios.

Decisiones del 03/12/2026:
- El nombre de pila sí se ve en las pantallas (los apellidos, en inicial); en los logs, no.
- Excepciones, siempre por POST y con no-store: las respuestas del alta de cliente (POST
  /clientes/nuevo), que devuelven lo que la persona acaba de escribir, y «Ver datos
  completos» (POST /clientes/<alias>/datos). Sus logs sí se comprueban."""

from __future__ import annotations

import re

from django.urls import reverse

from cita_watcher.datos.nie import letra_control, sin_acentos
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
    "/clientes", "/clientes?filtro=con_cita", f"/clientes?nac={datos.NOMBRE}", f"/clientes?filtro={datos.NIE}&p_tam={datos.MOVIL}x",
    f"/clientes/{datos.ALIAS}?estado={datos.NIE}&otro={datos.EMAIL}",
    f"/clientes/{datos.ALIAS}", f"/clientes/{datos.ALIAS_2}", f"/clientes/{datos.ALIAS}?estado=reservadas",
    "/clientes/nuevo", "/clientes/no-existe",
    f"/clientes/{datos.ALIAS}/editar", f"/clientes/{datos.ALIAS_2}/editar", "/clientes/no-existe/editar",
    "/citas", "/citas?periodo=todas", f"/citas?estado={datos.NIE}&busqueda={datos.EMAIL}&periodo={datos.MOVIL}",
    "/citas?periodo=historico", f"/citas?periodo=rango&desde={datos.NIE}&hasta={datos.MOVIL}",
    "/citas?periodo=rango&desde=2026-01-01&hasta=2027-01-01", "/citas/999999999", f"/busquedas/{datos.PAUSADA}/borrar", "/?estado=anulada",
    "/parametros", "/parametros?n=" + datos.MOVIL, "/parametros/frecuencia.franjas",
    "/parametros/intervalo.minimo_s", f"/parametros/{datos.NIE}",
    "/actividad", f"/actividad?tipo={datos.NIE}&origen={datos.MOVIL}&e_pag={datos.EMAIL}",
    f"/actividad?periodo=rango&desde={datos.NIE}&hasta=2026-12-01",
    "/actividad/logs", f"/actividad/logs?q={datos.NIE}", f"/actividad/logs?q={datos.EMAIL}&dia={datos.NIE}",
    # 2e-3: catálogo (datos públicos de ICP); parámetros desconocidos que no vuelven.
    "/tramites", "/tramites/huellas", "/tramites/nuevo", "/tramites/importar", f"/tramites/{datos.NIE.lower()}",
    "/provincias", f"/provincias?filtro={datos.NIE}&x={datos.EMAIL}", "/provincias/Burgos",
    f"/provincias/Burgos?grupo={datos.MOVIL}&y={datos.NIE}", f"/provincias/{datos.NOMBRE}",
    f"/actividad/logs?q={datos.MOVIL}&componente={datos.NOMBRE}&busqueda={datos.EMAIL}&nivel={datos.NIE}",
    f"/actividad/logs/descargar?q={datos.NIE}&rango={datos.MOVIL}&formato={datos.EMAIL}",
]
POSTS = [
    ("/busquedas/nueva", {"cliente": datos.ALIAS, "perfil": "burgos-huella-tie", "nombre": "Mal Nombre"}),
    ("/busquedas/nueva", {"cliente": datos.NIE, "perfil": datos.NOMBRE, "nombre": datos.ACTIVA}),
    (f"/busquedas/{datos.SIN_HORARIO}/activar", {}),
    ("/busquedas/no-existe/pausar", {}),
    (f"/busquedas/{datos.ACTIVA}/horario", {"dias": [datos.NIE], "desde": datos.NOMBRE, "hasta": datos.MOVIL,
                                            "efectiva": "programar", "cuando": datos.EMAIL}),
    (f"/busquedas/{datos.SIN_HORARIO}/horario/cancelar", {}),
    (f"/clientes/{datos.ALIAS_2}/baja", {"confirmacion": datos.NIE_2}),
    ("/clientes", {"buscar": datos.NIE}),
    ("/clientes", {"buscar": datos.NOMBRE_2}),
    ("/clientes?filtro=buscando", {"buscar": datos.MOVIL}),
    (f"/busquedas/{datos.PAUSADA}/borrar", {"confirmacion": datos.NIE}),
    (f"/busquedas/{datos.PAUSADA}/reabrir", {"volver": f"/?q={datos.NIE}"}),
    ("/citas/999999999/anular", {"confirmacion": datos.NIE, "motivo": datos.NOMBRE}),
    ("/parametros", {"accion": "validar", "filas": "1", "f0-nombre": datos.NIE, "f0-dias": [datos.MOVIL],
                     "f0-desde": datos.NOMBRE, "f0-hasta": datos.EMAIL, "f0-min_s": datos.NIE_2,
                     "defecto-nombre": datos.NOMBRE_2, "base-franjas": datos.NIE}),
    ("/parametros", {"accion": "subir-" + datos.MOVIL, "filas": datos.NIE, "n": datos.EMAIL}),
]
# El alta: lo escrito vuelve al navegador (excepción), pero nunca a los logs.
ALTAS = [
    {"paso": "revisar", "alias": datos.NIE_2.lower(), "nie": datos.NIE_2, "nombre": datos.NOMBRE_2,
     "nacionalidad": datos.NOMBRE, "movil": datos.MOVIL_2, "email": datos.EMAIL_2, "consentimiento": datos.NIE},
    {"paso": "guardar", "alias": "x", "nie": datos.NIE, "nombre": datos.NOMBRE, "nacionalidad": "MARRUECOS",
     "movil": datos.MOVIL, "email": datos.EMAIL, "consentimiento": "2026-12-01"},
]

# La edición, sin guardar nada: revisar (resumen enmascarado) y errores de cada campo.
EDICIONES = [
    {"paso": "revisar", "nie": datos.NIE_2, "nombre": datos.NOMBRE_2, "movil": datos.MOVIL_2, "email": datos.EMAIL_2},
    {"paso": "guardar", "nie": datos.NIE, "nombre": datos.NIE, "movil": datos.EMAIL, "email": datos.MOVIL,
     "nacionalidad": datos.NOMBRE, "consentimiento": datos.NIE},
]


class SinDatosPersonales(ConSesion):
    def comprobar(self, texto: str, donde: str, prohibidos: list[str] = datos.PROHIBIDOS_EN_PANTALLA) -> None:
        texto = sin_acentos(texto)
        for dato in prohibidos:
            self.assertNotIn(sin_acentos(dato), texto, f"{dato!r} aparece en {donde}")

    def test_pantallas_y_logs(self) -> None:
        with logs_capturados() as logs:
            for ruta in PANTALLAS:
                r = self.client.get(ruta)
                self.assertIn(r.status_code, (200, 404), ruta)
                self.comprobar(r.content.decode(), ruta)
            for ruta, cuerpo in POSTS:
                r = self.client.post(ruta, cuerpo, follow=True)
                self.comprobar(r.content.decode(), f"POST {ruta}")
            for cuerpo in ALTAS:
                r = self.client.post("/clientes/nuevo", cuerpo)
                self.assertEqual(r.status_code, 422)
                self.assertIn("no-store", r["Cache-Control"])
            for cuerpo in EDICIONES:  # como el alta: lo escrito vuelve, con no-store; nunca a los logs
                r = self.client.post(f"/clientes/{datos.ALIAS_2}/editar", cuerpo)
                self.assertIn("no-store", r["Cache-Control"])
            r = self.client.post(f"/clientes/{datos.ALIAS}/datos")
            self.assertEqual(r.status_code, 200)
            self.assertIn("no-store", r["Cache-Control"])
        self.comprobar("\n".join(logs.textos), "los logs", datos.PROHIBIDOS)

    def test_nombre_de_pila_si_apellidos_no(self) -> None:
        r = self.client.get("/clientes")
        self.assertContains(r, "Zacarías Q*** É***")
        self.assertContains(r, "Eulalia B*** Q***")

    def test_ver_datos_completos(self) -> None:
        """Solo por POST, con no-store; la ficha normal vuelve a enmascarar."""
        self.assertEqual(self.client.get(f"/clientes/{datos.ALIAS}/datos").status_code, 405)
        r = self.client.post(f"/clientes/{datos.ALIAS}/datos")
        for dato in (datos.NIE, datos.NOMBRE, datos.MOVIL, datos.EMAIL):
            self.assertContains(r, dato)
        self.assertNotContains(r, datos.NIE_2)  # solo los de ese cliente
        self.assertIn("no-store", r["Cache-Control"])
        self.comprobar(self.client.get(f"/clientes/{datos.ALIAS}").content.decode(), "la ficha")
        self.assertEqual(self.client.post("/clientes/no-existe/datos").status_code, 404)

    def test_resumen_del_alta_enmascarado(self) -> None:
        """Paso «Revisar»: lo visible va enmascarado; los datos solo en los campos ocultos."""
        cuerpo = {"paso": "revisar", "alias": "cms-resumen", "nie": "Z1234567" + letra_control("Z1234567"),
                  "nombre": datos.NOMBRE, "nacionalidad": "MARRUECOS", "movil": "699111222",
                  "email": "resumen@ejemplo.test", "consentimiento": "2026-12-01"}
        with logs_capturados() as logs:
            r = self.client.post("/clientes/nuevo", cuerpo)
        self.assertEqual(r.status_code, 200, r.context.get("errores"))
        visible = re.sub(r'<input type="hidden"[^>]*>', "", r.content.decode())
        for dato in (cuerpo["nie"], *datos.NOMBRE.split()[1:], cuerpo["movil"], cuerpo["email"]):
            self.assertNotIn(dato, visible)
            self.assertNotIn(dato, "\n".join(logs.textos))
        self.assertIn("no-store", r["Cache-Control"])

    def test_los_datos_del_formulario_no_vuelven_si_son_de_otro_campo(self) -> None:
        # Un NIE escrito por error en «cliente» no se repite en la página de error.
        r = self.client.post(reverse("panel:nueva"), {"cliente": datos.NIE, "perfil": "burgos-huella-tie"})
        self.assertEqual(r.status_code, 422)
        self.assertNotContains(r, datos.NIE, status_code=422)
