"""`vigilar` PROVISIONAL (paso 1a): no contacta con ICP.

Comprueba que el esquema es el que espera la imagen (si no, termina con error),
escucha `LISTEN cita_busquedas` y, en cada aviso, relee de PostgreSQL las búsquedas
activas y registra en el log el plan que atendería. El ciclo real (comprobación
previa, recorrido, clasificación) llega en el paso 1c.
"""

from __future__ import annotations

import logging

import psycopg

from cita_watcher import db
from cita_watcher.datos import CANAL_BUSQUEDAS, busquedas
from cita_watcher.tiempo import local

log = logging.getLogger(__name__)

# Comprobación periódica de la conexión mientras no llegan avisos.
LATIDO_S = 60.0


def describir_plan(conn: psycopg.Connection) -> str:
    activas = [b for b in busquedas.listar(conn) if b.activa]
    if not activas:
        return "ninguna búsqueda activa"
    partes = []
    for b in activas:
        if b.vigente:
            partes.append(f"{b.nombre} ({b.vigente.describir()})")
        else:
            partes.append(f"{b.nombre} (sin horario vigente; programado desde {local(b.programado_desde)})")
    return f"{len(activas)} activa(s): " + "; ".join(partes)


def ejecutar(conn: psycopg.Connection, max_avisos: int | None = None) -> None:
    """Bucle de escucha. `max_avisos` solo para los tests."""
    db.comprobar_migraciones(conn)
    conn.execute(f"LISTEN {CANAL_BUSQUEDAS}")
    log.warning("vigilar PROVISIONAL (paso 1a): no contacta con ICP; solo registra el plan")
    log.info("plan inicial: %s", describir_plan(conn))
    recibidos = 0
    while max_avisos is None or recibidos < max_avisos:
        # Se consume el generador antes de usar la conexión para otra cosa.
        avisos = list(conn.notifies(timeout=LATIDO_S, stop_after=1))
        if avisos:
            recibidos += 1
            log.info("aviso %s recibido; plan: %s", CANAL_BUSQUEDAS, describir_plan(conn))
        else:
            conn.execute("SELECT 1")
