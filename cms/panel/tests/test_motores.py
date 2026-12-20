"""Motores en el CMS (fase 4b; plan aprobado el 19/12/2026; motor 0032 y 0033, CMS 0012):
la pantalla Motores, el motor de cada búsqueda (columna, alta y cambio), reconocer con
motor, la cabecera y Actividad con más de un motor. Con uno solo, todo como antes.

El segundo motor (LOCAL) se crea en cada test y se borra al terminar, con lo que lleve.
"""

from __future__ import annotations

from django.urls import reverse

from panel.tests import datos
from panel.tests.base import ConSesion, admin, eventos
from panel.tests.test_perfiles import NUEVO, _borrar_perfil

LOCAL = "LOCAL"
COLUMNAS_NAS = "latido, arranque, version, ip_salida, asn, salida_vista"


def motor_de(nombre: str) -> str:
    with admin() as c:
        fila = c.execute("SELECT motor FROM busqueda WHERE nombre = %s", (nombre,)).fetchone()
    assert fila is not None
    return fila[0]


class ConMotores(ConSesion):
    """Guarda y repone la fila de NAS; LOCAL solo si el test lo da de alta (`dos`)."""

    def setUp(self) -> None:
        super().setUp()
        with admin() as c:
            self._nas = c.execute(f"SELECT {COLUMNAS_NAS} FROM motor WHERE nombre = 'NAS'").fetchone()

    def dos(self, latido_local: bool = False) -> None:
        with admin() as c:
            c.execute("INSERT INTO motor (nombre, sitio) VALUES (%s, 'local')", (LOCAL,))
            c.execute("UPDATE motor SET latido = now() WHERE nombre = 'NAS'")
            if latido_local:
                c.execute("UPDATE motor SET latido = now(), version = '0.0.1' WHERE nombre = %s", (LOCAL,))

    def tearDown(self) -> None:
        with admin() as c:
            c.execute("UPDATE busqueda SET motor = 'NAS' WHERE motor = %s", (LOCAL,))
            c.execute("DELETE FROM busqueda_evento WHERE evento = 'motor'")  # también los de vuelta a NAS
            for tabla in ("busqueda_evento", "reconocimiento", "breaker_evento", "aviso_problema", "icp_recorrido"):
                c.execute(f"DELETE FROM {tabla} WHERE motor = %s", (LOCAL,))
            c.execute("DELETE FROM motor WHERE nombre = %s", (LOCAL,))
            c.execute(
                "UPDATE motor SET latido = %s, arranque = %s, version = %s, ip_salida = %s, asn = %s, salida_vista = %s "
                "WHERE nombre = 'NAS'", self._nas,
            )


class Pantalla(ConMotores):
    def test_un_motor(self) -> None:
        r = self.client.get(reverse("panel:motores"))
        self.assertEqual(r.status_code, 200)
        self.assertEqual([f.nombre for f in r.context["fichas"]], ["NAS"])
        self.assertContains(r, 'href="/motores"', html=False)  # en la barra lateral
        self.assertContains(r, "motor alta NOMBRE")

    def test_dos_motores_con_su_estado(self) -> None:
        self.dos(latido_local=True)
        with admin() as c:
            c.execute(
                "INSERT INTO breaker_evento (abierto, causa, espera, motor) "
                "VALUES (now() - interval '5 minutes', 'WAF_RECHAZO', interval '1 hour', %s)", (LOCAL,)
            )
            c.execute("UPDATE busqueda SET motor = %s WHERE nombre = %s", (LOCAL, datos.ACTIVA))
            c.execute("UPDATE motor SET latido = now() - interval '1 hour' WHERE nombre = 'NAS'")
        r = self.client.get(reverse("panel:motores"))
        fichas = {f.nombre: f for f in r.context["fichas"]}
        self.assertEqual(list(fichas), [LOCAL, "NAS"])
        local, nas = fichas[LOCAL], fichas["NAS"]
        self.assertEqual((local.estado, nas.estado), ("vivo", "sin_latido"))
        self.assertIsNotNone(local.breaker_hasta)
        self.assertIsNone(nas.breaker_hasta)
        self.assertEqual((local.activas, local.total), (1, 1))
        self.assertTrue(local.version_distinta)
        self.assertContains(r, "SIN LATIDO")
        self.assertContains(r, f"?busqueda={datos.ACTIVA}")

    def test_get_solo(self) -> None:
        self.assertEqual(self.client.post(reverse("panel:motores")).status_code, 405)


