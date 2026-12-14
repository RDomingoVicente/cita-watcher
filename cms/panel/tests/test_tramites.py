"""Catálogo de trámites en el CMS (fase 2e-3; plan aprobado el 09/12/2026).

Con el catálogo de panel.tests.datos (Burgos, Badajoz, Santa Cruz de Tenerife con captura;
Melilla pendiente; Ceuta con fallo). Cada test deja la base como estaba: lo que crea lo
borra y lo que cambia lo restaura con SQL desde la conexión de administración.
"""

from __future__ import annotations

import json

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TransactionTestCase
from django.urls import reverse

from panel.tests import datos
from panel.tests.base import ConSesion, PASSWORD, USUARIO, admin, logs_capturados
from panel.vistas_catalogo import CLAVE_HUELLA, MAX_FICHERO

NUEVA = "Zamora"  # provincia que solo crean (y borran) los tests de importación


def _json(provincias: dict) -> SimpleUploadedFile:
    return SimpleUploadedFile("tramites.json", json.dumps(provincias).encode("utf-8"), "application/json")


def _zamora(capturado: str = "2026-12-01T09:00:00+00:00") -> dict:
    return {NUEVA: {"p": 49, "base_path": "/icpplus", "capturado": capturado, "fuente": "icp",
                    "tramites": [{"codigo": "4010", "grupo": datos.POLICIA, "texto": datos.HUELLAS}]}}


def _existe_provincia(nombre: str) -> bool:
    with admin() as c:
        return c.execute("SELECT 1 FROM provincia WHERE nombre = %s", (nombre,)).fetchone() is not None


def _codigos(alias: str) -> list[str]:
    with admin() as c:
        return [r for (r,) in c.execute("SELECT codigo FROM tramite_codigo WHERE alias = %s ORDER BY prioridad", (alias,))]


def _poner_codigos(alias: str, codigos: list[str]) -> None:
    """Restaura los códigos sin validar (los sembrados no están todos en el catálogo de test)."""
    with admin() as c, c.transaction():
        c.execute("DELETE FROM tramite_codigo WHERE alias = %s", (alias,))
        for i, codigo in enumerate(codigos, start=1):
            c.execute("INSERT INTO tramite_codigo (alias, codigo, prioridad) VALUES (%s, %s, %s)", (alias, codigo, i))


