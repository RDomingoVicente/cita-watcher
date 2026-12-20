"""Pestaña Logs de Actividad (fase 2d-3b; desde la 4c, de la tabla `log_motor`): filtros sin
JavaScript (también por motor), directo por SSE con Last-Event-ID (por id de fila) y
descargas. Cada test escribe los logs ficticios (logs_ejemplo.py) en la base de test."""

from __future__ import annotations

import gzip
import json
from datetime import datetime, timedelta
from unittest import mock

from panel import lecturas_logs as ll
from panel import vistas_logs
from panel.tests import datos, logs_ejemplo as ej
from panel.tests.base import ConSesion, admin


class ConLogs(ConSesion):
    def setUp(self) -> None:
        super().setUp()
        self.ahora = datetime.now(ll.MADRID)
        with admin() as c:
            self.por_dia = ej.escribir(c, self.ahora)
        self.hoy = self.ahora.date()
        self.ayer = self.hoy - timedelta(days=1)
        self.addCleanup(self._limpiar)

    @staticmethod
    def _limpiar() -> None:
        with admin() as c:
            c.execute("DELETE FROM log_motor")

    def total(self, dia) -> int:
        return len(self.por_dia[dia])


class Pantalla(ConLogs):
    def test_hoy_lo_mas_reciente_arriba_y_en_directo(self) -> None:
        r = self.client.get("/actividad/logs")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Logs del motor")
        self.assertContains(r, 'href="/actividad"')  # pestaña Resumen
        lineas = r.context["lineas"]
        self.assertContains(r, "aviso busquedas recibido; plan: 2 activa(s)")
        instantes = [ln.instante for ln in lineas]
        self.assertEqual(instantes, sorted(instantes, reverse=True))
        self.assertIsNotNone(r.context["url_directo"])
        self.assertContains(r, "/estatico/logs.js")
        self.assertContains(r, 'data-url="/actividad/logs/directo?')
        self.assertEqual(r.context["total_dia"], self.total(self.hoy))
        # Con un solo motor, ni columna ni filtro de motor.
        self.assertFalse(r.context["varios_motores"])
        self.assertNotContains(r, 'name="motor"')
        self.assertNotContains(r, "data-motor")

    def test_dia_cerrado_sin_directo(self) -> None:
        r = self.client.get(f"/actividad/logs?dia={self.ayer.isoformat()}")
        self.assertEqual(r.context["dia"], self.ayer)
        self.assertIsNone(r.context["url_directo"])
        self.assertNotContains(r, "logs.js")
        self.assertContains(r, "día cerrado")
        self.assertEqual(r.context["paginacion"]["pagina"].total, self.total(self.ayer))

    def test_dia_que_no_vale_es_hoy(self) -> None:
        for dia in ("2026-13-01", "nada", (self.hoy - timedelta(days=40)).isoformat()):
            r = self.client.get(f"/actividad/logs?dia={dia}")
            self.assertEqual(r.context["dia"], self.hoy, dia)

    def test_filtros(self) -> None:
        dia = f"dia={self.ayer.isoformat()}"
        r = self.client.get(f"/actividad/logs?{dia}&nivel=WARNING&l_tam=100")
        niveles = {ln.nivel for ln in r.context["lineas"]}
        self.assertEqual(niveles, {"WARNING", "ERROR"})
        r = self.client.get(f"/actividad/logs?{dia}&componente=breaker")
        mensajes = [ln.mensaje for ln in r.context["lineas"]]
        self.assertEqual(mensajes[0], "breaker cerrado")
        self.assertTrue(mensajes[1].startswith("WAF_RECHAZO"))
        r = self.client.get(f"/actividad/logs?{dia}&busqueda={ej.OTRA}&l_tam=100")
        self.assertTrue(r.context["lineas"])
        self.assertEqual({ln.busqueda for ln in r.context["lineas"]}, {ej.OTRA})
        # Texto sin distinguir mayúsculas, también en la traza; un support ID sí se busca.
        r = self.client.get(f"/actividad/logs?{dia}&q=PÁGINA+LENTA")
        self.assertEqual([ln.nivel for ln in r.context["lineas"]], ["ERROR"])
        self.assertContains(r, "<summary>traza</summary>", html=False)
        r = self.client.get(f"/actividad/logs?{dia}&q=18446744073709551615")
        self.assertEqual(len(r.context["lineas"]), 1)
        self.assertFalse(r.context["descartado"])
        self.assertContains(r, "Quitar filtros")

    def test_el_texto_es_literal(self) -> None:
        """% y _ no son comodines: buscar «%» no devuelve todo."""
        r = self.client.get(f"/actividad/logs?dia={self.ayer.isoformat()}&q=%25")
        self.assertEqual(r.context["lineas"], [])
        r = self.client.get(f"/actividad/logs?dia={self.ayer.isoformat()}&q=SIN_CITA&l_tam=100")
        self.assertEqual(len(r.context["lineas"]), 32)

    def test_el_sql_filtra_como_el_filtro(self) -> None:
        """Las mismas líneas que el filtro en Python, para varias combinaciones."""
        filtros = [ll.Filtro(nivel="WARNING"), ll.Filtro(busqueda=ej.BUSQUEDA, texto="acCitar"),
                   ll.Filtro(componente="recorrido", nivel="ERROR"), ll.Filtro(texto="breaker")]
        with admin() as c:
            todas = ll.del_dia(c, self.ayer, ll.Filtro(), 0, 1000).lineas
            for f in filtros:
                leidas = ll.del_dia(c, self.ayer, f, 0, 1000)
                self.assertEqual([ln.id for ln in leidas.lineas], [ln.id for ln in todas if f.acepta(ln)], f)
                self.assertEqual(leidas.total, len(leidas.lineas), f)

    def test_componente_y_busqueda_que_no_salen_ese_dia_se_ignoran(self) -> None:
        r = self.client.get("/actividad/logs?componente=otro&busqueda=nadie&motor=NADIE")
        f = r.context["filtro"]
        self.assertEqual((f.componente, f.busqueda, f.motor), ("", "", ""))
        self.assertNotContains(r, "nadie")
        self.assertNotContains(r, "NADIE")

    def test_texto_que_parece_dato_personal_no_se_busca(self) -> None:
        for q in (datos.NIE, datos.MOVIL, datos.EMAIL):
            r = self.client.get("/actividad/logs", {"q": q})
            self.assertTrue(r.context["descartado"], q)
            self.assertEqual(r.context["filtro"].texto, "")
            self.assertNotContains(r, q)
            self.assertContains(r, "parece un dato personal")

    def test_paginacion(self) -> None:
        r = self.client.get(f"/actividad/logs?dia={self.ayer.isoformat()}&l_tam=10&l_pag=2")
        self.assertEqual(len(r.context["lineas"]), 10)
        self.assertEqual(r.context["paginacion"]["pagina"].numero, 2)
        self.assertIn(f"dia={self.ayer.isoformat()}", r.context["paginacion"]["anterior"])

    def test_sin_lineas(self) -> None:
        self._limpiar()
        r = self.client.get("/actividad/logs")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Ninguna línea este día")
        self.assertEqual(r.context["dias"], [self.hoy])

    def test_resumen_enlaza_a_logs(self) -> None:
        self.assertContains(self.client.get("/actividad"), 'href="/actividad/logs"')


