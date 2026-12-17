"""Pantalla de búsquedas (docs/cms-maquetas.md §6.1): listado, periodo, filtros,
paginación, detalle de consultas, activar y pausar."""

from __future__ import annotations

from django.urls import reverse

from cita_watcher.datos import CANAL_BUSQUEDAS
from panel.tests import datos
from panel.tests.base import ConSesion, admin, busqueda, eventos


class Listado(ConSesion):
    def test_listado_con_estados_tramite_y_ventana(self) -> None:
        r = self.client.get("/")
        self.assertEqual(r.status_code, 200)
        for esperado in (datos.ACTIVA, datos.SIN_HORARIO, datos.PAUSADA, "cliente ficticio", "ACTIVA",
                         "PAUSADA", "SIN HORARIO", "burgos-huella-tie · 4010", "Burgos · cualquier oficina",
                         "L–D 00:00–23:59", "nunca consultada"):
            self.assertContains(r, esperado)
        self.assertContains(r, f'href="/busquedas/{datos.SIN_HORARIO}/horario">Definir horario</a>', html=False)
        self.assertContains(r, f'href="/busquedas/{datos.ACTIVA}/horario">Horario</a>', html=False)
        self.assertNotContains(r, "con la CLI")

    def test_filtros_de_busqueda_con_recuento(self) -> None:
        r = self.client.get("/")
        cuentas = {f["clave"]: f["n"] for f in r.context["filtros"]}
        self.assertEqual(cuentas, {"todas": 3, "activa": 1, "pausada": 1, "sin_horario": 1, "anulada": 0})
        r = self.client.get("/?estado=pausada")
        self.assertEqual([f.nombre for f in r.context["filas"]], [datos.PAUSADA])
        r = self.client.get("/?estado=inventado")
        self.assertEqual(len(r.context["filas"]), 3)

    def test_indicadores_del_periodo(self) -> None:
        r = self.client.get("/?periodo=7d")
        ind = r.context["indicadores"]
        self.assertEqual(ind.consultas, len(datos.CONSULTAS) + 1)
        self.assertEqual(ind.hay_cita, 1)
        self.assertEqual(ind.waf, 1)
        self.assertEqual(ind.incidencias, 2)  # ERROR_RED y ERROR_ICP
        self.assertEqual(ind.aperturas_breaker, 1)
        self.assertIsNone(ind.breaker_hasta)

    def test_periodo_hoy_cuenta_las_de_hoy_en_madrid(self) -> None:
        with admin() as c:
            esperado = c.execute(
                "SELECT count(*) FROM consulta WHERE (inicio AT TIME ZONE 'Europe/Madrid')::date "
                "= (now() AT TIME ZONE 'Europe/Madrid')::date"
            ).fetchone()[0]
        r = self.client.get("/?periodo=hoy")
        self.assertEqual(r.context["periodo"].n_dias, 1)
        self.assertEqual(r.context["indicadores"].consultas, esperado)

    def test_rango_y_valores_raros_no_rompen(self) -> None:
        for consulta in ("?periodo=rango&desde=2026-11-01&hasta=2026-11-03", "?desde=basura", "?periodo=99d",
                         "?b_tam=7&b_pag=-3", "?c_tam=abc&c_pag=9999", "?busqueda=no-existe",
                         "?periodo=rango&desde=2026-12-31&hasta=2020-01-01"):
            with self.subTest(consulta=consulta):
                self.assertEqual(self.client.get("/" + consulta).status_code, 200)
        r = self.client.get("/?periodo=rango&desde=2026-11-01&hasta=2026-11-03")
        self.assertEqual(r.context["periodo"].n_dias, 3)
        self.assertContains(r, 'name="desde"')

    def test_paginacion_de_busquedas(self) -> None:
        r = self.client.get("/?b_tam=10")
        self.assertEqual(r.context["paginacion"]["pagina"].texto, "1–3 de 3")
        self.assertIsNone(r.context["paginacion"]["siguiente"])


