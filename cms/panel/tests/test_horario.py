"""Horario de una búsqueda (docs/cms-maquetas.md §6.3, fase 2b): ver la ventana sobre las
franjas, establecerla ahora o programarla, cancelar la programada e historial.

Cada test trabaja sobre una búsqueda propia (`cms-horario`) que se borra al terminar: las
tablas del motor no se vacían entre tests.
"""

from __future__ import annotations

from datetime import timedelta

from django.urls import reverse

from cita_watcher.datos import CANAL_BUSQUEDAS, busquedas
from panel import lecturas
from panel.tests import datos
from panel.tests.base import ConSesion, admin

NOMBRE = "cms-horario"
URL = f"/busquedas/{NOMBRE}/horario"
CANCELAR = f"/busquedas/{NOMBRE}/horario/cancelar"
LV_8_14 = {"dias": ["1", "2", "3", "4", "5"], "desde": "08:00", "hasta": "14:00", "efectiva": "ahora"}


def ventanas() -> list[tuple[str, list[int], str, str]]:
    """(estado, días, desde, hasta) de cms-horario, de la más antigua a la más nueva."""
    with admin() as c:
        return [
            (f[0], list(f[1]), f"{f[2]:%H:%M}", f"{f[3]:%H:%M}")
            for f in c.execute(
                """
                SELECT CASE WHEN lower(h.vigencia) > now() THEN 'programado'
                            WHEN h.vigencia @> now() THEN 'vigente' ELSE 'histórico' END,
                       h.dias, h.desde, h.hasta
                FROM busqueda_horario h JOIN busqueda b ON b.id = h.busqueda_id
                WHERE b.nombre = %s ORDER BY lower(h.vigencia)
                """,
                (NOMBRE,),
            )
        ]


def manana_local() -> str:
    """Mañana a las 09:00, hora de Madrid, como lo manda un `datetime-local`."""
    return f"{(lecturas.ahora_madrid() + timedelta(days=1)):%Y-%m-%d}T09:00"


