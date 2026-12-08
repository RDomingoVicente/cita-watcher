"""Clientes (docs/cms-maquetas.md §6.4 y §6.5, fase 2c): listado enmascarado, alta en dos
pasos, ficha con sus trámites y baja escribiendo el alias.

Los clientes que crea cada test se borran al terminar: las tablas del motor no se vacían
entre tests.
"""

from __future__ import annotations

from datetime import timedelta

from cita_watcher.datos import busquedas, titulares
from cita_watcher.datos.nie import enmascarar_nie, letra_control
from panel import lecturas
from panel.tests import datos
from panel.tests.base import ConSesion, admin

NUEVO = "cms-nuevo"
NIE_NUEVO = "Z1234567" + letra_control("Z1234567")
CAMPOS = {
    "alias": NUEVO, "nie": NIE_NUEVO, "nombre": "Wenceslao Ruiperez Abal", "nacionalidad": "COLOMBIA",
    "movil": "+34 699 111 222", "email": "nuevo@ejemplo.test",
}


def hoy() -> str:
    return lecturas.ahora_madrid().date().isoformat()


def campos(**cambios: str) -> dict[str, str]:
    return {**CAMPOS, "consentimiento": hoy(), **cambios}


def borrar_cliente(alias: str) -> None:
    with admin() as c:
        c.execute("UPDATE busqueda SET titular_id = NULL WHERE titular_id = (SELECT id FROM titular WHERE alias = %s)",
                  (alias,))
        c.execute("DELETE FROM titular WHERE alias = %s", (alias,))


class Listado(ConSesion):
    def test_enmascarado_con_tramites(self) -> None:
        r = self.client.get("/clientes")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, enmascarar_nie(datos.NIE))
        self.assertNotContains(r, datos.NIE)
        filas = {f.alias: f for f in r.context["filas"]}
        self.assertEqual((filas[datos.ALIAS].buscando, filas[datos.ALIAS].total), (1, 3))
        self.assertEqual((filas[datos.ALIAS_2].buscando, filas[datos.ALIAS_2].total), (0, 0))
        self.assertContains(r, 'href="/clientes/nuevo"')

    def test_filtros(self) -> None:
        alias = lambda r: [f.alias for f in r.context["filas"]]  # noqa: E731
        self.assertEqual(alias(self.client.get("/clientes?filtro=buscando")), [datos.ALIAS])
        self.assertEqual(alias(self.client.get("/clientes?filtro=sin_tramites")), [datos.ALIAS_2])
        self.assertEqual(alias(self.client.get("/clientes?filtro=con_cita")), [])
        self.assertEqual(alias(self.client.get("/clientes?filtro=raro")), [datos.ALIAS, datos.ALIAS_2])

    def test_buscar_por_nombre_nie_o_alias(self) -> None:
        """Por POST; se compara dentro de la base, sin acentos ni mayúsculas (03/12/2026)."""
        casos = [
            ("OTRO", [datos.ALIAS_2]),
            ("quintanilla", [datos.ALIAS]),
            ("zacarias EBANO", [datos.ALIAS]),
            ("eulalia quiñones", [datos.ALIAS_2]),
            (datos.NIE.lower(), [datos.ALIAS]),
            (datos.NIE_2[1:7], [datos.ALIAS_2]),
            ("zacarias eulalia", []),
            ("z", []),
        ]
        for texto, esperado in casos:
            with self.subTest(texto=texto):
                r = self.client.post("/clientes", {"buscar": texto})
                self.assertEqual(r.status_code, 200)
                self.assertIn("no-store", r["Cache-Control"])
                self.assertEqual([f.alias for f in r.context["filas"]], esperado)
                if len(texto) >= 3:
                    self.assertNotContains(r, texto)  # lo buscado no vuelve a la página
        r = self.client.post("/clientes", {"buscar": "nadie-asi"})
        self.assertContains(r, "Ningún cliente coincide con la búsqueda")

    def test_filtro_por_nacionalidad(self) -> None:
        r = self.client.get("/clientes")
        self.assertContains(r, f'<option value="{datos.NACIONALIDAD}">{datos.NACIONALIDAD} (2)</option>')
        r = self.client.get(f"/clientes?nac={datos.NACIONALIDAD}&filtro=sin_tramites")
        self.assertEqual([f.alias for f in r.context["filas"]], [datos.ALIAS_2])
        r = self.client.get("/clientes?nac=ATLANTIDA")  # no es de ningún cliente: se ignora
        self.assertEqual((r.context["nac"], len(r.context["filas"])), ("", 2))