class Busquedas(ConMotores):
    def test_con_un_motor_no_se_ve(self) -> None:
        r = self.client.get("/")
        self.assertNotContains(r, "Cambiar de motor")
        self.assertNotContains(r, '<th scope="col">Motor</th>', html=False)
        r = self.client.get(reverse("panel:nueva"))
        self.assertNotContains(r, "5 · Motor")

    def test_columna_y_cambio_con_dos(self) -> None:
        self.dos()
        r = self.client.get("/")
        self.assertContains(r, '<th scope="col">Motor</th>', html=False)
        self.assertContains(r, f'action="/busquedas/{datos.ACTIVA}/motor"', html=False)
        self.assertEqual({f.motor for f in r.context["filas"]}, {"NAS"})
        url = reverse("panel:motor", args=[datos.ACTIVA])
        r = self.client.post(url, {"motor": LOCAL, "volver": "/?estado=activa"})
        self.assertEqual(r.status_code, 303)
        self.assertEqual(r["Location"], "/?estado=activa")
        self.assertEqual(motor_de(datos.ACTIVA), LOCAL)
        self.assertEqual(eventos(datos.ACTIVA)[-1], ("motor", "cms"))
        r = self.client.get("/")
        self.assertContains(r, "ese motor no late")  # LOCAL nunca ha latido
        r = self.client.post(url, {"motor": LOCAL}, follow=True)
        self.assertContains(r, "ya la vigilaba LOCAL")
        r = self.client.post(url, {"motor": "nas"}, follow=True)  # NAS late (dos)
        self.assertContains(r, "ahora la vigila NAS")
        self.assertEqual(motor_de(datos.ACTIVA), "NAS")

    def test_motor_que_no_existe(self) -> None:
        self.dos()
        r = self.client.post(reverse("panel:motor", args=[datos.ACTIVA]), {"motor": "OTRO"}, follow=True)
        self.assertContains(r, "no existe el motor")
        self.assertEqual(motor_de(datos.ACTIVA), "NAS")
        self.assertEqual(self.client.get(reverse("panel:motor", args=[datos.ACTIVA])).status_code, 405)

    def test_alta_con_motor(self) -> None:
        self.dos()
        try:
            r = self.client.get(reverse("panel:nueva"))
            self.assertContains(r, "5 · Motor")
            self.assertContains(r, f'<option value="{LOCAL}">', html=False)
            r = self.client.post(reverse("panel:nueva"), {"cliente": datos.ALIAS_2, "perfil": "burgos-huella-tie",
                                                         "nombre": "cms-local", "motor": LOCAL})
            self.assertEqual(r.status_code, 303)
            self.assertEqual(motor_de("cms-local"), LOCAL)
            # Un motor que no es de la lista no llega: NAS.
            self.client.post(reverse("panel:nueva"), {"cliente": datos.ALIAS_2, "perfil": "burgos-huella-tie",
                                                     "nombre": "cms-otro", "motor": "OTRO"})
            self.assertEqual(motor_de("cms-otro"), "NAS")
        finally:
            with admin() as c:
                for nombre in ("cms-local", "cms-otro"):
                    c.execute("DELETE FROM busqueda_evento WHERE busqueda_id = (SELECT id FROM busqueda WHERE nombre = %s)",
                              (nombre,))
                    c.execute("DELETE FROM busqueda WHERE nombre = %s", (nombre,))


