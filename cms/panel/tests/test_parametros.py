"""Parámetros (fase 2d-2, §6.9; decisiones del usuario del 03/12/2026): franjas en borrador,
validar y aplicar con datos.parametros.fijar_varios; el resto, solo lectura con historial.

Cada test deja frecuencia.franjas y frecuencia.por_defecto como estaban (con fijar_varios:
quedan versiones de más en el historial, que ningún test cuenta en absoluto)."""

from __future__ import annotations

from cita_watcher.datos import parametros
from panel import lecturas_parametros as lp
from panel.tests import datos
from panel.tests.base import ConSesion, admin, logs_capturados


def _post_de(valores: dict, base: dict, accion: str, **extra: str) -> dict:
    """El formulario tal como lo enviaría el navegador para estas franjas."""
    cuerpo: dict = {"accion": accion, "filas": str(len(valores[lp.FRANJAS])),
                    "base-franjas": base[lp.FRANJAS].isoformat(), "base-defecto": base[lp.DEFECTO].isoformat()}
    for i, f in enumerate(valores[lp.FRANJAS]):
        cuerpo |= {f"f{i}-nombre": f["nombre"], f"f{i}-dias": [str(d) for d in f["dias"]],
                   f"f{i}-desde": f["desde"], f"f{i}-hasta": f["hasta"],
                   f"f{i}-min_s": str(f["min_s"]), f"f{i}-max_s": str(f["max_s"])}
    d = valores[lp.DEFECTO]
    cuerpo |= {"defecto-nombre": d["nombre"], "defecto-min_s": str(d["min_s"]), "defecto-max_s": str(d["max_s"])}
    return cuerpo | extra


