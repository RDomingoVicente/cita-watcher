"""Titulares, búsquedas y horarios: los datos que se gestionan desde la CLI."""

from __future__ import annotations

import psycopg

# vigilar escucha este canal y recalcula su plan al recibir un aviso (E1.4).
CANAL_BUSQUEDAS = "cita_busquedas"


def notificar_cambio(conn: psycopg.Connection) -> None:
    """NOTIFY dentro de la transacción en curso: solo se entrega si hay commit."""
    conn.execute(f"NOTIFY {CANAL_BUSQUEDAS}")
