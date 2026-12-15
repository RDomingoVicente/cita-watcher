"""Perfiles en el CMS (fase 2f-2; plan aprobado el 14/12/2026): /perfiles con el desplegable
de provincia, alta desde el catálogo, ficha y edición, plantilla del trámite, alta en lote y
«Nueva búsqueda» por provincia.

Con el catálogo de panel.tests.datos: Burgos y Badajoz (/icpplus, vigilables) y Santa Cruz
de Tenerife (/icpco). Badajoz tiene 4036 (recogida de TIE) sin perfil: es lo que se crea.
Los 16 perfiles sembrados (motor 0025) no se cambian; lo que crea cada test se borra.
"""

from __future__ import annotations

from datetime import time

from django.test import TransactionTestCase
from django.urls import reverse

from cita_watcher.datos import horarios

from panel.tests import datos
from panel.tests.base import PASSWORD, USUARIO, ConSesion, admin, busqueda

NUEVO = "badajoz-recogida-tie"  # el que sale de «<provincia>-<alias>» para recogida-tie en Badajoz
TENERIFE = "Santa Cruz de Tenerife"


def _borrar_perfil(perfil_id: str) -> None:
    with admin() as c:
        for tabla in ("busqueda_evento", "busqueda_horario"):
            c.execute(f"DELETE FROM {tabla} WHERE busqueda_id IN (SELECT id FROM busqueda WHERE perfil = %s)",
                      (perfil_id,))
        c.execute("DELETE FROM busqueda WHERE perfil = %s", (perfil_id,))
        c.execute("DELETE FROM reconocimiento WHERE perfil_id = %s", (perfil_id,))  # 2f-3
        c.execute("DELETE FROM perfil_version WHERE perfil_id = %s", (perfil_id,))
        c.execute("DELETE FROM perfil WHERE id = %s", (perfil_id,))


def _versiones(perfil_id: str) -> list[tuple]:
    with admin() as c:
        return c.execute(
            "SELECT documento, campos, verificacion, origen, upper_inf(vigencia) FROM perfil_version "
            "WHERE perfil_id = %s ORDER BY lower(vigencia)", (perfil_id,)
        ).fetchall()


def _plantilla(alias: str) -> tuple:
    with admin() as c:
        return c.execute("SELECT documento, campos FROM tramite WHERE alias = %s", (alias,)).fetchone()