class Alta(ConSesion):
    def tearDown(self) -> None:
        borrar_cliente(NUEVO)

    def test_formulario(self) -> None:
        r = self.client.get("/clientes/nuevo")
        self.assertEqual(r.status_code, 200)
        self.assertIn("no-store", r["Cache-Control"])
        self.assertContains(r, 'autocomplete="off"')
        self.assertContains(r, '<datalist id="paises">')
        self.assertContains(r, '<option value="COLOMBIA">')
        self.assertEqual(r.context["valores"]["consentimiento"], hoy())
        self.assertEqual(r.context["valores"]["alias"], "c-0001")  # número de expediente propuesto

    def test_en_dos_pasos(self) -> None:
        # 1. Revisar: valida y enseña el resumen enmascarado; no guarda nada.
        r = self.client.post("/clientes/nuevo", {**campos(), "paso": "revisar"})
        self.assertEqual(r.status_code, 200, r.context.get("errores"))
        self.assertIn("no-store", r["Cache-Control"])
        self.assertContains(r, "Revisa el nuevo cliente")
        self.assertContains(r, enmascarar_nie(NIE_NUEVO))
        self.assertContains(r, "Wenceslao R*** A***")
        self.assertFalse(self._existe())
        # 2. Corregir: vuelve al formulario con lo escrito.
        r = self.client.post("/clientes/nuevo", {**campos(), "paso": "corregir"})
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, 'id="alias"')
        self.assertEqual(r.context["valores"]["alias"], NUEVO)
        # 3. Guardar: valida otra vez, guarda y va a la ficha.
        r = self.client.post("/clientes/nuevo", {**campos(), "paso": "guardar"})
        self.assertEqual((r.status_code, r["Location"]), (303, f"/clientes/{NUEVO}"))
        self.assertTrue(self._existe())
        with admin() as c:
            d = titulares.descifrar(c, datos.CLAVE, NUEVO)
            consentimiento = c.execute("SELECT consentimiento FROM titular WHERE alias = %s", (NUEVO,)).fetchone()
        self.assertEqual((d.nie, d.nacionalidad, d.movil), (NIE_NUEVO, "COLOMBIA", "699111222"))
        self.assertEqual(consentimiento[0].isoformat(), hoy())
        r = self.client.get(f"/clientes/{NUEVO}")
        self.assertContains(r, f"Cliente {NUEVO} dado de alta")

    def test_errores_con_422_sin_guardar(self) -> None:
        r = self.client.post("/clientes/nuevo", {"paso": "revisar"})
        self.assertEqual(r.status_code, 422)
        # Vacíos valen el tipo (NIE), el año y la caducidad (0024: opcionales).
        self.assertEqual(set(r.context["errores"]), set(titulares.CAMPOS_ALTA) - {"tipo_documento", "anno_nacimiento", "caducidad_tarjeta"})
        self.assertIn("no-store", r["Cache-Control"])
        manana = (lecturas.ahora_madrid().date() + timedelta(days=1)).isoformat()
        casos = [
            ("alias", "Mal Alias", "Alias no válido"),
            ("nie", "Y7654321A", "NIE"),
            ("tipo_documento", "dni", "Tipo de documento no válido"),
            ("anno_nacimiento", "85", "Año de nacimiento no válido"),
            ("caducidad_tarjeta", "2027-02-30", "Fecha de caducidad no válida"),
            ("nacionalidad", "Atlantis", "no figura en el desplegable"),
            ("movil", "912345678", "Móvil no válido"),
            ("email", "sin-arroba", "Email no válido"),
            ("consentimiento", manana, "no puede ser futura"),
        ]
        for campo, valor, mensaje in casos:
            with self.subTest(campo=campo):
                r = self.client.post("/clientes/nuevo", {**campos(**{campo: valor}), "paso": "guardar"})
                self.assertEqual(r.status_code, 422)
                self.assertEqual(list(r.context["errores"]), [campo])
                self.assertContains(r, mensaje, status_code=422)
        self.assertFalse(self._existe())

    def test_nie_ya_dado_de_alta(self) -> None:
        r = self.client.post("/clientes/nuevo", {**campos(nie=datos.NIE), "paso": "revisar"})
        self.assertEqual(r.status_code, 422)
        self.assertEqual(r.context["errores"]["nie"], f"Ese NIE ya está dado de alta con el alias {datos.ALIAS}.")

    def test_con_pasaporte_y_datos_opcionales(self) -> None:
        """0024 (08/12/2026): pasaporte, año de nacimiento y caducidad, cifrados; el resumen y
        la ficha no los enseñan (solo «Ver datos completos»)."""
        cuerpo = {**campos(tipo_documento="pasaporte", nie="ab1234567", anno_nacimiento="1961",
                           caducidad_tarjeta="2031-07-19"), "paso": "revisar"}
        r = self.client.post("/clientes/nuevo", cuerpo)
        self.assertEqual(r.status_code, 200, r.context.get("errores"))
        self.assertEqual(r.context["resumen"]["Documento"], "pasaporte " + enmascarar_nie("AB1234567"))
        self.assertEqual(r.context["resumen"]["Año de nacimiento"], "escrito (oculto)")
        r = self.client.post("/clientes/nuevo", {**cuerpo, "paso": "guardar"})
        self.assertEqual(r.status_code, 303)
        with admin() as c:
            d = titulares.descifrar(c, datos.CLAVE, NUEVO)
        self.assertEqual((d.tipo_documento, d.nie, d.anno_nacimiento, d.caducidad_tarjeta.isoformat()),  # type: ignore[union-attr]
                         ("pasaporte", "AB1234567", 1961, "2031-07-19"))
        r = self.client.get(f"/clientes/{NUEVO}")
        self.assertContains(r, "Pasaporte")
        self.assertContains(r, "guardado (oculto)")
        for dato in ("AB1234567", "1961", "19/07/2031", "2031-07-19"):
            self.assertNotContains(r, dato)
        r = self.client.post(f"/clientes/{NUEVO}/datos")
        self.assertContains(r, "AB1234567")
        self.assertContains(r, "1961")
        self.assertContains(r, "19/07/2031")
        # Un trámite que se pide con NIE no admite a este cliente.
        r = self.client.post("/busquedas/nueva", {"cliente": NUEVO, "perfil": "burgos-huella-tie", "nombre": "cms-pas"})
        self.assertContains(r, "se pide con NIE y el cliente está dado de alta con pasaporte", status_code=422)
        with admin() as c:
            self.assertIsNone(c.execute("SELECT 1 FROM busqueda WHERE nombre = 'cms-pas'").fetchone())

    def _existe(self) -> bool:
        with admin() as c:
            return titulares.existe(c, NUEVO)