class VariosMotores(ConLogs):
    """Con líneas de dos motores, columna y filtro de motor (como en Búsquedas, 4b)."""

    def setUp(self) -> None:
        super().setUp()
        with admin() as c:
            ej.insertar(c, [ej.linea(self.ahora - timedelta(minutes=5), "WARNING", "vigilar",
                                     "línea del otro motor", motor="LOCAL")])

    def test_columna_y_filtro(self) -> None:
        r = self.client.get("/actividad/logs?l_tam=100")
        self.assertTrue(r.context["varios_motores"])
        self.assertEqual(r.context["motores_dia"], ["LOCAL", "NAS"])
        self.assertContains(r, 'name="motor"')
        self.assertContains(r, 'data-etiqueta="Motor">LOCAL<', html=False)
        self.assertContains(r, 'data-motor="1"')
        r = self.client.get("/actividad/logs?motor=LOCAL")
        self.assertEqual([ln.mensaje for ln in r.context["lineas"]], ["línea del otro motor"])
        self.assertIn("motor=LOCAL", r.context["url_directo"])
        r = self.client.get("/actividad/logs?motor=NAS&l_tam=100")
        self.assertEqual({ln.motor for ln in r.context["lineas"]}, {"NAS"})

    def test_descarga_con_motor(self) -> None:
        r = self.client.get("/actividad/logs/descargar?rango=dia&formato=log&motor=LOCAL")
        self.assertIn(" LOCAL WARNING vigilar", r.content.decode())
        r = self.client.get("/actividad/logs/descargar?rango=dia&formato=jsonl.gz&motor=LOCAL")
        (fila,) = [json.loads(x) for x in gzip.decompress(r.content).decode().splitlines()]
        self.assertEqual((fila["motor"], fila["mensaje"]), ("LOCAL", "línea del otro motor"))


