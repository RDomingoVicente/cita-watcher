"""Pestaña Logs de Actividad (fase 2d-3b): lectura de los logs JSON del motor, filtros sin
JavaScript, directo por SSE con Last-Event-ID y descargas. Sin base de datos: cada test
escribe los logs ficticios (logs_ejemplo.py) en una carpeta temporal."""

from __future__ import annotations

import gzip
import json
import os
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from panel import lecturas_logs as ll
from panel import vistas_logs
from panel.tests import datos, logs_ejemplo as ej
from panel.tests.base import ConSesion


class ConLogs(ConSesion):
    def setUp(self) -> None:
        super().setUp()
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.ahora = datetime.now(ll.MADRID)
        ej.escribir(self.base, self.ahora)
        self.hoy = self.ahora.date()
        self.ayer = self.hoy - timedelta(days=1)
        entorno = mock.patch.dict(os.environ, {"CITA_LOGS_DIR": str(self.base)})
        entorno.start()
        self.addCleanup(entorno.stop)
        self.addCleanup(self._tmp.cleanup)

    def lineas_fichero(self, dia) -> list[str]:
        return (self.base / f"{dia.isoformat()}.jsonl").read_text(encoding="utf-8").splitlines()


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
        self.assertEqual(r.context["total_dia"], len(self.lineas_fichero(self.hoy)))

    def test_dia_cerrado_sin_directo(self) -> None:
        r = self.client.get(f"/actividad/logs?dia={self.ayer.isoformat()}")
        self.assertEqual(r.context["dia"], self.ayer)
        self.assertIsNone(r.context["url_directo"])
        self.assertNotContains(r, "logs.js")
        self.assertContains(r, "día cerrado")
        self.assertEqual(r.context["paginacion"]["pagina"].total, len(self.lineas_fichero(self.ayer)))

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

    def test_componente_y_busqueda_que_no_salen_ese_dia_se_ignoran(self) -> None:
        r = self.client.get("/actividad/logs?componente=otro&busqueda=nadie")
        self.assertEqual((r.context["filtro"].componente, r.context["filtro"].busqueda), ("", ""))
        self.assertNotContains(r, "nadie")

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

    def test_sin_directorio(self) -> None:
        with mock.patch.dict(os.environ, {"CITA_LOGS_DIR": str(self.base / "no-existe")}):
            r = self.client.get("/actividad/logs")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "no ve el directorio de logs")
        self.assertContains(r, "Ninguna línea este día")

    def test_resumen_enlaza_a_logs(self) -> None:
        self.assertContains(self.client.get("/actividad"), 'href="/actividad/logs"')


class Lectura(ConLogs):
    def test_linea_a_medio_escribir_se_deja_para_luego(self) -> None:
        f = self.base / f"{self.hoy.isoformat()}.jsonl"
        tam = f.stat().st_size
        with f.open("a", encoding="utf-8") as fh:
            fh.write('{"t": "2026-12-07T10:00:00.000Z", "nivel": "INFO", "mens')
        lectura = ll.leer(self.base, self.hoy)
        self.assertEqual(lectura.fin, tam)
        with f.open("a", encoding="utf-8") as fh:
            fh.write('aje": "completa"}\nno es json\n')
        resto = ll.leer(self.base, self.hoy, lectura.fin)
        self.assertEqual([ln.mensaje for ln in resto.lineas], ["completa"])  # la que no es JSON, fuera
        self.assertEqual(resto.fin, f.stat().st_size)

    def test_posicion_mas_alla_del_final_vuelve_al_principio(self) -> None:
        lectura = ll.leer(self.base, self.hoy, 10**9)
        self.assertEqual(len(lectura.lineas), len(self.lineas_fichero(self.hoy)))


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

    def test_solo_lo_nuevo_desde_last_event_id(self) -> None:
        f = self.base / f"{self.hoy.isoformat()}.jsonl"
        tam = f.stat().st_size
        ej.anadir(self.base, "INFO", "nueva línea en directo")
        ej.anadir(self.base, "ERROR", "nuevo error en directo")
        evs = self.eventos(self.leer_flujo(f"/actividad/logs/directo?dia={self.hoy.isoformat()}&desde=0",
                                           HTTP_LAST_EVENT_ID=str(tam)))
        con_datos = [e for e in evs if "data" in e]
        self.assertEqual([e["data"]["mensaje"] for e in con_datos], ["nueva línea en directo", "nuevo error en directo"])
        self.assertTrue(con_datos[1]["data"]["grave"])
        self.assertEqual(int(evs[-1]["id"]), f.stat().st_size)

    def test_filtro_y_id_sin_datos(self) -> None:
        f = self.base / f"{self.hoy.isoformat()}.jsonl"
        tam = f.stat().st_size
        ej.anadir(self.base, "INFO", "no pasa el filtro")
        evs = self.eventos(self.leer_flujo(f"/actividad/logs/directo?dia={self.hoy.isoformat()}&nivel=ERROR&desde={tam}"))
        self.assertFalse([e for e in evs if "data" in e])
        # El id avanza igual: al reconectar no se vuelve a leer lo descartado.
        self.assertEqual(int(evs[-1]["id"]), f.stat().st_size)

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
        self.assertEqual(texto.count("\n") - texto.count("\n    "), len(self.lineas_fichero(self.ayer)))
        self.assertIn(f"[{ej.BUSQUEDA}]", texto)
        self.assertIn("    TimeoutError: página lenta", texto)  # la traza, sangrada
        self.assertIn("cli (probar)", texto)

    def test_jsonl_gz_filtrado(self) -> None:
        r = self.client.get(f"/actividad/logs/descargar?dia={self.ayer.isoformat()}&rango=dia&formato=jsonl.gz&nivel=ERROR")
        self.assertEqual(r["Content-Type"], "application/gzip")
        self.assertIn("-filtrado.jsonl.gz", r["Content-Disposition"])
        lineas = gzip.decompress(r.content).decode().splitlines()
        originales = [x for x in self.lineas_fichero(self.ayer) if json.loads(x)["nivel"] == "ERROR"]
        self.assertEqual(lineas, originales)  # tal cual las escribió el motor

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