class Ficha(ConSesion):
    def test_ficha_y_tramites(self) -> None:
        r = self.client.get(f"/clientes/{datos.ALIAS}")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, enmascarar_nie(datos.NIE))
        estados = {t.busqueda: t.estado for t in r.context["p"].tramites}
        self.assertEqual(estados, {datos.ACTIVA: "EN CURSO", datos.SIN_HORARIO: "SIN HORARIO",
                                   datos.PAUSADA: "PAUSADA"})
        self.assertContains(r, f'href="/busquedas/nueva?cliente={datos.ALIAS}"')
        r = self.client.get(f"/clientes/{datos.ALIAS}?estado=en_curso")
        self.assertEqual([t.busqueda for t in r.context["tramites"]], [datos.ACTIVA])

    def test_reserva_confirmada_es_proxima_cita(self) -> None:
        with admin() as c:
            cid = c.execute(
                "SELECT c.id FROM consulta c JOIN busqueda b ON b.id = c.busqueda_id WHERE b.nombre = %s",
                (datos.PAUSADA,),
            ).fetchone()[0]
            c.execute("INSERT INTO sesion_reserva (consulta_id, abierta, cerrada, resultado) "
                      "VALUES (%s, now() - interval '3 days', now() - interval '3 days', 'confirmada')", (cid,))
            c.execute("INSERT INTO cita_reservada (consulta_id, localizador, fecha_cita, hora_cita, oficina, origen) "
                      "VALUES (%s, 'LOC123', current_date + 40, '11:15', 'CNP FICTICIA', 'detector')", (cid,))
        try:
            r = self.client.get(f"/clientes/{datos.ALIAS}?estado=reservadas")
            [t] = r.context["tramites"]
            self.assertEqual((t.busqueda, t.estado, t.cita.localizador), (datos.PAUSADA, "RESERVADA", "LOC123"))
            r = self.client.get("/clientes?filtro=con_cita")
            self.assertEqual([f.alias for f in r.context["filas"]], [datos.ALIAS])
            self.assertContains(r, "11:15")
        finally:
            with admin() as c:
                c.execute("DELETE FROM cita_reservada WHERE consulta_id = %s", (cid,))
                c.execute("DELETE FROM sesion_reserva WHERE consulta_id = %s", (cid,))

    def test_no_existe(self) -> None:
        self.assertEqual(self.client.get("/clientes/no-existe").status_code, 404)
        self.assertEqual(self.client.post("/clientes/no-existe/baja", {"confirmacion": "no-existe"}).status_code, 404)


