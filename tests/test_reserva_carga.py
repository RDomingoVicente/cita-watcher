"""Lectura de la página en la reserva cuando el documento cambia a mitad (sin navegador).

Carrera vista en el CI el 29/11/2026 (test_captcha_mal_escrito_sigue_esperando): durante el
relevo del paso 3, `_cargada` respondía el documento viejo (completo) y `_contenido` leía
el paso 4 a medio cargar, sin «Paso N de 5»; la reserva paraba con el CAPTCHA ya escrito.
Aquí la página es un doble que reproduce esa secuencia de forma determinista.
"""

from __future__ import annotations

from collections.abc import Iterator

from cita_watcher.icp import reserva

PASO3 = "<html><body><ul><li>Paso 3 de 5</li></ul><input id='captcha'></body></html>"
PASO4_A_MEDIAS = "<html><head><title>Cita</title></head>"
PASO4 = "<html><body><ul><li>Paso 4 de 5</li></ul><input id='chkTotal'></body></html>"


class PaginaDoble:
    """Cada lectura (`evaluate` de timeOrigin o readyState, `content`) consume el siguiente
    estado de `estados`: (timeOrigin, readyState, html). Así se fija en qué lectura exacta
    cambia el documento."""

    def __init__(self, estados: list[tuple[float, str, str]]) -> None:
        self._estados: Iterator[tuple[float, str, str]] = iter(estados)
        self._ultimo = estados[0]
        self.esperas = 0

    def _siguiente(self) -> tuple[float, str, str]:
        self._ultimo = next(self._estados, self._ultimo)
        return self._ultimo

    def evaluate(self, js: str) -> object:
        origen, estado, _ = self._siguiente()
        if js == reserva.JS_DOCUMENTO:
            return origen
        if js == reserva.JS_ESTADO_CARGA:
            return estado
        raise AssertionError(f"evaluate inesperado: {js}")

    def content(self) -> str:
        return self._siguiente()[2]

    def wait_for_timeout(self, _ms: float) -> None:
        self.esperas += 1


def nueva_reserva() -> reserva.Reserva:
    """Solo para los métodos de lectura: no necesitan cliente ni titular."""
    r = object.__new__(reserva.Reserva)
    r.reloj = iter(range(10_000)).__next__  # cada consulta del reloj avanza 1 s
    return r


VIEJO = (1.0, "complete", PASO3)
NUEVO_CARGANDO = (2.0, "loading", PASO4_A_MEDIAS)
NUEVO = (2.0, "complete", PASO4)


def test_documento_que_cambia_al_leer_se_descarta() -> None:
    # timeOrigin y readyState del viejo; content ya del nuevo a medio cargar.
    pagina = PaginaDoble([VIEJO, VIEJO, NUEVO_CARGANDO, NUEVO_CARGANDO, NUEVO_CARGANDO])
    assert nueva_reserva()._contenido_estable(pagina) is None  # type: ignore[arg-type]


def test_documento_cargando_no_se_lee() -> None:
    pagina = PaginaDoble([NUEVO_CARGANDO] * 5)
    assert nueva_reserva()._contenido_estable(pagina) is None  # type: ignore[arg-type]


def test_documento_estable_se_lee() -> None:
    p = nueva_reserva()._contenido_estable(PaginaDoble([NUEVO] * 5))  # type: ignore[arg-type]
    assert p is not None and "Paso 4 de 5" in p.texto


def test_esperar_carga_no_da_por_buena_una_pagina_a_medias() -> None:
    # Dos sondeos con el paso 4 cargando; después, completo.
    pagina = PaginaDoble([NUEVO_CARGANDO] * 4 + [NUEVO] * 4)
    nueva_reserva()._esperar_carga(pagina)  # type: ignore[arg-type]
    assert pagina.esperas >= 1
    assert "Paso 4 de 5" in pagina.content()