class Reconocer(ConMotores):
    def setUp(self) -> None:
        super().setUp()
        r = self.client.post(reverse("panel:perfil_nuevo"), {"provincia": "Badajoz", "tramite": "recogida-tie"})
        self.assertEqual(r.status_code, 303)

    def tearDown(self) -> None:
        with admin() as c:
            c.execute("DELETE FROM reconocimiento WHERE perfil_id = %s", (NUEVO,))
        _borrar_perfil(NUEVO)
        super().tearDown()

    def _motores(self) -> list[str]:
        with admin() as c:
            return [f[0] for f in c.execute("SELECT motor FROM reconocimiento WHERE perfil_id = %s", (NUEVO,))]

    def test_con_un_motor_lo_hace_nas(self) -> None:
        r = self.client.get(reverse("panel:perfil", args=[NUEVO]))
        self.assertNotContains(r, 'id="motor-reconocer"', html=False)
        r = self.client.post(reverse("panel:perfil_reconocer", args=[NUEVO]), follow=True)
        self.assertContains(r, "Lo hace el motor NAS")
        self.assertEqual(self._motores(), ["NAS"])

    def test_elegir_motor(self) -> None:
        self.dos()
        r = self.client.get(reverse("panel:perfil", args=[NUEVO]))
        self.assertContains(r, 'id="motor-reconocer"', html=False)
        r = self.client.post(reverse("panel:perfil_reconocer", args=[NUEVO]), {"motor": LOCAL}, follow=True)
        self.assertContains(r, "Lo hace el motor LOCAL")
        self.assertEqual(self._motores(), [LOCAL])

    def test_provincia_con_motor_y_motor_que_no_existe(self) -> None:
        self.dos()
        r = self.client.post(reverse("panel:perfiles_reconocer"), {"provincia": "Badajoz", "motor": "OTRO"}, follow=True)
        self.assertContains(r, "no existe el motor")
        self.assertEqual(self._motores(), [])
        r = self.client.post(reverse("panel:perfiles_reconocer"), {"provincia": "Badajoz", "motor": LOCAL}, follow=True)
        self.assertContains(r, "El motor LOCAL los hace")
        self.assertEqual(self._motores(), [LOCAL])


class CabeceraYActividad(ConMotores):
    def test_chips_con_un_motor_como_antes(self) -> None:
        textos = [c["texto"] for c in self.client.get("/").context["chips"]]
        self.assertIn("breaker cerrado", textos)
        self.assertFalse(any("motores" in t for t in textos), textos)

    def test_chips_por_motor(self) -> None:
        self.dos()
        with admin() as c:
            c.execute(
                "INSERT INTO breaker_evento (abierto, causa, espera, motor) "
                "VALUES (now() - interval '5 minutes', 'WAF_RECHAZO', interval '1 hour', %s)", (LOCAL,)
            )
            c.execute("INSERT INTO aviso_problema (clave, motor) VALUES ('parado', %s)", (LOCAL,))
        r = self.client.get("/")
        textos = [c["texto"] for c in r.context["chips"]]
        self.assertIn(f"motor {LOCAL} parado", textos)
        self.assertTrue(any(t.startswith(f"breaker {LOCAL} abierto hasta") for t in textos), textos)
        self.assertIn("salida · 2 motores", textos)
        self.assertNotIn("breaker cerrado", textos)
        self.assertEqual(r.context["motores"], [LOCAL, "NAS"])

    def test_actividad_dice_el_motor(self) -> None:
        self.dos()
        with admin() as c:
            c.execute(
                "INSERT INTO breaker_evento (abierto, causa, espera, motor) "
                "VALUES (now() - interval '5 minutes', 'WAF_RECHAZO', interval '1 hour', %s)", (LOCAL,)
            )
            c.execute("INSERT INTO aviso_problema (clave, motor) VALUES ('parado', %s)", (LOCAL,))
        r = self.client.get("/actividad?tipo=breaker")
        self.assertTrue(any(e.quien == f"WAF_RECHAZO · {LOCAL}" for e in r.context["eventos"]),
                        [e.quien for e in r.context["eventos"]])
        r = self.client.get("/actividad?tipo=problemas")
        self.assertTrue(any(e.quien == LOCAL and "motor parado" in e.texto for e in r.context["eventos"]))