class Baja(ConSesion):
    def setUp(self) -> None:
        super().setUp()
        with admin() as c:
            titulares.guardar(c, datos.CLAVE, titulares.DatosTitular(
                NUEVO, NIE_NUEVO, "Wenceslao Ruiperez Abal", "COLOMBIA", "699111222", "nuevo@ejemplo.test",
                lecturas.ahora_madrid().date()))
            busquedas.alta(c, "cms-baja", "burgos-huella-tie", NUEVO, origen=datos.ORIGEN)

    def tearDown(self) -> None:
        borrar_cliente(NUEVO)
        with admin() as c:
            c.execute("DELETE FROM busqueda_evento WHERE busqueda_id = (SELECT id FROM busqueda WHERE nombre = 'cms-baja')")
            c.execute("DELETE FROM busqueda WHERE nombre = 'cms-baja'")

    def test_confirmacion_incorrecta_no_borra(self) -> None:
        r = self.client.post(f"/clientes/{NUEVO}/baja", {"confirmacion": "cms"}, follow=True)
        self.assertContains(r, "no se ha borrado nada")
        with admin() as c:
            self.assertTrue(titulares.existe(c, NUEVO))

    def test_baja(self) -> None:
        r = self.client.post(f"/clientes/{NUEVO}/baja", {"confirmacion": NUEVO})
        self.assertEqual((r.status_code, r["Location"]), (303, "/clientes"))
        with admin() as c:
            self.assertFalse(titulares.existe(c, NUEVO))
            self.assertEqual(c.execute("SELECT activa, titular_id FROM busqueda WHERE nombre = 'cms-baja'").fetchone(),
                             (False, None))
            self.assertEqual(c.execute(
                "SELECT e.origen FROM busqueda_evento e JOIN busqueda b ON b.id = e.busqueda_id "
                "WHERE b.nombre = 'cms-baja' AND e.evento = 'titular_baja'").fetchall(), [("cms",)])
        r = self.client.get("/clientes")
        self.assertContains(r, f"Cliente {NUEVO} dado de baja")
        self.assertContains(r, "cms-baja")


EVENTOS = "SELECT e.campos, e.origen FROM titular_evento e JOIN titular t ON t.id = e.titular_id WHERE t.alias = %s"


