"""Intervalo mínimo global entre recorridos contra ICP (5 minutos, no configurable).

Se comprueba en PostgreSQL (tabla icp_recorrido) y no en memoria, porque `vigilar` y
`probar` son procesos distintos. La reserva se hace antes de tocar ICP, bajo un
advisory lock de transacción, con el reloj de la base: dos procesos nunca obtienen
permiso dentro de la misma ventana de 5 minutos.

`PermisoRecorrido` solo se obtiene con `reservar`; el cliente de ICP lo exige para abrir
un recorrido. Un test comprueba que ningún otro módulo de src/ lo construye.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timedelta

import psycopg

from cita_watcher.errores import ErrorUsuario

INTERVALO_MINIMO = timedelta(minutes=5)
LOCK_RECORRIDO = 2_481_126_002
ORIGENES = ("vigilar", "probar")


class IntervaloNoCumplido(ErrorUsuario):
    """Aún no han pasado 5 minutos desde el último recorrido. No se toca ICP."""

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


def restante(conn: psycopg.Connection) -> timedelta:
    """Tiempo que falta para poder hacer otro recorrido (cero si ya se puede)."""
    fila = conn.execute(
        "SELECT max(inicio) + %s - clock_timestamp() FROM icp_recorrido", (INTERVALO_MINIMO,)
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