class Parametros(ConSesion):
    def setUp(self) -> None:
        super().setUp()
        with admin() as c:
            self.antes = {n: v for n, v in parametros.vigentes(c).items() if n in parametros.EDITABLES_CMS}
            self.base = {f.nombre: f.desde for f in parametros.listar(c) if f.nombre in parametros.EDITABLES_CMS}

    def tearDown(self) -> None:
        with admin() as c:
            parametros.fijar_varios(c, self.antes, origen="cli")
        super().tearDown()

    def vigentes(self) -> dict:
        with admin() as c:
            return {n: v for n, v in parametros.vigentes(c).items() if n in parametros.EDITABLES_CMS}

    def post(self, accion: str, valores: dict | None = None, **extra: str):  # type: ignore[no-untyped-def]
        return self.client.post("/parametros", _post_de(valores or self.antes, self.base, accion, **extra))

    # --- ver --------------------------------------------------------------------------------

    def test_pantalla(self) -> None:
        r = self.client.get("/parametros")
        self.assertEqual(r.status_code, 200)
        self.assertIn("no-store", r["Cache-Control"])
        self.assertEqual(len(r.context["b"].filas), len(self.antes[lp.FRANJAS]))
        self.assertTrue(r.context["semana"])
        self.assertContains(r, "intervalo.minimo_s")
        self.assertContains(r, "sesion.nueva_min_s")
        self.assertContains(r, "Validar")

    def test_todos_los_parametros_se_ven(self) -> None:
        """Ninguno se queda sin sitio: las franjas arriba y el resto en algún grupo."""
        en_grupos = [n for _, filas in lp.GRUPOS for n, _ in filas]
        self.assertEqual(sorted([*en_grupos, *parametros.EDITABLES_CMS]), sorted(parametros.NOMBRES))
        self.assertEqual(len(en_grupos), len(set(en_grupos)))

    def test_ritmo_en_pantalla(self) -> None:
        r = self.client.get("/parametros")
        self.assertTrue(r.context["ritmo"])
        self.assertContains(r, "Consultas a ICP por hora")
        self.assertNotContains(r, 'name="n"')
        # Los datos ficticios traen consultas de 25 s en los últimos días; leídas como cita_cms.
        p = r.context["p"]
        self.assertIsNotNone(p.duracion)
        self.assertGreaterEqual(p.duracion.muestras, len(datos.CONSULTAS))
        self.assertGreaterEqual(p.activas, 1)
        self.assertContains(r, "una consulta tarda")

    def test_ritmo_cuenta_lo_que_tarda_la_consulta(self) -> None:
        defecto = {lp.FRANJAS: [], lp.DEFECTO: {"nombre": "templada", "min_s": 120, "max_s": 300}}
        # Sin duración: solo la espera, 3600 ÷ 300 – 3600 ÷ 120.
        self.assertEqual(lp.ritmo(defecto, 1, 20, None)[0].por_busqueda, "12–30")
        # 30 s por consulta: 3600 ÷ 330 – 3600 ÷ 150.
        f = lp.ritmo(defecto, 1, 20, 30)[0]
        self.assertEqual((f.por_busqueda, f.con_activas, f.tope), ("11–24", "11–24", False))

    def test_ritmo_con_varias_activas_tope_del_turno(self) -> None:
        caliente = {lp.FRANJAS: [], lp.DEFECTO: {"nombre": "caliente", "min_s": 22, "max_s": 43}}
        # Sin duración, el suelo de 20 s: 180/h como mucho.
        f = lp.ritmo(caliente, 5, 20, None)[0]
        self.assertEqual((f.por_busqueda, f.con_activas, f.tope), ("84–164", "180–180", True))
        # Una consulta de 40 s pesa más que el suelo: 3600 ÷ 40 = 90/h entre todas.
        f = lp.ritmo(caliente, 5, 20, 40)[0]
        self.assertEqual((f.por_busqueda, f.con_activas, f.tope), ("43–58", "90–90", True))
        # Ninguna activa cuenta como una.
        self.assertEqual(lp.ritmo(caliente, 0, 20, 40)[0].con_activas, "43–58")

    # --- borrador -----------------------------------------------------------------------

    def test_subir_bajar_quitar_y_anadir_no_guardan(self) -> None:
        n = len(self.antes[lp.FRANJAS])
        r = self.post("subir-1")
        self.assertEqual(r.status_code, 200)
        filas = r.context["b"].filas
        self.assertEqual(filas[0].como_json(), lp._fila_de_json(self.antes[lp.FRANJAS][1]).como_json())
        self.assertEqual(len(self.post("quitar-0").context["b"].filas), n - 1)
        self.assertEqual(len(self.post("anadir").context["b"].filas), n + 1)
        self.assertEqual(self.post("bajar-99").status_code, 200)  # fuera de rango: nada
        self.assertEqual(self.vigentes(), self.antes)

    def test_validar_enseña_los_cambios_sin_guardar(self) -> None:
        nuevas = {**self.antes, lp.FRANJAS: list(reversed(self.antes[lp.FRANJAS]))}
        r = self.post("validar", nuevas)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.context["paso"], "revisar")
        lista, solo_orden, defecto = r.context["cambios"]
        self.assertTrue(solo_orden)
        self.assertFalse(defecto)
        self.assertContains(r, "Aplicar")
        self.assertEqual(self.vigentes(), self.antes)

    def test_aplicar_guarda_con_origen_cms(self) -> None:
        nuevas = {lp.FRANJAS: [{"nombre": "caliente", "dias": [1, 2, 3], "desde": "08:00", "hasta": "10:00",
                                "min_s": 300, "max_s": 480}],
                  lp.DEFECTO: {"nombre": "valle", "min_s": 900, "max_s": 1200}}
        r = self.post("aplicar", nuevas)
        self.assertEqual(r.status_code, 303)
        self.assertEqual(self.vigentes(), nuevas)
        with admin() as c:
            self.assertEqual({v.origen for v in (parametros.historial(c, lp.FRANJAS)[0],
                                                 parametros.historial(c, lp.DEFECTO)[0])}, {"cms"})
        r = self.client.get("/parametros/frecuencia.franjas")
        self.assertContains(r, "CMS")
        self.assertContains(r, "VIGENTE")

    def test_aplicar_sin_cambios(self) -> None:
        r = self.post("aplicar")
        self.assertEqual(r.status_code, 303)
        self.assertContains(self.client.get("/parametros"), "No había cambios")

    def test_errores_por_campo_con_422(self) -> None:
        malas = {lp.FRANJAS: [{"nombre": "caliente", "dias": [], "desde": "10:00", "hasta": "09:00",
                               "min_s": 60, "max_s": 30}],
                 lp.DEFECTO: {"nombre": "valle", "min_s": 0, "max_s": 10}}
        r = self.post("aplicar", malas)
        self.assertEqual(r.status_code, 422)
        fila = r.context["b"].filas[0]
        self.assertEqual(set(fila.errores), {"dias", "hasta", "max_s"})
        self.assertIn("min_s", r.context["b"].defecto.errores)
        self.assertEqual(self.vigentes(), self.antes)

    def test_lo_que_no_cuadra_no_vuelve_al_formulario(self) -> None:
        cuerpo = _post_de(self.antes, self.base, "validar")
        cuerpo |= {"f0-nombre": datos.NIE, "f0-desde": datos.NOMBRE, "f0-min_s": datos.MOVIL + "x",
                   "defecto-nombre": datos.EMAIL}
        r = self.client.post("/parametros", cuerpo)
        self.assertEqual(r.status_code, 422)
        for dato in (datos.NIE, datos.NOMBRE, datos.EMAIL, datos.MOVIL):
            self.assertNotContains(r, dato, status_code=422)

    def test_conflicto_si_otro_cambio_entre_medias(self) -> None:
        with admin() as c:
            parametros.fijar(c, lp.DEFECTO, '{"nombre": "templada", "min_s": 100, "max_s": 200}')
        nuevas = {**self.antes, lp.FRANJAS: self.antes[lp.FRANJAS][:1]}
        r = self.post("aplicar", nuevas)
        self.assertEqual(r.status_code, 409)
        self.assertContains(r, "ha cambiado mientras lo editabas", status_code=409)
        self.assertEqual(self.vigentes()[lp.FRANJAS], self.antes[lp.FRANJAS])

    def test_solo_se_escriben_las_franjas(self) -> None:
        """Un campo de otro parámetro metido en el POST no cambia nada."""
        with admin() as c:
            antes = parametros.vigentes(c)["intervalo.minimo_s"]
        r = self.post("aplicar", **{"intervalo.minimo_s": "5", "f0-intervalo.minimo_s": "5"})
        self.assertEqual(r.status_code, 303)
        with admin() as c:
            self.assertEqual(parametros.vigentes(c)["intervalo.minimo_s"], antes)

    # --- historial ----------------------------------------------------------------------

    def test_historial(self) -> None:
        r = self.client.get("/parametros/intervalo.minimo_s")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "solo lectura")
        self.assertEqual(self.client.get("/parametros/no.existe").status_code, 404)
        self.assertEqual(self.client.get(f"/parametros/{datos.NIE}").status_code, 404)

    def test_sin_logs_de_datos(self) -> None:
        with logs_capturados() as logs:
            self.client.get("/parametros")
            self.post("validar")
        texto = "\n".join(logs.textos)
        for dato in datos.PROHIBIDOS:
            self.assertNotIn(dato, texto)