class Tramites(ConSesion):
    def test_listado_con_provincias_y_busquedas(self) -> None:
        r = self.client.get(reverse("panel:tramites"))
        self.assertEqual(r.status_code, 200)
        p = r.context["p"]
        self.assertEqual(p.capturadas, 3)
        filas = {f.alias: f for f in p.filas}
        self.assertEqual(set(filas), {"huellas", "recogida-tie", "asignacion-nie", "certificado-ue", "regreso"})
        self.assertEqual(filas["huellas"].provincias, 3)
        self.assertEqual(filas["recogida-tie"].provincias, 2)
        self.assertEqual(filas["asignacion-nie"].codigos, ("4031", "4096", "4079", "4130"))
        self.assertEqual(set(filas["huellas"].perfiles), {"badajoz-huella-tie", "barcelona-huella-tie", "burgos-huella-tie", "madrid-huella-tie"})
        with admin() as c:
            esperadas = c.execute(
                "SELECT count(*) FROM busqueda WHERE archivada IS NULL "
                "AND perfil IN ('badajoz-huella-tie', 'burgos-huella-tie')"
            ).fetchone()[0]
        self.assertEqual(filas["huellas"].busquedas, esperadas)
        self.assertGreater(esperadas, 0)
        self.assertContains(r, reverse("panel:tramite", args=["recogida-tie"]))

    def test_coherencia_de_los_perfiles(self) -> None:
        r = self.client.get(reverse("panel:tramites"))
        estados = {c.perfil: c for c in r.context["p"].coherencia}
        for perfil in ("burgos-huella-tie", "badajoz-huella-tie", "burgos-recogida-tie", "burgos-asignacion-nie",
                       "burgos-certificado-ue"):
            with self.subTest(perfil=perfil):
                self.assertEqual(estados[perfil].estado, "ok")
        regreso = estados["burgos-regreso"]
        self.assertEqual(regreso.estado, "texto")
        self.assertEqual(regreso.en_catalogo, datos.REGRESO_OTRO_TEXTO)
        self.assertEqual(regreso.alias, ("regreso",))
        # Madrid y Barcelona no están en el catálogo de test (perfiles del 10 y el 14/12/2026).
        for provincia in ("madrid", "barcelona"):
            for tramite in ("huella-tie", "recogida-tie", "asignacion-nie", "certificado-ue", "regreso"):
                with self.subTest(perfil=f"{provincia}-{tramite}"):
                    self.assertEqual(estados[f"{provincia}-{tramite}"].estado, "sin_provincia")
        self.assertContains(r, "texto distinto")
        self.assertContains(r, "provincia fuera del catálogo")
        self.assertContains(r, "11 por revisar")

    def test_cobertura_primero_las_que_no_lo_tienen(self) -> None:
        r = self.client.get(reverse("panel:tramite", args=["recogida-tie"]))
        self.assertEqual(r.status_code, 200)
        c = r.context["c"]
        self.assertEqual(c.con_tramite, 2)
        primera = c.filas[0]
        self.assertEqual((primera.provincia, primera.codigo, primera.acceso[0]),
                         ("Santa Cruz de Tenerife", None, "no admitida"))
        burgos = next(f for f in c.filas if f.provincia == "Burgos")
        self.assertEqual((burgos.codigo, burgos.texto, burgos.preferido), ("4036", datos.RECOGIDA, True))
        self.assertEqual(burgos.acceso[0], "vigilancia")
        self.assertContains(r, datos.RECOGIDA)

    def test_codigo_preferido(self) -> None:
        """asignacion-nie: en el catálogo de test solo está el 4031, que es el preferido."""
        c = self.client.get(reverse("panel:tramite", args=["asignacion-nie"])).context["c"]
        burgos = next(f for f in c.filas if f.provincia == "Burgos")
        self.assertTrue(burgos.preferido)

    def test_tramite_inexistente(self) -> None:
        self.assertEqual(self.client.get(reverse("panel:tramite", args=["no-existe"])).status_code, 404)

    def test_cambiar_codigos(self) -> None:
        antes = _codigos("asignacion-nie")
        try:
            r = self.client.post(reverse("panel:tramite", args=["asignacion-nie"]), {"codigos": "4031"})
            self.assertEqual(r.status_code, 303)
            self.assertEqual(_codigos("asignacion-nie"), ["4031"])
            r = self.client.get(r["Location"])
            self.assertContains(r, "Códigos de asignacion-nie guardados")
        finally:
            _poner_codigos("asignacion-nie", antes)

    def test_codigos_que_no_valen_no_cambian_nada(self) -> None:
        antes = _codigos("asignacion-nie")
        casos = {
            "4031, 30": "no es del grupo",  # 30 es de extranjería
            "4031, 9999": "no está en el catálogo",
            "4031, 4031": "repetidos",
            "": "al menos un código",
        }
        for escrito, mensaje in casos.items():
            with self.subTest(escrito=escrito):
                r = self.client.post(reverse("panel:tramite", args=["asignacion-nie"]), {"codigos": escrito})
                self.assertEqual(r.status_code, 422)
                self.assertContains(r, mensaje, status_code=422)
                self.assertEqual(_codigos("asignacion-nie"), antes)

    def test_alta_de_un_tramite(self) -> None:
        try:
            r = self.client.post(reverse("panel:tramite_nuevo"), {
                "alias": "residencia-larga", "nombre": "Residencia de larga duración", "grupo": "extranjeria",
                "codigos": "30",
            })
            self.assertEqual(r.status_code, 303)
            self.assertEqual(r["Location"], reverse("panel:tramite", args=["residencia-larga"]))
            self.assertEqual(_codigos("residencia-larga"), ["30"])
            c = self.client.get(r["Location"]).context["c"]
            self.assertEqual([f.provincia for f in c.filas if f.codigo], ["Burgos"])
        finally:
            with admin() as c:
                c.execute("DELETE FROM tramite WHERE alias = 'residencia-larga'")

    def test_alta_que_no_vale(self) -> None:
        casos = [
            ({"alias": "nuevo"}, "reservado"),
            ({"alias": "importar"}, "reservado"),
            ({"alias": "con espacios"}, "Alias no válido"),
            ({"alias": "huellas"}, "Ya existe el trámite huellas"),
            ({"codigos": "4010"}, "no es del grupo"),  # 4010 es de policía
            ({"nombre": ""}, "Nombre vacío"),
            ({"grupo": "otro"}, "Grupo debe ser"),
        ]
        base = {"alias": "prueba-mala", "nombre": "Prueba", "grupo": "extranjeria", "codigos": "30"}
        for cambio, mensaje in casos:
            with self.subTest(cambio=cambio):
                r = self.client.post(reverse("panel:tramite_nuevo"), base | cambio)
                self.assertEqual(r.status_code, 422)
                self.assertContains(r, mensaje, status_code=422)
        with admin() as c:
            self.assertEqual(c.execute("SELECT count(*) FROM tramite").fetchone()[0], 5)


