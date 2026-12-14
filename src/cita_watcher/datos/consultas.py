"""Registro de consultas a ICP (tabla `consulta`, una fila por consulta).

Cada consulta se asocia a su búsqueda; el titular (alias) se obtiene por
`busqueda.titular_id` y lo expone la vista `v_consulta`. En HAY_CITA se guardan además
las ofertas visibles en `cita_ofertada`. El mensaje y las ofertas llegan ya ofuscados
del flujo (icp/flujo.py): aquí no se reciben datos personales.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any

import psycopg
from psycopg.types.json import Jsonb


def registrar(
    conn: psycopg.Connection,
    *,
    busqueda_id: int,
    estado: str,
    inicio: datetime,
    fin: datetime | None,
    horario_id: int | None = None,
    perfil_version_id: int | None = None,
    paso: str | None = None,
    ip: str | None = None,
    asn: int | None = None,
    support_id: str | None = None,
    mensaje: str | None = None,
    html_ref: str | None = None,
    detalle: dict[str, Any] | None = None,
    ofertas: Sequence[str] = (),
) -> int:
    """Inserta la consulta (y sus ofertas) y actualiza busqueda.ultima_consulta."""
    with conn.transaction():
        fila = conn.execute(
            """
            INSERT INTO consulta (busqueda_id, horario_id, perfil_version_id, inicio, fin, estado,
                                  paso_alcanzado, ip_salida, asn, support_id, mensaje, html_ref, detalle)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING id
            """,
            (busqueda_id, horario_id, perfil_version_id, inicio, fin, estado, paso, ip, asn, support_id,
             mensaje, html_ref, Jsonb(detalle or {})),
        ).fetchone()
        assert fila is not None
        consulta_id = fila[0]
        for oferta in ofertas:
            conn.execute(
                "INSERT INTO cita_ofertada (consulta_id, oficina, texto) VALUES (%s, %s, %s)",
                (consulta_id, oferta, oferta),
            )
        conn.execute(
            "UPDATE busqueda SET ultima_consulta = %s WHERE id = %s", (fin or inicio, busqueda_id)
        )
    return consulta_id


def ultima(conn: psycopg.Connection, busqueda_id: int | None = None) -> datetime | None:
    """Inicio de la última consulta de la búsqueda (o de cualquiera, si no se indica)."""
    if busqueda_id is None:
        fila = conn.execute("SELECT max(inicio) FROM consulta").fetchone()
    else:
        fila = conn.execute("SELECT max(inicio) FROM consulta WHERE busqueda_id = %s", (busqueda_id,)).fetchone()
    return fila[0] if fila else None


def racha(conn: psycopg.Connection, busqueda_id: int) -> tuple[str | None, int]:
    """Estado de la última consulta y cuántas seguidas lo repiten (p. ej. ERROR_ICP ×3)."""
    estados = [
        f[0]
        for f in conn.execute(
            "SELECT estado FROM consulta WHERE busqueda_id = %s ORDER BY inicio DESC, id DESC LIMIT 100",
            (busqueda_id,),
        )
    ]
    if not estados:
        return None, 0
    n = 0
    for e in estados:
        if e != estados[0]:
            break
        n += 1
    return estados[0], n
