"""Escrituras del CMS: siempre con las funciones de cita_watcher.datos, como la CLI.

Así hay un solo sitio con las reglas (validación, busqueda_evento y el NOTIFY
cita_busquedas que escucha `vigilar`). El CMS no escribe SQL propio ni habla con ICP.
"""

from __future__ import annotations

import re

from cita_watcher.datos import busquedas

from panel.bd import conectar

ORIGEN = "cms"  # busqueda_evento.origen
LONGITUD_NOMBRE = 40  # busqueda.nombre (0001)


def alta(nombre: str, perfil: str, alias: str) -> None:
    with conectar() as conn:
        busquedas.alta(conn, nombre, perfil, alias, origen=ORIGEN)


def activar(nombre: str) -> busquedas.Resultado:
    """Varias búsquedas activas a la vez: el motor limita las sesiones nuevas frente a F5
    entre todas ellas (sesion.nueva_min_s, 0015)."""
    with conectar() as conn:
        return busquedas.activar(conn, nombre, origen=ORIGEN)


def pausar(nombre: str) -> busquedas.Resultado:
    with conectar() as conn:
        return busquedas.desactivar(conn, nombre, origen=ORIGEN)


def nombre_sugerido(perfil: str, alias: str) -> str:
    """«<perfil>-<cliente>», recortado a 40 caracteres sin guion al final.

    Hasta la 2e el perfil hace de trámite y ya lleva la provincia (burgos-huella-tie).
    """
    nombre = re.sub(r"[^a-z0-9-]+", "-", f"{perfil}-{alias}".lower()).strip("-")
    return nombre[:LONGITUD_NOMBRE].rstrip("-")