class LoEscritoNoVaALosLogs(ConSesion):
    def test_formularios_con_datos_personales(self) -> None:
        """Si alguien escribe un dato personal en un formulario del catálogo, vuelve a su
        navegador (no-store) para corregirlo, pero nunca llega a los logs ni a la base."""
        with logs_capturados() as logs:
            r = self.client.post(reverse("panel:tramite_nuevo"), {
                "alias": datos.NIE.lower(), "nombre": datos.NOMBRE, "grupo": "policia", "codigos": datos.MOVIL})
            self.assertEqual(r.status_code, 422)
            self.assertIn("no-store", r["Cache-Control"])
            r = self.client.post(reverse("panel:tramite", args=["huellas"]), {"codigos": datos.EMAIL})
            self.assertEqual(r.status_code, 422)
            self.assertIn("no-store", r["Cache-Control"])
            r = self.client.post(reverse("panel:provincia_objetivo", args=["Burgos"]), {"objetivo": datos.NIE})
            self.assertEqual(r.status_code, 303)
        texto = "\n".join(logs.textos)
        for dato in datos.PROHIBIDOS:
            self.assertNotIn(dato, texto)
        with admin() as c:
            self.assertEqual(c.execute("SELECT count(*) FROM tramite").fetchone()[0], 5)


class Importar(ConSesion):
    def tearDown(self) -> None:
        with admin() as c:
            c.execute("DELETE FROM provincia WHERE nombre = %s", (NUEVA,))
        super().tearDown()

    def _previa(self, provincias: dict) -> object:
        return self.client.post(reverse("panel:catalogo_importar"), {"paso": "previa", "fichero": _json(provincias)})

    def test_previa_no_escribe_y_aplicar_guarda_lo_revisado(self) -> None:
        r = self._previa(_zamora())
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.context["previa"].provincias_nuevas, [NUEVA])
        self.assertEqual(r.context["nuevos"]["n"], 1)
        self.assertFalse(_existe_provincia(NUEVA))
        r = self.client.post(reverse("panel:catalogo_importar"), {"paso": "aplicar", "contenido": r.context["contenido"]})
        self.assertEqual(r.status_code, 303)
        self.assertEqual(r["Location"], reverse("panel:provincias"))
        self.assertTrue(_existe_provincia(NUEVA))
        self.assertNotIn(CLAVE_HUELLA, self.client.session)
        self.assertContains(self.client.get(r["Location"]), "1 provincias nuevas, 1 trámites nuevos")

    def test_aplicar_otro_contenido_no_vale(self) -> None:
        r = self._previa(_zamora())
        otro = json.dumps(_zamora() | {"Otra": _zamora()[NUEVA] | {"p": 50}})
        r = self.client.post(reverse("panel:catalogo_importar"), {"paso": "aplicar", "contenido": otro})
        self.assertEqual(r.status_code, 409)
        self.assertContains(r, "sube el fichero otra vez", status_code=409)
        self.assertFalse(_existe_provincia(NUEVA))
        self.assertFalse(_existe_provincia("Otra"))

    def test_aplicar_sin_vista_previa_no_vale(self) -> None:
        contenido = json.dumps(_zamora(), ensure_ascii=False, separators=(",", ":"), sort_keys=True)
        r = self.client.post(reverse("panel:catalogo_importar"), {"paso": "aplicar", "contenido": contenido})
        self.assertEqual(r.status_code, 409)
        self.assertFalse(_existe_provincia(NUEVA))

    def test_ficheros_que_no_valen(self) -> None:
        casos = [
            (SimpleUploadedFile("t.json", b"{no es json", "application/json"), "no es JSON válido"),
            (SimpleUploadedFile("t.json", b"[]", "application/json"), "al menos una provincia"),
            (SimpleUploadedFile("t.json", "{}".encode("utf-16"), "application/json"), "UTF-8"),
            (SimpleUploadedFile("t.json", b" " * (MAX_FICHERO + 1), "application/json"), "más de 2 MB"),
            (_json({NUEVA: _zamora()[NUEVA] | {"base_path": "/otra"}}), "base_path"),
        ]
        for fichero, mensaje in casos:
            with self.subTest(mensaje=mensaje):
                r = self.client.post(reverse("panel:catalogo_importar"), {"paso": "previa", "fichero": fichero})
                self.assertEqual(r.status_code, 422)
                self.assertContains(r, mensaje, status_code=422)
        r = self.client.post(reverse("panel:catalogo_importar"), {"paso": "previa"})
        self.assertContains(r, "Elige el fichero", status_code=422)
        self.assertFalse(_existe_provincia(NUEVA))

    def test_captura_mas_antigua_se_salta_y_cambios_se_ven(self) -> None:
        burgos = datos.CATALOGO["Burgos"] | {"capturado": "2026-01-01T00:00:00+00:00"}
        r = self._previa({"Burgos": burgos})
        self.assertEqual([n for n, _ in r.context["previa"].saltadas], ["Burgos"])
        badajoz = datos.CATALOGO["Badajoz"] | {
            "capturado": "2026-12-05T00:00:00+00:00",
            "tramites": [{"codigo": "4010", "grupo": datos.POLICIA, "texto": datos.HUELLAS + " (NUEVO)"}],
        }
        r = self._previa({"Badajoz": badajoz})
        self.assertEqual(r.context["cambiados"]["n"], 1)
        self.assertEqual(r.context["ausentes"]["n"], 1)  # 4036 deja de verse
        self.assertContains(r, "(NUEVO)")
        with admin() as c:  # la vista previa no cambia nada
            self.assertEqual(c.execute(
                "SELECT count(*) FROM provincia_tramite pt JOIN provincia p ON p.id = pt.provincia_id "
                "WHERE p.nombre = 'Badajoz' AND NOT pt.ausente").fetchone()[0], 2)