class Perfiles(ConSesion):
    def tearDown(self) -> None:
        _borrar_perfil(NUEVO)
        with admin() as c:
            c.execute("UPDATE tramite SET documento = 'nie', campos = ARRAY['nie', 'nombre'] WHERE alias = 'recogida-tie'")

    def _crear(self) -> None:
        r = self.client.post(reverse("panel:perfil_nuevo"), {"provincia": "Badajoz", "tramite": "recogida-tie"})
        self.assertEqual(r.status_code, 303)

    # --- /perfiles ---

    def test_resumen_por_provincia(self) -> None:
        r = self.client.get(reverse("panel:perfiles"))
        self.assertEqual(r.status_code, 200)
        resumen = {f.provincia: f for f in r.context["resumen"]}
        self.assertEqual(set(resumen), {"Badajoz", "Barcelona", "Burgos", "Madrid"})
        burgos = resumen["Burgos"]
        self.assertEqual(burgos.perfiles, 5)
        self.assertEqual([n for n, _, _ in burgos.por_nivel], [0, 4, 1])  # sin reconocer, acEntrada, acCitar
        self.assertGreaterEqual(burgos.activas, 1)  # burgos-ficticia
        self.assertEqual(r.context["provincias"], ["Badajoz", "Barcelona", "Burgos", "Madrid"])
        self.assertContains(r, "Todas (resumen)")
        self.assertContains(r, "?provincia=Burgos")

    def test_perfiles_de_una_provincia(self) -> None:
        r = self.client.get(reverse("panel:perfiles"), {"provincia": "Badajoz"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual([f.perfil.id for f in r.context["filas"]], ["badajoz-huella-tie"])
        fila = r.context["filas"][0]
        self.assertEqual((fila.alias, fila.verificacion[0], fila.coherencia.estado), (("huellas",), "hasta acCitar", "ok"))
        sin = r.context["sin_perfil"]
        self.assertEqual([(s.alias, s.codigo, s.estado, s.id) for s in sin], [("recogida-tie", "4036", "crear", NUEVO)])
        self.assertContains(r, f"{reverse('panel:perfil_nuevo')}?provincia=Badajoz&amp;tramite=recogida-tie")

    def test_provincia_que_no_es_de_la_lista_no_vuelve(self) -> None:
        for valor in ("<b>Inventada</b>", TENERIFE, "Melilla"):
            with self.subTest(valor=valor):
                r = self.client.get(reverse("panel:perfiles"), {"provincia": valor})
                self.assertEqual(r.status_code, 200)
                self.assertIsNone(r.context["provincia"])
                self.assertNotContains(r, "Inventada")
                self.assertIn("resumen", r.context)

    # --- Alta desde el catálogo ---

    def test_alta_desde_el_catalogo(self) -> None:
        url = reverse("panel:perfil_nuevo")
        r = self.client.get(url, {"provincia": "Badajoz", "tramite": "recogida-tie"})
        self.assertEqual(r.status_code, 200)
        p = r.context["propuesto"]
        self.assertEqual((p.id, p.tramite.codigo, p.tramite.texto, p.documento, p.campos),
                         (NUEVO, "4036", datos.RECOGIDA, "nie", ("nie", "nombre")))
        self.assertContains(r, "Crear perfil")
        self.assertEqual(_versiones(NUEVO), [])  # ver no guarda nada
        r = self.client.post(url, {"provincia": "Badajoz", "tramite": "recogida-tie"})
        self.assertEqual(r.status_code, 303)
        self.assertEqual(r["Location"], reverse("panel:perfil", args=[NUEVO]))
        self.assertEqual(_versiones(NUEVO), [("nie", ["nie", "nombre"], "sin_reconocer", "cms", True)])
        r = self.client.get(r["Location"])
        self.assertContains(r, "creado, sin reconocer")
        # 2f-3: se reconoce desde la ficha (lo hace el motor), ya no con un comando del HP.
        self.assertContains(r, "Reconocer</button>")
        self.assertNotContains(r, "catalogo.sh reconocer")
        # Otra vez: ya tiene perfil.
        r = self.client.post(url, {"provincia": "Badajoz", "tramite": "recogida-tie"})
        self.assertEqual(r.status_code, 422)
        self.assertContains(r, "ya tiene perfil", status_code=422)
        self.assertEqual(len(_versiones(NUEVO)), 1)

    def test_alta_que_no_se_puede(self) -> None:
        url = reverse("panel:perfil_nuevo")
        for provincia, tramite, mensaje in (
            (TENERIFE, "huellas", "no se puede vigilar"),
            ("Burgos", "huellas", "ya tiene perfil"),
            ("Badajoz", "regreso", "no tiene el trámite"),
            ("Melilla", "huellas", "no está en el catálogo"),
            ("Badajoz", "no-existe", "No existe el trámite"),  # al principio del mensaje: con mayúscula
        ):
            with self.subTest(provincia=provincia, tramite=tramite):
                r = self.client.get(url, {"provincia": provincia, "tramite": tramite})
                self.assertContains(r, mensaje)
                self.assertNotContains(r, "Crear perfil</button>")
                r = self.client.post(url, {"provincia": provincia, "tramite": tramite})
                self.assertEqual(r.status_code, 422)
        with admin() as c:
            self.assertEqual(c.execute("SELECT count(*) FROM perfil").fetchone()[0], 16)

    # --- Ficha y edición ---

    def test_ficha_y_version_nueva(self) -> None:
        self._crear()
        url = reverse("panel:perfil", args=[NUEVO])
        r = self.client.get(url)
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Sin reconocer: sus búsquedas no se pueden activar")
        self.assertNotContains(r, "Tomar el texto que tiene hoy")  # coincide con el catálogo
        r = self.client.post(url, {"documento": "pasaporte", "campos": ["nacionalidad"]})
        self.assertEqual(r.status_code, 303)
        self.assertEqual([v[:3] for v in _versiones(NUEVO)], [
            ("nie", ["nie", "nombre"], "sin_reconocer"), ("pasaporte", ["nie", "nombre", "nacionalidad"], "sin_reconocer"),
        ])
        r = self.client.get(url)
        self.assertContains(r, "Versión nueva de")
        self.assertEqual(len(r.context["historial"]), 2)
        # Lo mismo otra vez: sin cambios.
        r = self.client.post(url, {"documento": "pasaporte", "campos": ["nacionalidad", "nie"]}, follow=True)
        self.assertContains(r, "Sin cambios")
        self.assertEqual(len(_versiones(NUEVO)), 2)

    def test_edicion_que_no_vale(self) -> None:
        self._crear()
        url = reverse("panel:perfil", args=[NUEVO])
        for valores, mensaje in (({"documento": "dni"}, "Documento no admitido"),
                                 ({"documento": "nie", "campos": ["otro"]}, "Campos no válidos")):
            with self.subTest(valores=valores):
                r = self.client.post(url, valores)
                self.assertEqual(r.status_code, 422)
                self.assertContains(r, mensaje, status_code=422)
                self.assertContains(r, 'role="alert"', status_code=422)
        self.assertEqual(len(_versiones(NUEVO)), 1)

    def test_ficha_con_busqueda_activa_y_texto_distinto(self) -> None:
        r = self.client.get(reverse("panel:perfil", args=["burgos-huella-tie"]))
        self.assertContains(r, "búsqueda activa con este perfil")
        self.assertContains(r, datos.ACTIVA)
        self.assertContains(r, "hasta acCitar")
        # burgos-regreso: el catálogo de test tiene otro texto para el 20.
        r = self.client.get(reverse("panel:perfil", args=["burgos-regreso"]))
        self.assertContains(r, "Tomar el texto que tiene hoy el código 20")
        self.assertContains(r, datos.REGRESO_OTRO_TEXTO)

    def test_perfil_inexistente(self) -> None:
        for perfil in ("no-existe", "Con-Mayusculas"):
            with self.subTest(perfil=perfil):
                self.assertEqual(self.client.get(f"/perfiles/{perfil}").status_code, 404)
                self.assertEqual(self.client.post(f"/perfiles/{perfil}", {"documento": "nie"}).status_code, 404)

    # --- Desde el trámite: plantilla y lote ---

    def test_tramite_con_plantilla_y_perfiles(self) -> None:
        r = self.client.get(reverse("panel:tramite", args=["recogida-tie"]))
        self.assertEqual(r.status_code, 200)
        # Primero lo que se puede crear; Tenerife no tiene el 4036 en el catálogo de test.
        self.assertEqual([(k.provincia, k.estado) for k in r.context["candidatos"]],
                         [("Badajoz", "crear"), ("Burgos", "ya_tiene"), (TENERIFE, "no_lo_tiene")])
        self.assertEqual(r.context["por_crear"], 1)
        self.assertContains(r, "Plantilla de los perfiles")
        self.assertContains(r, 'name="provincias" value="Badajoz"')
        self.assertContains(r, reverse("panel:perfil", args=["burgos-recogida-tie"]))

    def test_cambiar_la_plantilla(self) -> None:
        url = reverse("panel:tramite_plantilla", args=["recogida-tie"])
        r = self.client.post(url, {"documento": "pasaporte", "campos": ["anno_nacimiento", "nacionalidad"]})
        self.assertEqual(r.status_code, 303)
        self.assertEqual(_plantilla("recogida-tie"), ("pasaporte", ["nie", "nombre", "nacionalidad", "anno_nacimiento"]))
        self.assertEqual(_versiones("burgos-recogida-tie")[0][:2], ("nie", ["nie", "nombre"]))  # no cambia
        r = self.client.post(url, {"documento": "dni"}, follow=True)
        self.assertContains(r, "Plantilla sin cambiar")
        self.assertEqual(_plantilla("recogida-tie")[0], "pasaporte")
        self.assertEqual(self.client.post(reverse("panel:tramite_plantilla", args=["no-existe"]),
                                          {"documento": "nie"}).status_code, 404)
        # El perfil nuevo la toma.
        self._crear()
        self.assertEqual(_versiones(NUEVO)[0][:2], ("pasaporte", ["nie", "nombre", "nacionalidad", "anno_nacimiento"]))

    def test_alta_en_lote_con_vista_previa(self) -> None:
        url = reverse("panel:tramite_perfiles", args=["recogida-tie"])
        r = self.client.post(url, {"paso": "previa", "provincias": ["Badajoz", "Burgos", "Inventada"]})
        self.assertEqual(r.status_code, 200)
        self.assertEqual([c.provincia for c in r.context["validas"]], ["Badajoz"])
        self.assertEqual(r.context["desconocidas"], 1)
        self.assertContains(r, NUEVO)
        self.assertContains(r, "ya tiene perfil")
        self.assertContains(r, "Crear 1 perfil")
        self.assertNotContains(r, "Inventada")
        self.assertEqual(_versiones(NUEVO), [])  # la vista previa no guarda
        r = self.client.post(url, {"paso": "aplicar", "provincias": ["Badajoz"]}, follow=True)
        self.assertContains(r, f"1 perfil de recogida-tie creado, sin reconocer: {NUEVO}")
        self.assertEqual(len(_versiones(NUEVO)), 1)

    def test_lote_que_no_vale_no_crea_nada(self) -> None:
        url = reverse("panel:tramite_perfiles", args=["recogida-tie"])
        r = self.client.post(url, {"paso": "previa", "provincias": ["Burgos"]})
        self.assertEqual(r.status_code, 422)
        self.assertNotContains(r, "Crear 1 perfil", status_code=422)
        # Aplicar a mano con una que no vale: ninguno.
        r = self.client.post(url, {"paso": "aplicar", "provincias": ["Badajoz", "Burgos"]}, follow=True)
        self.assertContains(r, "No se ha creado ningún perfil")
        self.assertEqual(_versiones(NUEVO), [])
        self.assertEqual(self.client.post(reverse("panel:tramite_perfiles", args=["no-existe"]),
                                          {"paso": "previa"}).status_code, 404)

    # --- Nueva búsqueda por provincia ---

    def test_nueva_busqueda_por_provincia(self) -> None:
        self._crear()
        url = reverse("panel:nueva")
        r = self.client.post(url, {"cliente": datos.ALIAS_2, "provincia": "Badajoz", "paso": "provincia"})
        self.assertEqual(r.status_code, 200)  # no crea nada
        self.assertEqual([t.perfil for t in r.context["tramites_provincia"]], ["badajoz-huella-tie", NUEVO])
        self.assertContains(r, f'id="cliente-{datos.ALIAS_2}" name="cliente" value="{datos.ALIAS_2}" checked')
        self.assertContains(r, "sin reconocer</span>")
        self.assertEqual(r.context["errores"], {})
        # Se crea con un perfil sin reconocer (nace inactiva), pero no se activa.
        r = self.client.post(url, {"cliente": datos.ALIAS_2, "provincia": "Badajoz", "perfil": NUEVO, "nombre": "cms-sin-reconocer"})
        self.assertEqual(r.status_code, 303)
        self.assertEqual(busqueda("cms-sin-reconocer"), (False, NUEVO))
        with admin() as c:
            horarios.establecer(c, "cms-sin-reconocer", horarios.Horario((1, 2, 3, 4, 5, 6, 7), time(0), time(23, 59), 15, 5))
        r = self.client.post(reverse("panel:activar", args=["cms-sin-reconocer"]), follow=True)
        self.assertContains(r, "está sin reconocer")
        self.assertEqual(busqueda("cms-sin-reconocer"), (False, NUEVO))

    def test_nueva_busqueda_desde_un_perfil(self) -> None:
        r = self.client.get(reverse("panel:nueva"), {"perfil": "burgos-recogida-tie"})
        self.assertEqual(r.context["valores"]["provincia"], "Burgos")
        self.assertContains(r, 'value="burgos-recogida-tie" checked')
        # Un perfil de otra provincia que la elegida no vale.
        r = self.client.post(reverse("panel:nueva"), {"cliente": datos.ALIAS_2, "provincia": "Badajoz",
                                                     "perfil": "burgos-recogida-tie", "nombre": "x-otra"})
        self.assertEqual(r.status_code, 422)
        self.assertIn("perfil", r.context["errores"])
        self.assertIsNone(busqueda("x-otra"))


class AccesoPerfiles(TransactionTestCase):
    RUTAS = [
        ("get", "/perfiles"), ("get", "/perfiles/nuevo"), ("post", "/perfiles/nuevo"),
        ("get", "/perfiles/burgos-huella-tie"), ("post", "/perfiles/burgos-huella-tie"),
        ("post", "/tramites/huellas/plantilla"), ("post", "/tramites/huellas/perfiles"),
    ]

    def test_sin_sesion_lleva_a_entrar(self) -> None:
        for metodo, ruta in self.RUTAS:
            with self.subTest(metodo=metodo, ruta=ruta):
                r = getattr(self.client, metodo)(ruta)
                self.assertEqual(r.status_code, 302)
                self.assertTrue(r["Location"].startswith(reverse("login")))

    def test_post_sin_csrf_se_rechaza(self) -> None:
        from django.contrib.auth import get_user_model

        get_user_model().objects.create_user(USUARIO, password=PASSWORD)
        cliente = self.client_class(enforce_csrf_checks=True)
        cliente.login(username=USUARIO, password=PASSWORD)
        for metodo, ruta in self.RUTAS:
            if metodo == "post":
                with self.subTest(ruta=ruta):
                    self.assertEqual(cliente.post(ruta).status_code, 403)
        self.assertEqual(_plantilla("huellas"), ("nie", ["nie", "nombre", "nacionalidad"]))

    def test_menu(self) -> None:
        from django.contrib.auth import get_user_model

        get_user_model().objects.create_user(USUARIO, password=PASSWORD)
        self.client.login(username=USUARIO, password=PASSWORD)
        r = self.client.get(reverse("panel:busquedas"))
        self.assertContains(r, f'href="{reverse("panel:perfiles")}"')
        self.assertNotContains(r, "Llega en la fase 2f")
