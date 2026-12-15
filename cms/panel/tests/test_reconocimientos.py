"""Reconocimientos desde el CMS (fase 2f-3; plan aprobado el 15/12/2026; motor 0027, CMS
0010): pedirlo desde la ficha o para toda la provincia, cancelar el pendiente y ver el
resultado. El CMS solo pone peticiones en cola: las atiende `vigilar` (no se toca ICP).

Con el catálogo de panel.tests.datos: el perfil que se crea en cada test es
badajoz-recogida-tie (sin reconocer); se borra al terminar.
"""

from __future__ import annotations

from django.urls import reverse

from panel.tests.base import ConSesion, admin
from panel.tests.test_perfiles import NUEVO, _borrar_perfil


def _peticiones(perfil_id: str) -> list[tuple]:
    with admin() as c:
        return c.execute(
            "SELECT estado, origen, mensaje FROM reconocimiento WHERE perfil_id = %s ORDER BY id", (perfil_id,)
        ).fetchall()


class Reconocimientos(ConSesion):
    def setUp(self) -> None:
        super().setUp()
        r = self.client.post(reverse("panel:perfil_nuevo"), {"provincia": "Badajoz", "tramite": "recogida-tie"})
        self.assertEqual(r.status_code, 303)
        self.ficha = reverse("panel:perfil", args=[NUEVO])

    def tearDown(self) -> None:
        _borrar_perfil(NUEVO)
        with admin() as c:
            c.execute("DELETE FROM reconocimiento WHERE perfil_id = 'burgos-huella-tie'")

    def _seguir(self, r):  # type: ignore[no-untyped-def]
        self.assertEqual(r.status_code, 303)
        return self.client.get(r["Location"].split("#")[0])

    def test_pedir_desde_la_ficha(self) -> None:
        r = self.client.get(self.ficha)
        self.assertContains(r, "Reconocer</button>")
        self.assertNotContains(r, "catalogo.sh reconocer")
        r = self.client.post(reverse("panel:perfil_reconocer", args=[NUEVO]))
        self.assertEqual(r["Location"], self.ficha + "#reconocimiento")
        self.assertEqual(_peticiones(NUEVO), [("pendiente", "cms", None)])
        r = self._seguir(r)
        self.assertContains(r, "en cola")
        self.assertContains(r, "Cancelar el reconocimiento en cola")
        self.assertNotContains(r, "Reconocer</button>")
        # Otra vez: ya hay uno en cola y no se duplica.
        r = self._seguir(self.client.post(reverse("panel:perfil_reconocer", args=[NUEVO])))
        self.assertContains(r, "ya tiene un reconocimiento en cola")
        self.assertEqual(len(_peticiones(NUEVO)), 1)

    def test_cancelar_el_pendiente(self) -> None:
        self.client.post(reverse("panel:perfil_reconocer", args=[NUEVO]))
        r = self._seguir(self.client.post(reverse("panel:perfil_cancelar", args=[NUEVO])))
        self.assertContains(r, "cancelado")
        self.assertEqual(_peticiones(NUEVO), [("cancelado", "cms", "cancelado a mano (cms)")])
        self.assertContains(r, "Reconocer</button>")  # se puede volver a pedir
        r = self._seguir(self.client.post(reverse("panel:perfil_cancelar", args=[NUEVO])))
        self.assertContains(r, "no tiene ningún reconocimiento en cola")

    def test_el_que_esta_en_curso_no_se_cancela(self) -> None:
        self.client.post(reverse("panel:perfil_reconocer", args=[NUEVO]))
        with admin() as c:
            c.execute("UPDATE reconocimiento SET estado = 'en_curso', empezado = now() WHERE perfil_id = %s", (NUEVO,))
        r = self._seguir(self.client.post(reverse("panel:perfil_cancelar", args=[NUEVO])))
        self.assertContains(r, "ya está en curso")
        self.assertEqual(_peticiones(NUEVO)[0][0], "en_curso")
        self.assertNotContains(r, "Cancelar el reconocimiento en cola")

    def test_no_se_pide_si_ya_esta_verificado(self) -> None:
        r = self._seguir(self.client.post(reverse("panel:perfil_reconocer", args=["burgos-huella-tie"])))
        self.assertContains(r, "ya está verificado")
        self.assertEqual(_peticiones("burgos-huella-tie"), [])
        self.assertNotContains(r, "Reconocer</button>")

    def test_perfil_que_no_existe(self) -> None:
        for vista in ("panel:perfil_reconocer", "panel:perfil_cancelar"):
            with self.subTest(vista=vista):
                self.assertEqual(self.client.post(reverse(vista, args=["no-existe"])).status_code, 404)
                self.assertEqual(self.client.get(reverse(vista, args=[NUEVO])).status_code, 405)

    def test_version_nueva_cancela_el_pendiente(self) -> None:
        self.client.post(reverse("panel:perfil_reconocer", args=[NUEVO]))
        r = self.client.post(self.ficha, {"documento": "pasaporte", "campos": ["nacionalidad"]})
        self.assertEqual(r.status_code, 303)
        (estado, _, mensaje), = _peticiones(NUEVO)
        self.assertEqual(estado, "cancelado")
        self.assertIn("cambió de versión", mensaje)
        r = self.client.get(self.ficha)
        self.assertContains(r, "de una versión anterior")
        self.assertContains(r, "Reconocer</button>")

    def test_todos_los_de_la_provincia(self) -> None:
        url = reverse("panel:perfiles")
        r = self.client.get(url, {"provincia": "Badajoz"})
        self.assertEqual(r.context["por_reconocer"], [NUEVO])
        self.assertContains(r, "Reconocer el perfil sin reconocer")
        r = self.client.post(reverse("panel:perfiles_reconocer"), {"provincia": "Badajoz"})
        self.assertEqual(r["Location"], f"{url}?provincia=Badajoz")
        self.assertEqual(_peticiones(NUEVO), [("pendiente", "cms", None)])
        r = self._seguir(r)
        self.assertContains(r, "1 reconocimiento en cola")
        self.assertEqual(r.context["por_reconocer"], [])
        self.assertContains(r, '<span class="tag pausada">en cola</span>')
        # Ya no queda ninguno por pedir.
        r = self._seguir(self.client.post(reverse("panel:perfiles_reconocer"), {"provincia": "Badajoz"}))
        self.assertContains(r, "no tiene perfiles sin reconocer por poner en cola")

    def test_provincia_que_no_es_de_la_lista(self) -> None:
        r = self.client.post(reverse("panel:perfiles_reconocer"), {"provincia": "<b>Inventada</b>"})
        self.assertEqual(r["Location"], reverse("panel:perfiles"))
        r = self.client.get(r["Location"])
        self.assertContains(r, "Elige una provincia de la lista")
        self.assertNotContains(r, "Inventada")
        self.assertEqual(_peticiones(NUEVO), [])

    def test_resultado_en_la_ficha(self) -> None:
        with admin() as c:
            c.execute(
                "INSERT INTO reconocimiento (perfil_id, perfil_version_id, origen, estado, empezado, terminado, "
                "paso, diferencias, mensaje) SELECT %s, id, 'cms', 'no_coincide', now(), now(), 'acEntrada', "
                "ARRAY['acEntrada pide año de nacimiento y el perfil no'], 'no coincide' "
                "FROM perfil_version WHERE perfil_id = %s",
                (NUEVO, NUEVO),
            )
        r = self.client.get(self.ficha)
        self.assertContains(r, '<span class="tag waf">no coincide</span>')
        self.assertContains(r, "acEntrada pide año de nacimiento y el perfil no")
        self.assertContains(r, "Reconocer</button>")  # se puede volver a pedir (tras corregirlo)