class Edicion(ConSesion):
    """Edición (03/12/2026): campos vacíos = no cambian; sin búsquedas, todo; con búsquedas,
    solo móvil, correo y consentimiento; el alias nunca."""

    def setUp(self) -> None:
        super().setUp()
        with admin() as c:
            titulares.guardar(c, datos.CLAVE, titulares.DatosTitular(
                NUEVO, NIE_NUEVO, "Wenceslao Ruiperez Abal", "COLOMBIA", "699111222", "nuevo@ejemplo.test",
                lecturas.ahora_madrid().date()))

    def tearDown(self) -> None:
        borrar_cliente(NUEVO)
        with admin() as c:
            c.execute("DELETE FROM busqueda_evento WHERE busqueda_id = (SELECT id FROM busqueda WHERE nombre = 'cms-edicion')")
            c.execute("DELETE FROM busqueda WHERE nombre = 'cms-edicion'")

    def test_formulario_vacio_con_lo_actual_enmascarado(self) -> None:
        r = self.client.get(f"/clientes/{NUEVO}/editar")
        self.assertEqual(r.status_code, 200)
        self.assertIn("no-store", r["Cache-Control"])
        self.assertEqual(r.context["editables"], titulares.CAMPOS_EDICION)
        self.assertContains(r, f"(ahora {enmascarar_nie(NIE_NUEVO)})")
        self.assertContains(r, "(ahora Wenceslao R*** A***)")
        self.assertNotContains(r, NIE_NUEVO)
        self.assertNotContains(r, "699111222")
        self.assertNotContains(r, 'name="alias"')

    def test_revisar_y_guardar(self) -> None:
        cuerpo = {"paso": "revisar", "nie": "", "nombre": "", "nacionalidad": "", "movil": "655 444 333",
                  "email": "", "consentimiento": ""}
        r = self.client.post(f"/clientes/{NUEVO}/editar", cuerpo)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.context["resumen"], {"Móvil": "******333"})
        r = self.client.post(f"/clientes/{NUEVO}/editar", {**cuerpo, "paso": "corregir"})
        self.assertIsNone(r.context["resumen"])
        r = self.client.post(f"/clientes/{NUEVO}/editar", {**cuerpo, "paso": "guardar"})
        self.assertEqual((r.status_code, r["Location"]), (303, f"/clientes/{NUEVO}"))
        with admin() as c:
            self.assertEqual(titulares.descifrar(c, datos.CLAVE, NUEVO).movil, "655444333")
            self.assertEqual(c.execute(EVENTOS, (NUEVO,)).fetchall(), [(["movil"], "cms")])
        r = self.client.get(f"/clientes/{NUEVO}")
        self.assertContains(r, f"Cliente {NUEVO}: cambiado móvil.")
        self.assertContains(r, "Última edición")

    def test_anno_y_caducidad(self) -> None:
        """0024: se añaden sin enseñar el valor en el resumen; el registro, sin valores."""
        cuerpo = {"paso": "revisar", "anno_nacimiento": "1961", "caducidad_tarjeta": "2031-07-19"}
        r = self.client.post(f"/clientes/{NUEVO}/editar", cuerpo)
        self.assertEqual(r.status_code, 200, r.context.get("errores"))
        self.assertEqual(r.context["resumen"], {"Año de nacimiento": "escrito (oculto)",
                                                "Caducidad de la tarjeta": "escrito (oculto)"})
        r = self.client.post(f"/clientes/{NUEVO}/editar", {**cuerpo, "paso": "guardar"})
        self.assertEqual(r.status_code, 303)
        with admin() as c:
            d = titulares.descifrar(c, datos.CLAVE, NUEVO)
            self.assertEqual(c.execute(EVENTOS, (NUEVO,)).fetchall(), [(["anno_nacimiento", "caducidad_tarjeta"], "cms")])
        self.assertEqual(d.anno_nacimiento, 1961)
        r = self.client.get(f"/clientes/{NUEVO}/editar")
        self.assertContains(r, "(ahora guardado, oculto)")
        self.assertNotContains(r, "1961")

    def test_sin_cambios_y_errores(self) -> None:
        r = self.client.post(f"/clientes/{NUEVO}/editar", {"paso": "revisar"})
        self.assertContains(r, "No has escrito ningún cambio", status_code=422)
        r = self.client.post(f"/clientes/{NUEVO}/editar", {"paso": "guardar", "movil": "12", "nie": datos.NIE})
        self.assertEqual(r.status_code, 422)
        self.assertEqual(set(r.context["errores"]), {"movil", "nie"})  # el NIE ya es de otro cliente
        with admin() as c:
            self.assertEqual(c.execute(EVENTOS, (NUEVO,)).fetchall(), [])

    def test_con_busquedas_solo_contacto(self) -> None:
        with admin() as c:
            busquedas.alta(c, "cms-edicion", "burgos-huella-tie", NUEVO, origen=datos.ORIGEN)
        r = self.client.get(f"/clientes/{NUEVO}/editar")
        self.assertEqual(r.context["editables"], titulares.CAMPOS_SIEMPRE)
        self.assertContains(r, "Tiene búsquedas")
        self.assertNotContains(r, 'name="nie"')
        # Aunque se fuerce el POST, el servidor no lo deja.
        r = self.client.post(f"/clientes/{NUEVO}/editar", {"paso": "guardar", "nombre": "Otro Nombre Cualquiera"})
        self.assertEqual(r.status_code, 422)
        with admin() as c:
            self.assertEqual(titulares.descifrar(c, datos.CLAVE, NUEVO).nombre, "Wenceslao Ruiperez Abal")

    def test_no_existe(self) -> None:
        self.assertEqual(self.client.get("/clientes/no-existe/editar").status_code, 404)
