"""Breaker: pausa sin tocar ICP tras un rechazo (tabla `breaker_evento`, 0001).

- `abrir` registra una pausa. Si la anterior **de la misma causa** no se cerró con un
  éxito (es decir, se vuelve a fallar al reanudar), la espera se multiplica por
  `breaker.factor` hasta `breaker.max_s`; si no, empieza en la espera base.
- `cerrar` (tras una consulta con éxito: SIN_CITA o HAY_CITA) cierra el abierto y la
  siguiente apertura vuelve a la espera base.
- `abierto_hasta` dice hasta cuándo no se puede tocar ICP (None = se puede).

Las esperas (WAF_RECHAZO, CAPTCHA/DESCONOCIDO) salen de la tabla `parametro`.
ERROR_ICP no abre el breaker (decisión del 24/11/2026).
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta

import psycopg

log = logging.getLogger(__name__)


def abrir(
    conn: psycopg.Connection,
    causa: str,
    espera_base_s: float,
    factor: float = 1.0,
    maximo_s: float | None = None,
) -> datetime:
    """Abre (o reabre escalando) el breaker. Devuelve el instante hasta el que dura."""
    with conn.transaction():
        conn.execute("LOCK TABLE breaker_evento IN SHARE ROW EXCLUSIVE MODE")
        ahora = conn.execute("SELECT clock_timestamp()").fetchone()[0]  # type: ignore[index]
        previo = conn.execute(
            "SELECT id, causa, espera FROM breaker_evento WHERE cerrado IS NULL ORDER BY abierto DESC LIMIT 1"
        ).fetchone()
        espera_s = espera_base_s
        if previo is not None:
            pid, pcausa, pespera = previo
            if pcausa == causa:
                espera_s = pespera.total_seconds() * factor
            conn.execute("UPDATE breaker_evento SET cerrado = %s WHERE id = %s", (ahora, pid))
        if maximo_s is not None:
            espera_s = min(espera_s, maximo_s)
        espera = timedelta(seconds=espera_s)
        conn.execute(
            "INSERT INTO breaker_evento (abierto, causa, espera) VALUES (%s, %s, %s)", (ahora, causa, espera)
        )
    hasta = ahora + espera
    log.warning("breaker abierto por %s durante %s (hasta %s)", causa, espera, hasta.isoformat(timespec="seconds"))
    return hasta


def cerrar(conn: psycopg.Connection) -> bool:
    """Cierra el breaker tras un éxito. True si había uno abierto."""
    fila = conn.execute(
        "UPDATE breaker_evento SET cerrado = clock_timestamp() WHERE cerrado IS NULL RETURNING id"
    ).fetchone()
    if fila:
        log.info("breaker cerrado tras una consulta con éxito")
    return fila is not None


def abierto_hasta(conn: psycopg.Connection) -> datetime | None:
    """Fin de la pausa vigente, o None si se puede tocar ICP."""
    fila = conn.execute(
        """
        SELECT abierto + espera FROM breaker_evento
        WHERE cerrado IS NULL AND abierto + espera > clock_timestamp()
        ORDER BY abierto DESC LIMIT 1
        """
    ).fetchone()
    return fila[0] if fila else None
