"""Actividad del sistema, pestaña Resumen (fase 2d-3a, §6.10): indicadores, breaker de 7
días y eventos unificados con filtros, periodo y paginación. Solo lectura.

Los datos ficticios (datos.crear) traen un breaker abierto y cerrado hace un día, avisos de
ntfy (uno no entregado de hace más de 24 h) y un problema `waf` resuelto. Los tests que
añaden filas las borran al terminar."""

from __future__ import annotations

from datetime import timedelta

from panel import lecturas, lecturas_actividad as la
from panel.tests import datos
from panel.tests.base import ConSesion, admin


class Actividad(ConSesion):
    def test_pantalla(self) -> None:
        r = self.client.get("/actividad")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Breaker · últimos 7 días")
        self.assertContains(r, "Eventos")
        i = r.context["i"]
        self.assertIsNone(i.breaker_hasta)
        self.assertIsNotNone(i.ultimo_cierre)
        self.assertEqual(i.aperturas, 1)
        self.assertEqual(i.minutos_bloqueados, 15)  # cerrado 15 min después de abrirse
        self.assertEqual(i.avisos_fallidos, 0)  # el no entregado es de hace más de 24 h
        self.assertEqual(len(r.context["dias"]), la.DIAS_BREAKER)
        self.assertEqual(sum(d.minutos for d in r.context["dias"]), 15)
        # La barra lateral ya enlaza a la sección.
        self.assertContains(r, 'href="/actividad"')

    def test_eventos_unificados_y_recuentos(self) -> None:
        r = self.client.get("/actividad?periodo=7d")
        cuentas = {f["clave"]: f["n"] for f in r.context["filtros_tipo"]}
        self.assertEqual(cuentas["breaker"], 2)  # abierto y cerrado
        self.assertEqual(cuentas["avisos"], len(datos.AVISOS))
        self.assertEqual(cuentas["problemas"], 2)  # waf: se abre y se resuelve
        self.assertGreaterEqual(cuentas["busquedas"], 1)
        self.assertEqual(cuentas["todos"], sum(n for c, n in cuentas.items() if c != "todos"))
        instantes = [e.instante for e in r.context["eventos"]]
        self.assertEqual(instantes, sorted(instantes, reverse=True))
        # Lo más reciente son las versiones de parámetros (migraciones y tests de la 2d-2): el
        # breaker y los avisos, de hace días, se buscan con su filtro.
        r = self.client.get("/actividad?periodo=7d&tipo=breaker")
        self.assertEqual([e.tipo for e in r.context["eventos"]], ["breaker", "breaker"])
        self.assertContains(r, "abierto · pausa de 15 min")
        r = self.client.get("/actividad?periodo=7d&tipo=avisos")
        self.assertContains(r, "no entregado (URLError)")

    def test_filtro_por_tipo_y_origen(self) -> None:
        r = self.client.get("/actividad?tipo=avisos")
        self.assertEqual({e.tipo for e in r.context["eventos"]}, {"avisos"})
        self.assertEqual(r.context["paginacion"]["pagina"].total, len(datos.AVISOS))
        r = self.client.get("/actividad?origen=cms&tipo=breaker")
        self.assertEqual(r.context["eventos"], [])
        self.assertContains(r, "Ningún evento")
        # Un valor que no se entiende vuelve al de por defecto.
        r = self.client.get("/actividad?tipo=otro&origen=nadie")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(next(f for f in r.context["filtros_tipo"] if f["clave"] == "todos")["on"])

    def test_paginacion(self) -> None:
        r = self.client.get("/actividad?tipo=avisos&e_tam=10&e_pag=1")
        self.assertEqual(len(r.context["eventos"]), len(datos.AVISOS))
        r = self.client.get("/actividad?e_tam=10&e_pag=999")
        self.assertEqual(r.context["paginacion"]["pagina"].numero, r.context["paginacion"]["pagina"].paginas)

    def test_periodo_hoy_sin_eventos_viejos(self) -> None:
        r = self.client.get("/actividad?periodo=hoy&tipo=breaker")
        self.assertEqual(r.context["eventos"], [])

    def test_aviso_no_entregado_reciente_pide_atencion(self) -> None:
        with admin() as c:
            aid = c.execute(
                "INSERT INTO aviso (canal, prioridad, titulo, entregado, error) "
                "VALUES ('cita', 5, 'CITA · prueba', false, 'HTTP 502') RETURNING id"
            ).fetchone()[0]
        try:
            r = self.client.get("/actividad")
            self.assertEqual(r.context["i"].avisos_fallidos, 1)
            self.assertGreaterEqual(r.context["i"].atencion, 1)
            self.assertContains(r, "1 aviso ntfy no entregado")
            self.assertGreaterEqual(r.context["atencion"], 1)  # contador de la barra lateral
        finally:
            with admin() as c:
                c.execute("DELETE FROM aviso WHERE id = %s", (aid,))

    def test_breaker_abierto(self) -> None:
        with admin() as c:
            bid = c.execute(
                "INSERT INTO breaker_evento (abierto, causa, espera) "
                "VALUES (now() - interval '5 minutes', 'WAF_RECHAZO', interval '1 hour') RETURNING id"
            ).fetchone()[0]
        try:
            r = self.client.get("/actividad")
            i = r.context["i"]
            self.assertIsNotNone(i.breaker_hasta)
            self.assertContains(r, "Abierto")
            self.assertEqual(i.aperturas, 2)
            self.assertIn(i.minutos_bloqueados, (19, 20, 21))  # 15 de antes + los 5 de esta
            hoy = r.context["dias"][-1]
            self.assertTrue(hoy.tramos)
        finally:
            with admin() as c:
                c.execute("DELETE FROM breaker_evento WHERE id = %s", (bid,))

    def test_problema_de_una_busqueda_sale_con_su_nombre(self) -> None:
        with admin() as c:
            pid = c.execute(
                "INSERT INTO aviso_problema (clave) SELECT 'racha:' || id FROM busqueda WHERE nombre = %s RETURNING id",
                (datos.ACTIVA,),
            ).fetchone()[0]
        try:
            r = self.client.get("/actividad?tipo=problemas")
            self.assertTrue(any(e.quien == datos.ACTIVA and "racha" in e.texto for e in r.context["eventos"]))
        finally:
            with admin() as c:
                c.execute("DELETE FROM aviso_problema WHERE id = %s", (pid,))


class BreakerDias(ConSesion):
    def test_tramo_que_cruza_la_medianoche(self) -> None:
        ahora = lecturas.ahora_madrid()
        hoy0 = ahora.replace(hour=0, minute=0, second=0, microsecond=0)
        if ahora - hoy0 < timedelta(minutes=30):
            self.skipTest("demasiado cerca de la medianoche")
        with admin() as c:
            bid = c.execute(
                "INSERT INTO breaker_evento (abierto, cerrado, causa, espera) "
                "VALUES (%s, %s, 'WAF_RECHAZO', interval '1 hour') RETURNING id",
                (hoy0 - timedelta(minutes=10), hoy0 + timedelta(minutes=20)),
            ).fetchone()[0]
        try:
            with admin() as c:
                dias = la.breaker_dias(c, ahora)
            self.assertEqual(dias[-1].minutos, 20)
            self.assertGreaterEqual(dias[-2].minutos, 10)
            self.assertEqual(dias[-1].tramos[0].x, "0.00%")
        finally:
            with admin() as c:
                c.execute("DELETE FROM breaker_evento WHERE id = %s", (bid,))