class Detalle(ConSesion):
    def test_por_defecto_la_primera_y_al_elegir_otra(self) -> None:
        r = self.client.get("/?periodo=7d")
        self.assertEqual(r.context["seleccion"].nombre, r.context["filas"][0].nombre)
        r = self.client.get(f"/?periodo=7d&busqueda={datos.ACTIVA}")
        self.assertEqual(r.context["detalle"]["fila"].nombre, datos.ACTIVA)
        cuentas = {f["clave"]: f["n"] for f in r.context["detalle"]["filtros"]}
        self.assertEqual(cuentas, {"todos": 9, "SIN_CITA": 5, "HAY_CITA": 1, "inc": 2, "WAF_RECHAZO": 1})
        self.assertContains(r, "Consultas de")

    def test_filtro_de_incidencias(self) -> None:
        r = self.client.get(f"/?periodo=7d&busqueda={datos.ACTIVA}&c_estado=inc")
        self.assertEqual({c.estado for c in r.context["detalle"]["consultas"]}, {"ERROR_RED", "ERROR_ICP"})

    def test_filtro_sin_resultados_muestra_texto(self) -> None:
        r = self.client.get(f"/?periodo=7d&busqueda={datos.PAUSADA}&c_estado=HAY_CITA")
        self.assertEqual(r.context["detalle"]["consultas"], [])
        self.assertContains(r, "Ninguna consulta con este estado en el periodo.")
        r = self.client.get(f"/?busqueda={datos.SIN_HORARIO}")
        self.assertContains(r, "no se ha consultado nunca: no tiene horario")

    def test_cambiar_de_busqueda_vuelve_a_todos(self) -> None:
        r = self.client.get(f"/?busqueda={datos.ACTIVA}&c_estado=inc&c_pag=2")
        fila = next(f for f in r.context["filas"] if f.nombre == datos.PAUSADA)
        self.assertNotIn("c_estado", fila.url_sel)
        self.assertNotIn("c_pag", fila.url_sel)

    def test_paginacion_de_consultas(self) -> None:
        r = self.client.get(f"/?periodo=7d&busqueda={datos.ACTIVA}&c_tam=10")
        self.assertEqual(r.context["detalle"]["paginacion"]["pagina"].texto, "1–9 de 9")
        consultas = r.context["detalle"]["consultas"]
        self.assertEqual(consultas, sorted(consultas, key=lambda c: c.inicio, reverse=True))

    def test_pantalla_de_consultas_del_movil(self) -> None:
        r = self.client.get(reverse("panel:consultas", args=[datos.ACTIVA]) + "?periodo=7d")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(len(r.context["detalle"]["consultas"]), 9)
        self.assertEqual(self.client.get(reverse("panel:consultas", args=["no-existe"])).status_code, 404)


class Cabecera(ConSesion):
    def test_chips(self) -> None:
        r = self.client.get("/")
        textos = [c["texto"] for c in r.context["chips"]]
        self.assertTrue(any(t.startswith("último recorrido") for t in textos), textos)
        self.assertIn("AS3352", " ".join(textos))
        self.assertIn("breaker cerrado", textos)
        self.assertTrue(any(t.startswith("franja ") for t in textos), textos)
        self.assertTrue(any(t.startswith("próximo no antes de") for t in textos), textos)
        self.assertNotIn("vigilar", textos)


