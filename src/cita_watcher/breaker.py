"""Breaker: pausa sin tocar ICP tras un rechazo (tabla `breaker_evento`, 0001).

- `abrir` registra una pausa. Escala (la espera de la anterior por `breaker.factor`,
  hasta `breaker.max_s`) si la anterior **de la misma causa** sigue abierta (se vuelve a
  fallar al reanudar) o se abrió hace menos de `memoria_s` (`breaker.memoria_s`, 0011),
  aunque entre medias se cerrara con un éxito: F5 recuerda la IP más que la pausa
  (01/12/2026). Si no, empieza en la espera base.
- `cerrar` (tras una consulta con éxito: SIN_CITA o HAY_CITA) cierra el abierto: se puede
  volver a consultar, pero la escalada se conserva durante `memoria_s`.
- `abierto_hasta` dice hasta cuándo no se puede tocar ICP (None = se puede).

Las esperas (WAF_RECHAZO, CAPTCHA/DESCONOCIDO) salen de la tabla `parametro`.
ERROR_ICP no abre el breaker (decisión del 24/11/2026).

Desde la 0032 (fase 4a) el breaker es **por motor** (`breaker_evento.motor`): un rechazo
de F5 a la IP de un motor no para a los demás, y la escalada solo mira su historial. Sin
`motor`, el de este proceso (CITA_MOTOR); `abierto_hasta` sin motor mira todos (el CMS,
hasta la 4b).
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta

import psycopg

from cita_watcher import config

log = logging.getLogger(__name__)


def abrir(
    conn: psycopg.Connection,
    causa: str,
    espera_base_s: float,
    factor: float = 1.0,
    maximo_s: float | None = None,
    memoria_s: float = 0.0,
    motor: str | None = None,
) -> datetime:
    """Abre (o reabre escalando) el breaker del motor. Devuelve el instante hasta el que dura."""
    motor = motor if motor is not None else config.motor()
    with conn.transaction():
        conn.execute("LOCK TABLE breaker_evento IN SHARE ROW EXCLUSIVE MODE")
        ahora = conn.execute("SELECT clock_timestamp()").fetchone()[0]  # type: ignore[index]
        previo = conn.execute(
            "SELECT id, causa, espera FROM breaker_evento WHERE motor = %s AND cerrado IS NULL"
            " ORDER BY abierto DESC LIMIT 1",
            (motor,),
        ).fetchone()
        espera_s = espera_base_s
        escalado = False
        if previo is not None:
            pid, pcausa, pespera = previo
            if pcausa == causa:
                espera_s, escalado = pespera.total_seconds() * factor, True
            conn.execute("UPDATE breaker_evento SET cerrado = %s WHERE id = %s", (ahora, pid))
        if not escalado and memoria_s > 0:
            # Ya cerrado (por un éxito u otra causa), pero reciente: se escala desde él.
            reciente = conn.execute(
                """
                SELECT espera FROM breaker_evento
                WHERE motor = %s AND causa = %s AND abierto > %s - make_interval(secs => %s)
                ORDER BY abierto DESC LIMIT 1
                """,
                (motor, causa, ahora, memoria_s),
            ).fetchone()
            if reciente is not None:
                espera_s = reciente[0].total_seconds() * factor
        if maximo_s is not None:
            espera_s = min(espera_s, maximo_s)
        espera = timedelta(seconds=espera_s)
        conn.execute(
            "INSERT INTO breaker_evento (abierto, causa, espera, motor) VALUES (%s, %s, %s, %s)",
            (ahora, causa, espera, motor),
        )
    hasta = ahora + espera
    log.warning("breaker abierto por %s durante %s (hasta %s, motor %s)", causa, espera,
                hasta.isoformat(timespec="seconds"), motor)
    return hasta


def cerrar(conn: psycopg.Connection, antes_de: datetime | None = None, motor: str | None = None) -> bool:
    """Cierra el breaker del motor tras un éxito. True si había uno abierto.

    `antes_de` (0031, consultas solapadas): solo el abierto antes de que empezara la
    consulta con éxito; uno que abrió otra consulta mientras tanto sigue abierto."""
    motor = motor if motor is not None else config.motor()
    fila = conn.execute(
        """
        UPDATE breaker_evento SET cerrado = clock_timestamp()
        WHERE motor = %s AND cerrado IS NULL AND (%s::timestamptz IS NULL OR abierto < %s) RETURNING id
        """,
        (motor, antes_de, antes_de),
    ).fetchone()
    if fila:
        log.info("breaker cerrado tras una consulta con éxito")
    return fila is not None


def abierto_hasta(conn: psycopg.Connection, motor: str | None = None) -> datetime | None:
    """Fin de la pausa vigente del motor, o None si puede tocar ICP. Sin `motor`, la de
    cualquiera: el motor siempre pasa el suyo (el CMS usa `abiertos`)."""
    fila = conn.execute(
        """
        SELECT abierto + espera FROM breaker_evento
        WHERE (%s::text IS NULL OR motor = %s) AND cerrado IS NULL AND abierto + espera > clock_timestamp()
        ORDER BY abierto DESC LIMIT 1
        """,
        (motor, motor),
    ).fetchone()
    return fila[0] if fila else None


def abiertos(conn: psycopg.Connection) -> dict[str, datetime]:
    """Fin de la pausa vigente de cada motor con el breaker abierto (fase 4b: el CMS)."""
    return dict(conn.execute(
        """
        SELECT DISTINCT ON (motor) motor, abierto + espera FROM breaker_evento
        WHERE cerrado IS NULL AND abierto + espera > clock_timestamp()
        ORDER BY motor, abierto DESC
        """
    ).fetchall())
