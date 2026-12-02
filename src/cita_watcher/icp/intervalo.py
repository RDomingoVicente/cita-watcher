"""Suelo global entre consultas a ICP (parámetro `intervalo.minimo_s`, dinámico).

Sustituye al intervalo fijo de 5 minutos (decisión del 24/11/2026). El suelo sale de la
tabla `parametro` en cada reserva; si no hay fila vigente, INTERVALO_POR_DEFECTO. La
cadencia de cada franja horaria (más lenta) la decide el planificador; esto solo impide
que dos consultas, de cualquier proceso, salgan más juntas que el suelo.

Se comprueba en PostgreSQL (tabla icp_recorrido) y no en memoria, porque `vigilar` y
`probar` son procesos distintos. La reserva se hace antes de tocar ICP, bajo un
advisory lock de transacción, con el reloj de la base.

`PermisoRecorrido` solo se obtiene con `reservar` y vale para **una** consulta; el
cliente de ICP lo exige para abrir la sesión y para cada consulta que repite dentro de
ella. Un test comprueba que ningún otro módulo de src/ lo construye.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timedelta

import psycopg

from cita_watcher.errores import ErrorUsuario

# Si la tabla `parametro` no tiene `intervalo.minimo_s` vigente, y también suelo duro: un
# valor menor (metido a mano con SQL, sin pasar por `parametro fijar`) no lo baja. Igual
# que datos.parametros.INTERVALO_MINIMO_S (decisión del 01/12/2026; lo comprueba un test).
INTERVALO_POR_DEFECTO = timedelta(seconds=20)
LOCK_RECORRIDO = 2_481_126_002
ORIGENES = ("vigilar", "probar")


class IntervaloNoCumplido(ErrorUsuario):
    """Aún no ha pasado el suelo global desde la última consulta. No se toca ICP."""

    def __init__(self, restante: timedelta) -> None:
        self.restante = restante
        segundos = max(1, math.ceil(restante.total_seconds()))
        super().__init__(
            f"intervalo mínimo global: faltan {segundos} s para el siguiente recorrido contra ICP"
        )


@dataclass(frozen=True)
class PermisoRecorrido:
    id: int
    inicio: datetime
    origen: str


def minimo(conn: psycopg.Connection) -> timedelta:
    """Suelo vigente (`intervalo.minimo_s` de la tabla `parametro`), nunca menor de 20 s."""
    fila = conn.execute(
        """
        SELECT valor FROM parametro
        WHERE nombre = 'intervalo.minimo_s' AND vigencia @> clock_timestamp()
        """
    ).fetchone()
    if fila is None or isinstance(fila[0], bool) or not isinstance(fila[0], int | float) or fila[0] <= 0:
        return INTERVALO_POR_DEFECTO
    return max(timedelta(seconds=fila[0]), INTERVALO_POR_DEFECTO)


def restante(conn: psycopg.Connection) -> timedelta:
    """Tiempo que falta para poder hacer otra consulta (cero si ya se puede)."""
    fila = conn.execute(
        "SELECT max(inicio) + %s - clock_timestamp() FROM icp_recorrido", (minimo(conn),)
    ).fetchone()
    falta = fila[0] if fila else None
    return falta if falta is not None and falta > timedelta(0) else timedelta(0)


def reservar(conn: psycopg.Connection, origen: str, busqueda_id: int | None = None) -> PermisoRecorrido:
    """Registra un recorrido nuevo o lanza IntervaloNoCumplido sin registrar nada.

    Un registro con fecha futura (reloj de la base cambiado) también bloquea: cuenta
    desde su inicio, sea el que sea.
    """
    if origen not in ORIGENES:
        raise ValueError(f"origen no válido: {origen}")
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK_RECORRIDO,))
        falta = restante(conn)
        if falta > timedelta(0):
            raise IntervaloNoCumplido(falta)
        fila = conn.execute(
            "INSERT INTO icp_recorrido (origen, busqueda_id) VALUES (%s, %s) RETURNING id, inicio",
            (origen, busqueda_id),
        ).fetchone()
    assert fila is not None
    return PermisoRecorrido(id=fila[0], inicio=fila[1], origen=origen)
