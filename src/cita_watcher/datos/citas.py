"""Reservas: sesión de reserva, cita reservada y bloqueo por titular (migración 0005).

- `bloqueo_titular`: un solo proceso reserva a la vez para un titular (advisory lock de
  sesión de PostgreSQL), para que dos búsquedas del mismo titular no reserven dos citas.
- `tiene_cita`: el titular ya tiene una cita reservada de hoy en adelante; no se reserva
  otra.
- `abrir_sesion` / `cerrar_sesion`: fila de `sesion_reserva` (modo, paso, resultado,
  detalle ya ofuscado y directorio del justificante).
- `registrar_cita`: fila de `cita_reservada` (localizador, fecha, hora y oficina, sin
  datos personales).
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, time
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

log = logging.getLogger(__name__)

# Primera clave del advisory lock (la segunda es el id del titular).
CLAVE_RESERVA = 0x5E5E


def titular_id(conn: psycopg.Connection, busqueda_id: int) -> int | None:
    fila = conn.execute("SELECT titular_id FROM busqueda WHERE id = %s", (busqueda_id,)).fetchone()
    return fila[0] if fila else None


@contextmanager
def bloqueo_titular(conn: psycopg.Connection, id_titular: int) -> Iterator[bool]:
    """True si se obtuvo el bloqueo (y se libera al salir); False si otro lo tiene."""
    obtenido = conn.execute(
        "SELECT pg_try_advisory_lock(%s, %s)", (CLAVE_RESERVA, id_titular)
    ).fetchone()[0]  # type: ignore[index]
    try:
        yield bool(obtenido)
    finally:
        if obtenido:
            conn.execute("SELECT pg_advisory_unlock(%s, %s)", (CLAVE_RESERVA, id_titular))


def tiene_cita(conn: psycopg.Connection, id_titular: int) -> bool:
    """El titular tiene una cita reservada con fecha de hoy (Madrid) en adelante."""
    fila = conn.execute(
        """
        SELECT 1 FROM cita_reservada r
        JOIN consulta c ON c.id = r.consulta_id
        JOIN busqueda b ON b.id = c.busqueda_id
        WHERE b.titular_id = %s AND r.fecha_cita >= (now() AT TIME ZONE 'Europe/Madrid')::date
        LIMIT 1
        """,
        (id_titular,),
    ).fetchone()
    return fila is not None


def abrir_sesion(conn: psycopg.Connection, consulta_id: int, modo: str = "automatica") -> None:
    with conn.transaction():
        conn.execute(
            "INSERT INTO sesion_reserva (consulta_id, abierta, modo) VALUES (%s, clock_timestamp(), %s)",
            (consulta_id, modo),
        )


def cerrar_por_plazo(conn: psycopg.Connection, consulta_id: int) -> bool:
    """Cierra, sin resultado, una sesión de reserva que seguía abierta para la persona y
    cuyo plazo (`reserva.relevo_max_s`, 0014) se ha agotado: no se sabe si la terminó a
    mano. Conserva paso y detalle. True si estaba abierta."""
    with conn.transaction():
        fila = conn.execute(
            """
            UPDATE sesion_reserva
            SET cerrada = clock_timestamp(),
                detalle = coalesce(detalle, '{}'::jsonb) || '{"cierre": "plazo de la persona agotado"}'::jsonb
            WHERE consulta_id = %s AND cerrada IS NULL
            RETURNING 1
            """,
            (consulta_id,),
        ).fetchone()
    return fila is not None


def cerrar_sesion(
    conn: psycopg.Connection,
    consulta_id: int,
    *,
    resultado: str | None,
    paso: str | None,
    detalle: dict[str, Any] | None,
    dir_capturas: str | None,
    cerrar: bool = True,
) -> None:
    """`resultado`: 'confirmada', 'sin_confirmacion' o None (la persona sigue).
    `cerrar=False` deja la sesión abierta (la reserva paró y queda para la persona)."""
    with conn.transaction():
        conn.execute(
            """
            UPDATE sesion_reserva
            SET resultado = %(resultado)s, paso = %(paso)s, detalle = %(detalle)s,
                dir_capturas = coalesce(%(dir)s, dir_capturas),
                cerrada = CASE WHEN %(cerrar)s THEN clock_timestamp() ELSE cerrada END
            WHERE consulta_id = %(id)s
            """,
            {
                "resultado": resultado, "paso": paso, "detalle": Jsonb(detalle) if detalle else None,
                "dir": dir_capturas, "cerrar": cerrar, "id": consulta_id,
            },
        )


def registrar_cita(
    conn: psycopg.Connection,
    consulta_id: int,
    *,
    fecha: date,
    hora: time | None,
    oficina: str | None,
    localizador: str | None,
    origen: str = "automatica",
) -> int:
    with conn.transaction():
        fila = conn.execute(
            """
            INSERT INTO cita_reservada (consulta_id, localizador, fecha_cita, hora_cita, oficina, origen)
            VALUES (%s, %s, %s, %s, %s, %s) RETURNING id
            """,
            (consulta_id, localizador, fecha, hora, oficina, origen),
        ).fetchone()
    return fila[0]  # type: ignore[index]
