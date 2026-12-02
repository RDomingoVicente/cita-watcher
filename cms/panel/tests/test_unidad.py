"""Piezas sin base: periodo, paginación, enlaces y formato."""

from __future__ import annotations

from datetime import date, datetime, time

from django.test import SimpleTestCase

from cita_watcher.datos.horarios import Horario
from cita_watcher.tiempo import MADRID
from panel import formato, lecturas
from panel.filtros import Pagina, enlace, leer_pagina, leer_periodo

HOY = date(2026, 12, 1)


class Periodo(SimpleTestCase):
    def test_presets(self) -> None:
        self.assertEqual(leer_periodo({}, HOY).desde, date(2026, 11, 25))
        self.assertEqual(leer_periodo({"periodo": "hoy"}, HOY).n_dias, 1)
        self.assertEqual(leer_periodo({"periodo": "30d"}, HOY).desde, date(2026, 11, 2))
        self.assertEqual(leer_periodo({"periodo": "xx"}, HOY).clave, "7d")

    def test_rango(self) -> None:
        p = leer_periodo({"desde": "2026-11-25", "hasta": "2026-12-01"}, HOY)
        self.assertEqual((p.clave, p.n_dias, p.etiqueta), ("rango", 7, "25/11 – 01/12 · 7 días"))
        # Al revés, en el futuro o demasiado largo: se corrige.
        self.assertEqual(leer_periodo({"desde": "2026-12-05", "hasta": "2026-11-30"}, HOY).n_dias, 1)
        self.assertEqual(leer_periodo({"periodo": "rango", "hasta": "2027-01-01"}, HOY).hasta, HOY)
        self.assertEqual(leer_periodo({"desde": "2020-01-01", "hasta": "2026-12-01"}, HOY).n_dias, 92)

    def test_limites_en_hora_de_madrid(self) -> None:
        inicio, fin = leer_periodo({"periodo": "hoy"}, HOY).limites()
        self.assertEqual(inicio, datetime(2026, 12, 1, 0, 0, tzinfo=MADRID))
        self.assertEqual(fin, datetime(2026, 12, 2, 0, 0, tzinfo=MADRID))


class Paginas(SimpleTestCase):
    def test_pagina(self) -> None:
        self.assertEqual(Pagina(25, 1, 444).texto, "1–25 de 444")
        self.assertEqual(Pagina(25, 18, 444).texto, "426–444 de 444")
        self.assertEqual(Pagina(25, 1, 0).texto, "0 de 0")
        self.assertEqual(leer_pagina({"x_tam": "7", "x_pag": "99"}, "x", 30), Pagina(25, 2, 30))
        self.assertEqual(leer_pagina({"x_tam": "10", "x_pag": "-1"}, "x", 30), Pagina(10, 1, 30))

    def test_enlace(self) -> None:
        self.assertEqual(enlace({"a": "1", "b": "2"}, b=None, c="x y"), "?a=1&c=x+y")
        self.assertEqual(enlace({}), "?")


class Formato(SimpleTestCase):
    def test_dias_y_ventana(self) -> None:
        self.assertEqual(lecturas.describir_dias((1, 2, 3, 4, 5)), "L–V")
        self.assertEqual(lecturas.describir_dias((1, 2, 3, 4, 5, 6, 7)), "L–D")
        self.assertEqual(lecturas.describir_dias((1, 3, 5)), "L,X,V")
        self.assertEqual(lecturas.describir_dias((1, 2, 6, 7)), "L,M,S,D")
        h = Horario((1, 2, 3, 4, 5), time(7), time(23), 15, 5)
        self.assertEqual(lecturas.describir_ventana(h), "L–V 07:00–23:00")

    def test_fechas_y_duracion(self) -> None:
        martes = datetime(2026, 12, 1, 16, 2, tzinfo=MADRID)
        self.assertEqual(formato.fecha_corta(martes), "mar 01/12 16:02")
        self.assertEqual(formato.hora_o_fecha(martes, martes), "16:02")
        self.assertEqual(formato.hora_o_fecha(datetime(2026, 11, 30, 14, 24, tzinfo=MADRID), martes), "ayer 14:24")
        self.assertEqual(formato.duracion(34.4), "34 s")
        self.assertEqual(formato.duracion(125), "2 min 05 s")
        self.assertEqual(formato.entero(12345), "12.345")