class Horario(ConSesion):
    def setUp(self) -> None:
        super().setUp()
        with admin() as c:
            busquedas.alta(c, NOMBRE, "burgos-huella-tie", datos.ALIAS, origen=datos.ORIGEN)

    def tearDown(self) -> None:
        with admin() as c:
            for tabla in ("consulta", "busqueda_horario", "busqueda_evento"):
                c.execute(f"DELETE FROM {tabla} WHERE busqueda_id = (SELECT id FROM busqueda WHERE nombre = %s)",
                          (NOMBRE,))
            c.execute("DELETE FROM busqueda WHERE nombre = %s", (NOMBRE,))

    def test_sin_ventana(self) -> None:
        r = self.client.get(URL)
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Sin ventana")
        self.assertContains(r, "Todavía no tiene ninguna ventana")
        # Sin ventana, toda la semana es un grupo fuera de la ventana.
        [g] = r.context["p"].grupos
        self.assertEqual((g.dias, [(t.clase, t.horas) for t in g.tramos]), ("L–D", [("fuera", "00:00–24:00")]))
        # El formulario propone L–V 08:00–14:00.
        self.assertEqual(r.context["valores"]["dias"], ["1", "2", "3", "4", "5"])

    def test_establecer_ahora_avisa_al_motor(self) -> None:
        with admin() as oyente:
            oyente.execute(f"LISTEN {CANAL_BUSQUEDAS}")
            r = self.client.post(URL, LV_8_14)
            self.assertEqual(r.status_code, 303)
            self.assertEqual(r["Location"], URL)
            self.assertEqual(len(list(oyente.notifies(timeout=2, stop_after=1))), 1)
        self.assertEqual(ventanas(), [("vigente", [1, 2, 3, 4, 5], "08:00", "14:00")])
        with admin() as c:  # intervalo y jitter: legado, con sus valores por defecto
            self.assertEqual(c.execute("SELECT intervalo_min, jitter_min FROM busqueda_horario h JOIN busqueda b "
                                       "ON b.id = h.busqueda_id WHERE b.nombre = %s", (NOMBRE,)).fetchone(), (5, 0))
        r = self.client.get(URL)
        self.assertContains(r, "ventana L–V 08:00–14:00 desde ahora")
        self.assertContains(r, "VIGENTE")
        # La barra: L–V con la ventana 08:00–14:00 al minuto; S–D, fuera.
        lv, sd = r.context["p"].grupos
        self.assertEqual((lv.dias, sd.dias), ("L–V", "S,D"))
        self.assertEqual((lv.tramos[0].clase, lv.tramos[0].horas), ("fuera", "00:00–08:00"))
        self.assertEqual((lv.tramos[-1].clase, lv.tramos[-1].horas), ("fuera", "14:00–24:00"))
        self.assertTrue(all(t.clase != "fuera" for t in lv.tramos[1:-1]))
        self.assertIn("L–V: fuera de la ventana 00:00–08:00", lv.resumen)
        self.assertIn(("08:00", "middle"), [(m[1], m[2]) for m in lv.marcas])
        self.assertContains(r, 'class="tramos tarjetas"')
        # Con la ventana, ya se puede activar.
        with admin() as c:
            self.assertEqual(busquedas.activar(c, NOMBRE, origen=datos.ORIGEN).cambiadas, [NOMBRE])

    def test_cambio_cierra_la_vigente_y_cuenta_sus_consultas(self) -> None:
        self.client.post(URL, LV_8_14)
        with admin() as c:
            c.execute(
                """
                INSERT INTO consulta (busqueda_id, horario_id, inicio, fin, estado, paso_alcanzado)
                SELECT b.id, h.id, now() - interval '1 minute', now(), e, 'acCitar'
                FROM busqueda b JOIN busqueda_horario h ON h.busqueda_id = b.id,
                     unnest(ARRAY['SIN_CITA', 'SIN_CITA', 'HAY_CITA']) e
                WHERE b.nombre = %s
                """,
                (NOMBRE,),
            )
        r = self.client.get(URL)
        self.assertEqual((r.context["p"].vigente.consultas, r.context["p"].vigente.hay_cita), (3, 1))
        r = self.client.post(URL, {**LV_8_14, "dias": ["6", "7"], "desde": "09:30", "hasta": "13:00"})
        self.assertEqual(r.status_code, 303)
        self.assertEqual([v[0] for v in ventanas()], ["histórico", "vigente"])
        r = self.client.get(URL)
        historial = r.context["p"].historial
        self.assertEqual([(v.estado, v.ventana, v.consultas) for v in historial],
                         [("vigente", "S,D 09:30–13:00", 0), ("histórico", "L–V 08:00–14:00", 3)])

    def test_programar_y_cancelar(self) -> None:
        self.client.post(URL, LV_8_14)
        r = self.client.post(URL, {**LV_8_14, "dias": ["1", "3", "5"], "efectiva": "programar",
                                   "cuando": manana_local()})
        self.assertEqual(r.status_code, 303)
        self.assertEqual([v[0] for v in ventanas()], ["vigente", "programado"])
        r = self.client.get(URL)
        self.assertContains(r, "L,X,V 08:00–14:00")
        self.assertContains(r, "Cancelar programado")
        # Un segundo cambio, con uno programado: 422 sin escribir nada.
        r = self.client.post(URL, LV_8_14)
        self.assertEqual(r.status_code, 422)
        self.assertContains(r, "Ya hay un cambio programado", status_code=422)
        self.assertEqual(len(ventanas()), 2)
        with admin() as oyente:
            oyente.execute(f"LISTEN {CANAL_BUSQUEDAS}")
            r = self.client.post(CANCELAR)
            self.assertEqual(r.status_code, 303)
            self.assertEqual(len(list(oyente.notifies(timeout=2, stop_after=1))), 1)
        self.assertEqual(ventanas(), [("vigente", [1, 2, 3, 4, 5], "08:00", "14:00")])
        r = self.client.get(URL)
        self.assertContains(r, "cancelado el cambio programado")
        # Cancelar sin programado: el mensaje de datos.horarios.
        r = self.client.post(CANCELAR, follow=True)
        self.assertContains(r, "no tiene ningún horario programado")

    def test_errores_con_422_sin_escribir(self) -> None:
        casos = [
            ({**LV_8_14, "dias": []}, "dias", "Elige al menos un día"),
            ({**LV_8_14, "dias": ["8", "0", "x"]}, "dias", "Elige al menos un día"),
            ({**LV_8_14, "desde": "25:00"}, "desde", "Hora no válida"),
            ({**LV_8_14, "hasta": ""}, "hasta", "Hora no válida"),
            ({**LV_8_14, "desde": "14:00", "hasta": "08:00"}, "hasta", "posterior a «desde»"),
            ({**LV_8_14, "desde": "08:00", "hasta": "08:00"}, "hasta", "posterior a «desde»"),
            ({**LV_8_14, "efectiva": "programar", "cuando": ""}, "cuando", "Indica la fecha"),
            ({**LV_8_14, "efectiva": "programar", "cuando": "2020-01-01T08:00"}, "cuando", "fecha futura"),
        ]
        for valores, campo, mensaje in casos:
            with self.subTest(campo=campo, valores=valores):
                r = self.client.post(URL, valores)
                self.assertEqual(r.status_code, 422)
                self.assertIn(campo, r.context["errores"])
                self.assertContains(r, mensaje, status_code=422)
        self.assertEqual(ventanas(), [])

    def test_no_existe(self) -> None:
        self.assertEqual(self.client.get("/busquedas/no-existe/horario").status_code, 404)
        self.assertEqual(self.client.post("/busquedas/no-existe/horario", LV_8_14).status_code, 404)
        self.assertEqual(self.client.post("/busquedas/no-existe/horario/cancelar").status_code, 404)

    def test_activa_con_su_unica_ventana_programada_no_se_cancela(self) -> None:
        """La regla es de datos.horarios: el CMS solo enseña su mensaje."""
        self.client.post(URL, {**LV_8_14, "efectiva": "programar", "cuando": manana_local()})
        with admin() as c:
            busquedas.activar(c, NOMBRE, origen=datos.ORIGEN)
        r = self.client.post(CANCELAR, follow=True)
        self.assertContains(r, "desactívala antes")
        self.assertEqual([v[0] for v in ventanas()], ["programado"])
        with admin() as c:
            busquedas.desactivar(c, NOMBRE, origen=datos.ORIGEN)

    def test_listado_enlaza_al_horario(self) -> None:
        r = self.client.get(f"/?busqueda={NOMBRE}")
        self.assertContains(r, f'href="{reverse("panel:horario", args=[NOMBRE])}">Definir horario</a>', html=False)
