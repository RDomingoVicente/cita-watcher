"""Utilidades para probar el coordinador y los trabajadores de vigilar (fase 3b) sin red ni
ICP: ejecutores falsos que corren en los hilos de los trabajadores."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

import psycopg

from cita_watcher import recorrido, vigilar
from cita_watcher.trabajador import Pantalla, Trabajador


def sin_avisos(*_a: Any, **_k: Any) -> bool:
    return True


class SesionAbierta:
    """Navegador abierto y reutilizable (no cuenta como sesión nueva)."""

    def __init__(self) -> None:
        self.abierta = True
        self.cerrada = False

    def agotada(self) -> bool:
        return False

    def cerrar(self) -> None:
        self.abierta = False
        self.cerrada = True


@contextmanager
def coordinador(
    conn: psycopg.Connection,
    ejecutor: vigilar.Ejecutor,
    notificar: recorrido.Notificar = sin_avisos,
    *,
    reconocedor: vigilar.Reconocedor | None = None,
    pantalla: Pantalla | None = None,
    motor: str | None = None,
) -> Iterator[vigilar.Coordinador]:
    """Coordinador con la conexión del test (los trabajadores abren la suya con PGDATABASE,
    la base del test). Al salir, para a los trabajadores. `motor`: por defecto, CITA_MOTOR
    (NAS en los tests)."""
    c = vigilar.Coordinador(
        conn, ejecutor, notificar_de=lambda _c: notificar, reconocedor=reconocedor,
        pantalla=pantalla or Pantalla(respaldo=notificar), motor=motor,
    )
    try:
        yield c
    finally:
        c.parar(5)


def en_el_trabajador(
    c: vigilar.Coordinador, busqueda_id: int, fn: Callable[[recorrido.EstadoBusqueda], Any], orden: str = "prueba"
) -> None:
    """Prepara el estado de una búsqueda desde su propio hilo (regla de propiedad) y espera.
    Si su trabajador no existe aún, lo crea como lo haría el coordinador. Con
    `orden=CONSULTAR`, cuenta como un uso del navegador (`Resumen.ultimo_uso`)."""
    if busqueda_id not in c.trabajadores:
        (obj,) = (o for o in recorrido.objetivos(c.conn) if o.busqueda_id == busqueda_id)
        c.trabajadores[busqueda_id] = Trabajador(busqueda_id, obj.nombre, c.resultados, c.conectar)
    t = c.trabajadores[busqueda_id]
    assert t.enviar(orden, lambda _conn, e: fn(e)), "el trabajador está ocupado"
    c.asentar()


def con_sesion_abierta(c: vigilar.Coordinador, busqueda_id: int) -> SesionAbierta:
    sesion = SesionAbierta()
    en_el_trabajador(c, busqueda_id, lambda e: setattr(e, "sesion", sesion))
    return sesion
