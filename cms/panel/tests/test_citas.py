"""Citas e intentos de reserva (fase 2d-1, §6.7 y §6.8): estados, justificante, anulación,
asistencia, cerrar una reserva parada y la búsqueda ANULADA o archivada.

Cada test monta su propia búsqueda (`cms-cita`, del segundo cliente ficticio) con una
consulta HAY_CITA y la borra al terminar: las tablas del motor no se vacían entre tests."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path
from unittest import mock

from cita_watcher.datos import busquedas
from panel.tests import datos
from panel.tests.base import ConSesion, admin, eventos, logs_capturados

NOMBRE = "cms-cita"
CARPETA = "20261203-075000-cms-cita"


class Citas(ConSesion):
    def setUp(self) -> None:
        super().setUp()
        with admin() as c:
            busquedas.alta(c, NOMBRE, "burgos-huella-tie", datos.ALIAS_2, origen=datos.ORIGEN)
            self.consulta = c.execute(
                "INSERT INTO consulta (busqueda_id, inicio, fin, estado) SELECT id, now() - interval '2 hours', "
                "now() - interval '2 hours', 'HAY_CITA' FROM busqueda WHERE nombre = %s RETURNING id", (NOMBRE,)
            ).fetchone()[0]

    def tearDown(self) -> None:
        with admin() as c:
            ids = "(SELECT c.id FROM consulta c JOIN busqueda b ON b.id = c.busqueda_id WHERE b.nombre = %s)"
            c.execute(f"DELETE FROM cita_reservada WHERE consulta_id IN {ids}", (NOMBRE,))
            c.execute(f"DELETE FROM justificante WHERE consulta_id IN {ids}", (NOMBRE,))  # 0035
            c.execute(f"DELETE FROM sesion_reserva WHERE consulta_id IN {ids}", (NOMBRE,))
            c.execute(f"DELETE FROM consulta WHERE id IN {ids}", (NOMBRE,))
            c.execute("DELETE FROM busqueda_evento WHERE busqueda_id = (SELECT id FROM busqueda WHERE nombre = %s)",
                      (NOMBRE,))
            c.execute("DELETE FROM busqueda WHERE nombre = %s", (NOMBRE,))

    # --- preparar ------------------------------------------------------------------------

    def sesion(self, *, hace: str = "2 hours", cerrada: bool = True, resultado: str | None = "confirmada",
               detalle: str | None = None, carpeta: str | None = None) -> None:
        with admin() as c:
            c.execute(
                "INSERT INTO sesion_reserva (consulta_id, abierta, cerrada, resultado, modo, paso, detalle, dir_capturas) "
                "VALUES (%s, now() - %s::interval, CASE WHEN %s THEN now() - interval '1 hour' END, %s, 'automatica', "
                "'acReservar', %s::jsonb, %s)",
                (self.consulta, hace, cerrada, resultado, detalle, f"/citas/{carpeta}" if carpeta else None),
            )

    def cita(self, dias: int = 5) -> int:
        with admin() as c:
            return c.execute(
                "INSERT INTO cita_reservada (consulta_id, localizador, fecha_cita, hora_cita, oficina, origen) "
                "VALUES (%s, 'LOC777', current_date + %s, '09:40', 'CNP FICTICIA', 'automatica') RETURNING id",
                (self.consulta, dias),
            ).fetchone()[0]

    def fila(self):  # type: ignore[no-untyped-def]
        r = self.client.get("/citas?periodo=todas")
        return next(f for f in r.context["filas"] if f.consulta_id == self.consulta)

    # --- estados -------------------------------------------------------------------------

    def test_estados(self) -> None:
        self.sesion(hace="1 minute", cerrada=False, resultado=None)  # dentro del plazo: la lleva el motor
        self.assertEqual(self.fila().estado, "EN CURSO")
        with admin() as c:
            c.execute("UPDATE sesion_reserva SET abierta = now() - interval '1 day' WHERE consulta_id = %s",
                      (self.consulta,))
        f = self.fila()
        self.assertEqual((f.estado, f.sin_cerrar, f.se_puede_cerrar), ("PARADA", True, True))
        with admin() as c:
            c.execute("UPDATE sesion_reserva SET cerrada = now(), resultado = 'cancelada', "
                      "detalle = '{\"hueco\": \"Día 05/12/2026 a las 10:20\"}' WHERE consulta_id = %s", (self.consulta,))
        f = self.fila()
        self.assertEqual((f.estado, f.hueco), ("PERDIDA", "Día 05/12/2026 a las 10:20"))
        with admin() as c:
            c.execute("UPDATE sesion_reserva SET resultado = 'confirmada' WHERE consulta_id = %s", (self.consulta,))
        self.cita()
        self.assertEqual(self.fila().estado, "RESERVADA")

    def test_listado_filtros_e_indicadores(self) -> None:
        self.sesion()
        self.cita(dias=3)
        r = self.client.get("/citas")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.context["indicadores"]["semana"], 1)
        self.assertContains(r, "LOC777")
        self.assertEqual([f.busqueda for f in self.client.get("/citas?periodo=pasadas").context["filas"]
                          if f.busqueda == NOMBRE], [])
        r = self.client.get(f"/citas?estado=reservada&busqueda={NOMBRE}")
        self.assertEqual([f.consulta_id for f in r.context["filas"]], [self.consulta])
        r = self.client.get(f"/citas?estado={datos.NIE}&busqueda={datos.NOMBRE}")  # inválidos: se ignoran
        self.assertEqual((r.context["filtro"], r.context["busqueda"]), ("todos", ""))
        self.assertNotContains(r, datos.NIE)

    def periodos_de_la_cita(self, url: str = "") -> list[str]:
        """En qué periodos del listado sale la cita de la prueba."""
        return [p for p in ("proximas", "recientes", "historico", "todas")
                if self.consulta in [f.consulta_id for f in
                                     self.client.get(f"/citas?periodo={p}&busqueda={NOMBRE}{url}").context["filas"]]]

    def test_periodos_e_historico(self) -> None:
        """Próximas, últimos 30 días e histórico (decisión del usuario, 03/12/2026)."""
        self.sesion()
        cita_id = self.cita(dias=2)
        self.assertEqual(self.periodos_de_la_cita(), ["proximas", "todas"])
        with admin() as c:
            c.execute("UPDATE cita_reservada SET fecha_cita = current_date - 10 WHERE id = %s", (cita_id,))
        self.assertEqual(self.periodos_de_la_cita(), ["recientes", "todas"])
        self.assertIn(self.consulta, [f.consulta_id for f in  # enlace de antes: «pasadas»
                                      self.client.get("/citas?periodo=pasadas").context["filas"]])
        with admin() as c:
            c.execute("UPDATE cita_reservada SET fecha_cita = current_date - 40 WHERE id = %s", (cita_id,))
        self.assertEqual(self.periodos_de_la_cita(), ["historico", "todas"])
        # Una búsqueda archivada lleva al histórico hasta una cita futura.
        with admin() as c:
            c.execute("UPDATE cita_reservada SET fecha_cita = current_date + 5 WHERE id = %s", (cita_id,))
            busquedas.archivar(c, NOMBRE, origen="cms")
        self.assertEqual(self.periodos_de_la_cita(), ["historico", "todas"])

    def test_parada_sin_cerrar_sale_en_proximas(self) -> None:
        with admin() as c:  # hueco visto hace 20 días: por fecha iría a «últimos 30 días»
            c.execute("UPDATE consulta SET inicio = now() - interval '20 days', fin = now() - interval '20 days' "
                      "WHERE id = %s", (self.consulta,))
        self.sesion(hace="20 days", cerrada=False, resultado=None)
        self.assertEqual(self.periodos_de_la_cita(), ["proximas", "todas"])

    def test_rango_de_fechas(self) -> None:
        self.sesion()
        cita_id = self.cita(dias=45)
        with admin() as c:
            futura = c.execute("SELECT fecha_cita FROM cita_reservada WHERE id = %s", (cita_id,)).fetchone()[0]

        def en_rango(desde: str, hasta: str) -> bool:
            r = self.client.get(f"/citas?periodo=rango&desde={desde}&hasta={hasta}&busqueda={NOMBRE}")
            self.assertEqual(r.status_code, 200)
            return self.consulta in [f.consulta_id for f in r.context["filas"]]

        self.assertTrue(en_rango(futura.isoformat(), futura.isoformat()))
        self.assertTrue(en_rango(futura.isoformat(), "2020-01-01"))  # al revés: se ordenan
        self.assertFalse(en_rango("2020-01-01", "2020-12-31"))
        # Sin fechas o mal escritas: un mes a cada lado de hoy (la de dentro de 45 días, fuera).
        r = self.client.get(f"/citas?periodo=rango&desde={datos.NIE}&hasta=x&busqueda={NOMBRE}")
        self.assertEqual(r.status_code, 200)
        self.assertNotIn(self.consulta, [f.consulta_id for f in r.context["filas"]])
        self.assertNotContains(r, datos.NIE)
        # Solo desde: también es un rango.
        r = self.client.get(f"/citas?desde={futura.isoformat()}&busqueda={NOMBRE}")
        self.assertEqual(r.context["periodo"], "rango")

    # --- ficha y justificante ------------------------------------------------------------

    def test_ficha_sin_datos_personales(self) -> None:
        self.sesion()
        self.cita()
        r = self.client.get(f"/citas/{self.consulta}")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "LOC777")
        self.assertContains(r, datos.ALIAS_2)
        self.assertNotContains(r, "Justificante")  # sin carpeta
        texto = r.content.decode().lower()
        for dato in datos.PROHIBIDOS_EN_PANTALLA:
            self.assertNotIn(dato.lower(), texto)
        self.assertEqual(self.client.get("/citas/999999999").status_code, 404)

    def test_justificante_png_y_pdf(self) -> None:
        from PIL import Image

        with tempfile.TemporaryDirectory() as base, mock.patch.dict(os.environ, {"CITA_CITAS_DIR": base}):
            (Path(base) / CARPETA).mkdir()
            Image.new("RGB", (40, 80), "white").save(Path(base) / CARPETA / "justificante.png")
            self.sesion(carpeta=CARPETA)
            self.cita()
            r = self.client.get(f"/citas/{self.consulta}")
            self.assertContains(r, "Descargar PDF")
            r = self.client.get(f"/citas/{self.consulta}/justificante.png")
            self.assertEqual((r.status_code, r["Content-Type"]), (200, "image/png"))
            self.assertIn("no-store", r["Cache-Control"])
            r = self.client.get(f"/citas/{self.consulta}/justificante.pdf")
            self.assertEqual((r.status_code, r["Content-Type"]), (200, "application/pdf"))
            self.assertTrue(b"".join(r.streaming_content).startswith(b"%PDF"))
            self.assertIn("no-store", r["Cache-Control"])
            self.assertEqual(self.client.get(f"/citas/{self.consulta}/justificante.html").status_code, 404)

    def test_justificante_sin_permiso_no_da_error(self) -> None:
        """Carpeta sin permiso para el CMS (en local, ACL de podman): ficha sin justificante y
        aviso en el log, nunca un 500 (visto el 03/12/2026)."""
        with tempfile.TemporaryDirectory() as base, mock.patch.dict(os.environ, {"CITA_CITAS_DIR": base}):
            (Path(base) / CARPETA).mkdir()
            (Path(base) / CARPETA / "justificante.png").write_bytes(b"png")
            self.sesion(carpeta=CARPETA)
            self.cita()
            # Se simula el EACCES de stat(): con chmod no vale, los tests pueden correr como root.
            sin_permiso = mock.patch("panel.vistas_citas._legible",
                                     side_effect=PermissionError(13, "Permission denied"))
            with sin_permiso, logs_capturados() as logs:
                r = self.client.get(f"/citas/{self.consulta}")
                self.assertEqual(r.status_code, 200)
                self.assertNotContains(r, "Descargar PDF")
                self.assertEqual(self.client.get(f"/citas/{self.consulta}/justificante.png").status_code, 404)
            self.assertTrue(any("no puede leer el justificante" in t for t in logs.textos))

    def test_justificante_solo_dentro_de_citas(self) -> None:
        with tempfile.TemporaryDirectory() as base, mock.patch.dict(os.environ, {"CITA_CITAS_DIR": base}):
            self.sesion()
            with admin() as c:
                c.execute("UPDATE sesion_reserva SET dir_capturas = '/etc/../etc' WHERE consulta_id = %s",
                          (self.consulta,))
            self.assertEqual(self.client.get(f"/citas/{self.consulta}/justificante.png").status_code, 404)

    # --- justificante en la base (4d, 0035) ----------------------------------------------

    def en_base(self, *, png: bytes | None, estado: str = "en_base") -> None:
        with admin() as c:
            c.execute("UPDATE sesion_reserva SET motor = 'NAS', justificante = %s WHERE consulta_id = %s",
                      (estado, self.consulta))
            c.execute("INSERT INTO justificante (consulta_id, motor, png, html) VALUES (%s, 'NAS', %s, %s)",
                      (self.consulta, png, b"<html>justificante</html>"))

    @staticmethod
    def png(color: str = "white") -> bytes:
        import io

        from PIL import Image

        salida = io.BytesIO()
        Image.new("RGB", (40, 80), color).save(salida, "PNG")
        return salida.getvalue()

    def test_justificante_desde_la_base(self) -> None:
        """Motor remoto: la carpeta no está en citas/ del NAS; el PNG sale de la tabla."""
        png = self.png()
        with tempfile.TemporaryDirectory() as base, mock.patch.dict(os.environ, {"CITA_CITAS_DIR": base}):
            self.sesion(carpeta=CARPETA)
            self.en_base(png=png)
            self.cita()
            r = self.client.get(f"/citas/{self.consulta}")
            self.assertContains(r, "Descargar PDF")
            r = self.client.get(f"/citas/{self.consulta}/justificante.png")
            self.assertEqual((r.status_code, r["Content-Type"], r.content), (200, "image/png", png))
            self.assertIn("no-store", r["Cache-Control"])
            r = self.client.get(f"/citas/{self.consulta}/justificante.pdf")
            self.assertEqual((r.status_code, r["Content-Type"]), (200, "application/pdf"))
            self.assertTrue(b"".join(r.streaming_content).startswith(b"%PDF"))
            self.assertIn("no-store", r["Cache-Control"])

    def test_la_base_manda_sobre_citas(self) -> None:
        """Con el justificante en la base y también en citas/ (el NAS conserva la copia), se
        sirve el de la base."""
        de_la_base, del_fichero = self.png("white"), self.png("black")
        with tempfile.TemporaryDirectory() as base, mock.patch.dict(os.environ, {"CITA_CITAS_DIR": base}):
            (Path(base) / CARPETA).mkdir()
            (Path(base) / CARPETA / "justificante.png").write_bytes(del_fichero)
            self.sesion(carpeta=CARPETA)
            self.en_base(png=de_la_base)
            self.assertEqual(self.client.get(f"/citas/{self.consulta}/justificante.png").content, de_la_base)

    def test_pendiente_sale_de_citas(self) -> None:
        """Aún sin subir (o anterior a la 4d): de citas/, como antes. Una fila sin PNG en la
        base (solo HTML) tampoco tapa el fichero."""
        del_fichero = self.png("black")
        with tempfile.TemporaryDirectory() as base, mock.patch.dict(os.environ, {"CITA_CITAS_DIR": base}):
            (Path(base) / CARPETA).mkdir()
            (Path(base) / CARPETA / "justificante.png").write_bytes(del_fichero)
            self.sesion(carpeta=CARPETA)
            with admin() as c:
                c.execute("UPDATE sesion_reserva SET motor = 'NAS', justificante = 'pendiente' "
                          "WHERE consulta_id = %s", (self.consulta,))
            self.assertEqual(self.client.get(f"/citas/{self.consulta}/justificante.png").content, del_fichero)
            with admin() as c:
                c.execute("DELETE FROM sesion_reserva WHERE consulta_id = %s", (self.consulta,))
            self.sesion(carpeta=CARPETA)
            self.en_base(png=None)
            self.assertEqual(self.client.get(f"/citas/{self.consulta}/justificante.png").content, del_fichero)

    def test_en_base_sin_png_ni_fichero_es_404(self) -> None:
        with tempfile.TemporaryDirectory() as base, mock.patch.dict(os.environ, {"CITA_CITAS_DIR": base}):
            self.sesion(carpeta=CARPETA)
            self.en_base(png=None)
            self.cita()
            self.assertNotContains(self.client.get(f"/citas/{self.consulta}"), "Descargar PDF")
            self.assertEqual(self.client.get(f"/citas/{self.consulta}/justificante.png").status_code, 404)

    # --- anular, pausar y borrar ---------------------------------------------------------

    def test_anular_pasar_a_pausada_y_borrar(self) -> None:
        self.sesion()
        cita_id = self.cita()
        r = self.client.post(f"/citas/{self.consulta}/anular", {"motivo": "otra_via", "confirmacion": "otro"},
                             follow=True)
        self.assertContains(r, "no se ha cambiado nada")
        with logs_capturados() as logs:
            r = self.client.post(f"/citas/{self.consulta}/anular",
                                 {"motivo": "otra_via", "confirmacion": datos.ALIAS_2})
        self.assertEqual(r.status_code, 303)
        with admin() as c:
            self.assertEqual(c.execute("SELECT motivo_anulacion, origen_anulacion FROM cita_reservada WHERE id = %s",
                                       (cita_id,)).fetchone(), ("otra_via", "cms"))
            self.assertEqual(c.execute("SELECT activa, anulada IS NOT NULL FROM busqueda WHERE nombre = %s",
                                       (NOMBRE,)).fetchone(), (False, True))
        self.assertTrue(any("anulada" in t for t in logs.textos))
        r = self.client.get(f"/citas/{self.consulta}")
        self.assertContains(r, "ANULADA")
        self.assertContains(r, "Pasar a pausada")
        r = self.client.get("/?estado=anulada")
        self.assertIn(NOMBRE, [f.nombre for f in r.context["filas"]])
        # Activar está prohibido; pasar a pausada sí.
        r = self.client.post(f"/busquedas/{NOMBRE}/activar", follow=True)
        self.assertContains(r, "se anuló")
        self.client.post(f"/busquedas/{NOMBRE}/reabrir", {"volver": f"/citas/{self.consulta}"})
        self.assertEqual(eventos(NOMBRE)[-2:], [("cita_anulada", "cms"), ("reabierta", "cms")])
        # Borrar = archivar, escribiendo el nombre.
        r = self.client.post(f"/busquedas/{NOMBRE}/borrar", {"confirmacion": "cms"})
        self.assertEqual(r.status_code, 422)
        r = self.client.post(f"/busquedas/{NOMBRE}/borrar", {"confirmacion": NOMBRE})
        self.assertEqual((r.status_code, r["Location"]), (303, "/"))
        self.assertNotIn(NOMBRE, [f.nombre for f in self.client.get("/").context["filas"]])
        self.assertEqual(self.client.get(f"/busquedas/{NOMBRE}/borrar").status_code, 404)
        self.assertEqual(self.fila().estado, "ANULADA")  # el historial sigue en Citas

    def test_asistencia_y_cerrar(self) -> None:
        self.sesion()
        self.cita(dias=3)
        r = self.client.post(f"/citas/{self.consulta}/asistencia", {"asistencia": "acudio"}, follow=True)
        self.assertContains(r, "a partir del día")
        with admin() as c:
            c.execute("UPDATE cita_reservada SET fecha_cita = current_date - 1 WHERE consulta_id = %s", (self.consulta,))
        self.client.post(f"/citas/{self.consulta}/asistencia", {"asistencia": "no_acudio"})
        self.assertEqual(self.fila().asistencia, "no_acudio")
        # Cerrar: solo una PARADA.
        r = self.client.post(f"/citas/{self.consulta}/cerrar", follow=True)
        self.assertContains(r, "no está parada")

    def test_cerrar_parada(self) -> None:
        self.sesion(cerrada=False, resultado=None, detalle='{"motivo": "la página no cuadra"}')
        self.assertContains(self.client.get(f"/citas/{self.consulta}"), "Cerrar la reserva")
        r = self.client.post(f"/citas/{self.consulta}/cerrar", follow=True)
        self.assertContains(r, "Reserva cerrada en la base")
        f = self.fila()
        self.assertEqual((f.estado, f.se_puede_cerrar, f.motivo_parada), ("PARADA", False, "cerrada a mano"))
