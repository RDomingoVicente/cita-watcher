"""Deduplicación de los avisos de estado (tabla `aviso_problema`, migración 0009; E1.7).

Un problema se avisa al aparecer y al resolverse; mientras sigue activo, solo se recuerda
cada `avisos.recordatorio_s`. Aquí solo se lleva la cuenta en la base: quien llama
(recorrido.py) decide el texto, envía el aviso y, si ntfy lo acepta, llama a `avisado`.
Un aviso que no se pudo enviar se vuelve a intentar la próxima vez que se active el
problema (en la siguiente consulta), nunca en bucle.

Claves: `salida`, `waf`, `pagina:<busqueda_id>`, `racha:<busqueda_id>` y, desde la 0030,
`trabajador:<busqueda_id>` (fallo interno de su trabajador en vigilar; 0 = reconocimientos).

Desde la 0032 (fase 4a) `salida` y `waf`, los que dependen de la IP, son **por motor**
(`aviso_problema.motor`): el de cada motor se abre y se resuelve por separado. Sin
`motor`, el de este proceso (CITA_MOTOR). Los de una búsqueda no llevan motor. Desde la
0033 (4b), `parado`: lleva el motor que no late (lo abre otro motor). Desde la 0035 (4d),
`justificante`: justificantes de ese motor sin subir a la base.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from cita_watcher import config

SALIDA = "salida"
WAF = "waf"
PARADO = "parado"  # 0033: un motor sin latido (lleva el motor parado, no el que avisa)
JUSTIFICANTE = "justificante"  # 0035: justificantes del motor sin subir a la base

# Qué toca hacer tras `activar`.
NUEVO = "nuevo"          # avisar del problema (aún no se avisó)
RECORDAR = "recordar"    # sigue activo y ha pasado el plazo del recordatorio
NADA = "nada"


POR_MOTOR = (SALIDA, WAF, PARADO, JUSTIFICANTE)  # 0032, 0033 y 0035


def _motor_de(clave: str, motor: str | None) -> str | None:
    if clave not in POR_MOTOR:
        return None
    return motor if motor is not None else config.motor()


def pagina(busqueda_id: int) -> str:
    return f"pagina:{busqueda_id}"


def racha(busqueda_id: int) -> str:
    return f"racha:{busqueda_id}"


def trabajador(busqueda_id: int) -> str:
    return f"trabajador:{busqueda_id}"


@dataclass(frozen=True)
class Activo:
    id: int
    accion: str  # NUEVO, RECORDAR o NADA


@dataclass(frozen=True)
class Resuelto:
    clave: str
    desde: datetime
    notificado: bool  # si se llegó a avisar (si no, tampoco se avisa de que se resolvió)


def activar(
    conn: psycopg.Connection,
    clave: str,
    recordatorio_s: float,
    detalle: dict[str, Any] | None = None,
    *,
    motor: str | None = None,
) -> Activo:
    """Abre el problema si no lo estaba y dice si hay que avisar. El detalle se actualiza
    con el último visto. `salida` y `waf`: el del motor."""
    m = _motor_de(clave, motor)
    with conn.transaction():
        conn.execute(
            """
            INSERT INTO aviso_problema (clave, detalle, motor) VALUES (%s, %s, %s)
            ON CONFLICT (clave, (coalesce(motor, ''))) WHERE resuelto IS NULL
            DO UPDATE SET detalle = EXCLUDED.detalle
            """,
            (clave, Jsonb(detalle or {}), m),
        )
        fila = conn.execute(
            """
            SELECT id, notificado IS NULL,
                   ultimo_aviso <= clock_timestamp() - make_interval(secs => %s)
            FROM aviso_problema WHERE clave = %s AND motor IS NOT DISTINCT FROM %s AND resuelto IS NULL
            FOR UPDATE
            """,
            (recordatorio_s, clave, m),
        ).fetchone()
    assert fila is not None
    pid, sin_avisar, toca_recordar = fila
    if sin_avisar:
        return Activo(pid, NUEVO)
    return Activo(pid, RECORDAR if toca_recordar else NADA)


def avisado(conn: psycopg.Connection, problema_id: int) -> None:
    """ntfy aceptó el aviso (el primero o un recordatorio)."""
    conn.execute(
        """
        UPDATE aviso_problema
        SET notificado = coalesce(notificado, clock_timestamp()), ultimo_aviso = clock_timestamp(),
            avisos = avisos + 1
        WHERE id = %s
        """,
        (problema_id,),
    )


def resolver(
    conn: psycopg.Connection, *claves: str, antes_de: datetime | None = None, motor: str | None = None
) -> list[Resuelto]:
    """Cierra los problemas abiertos de esas claves. Devuelve los que lo estaban.
    `salida` y `waf`: solo los del motor (0032).

    `antes_de`: solo los abiertos antes (0031: una consulta que empezó antes de que otra
    abriera el problema no lo resuelve)."""
    m = motor if motor is not None else (config.motor() if any(c in POR_MOTOR for c in claves) else None)
    filas = conn.execute(
        """
        UPDATE aviso_problema SET resuelto = clock_timestamp()
        WHERE resuelto IS NULL AND clave = ANY(%s) AND (%s::timestamptz IS NULL OR desde < %s)
          AND (motor IS NULL OR motor = %s)
        RETURNING clave, desde, notificado IS NOT NULL
        """,
        (list(claves), antes_de, antes_de, m),
    ).fetchall()
    return [Resuelto(*f) for f in sorted(filas, key=lambda f: claves.index(f[0]))]


def abiertos(conn: psycopg.Connection) -> list[tuple[str, datetime]]:
    """Problemas abiertos (clave, desde), del más antiguo al más reciente."""
    return [
        (f[0], f[1])
        for f in conn.execute("SELECT clave, desde FROM aviso_problema WHERE resuelto IS NULL ORDER BY desde")
    ]