class Provincias(ConSesion):
    def test_filtros(self) -> None:
        esperado = {
            "todas": {"Badajoz", "Burgos", "Ceuta", "Melilla", "Santa Cruz de Tenerife"},
            "capturadas": {"Badajoz", "Burgos", "Santa Cruz de Tenerife"},
            "pendientes": {"Melilla"},
            "fallo": {"Ceuta"},
            "no_admitidas": {"Santa Cruz de Tenerife"},
        }
        for filtro, nombres in esperado.items():
            with self.subTest(filtro=filtro):
                r = self.client.get(reverse("panel:provincias"), {"filtro": filtro})
                self.assertEqual(r.status_code, 200)
                self.assertEqual({x["f"].nombre for x in r.context["filas"]}, nombres)
        self.assertContains(self.client.get(reverse("panel:provincias"), {"filtro": "fallo"}), "ERROR_ICP")

    def test_desplegable_de_una_provincia(self) -> None:
        r = self.client.get(reverse("panel:provincia", args=["Burgos"]))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(len(r.context["filas"]), 6)
        filas = {d.codigo: d for d in r.context["filas"]}
        self.assertEqual(filas["4010"].alias, ("huellas",))
        self.assertEqual(filas["30"].alias, ())
        r = self.client.get(reverse("panel:provincia", args=["Burgos"]), {"grupo": "extranjeria"})
        self.assertEqual([d.codigo for d in r.context["filas"]], ["30"])
        r = self.client.get(reverse("panel:provincia", args=["Santa Cruz de Tenerife"]))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "no admitida")
        self.assertEqual(self.client.get(reverse("panel:provincia", args=["No existe"])).status_code, 404)

    def test_objetivo_del_crawler(self) -> None:
        try:
            r = self.client.post(reverse("panel:provincia_objetivo", args=["Burgos"]), {"objetivo": "si"})
            self.assertEqual(r.status_code, 303)
            with admin() as c:
                self.assertEqual(c.execute("SELECT objetivo FROM provincia WHERE nombre = 'Burgos'").fetchone()[0], True)
            r = self.client.post(reverse("panel:provincia_objetivo", args=["Burgos"]), {"objetivo": "quizá"})
            self.assertEqual(r.status_code, 303)
            self.assertContains(self.client.get(r["Location"]), "no se ha cambiado nada")
            with admin() as c:
                self.assertEqual(c.execute("SELECT objetivo FROM provincia WHERE nombre = 'Burgos'").fetchone()[0], True)
            r = self.client.post(reverse("panel:provincia_objetivo", args=["No existe"]), {"objetivo": "si"})
            self.assertEqual(r.status_code, 404)
        finally:
            with admin() as c:
                c.execute("UPDATE provincia SET objetivo = false WHERE nombre = 'Burgos'")


class MenuYAcceso(TransactionTestCase):
    RUTAS = [
        ("get", "/tramites"), ("get", "/tramites/huellas"), ("post", "/tramites/huellas"),
        ("get", "/tramites/nuevo"), ("post", "/tramites/nuevo"),
        ("get", "/tramites/importar"), ("post", "/tramites/importar"),
        ("get", "/provincias"), ("get", "/provincias/Burgos"), ("post", "/provincias/Burgos/objetivo"),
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
        with admin() as c:
            self.assertEqual(c.execute("SELECT objetivo FROM provincia WHERE nombre = 'Burgos'").fetchone()[0], False)

    def test_menu(self) -> None:
        from django.contrib.auth import get_user_model

        get_user_model().objects.create_user(USUARIO, password=PASSWORD)
        self.client.login(username=USUARIO, password=PASSWORD)
        r = self.client.get(reverse("panel:busquedas"))
        self.assertContains(r, f'href="{reverse("panel:tramites")}"')
        self.assertContains(r, "Pendiente: sin fase decidida")  # Consultas (todas)
        self.assertNotContains(r, "Llega en la fase 2d")