class Directo(ConLogs):
    def leer_flujo(self, url: str, **cabeceras: str) -> str:
        with mock.patch.object(vistas_logs, "DURACION_S", 0.3), mock.patch.object(vistas_logs, "SONDEO_S", 0.05):
            r = self.client.get(url, **cabeceras)
            self.assertEqual(r.status_code, 200)
            self.assertTrue(r["Content-Type"].startswith("text/event-stream"))
            return b"".join(r).decode()

    def eventos(self, texto: str) -> list[dict]:
        salida = []
        for bloque in texto.split("\n\n"):
            ev: dict = {}
            for fila in bloque.splitlines():
                clave, _, valor = fila.partition(": ")
                if clave in ("id", "event"):
                    ev[clave] = valor
                elif clave == "data":
                    ev["data"] = json.loads(valor)
            if ev:
                salida.append(ev)
        return salida

    def ultimo(self) -> int:
        with admin() as c:
            return ll.ultimo_id(c)

    def test_solo_lo_nuevo_desde_last_event_id(self) -> None:
        desde = self.ultimo()
        with admin() as c:
            ej.anadir(c, "INFO", "nueva línea en directo")
            ultima = ej.anadir(c, "ERROR", "nuevo error en directo")
        evs = self.eventos(self.leer_flujo(f"/actividad/logs/directo?dia={self.hoy.isoformat()}&desde=0",
                                           HTTP_LAST_EVENT_ID=str(desde)))
        con_datos = [e for e in evs if "data" in e]
        self.assertEqual([e["data"]["mensaje"] for e in con_datos], ["nueva línea en directo", "nuevo error en directo"])
        self.assertTrue(con_datos[1]["data"]["grave"])
        self.assertEqual(con_datos[0]["data"]["motor"], ej.MOTOR)
        self.assertEqual(int(evs[-1]["id"]), ultima)

    def test_lo_recien_recibido_espera_al_margen(self) -> None:
        """Una fila recibida hace menos de MARGEN_DIRECTO aún no sale (ni avanza el id)."""
        desde = self.ultimo()
        with admin() as c:
            ej.anadir(c, "INFO", "todavía no", recibida=False)
        evs = self.eventos(self.leer_flujo(f"/actividad/logs/directo?dia={self.hoy.isoformat()}&desde={desde}"))
        self.assertFalse([e for e in evs if "data" in e])
        self.assertFalse([e for e in evs if "id" in e and int(e["id"]) > desde])

    def test_filtro_y_id_sin_datos(self) -> None:
        desde = self.ultimo()
        with admin() as c:
            ultima = ej.anadir(c, "INFO", "no pasa el filtro")
        evs = self.eventos(self.leer_flujo(f"/actividad/logs/directo?dia={self.hoy.isoformat()}&nivel=ERROR&desde={desde}"))
        self.assertFalse([e for e in evs if "data" in e])
        # El id avanza igual: al reconectar no se vuelve a leer lo descartado.
        self.assertEqual(int(evs[-1]["id"]), ultima)

    def test_otro_dia_avisa_y_cierra(self) -> None:
        evs = self.eventos(self.leer_flujo(f"/actividad/logs/directo?dia={self.ayer.isoformat()}"))
        self.assertEqual([e.get("event") for e in evs], ["dia"])

    def test_dia_no_valido(self) -> None:
        self.assertEqual(self.client.get("/actividad/logs/directo?dia=nada").status_code, 404)


class Descargas(ConLogs):
    def test_log_del_dia(self) -> None:
        r = self.client.get(f"/actividad/logs/descargar?dia={self.ayer.isoformat()}&rango=dia&formato=log")
        self.assertEqual(r.status_code, 200)
        self.assertIn(f'filename="motor-{self.ayer.isoformat()}.log"', r["Content-Disposition"])
        texto = r.content.decode()
        self.assertEqual(texto.count("\n") - texto.count("\n    "), self.total(self.ayer))
        self.assertIn(f"[{ej.BUSQUEDA}]", texto)
        self.assertIn("    TimeoutError: página lenta", texto)  # la traza, sangrada
        self.assertIn("cli (probar)", texto)
        self.assertNotIn(" NAS ", texto)  # con un solo motor, sin columna de motor

    def test_jsonl_gz_filtrado(self) -> None:
        r = self.client.get(f"/actividad/logs/descargar?dia={self.ayer.isoformat()}&rango=dia&formato=jsonl.gz&nivel=ERROR")
        self.assertEqual(r["Content-Type"], "application/gzip")
        self.assertIn("-filtrado.jsonl.gz", r["Content-Disposition"])
        (fila,) = [json.loads(x) for x in gzip.decompress(r.content).decode().splitlines()]
        self.assertEqual((fila["nivel"], fila["motor"], fila["busqueda"]), ("ERROR", ej.MOTOR, ej.OTRA))
        self.assertIn("TimeoutError", fila["traza"])
        self.assertTrue(fila["t"].endswith("Z"))

    def test_ultima_hora_y_siete_dias(self) -> None:
        if self.ahora.hour == 0 and self.ahora.minute < 15:
            self.skipTest("demasiado cerca de la medianoche")
        r = self.client.get("/actividad/logs/descargar?rango=hora&formato=log")
        texto = r.content.decode()
        self.assertIn("aviso busquedas recibido", texto)
        self.assertNotIn(self.ayer.strftime("%Y-%m-%d"), texto)
        r = self.client.get("/actividad/logs/descargar?rango=7d&formato=log")
        texto = r.content.decode()
        self.assertIn(self.ayer.strftime("%Y-%m-%d"), texto)
        self.assertIn(self.hoy.strftime("%Y-%m-%d"), texto)

    def test_valores_que_no_valen(self) -> None:
        r = self.client.get("/actividad/logs/descargar?rango=siempre&formato=exe")
        self.assertIn(f'filename="motor-{self.hoy.isoformat()}.log"', r["Content-Disposition"])
