"""Nueva búsqueda (docs/cms-maquetas.md §6.2): POST + 303 o 422 con el formulario relleno."""

from __future__ import annotations

from django.urls import reverse

from panel import servicios
from panel.tests import datos
from panel.tests.base import ConSesion, admin, busqueda, eventos

URL = "/busquedas/nueva"


class NuevaBusqueda(ConSesion):
    creadas: list[str]

    def setUp(self) -> None:
        super().setUp()
        self.creadas = []

    def tearDown(self) -> None:
        # Las tablas del motor no se vacían entre tests: se borra lo creado aquí.
        with admin() as c:
            for nombre in self.creadas:
                c.execute("DELETE FROM busqueda_evento WHERE busqueda_id = (SELECT id FROM busqueda WHERE nombre = %s)",
                          (nombre,))
                c.execute("DELETE FROM busqueda WHERE nombre = %s", (nombre,))

    def test_formulario(self) -> None:
        r = self.client.get(URL)
        self.assertEqual(r.status_code, 200)
        self.assertEqual([c.alias for c in r.context["sin_busqueda"]], [datos.ALIAS_2])
        self.assertEqual([c.alias for c in r.context["con_busqueda"]], [datos.ALIAS])
        self.assertContains(r, "Mostrar también clientes que ya tienen búsqueda")
        # 2f-2: provincia en un desplegable y sus trámites al elegirla.
        self.assertContains(r, '<option value="Burgos">Burgos</option>', html=False)
        self.assertContains(r, "Ver sus trámites")
        self.assertEqual(r.context["tramites_provincia"], [])
        self.assertContains(r, "Crear búsqueda")

    def test_alta_con_nombre(self) -> None:
        self.creadas.append("cms-nueva")
        r = self.client.post(URL, {"cliente": datos.ALIAS_2, "perfil": "burgos-huella-tie", "nombre": "cms-nueva"})
        self.assertEqual(r.status_code, 303)
        self.assertEqual(r["Location"], "/busquedas/cms-nueva/horario")  # 2b: a definir su ventana
        self.assertEqual(busqueda("cms-nueva"), (False, "burgos-huella-tie"))
        self.assertEqual(eventos("cms-nueva"), [("alta", "cms")])
        r = self.client.get(r["Location"])
        self.assertContains(r, "creada, inactiva y sin horario: define su ventana")
        self.assertContains(r, "Sin ventana")

    def test_alta_solo_avisar(self) -> None:
        """Fase 3d (motor 0029): «Ante una cita», reservar por defecto o solo avisar."""
        r = self.client.get(URL)
        self.assertContains(r, "Ante una cita")
        self.assertContains(r, 'id="accion-reservar" name="accion" value="reservar" checked', html=False)
        self.creadas.append("cms-detectar")
        r = self.client.post(URL, {"cliente": datos.ALIAS_2, "perfil": "burgos-huella-tie", "nombre": "cms-detectar",
                                   "accion": "detectar"})
        self.assertEqual(r.status_code, 303)
        with admin() as c:
            self.assertEqual(c.execute("SELECT accion FROM busqueda WHERE nombre = 'cms-detectar'").fetchone(),
                             ("detectar",))
        # Un valor que no es de la lista no llega: se queda en reservar.
        self.creadas.append("cms-otra")
        self.client.post(URL, {"cliente": datos.ALIAS_2, "perfil": "burgos-huella-tie", "nombre": "cms-otra",
                               "accion": "comprar"})
        with admin() as c:
            self.assertEqual(c.execute("SELECT accion FROM busqueda WHERE nombre = 'cms-otra'").fetchone(),
                             ("reservar",))

    def test_alta_sin_nombre_usa_el_sugerido(self) -> None:
        sugerido = servicios.nombre_sugerido("badajoz-huella-tie", datos.ALIAS_2)
        self.assertEqual(sugerido, "badajoz-huella-tie-otro-ficticio")
        self.creadas.append(sugerido)
        r = self.client.post(URL, {"cliente": datos.ALIAS_2, "perfil": "badajoz-huella-tie", "nombre": ""})
        self.assertEqual(r.status_code, 303)
        self.assertEqual(busqueda(sugerido), (False, "badajoz-huella-tie"))

    def test_errores_con_422_y_formulario_relleno(self) -> None:
        casos = [
            ({"cliente": "", "perfil": "burgos-huella-tie", "nombre": "x-1"}, "cliente", "Elige un cliente"),
            ({"cliente": "no-existe", "perfil": "burgos-huella-tie", "nombre": "x-1"}, "cliente", "Elige un cliente"),
            ({"cliente": datos.ALIAS, "perfil": "inventado", "nombre": "x-1"}, "perfil", "Elige un trámite"),
            ({"cliente": datos.ALIAS, "perfil": "burgos-huella-tie", "nombre": "Con Espacios"}, "nombre",
             "Nombre de búsqueda no válido"),
            ({"cliente": datos.ALIAS, "perfil": "burgos-huella-tie", "nombre": datos.ACTIVA}, "nombre",
             "Ya existe la búsqueda"),
        ]
        for valores, campo, mensaje in casos:
            with self.subTest(campo=campo, valores=valores):
                r = self.client.post(URL, valores)
                self.assertEqual(r.status_code, 422)
                self.assertIn(campo, r.context["errores"])
                self.assertContains(r, mensaje, status_code=422)
                self.assertContains(r, 'role="alert"', status_code=422)
                self.assertContains(r, 'aria-invalid="true"' if campo != "cliente" else 'id="error-cliente"',
                                    status_code=422)
        self.assertIsNone(busqueda("x-1"))
        self.assertIsNone(busqueda("Con Espacios"))

    def test_nombre_sugerido(self) -> None:
        self.assertEqual(servicios.nombre_sugerido("burgos-huella-tie", "jc"), "burgos-huella-tie-jc")
        largo = servicios.nombre_sugerido("perfil-con-un-nombre-muy-largo-de-verdad", "cliente-largo")
        self.assertLessEqual(len(largo), 40)
        self.assertFalse(largo.endswith("-"))

    def test_enlace_a_nueva_desde_el_listado(self) -> None:
        self.assertContains(self.client.get("/"), reverse("panel:nueva"))
