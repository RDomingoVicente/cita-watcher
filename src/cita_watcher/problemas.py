"""Deduplicación de los avisos de estado (tabla `aviso_problema`, migración 0009; E1.7).

Un problema se avisa al aparecer y al resolverse; mientras sigue activo, solo se recuerda
cada `avisos.recordatorio_s`. Aquí solo se lleva la cuenta en la base: quien llama
(recorrido.py) decide el texto, envía el aviso y, si ntfy lo acepta, llama a `avisado`.
Un aviso que no se pudo enviar se vuelve a intentar la próxima vez que se active el
problema (en la siguiente consulta), nunca en bucle.

Claves: `salida`, `waf`, `pagina:<busqueda_id>`, `racha:<busqueda_id>` y, desde la 0030,
`trabajador:<busqueda_id>` (fallo interno de su trabajador en vigilar; 0 = reconocimientos).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

SALIDA = "salida"
WAF = "waf"

# Qué toca hacer tras `activar`.
NUEVO = "nuevo"          # avisar del problema (aún no se avisó)
RECORDAR = "recordar"    # sigue activo y ha pasado el plazo del recordatorio
NADA = "nada"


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
    conn: psycopg.Connection, clave: str, recordatorio_s: float, detalle: dict[str, Any] | None = None
) -> Activo:
    """Abre el problema si no lo estaba y dice si hay que avisar. El detalle se actualiza
    con el último visto."""
    with conn.transaction():
        conn.execute(
            """
            INSERT INTO aviso_problema (clave, detalle) VALUES (%s, %s)
            ON CONFLICT (clave) WHERE resuelto IS NULL DO UPDATE SET detalle = EXCLUDED.detalle
            """,
            (clave, Jsonb(detalle or {})),
        )
        fila = conn.execute(
            """
            SELECT id, notificado IS NULL,
                   ultimo_aviso <= clock_timestamp() - make_interval(secs => %s)
            FROM aviso_problema WHERE clave = %s AND resuelto IS NULL
            FOR UPDATE
            """,
            (recordatorio_s, clave),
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


def resolver(conn: psycopg.Connection, *claves: str, antes_de: datetime | None = None) -> list[Resuelto]:
    """Cierra los problemas abiertos de esas claves. Devuelve los que lo estaban.

    `antes_de`: solo los abiertos antes (0031: una consulta que empezó antes de que otra
    abriera el problema no lo resuelve)."""
    filas = conn.execute(
        """
        UPDATE aviso_problema SET resuelto = clock_timestamp()
        WHERE resuelto IS NULL AND clave = ANY(%s) AND (%s::timestamptz IS NULL OR desde < %s)
        RETURNING clave, desde, notificado IS NOT NULL
        """,
        (list(claves), antes_de, antes_de),
    ).fetchall()
    return [Resuelto(*f) for f in sorted(filas, key=lambda f: claves.index(f[0]))]


def abiertos(conn: psycopg.Connection) -> list[tuple[str, datetime]]:
    """Problemas abiertos (clave, desde), del más antiguo al más reciente."""
    return [
        (f[0], f[1])
        for f in conn.execute("SELECT clave, desde FROM aviso_problema WHERE resuelto IS NULL ORDER BY desde")
    ]