class ActivarYPausar(ConSesion):
    def test_pausar_y_activar_avisan_al_motor(self) -> None:
        with admin() as oyente:
            oyente.execute(f"LISTEN {CANAL_BUSQUEDAS}")
            r = self.client.post(reverse("panel:pausar", args=[datos.ACTIVA]), {"volver": "/?estado=activa"})
            self.assertEqual(r.status_code, 303)
            self.assertEqual(r["Location"], "/?estado=activa")
            self.assertEqual(busqueda(datos.ACTIVA)[0], False)
            self.assertEqual(len(list(oyente.notifies(timeout=2, stop_after=1))), 1)
            r = self.client.post(reverse("panel:activar", args=[datos.ACTIVA]), follow=True)
            self.assertContains(r, "activada")
            self.assertEqual(busqueda(datos.ACTIVA)[0], True)
        self.assertEqual(eventos(datos.ACTIVA)[-2:], [("desactivada", "cms"), ("activada", "cms")])

    def test_activar_sin_horario_da_error(self) -> None:
        r = self.client.post(reverse("panel:activar", args=[datos.SIN_HORARIO]), follow=True)
        self.assertContains(r, "no tiene horario")
        self.assertEqual(busqueda(datos.SIN_HORARIO)[0], False)

    def test_varias_activas_a_la_vez(self) -> None:
        """El motor limita las sesiones nuevas entre todas (sesion.nueva_min_s, 0015)."""
        try:
            r = self.client.post(reverse("panel:activar", args=[datos.PAUSADA]), follow=True)
            self.assertContains(r, "activada")
            self.assertEqual((busqueda(datos.PAUSADA)[0], busqueda(datos.ACTIVA)[0]), (True, True))
            r = self.client.post(reverse("panel:activar", args=[datos.ACTIVA]), follow=True)
            self.assertContains(r, "ya estaba activa")
        finally:
            self.client.post(reverse("panel:pausar", args=[datos.PAUSADA]))
        self.assertEqual(busqueda(datos.PAUSADA)[0], False)

    def test_activar_una_que_no_existe(self) -> None:
        r = self.client.post(reverse("panel:activar", args=["no-existe"]), follow=True)
        self.assertContains(r, "no existe la búsqueda")

    def test_volver_solo_dentro_del_cms(self) -> None:
        for volver in ("https://ejemplo.test/", "//ejemplo.test/", "javascript:alert(1)"):
            with self.subTest(volver=volver):
                r = self.client.post(reverse("panel:pausar", args=[datos.PAUSADA]), {"volver": volver})
                self.assertEqual(r["Location"], reverse("panel:busquedas"))

    def test_get_no_cambia_nada(self) -> None:
        self.assertEqual(self.client.get(reverse("panel:pausar", args=[datos.ACTIVA])).status_code, 405)
        self.assertEqual(busqueda(datos.ACTIVA)[0], True)


def accion(nombre: str) -> str:
    with admin() as c:
        fila = c.execute("SELECT accion FROM busqueda WHERE nombre = %s", (nombre,)).fetchone()
    assert fila is not None
    return fila[0]


class AnteUnaCita(ConSesion):
    """Fase 3d (motor 0029, CMS 0011): reservar o solo avisar, desde el listado."""

    def test_columna_y_boton_en_el_listado(self) -> None:
        r = self.client.get("/")
        self.assertContains(r, "Ante una cita")
        self.assertContains(r, "RESERVAR")
        self.assertContains(r, f'action="/busquedas/{datos.ACTIVA}/accion"', html=False)
        self.assertContains(r, "Pasar a solo avisar")
        self.assertEqual({f.accion for f in r.context["filas"]}, {"reservar"})

    def test_cambiar_avisa_al_motor_y_queda_en_el_historial(self) -> None:
        url = reverse("panel:accion", args=[datos.ACTIVA])
        try:
            with admin() as oyente:
                oyente.execute(f"LISTEN {CANAL_BUSQUEDAS}")
                r = self.client.post(url, {"accion": "detectar", "volver": "/?estado=activa"})
                self.assertEqual(r.status_code, 303)
                self.assertEqual(r["Location"], "/?estado=activa")
                self.assertEqual(accion(datos.ACTIVA), "detectar")
                self.assertEqual(len(list(oyente.notifies(timeout=2, stop_after=1))), 1)
            r = self.client.get("/")
            self.assertContains(r, "ante una cita, solo avisar")
            self.assertContains(r, "SOLO AVISAR")
            self.assertContains(r, "Pasar a reservar")
            r = self.client.post(url, {"accion": "detectar"}, follow=True)
            self.assertContains(r, "ya estaba en «solo avisar»")
        finally:
            self.client.post(url, {"accion": "reservar"})
        self.assertEqual(accion(datos.ACTIVA), "reservar")
        self.assertEqual(eventos(datos.ACTIVA)[-2:], [("modo_detectar", "cms"), ("modo_reservar", "cms")])

    def test_valor_invalido_o_busqueda_inexistente(self) -> None:
        r = self.client.post(reverse("panel:accion", args=[datos.ACTIVA]), {"accion": "comprar"}, follow=True)
        self.assertContains(r, "acción no válida")
        self.assertEqual(accion(datos.ACTIVA), "reservar")
        r = self.client.post(reverse("panel:accion", args=["no-existe"]), {"accion": "detectar"}, follow=True)
        self.assertContains(r, "no existe la búsqueda")

    def test_get_no_cambia_nada(self) -> None:
        self.assertEqual(self.client.get(reverse("panel:accion", args=[datos.ACTIVA])).status_code, 405)
