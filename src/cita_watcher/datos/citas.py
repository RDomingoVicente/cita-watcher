"""Reservas: sesión de reserva, cita reservada y bloqueo por titular (migración 0005).

- `bloqueo_titular`: un solo proceso reserva a la vez para un titular (advisory lock de
  sesión de PostgreSQL), para que dos búsquedas del mismo titular no reserven dos citas.
- `tiene_cita`: el titular ya tiene una cita reservada de hoy en adelante; no se reserva
  otra.
- `abrir_sesion` / `cerrar_sesion`: fila de `sesion_reserva` (modo, paso, resultado,
  detalle ya ofuscado y directorio del justificante). Desde la 0035 (fase 4d), con el
  motor que reserva y, si hay justificante, `justificante = 'pendiente'` hasta que
  `datos.justificantes.subir` lo deja en la base.
- `registrar_cita`: fila de `cita_reservada` (localizador, fecha, hora y oficina, sin
  datos personales).
- `anular`, `marcar_asistencia` y `cerrar_a_mano` (fase 2d-1, 0019): lo que se registra a
  mano después (CMS). Una cita anulada no cuenta en `tiene_cita`.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, time
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from cita_watcher import config
from cita_watcher.datos import notificar_cambio
from cita_watcher.errores import ErrorUsuario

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
          AND r.anulada IS NULL
        LIMIT 1
        """,
        (id_titular,),
    ).fetchone()
    return fila is not None


def abrir_sesion(conn: psycopg.Connection, consulta_id: int, modo: str = "automatica") -> None:
    with conn.transaction():
        conn.execute(
            "INSERT INTO sesion_reserva (consulta_id, abierta, modo, motor) VALUES (%s, clock_timestamp(), %s, %s)",
            (consulta_id, modo, config.motor()),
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
                justificante = CASE WHEN %(dir)s::text IS NOT NULL AND justificante IS NULL
                                    THEN 'pendiente' ELSE justificante END,
                motor = CASE WHEN %(dir)s::text IS NOT NULL THEN coalesce(motor, %(motor)s) ELSE motor END,
                cerrada = CASE WHEN %(cerrar)s THEN clock_timestamp() ELSE cerrada END
            WHERE consulta_id = %(id)s
            """,
            {
                "resultado": resultado, "paso": paso, "detalle": Jsonb(detalle) if detalle else None,
                "dir": dir_capturas, "cerrar": cerrar, "id": consulta_id,
                "motor": config.motor() if dir_capturas is not None else None,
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


# --- Lo que se registra a mano (fase 2d-1, 0019) ------------------------------------------

MOTIVOS_ANULACION = {
    "otra_via": "el cliente consiguió cita por otro lado",
    "cliente_no_cumplio": "el cliente no hizo lo que se le pedía",
    "otro": "otro motivo",
}
ASISTENCIAS = {"acudio": "acudió", "no_acudio": "no acudió"}


def anular(conn: psycopg.Connection, cita_id: int, motivo: str, origen: str = "cli") -> str:
    """Registra que la cita se anuló en ICP (eso se hace a mano, fuera del motor). La deja
    ANULADA, deja de contar en `tiene_cita` y su búsqueda queda ANULADA y pausada: nunca
    vuelve sola a buscar (decisión del usuario, 03/12/2026). Devuelve el nombre de la
    búsqueda."""
    if motivo not in MOTIVOS_ANULACION:
        raise ErrorUsuario("motivo de anulación no válido")
    with conn.transaction():
        fila = conn.execute(
            """
            SELECT r.anulada, b.id, b.nombre FROM cita_reservada r
            JOIN consulta c ON c.id = r.consulta_id JOIN busqueda b ON b.id = c.busqueda_id
            WHERE r.id = %s FOR UPDATE OF r, b
            """,
            (cita_id,),
        ).fetchone()
        if not fila:
            raise ErrorUsuario("no existe esa cita")
        anulada, busqueda_id, nombre = fila
        if anulada is not None:
            raise ErrorUsuario("esa cita ya está anulada")
        conn.execute(
            """
            UPDATE cita_reservada SET anulada = clock_timestamp(), motivo_anulacion = %s, origen_anulacion = %s
            WHERE id = %s
            """,
            (motivo, origen, cita_id),
        )
        conn.execute(
            "UPDATE busqueda SET activa = false, anulada = clock_timestamp() WHERE id = %s AND archivada IS NULL",
            (busqueda_id,),
        )
        conn.execute(
            "INSERT INTO busqueda_evento (busqueda_id, evento, origen) VALUES (%s, 'cita_anulada', %s)",
            (busqueda_id, origen),
        )
        notificar_cambio(conn)
    log.info("cita %d anulada (%s); búsqueda %s anulada", cita_id, motivo, nombre)
    return nombre


def marcar_asistencia(conn: psycopg.Connection, cita_id: int, asistencia: str | None) -> None:
    """Acudió / no acudió (None la borra). Solo en citas no anuladas cuya fecha ya llegó."""
    if asistencia is not None and asistencia not in ASISTENCIAS:
        raise ErrorUsuario("asistencia no válida")
    with conn.transaction():
        fila = conn.execute(
            "SELECT anulada, fecha_cita FROM cita_reservada WHERE id = %s FOR UPDATE", (cita_id,)
        ).fetchone()
        if not fila:
            raise ErrorUsuario("no existe esa cita")
        anulada, fecha = fila
        if anulada is not None:
            raise ErrorUsuario("la cita está anulada")
        hoy = conn.execute("SELECT (now() AT TIME ZONE 'Europe/Madrid')::date").fetchone()[0]  # type: ignore[index]
        if fecha > hoy:
            raise ErrorUsuario("la asistencia se marca a partir del día de la cita")
        conn.execute("UPDATE cita_reservada SET asistencia = %s WHERE id = %s", (asistencia, cita_id))
    log.info("cita %d: asistencia %s", cita_id, asistencia or "sin marcar")


def cerrar_a_mano(conn: psycopg.Connection, consulta_id: int, plazo_s: float) -> None:
    """Cierra en la base una reserva PARADA que se quedó abierta (la persona no la terminó
    o el motor se cayó). Solo si el motor ya no la lleva: parada (con `detalle`) o abierta
    hace más de `plazo_s` (reserva.max_s + reserva.relevo_max_s). No toca el navegador del
    motor ni ICP; deja constancia en `detalle`."""
    with conn.transaction():
        fila = conn.execute(
            """
            UPDATE sesion_reserva
            SET cerrada = clock_timestamp(),
                detalle = coalesce(detalle, '{}'::jsonb) || '{"cierre": "cerrada a mano"}'::jsonb
            WHERE consulta_id = %s AND cerrada IS NULL AND resultado IS NULL
              AND (detalle IS NOT NULL OR abierta < clock_timestamp() - make_interval(secs => %s))
            RETURNING 1
            """,
            (consulta_id, plazo_s),
        ).fetchone()
        if fila is None:
            raise ErrorUsuario("esa reserva no está parada: el motor todavía la lleva, o ya está cerrada")
    log.info("reserva de la consulta %d cerrada a mano", consulta_id)
