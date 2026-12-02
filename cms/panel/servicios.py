"""Escrituras del CMS: siempre con las funciones de cita_watcher.datos, como la CLI.

Así hay un solo sitio con las reglas (validación, busqueda_evento y el NOTIFY
cita_busquedas que escucha `vigilar`). El CMS no escribe SQL propio ni habla con ICP.
"""

from __future__ import annotations

import re

from cita_watcher.datos import busquedas
from cita_watcher.errores import ErrorUsuario

from panel.bd import conectar

ORIGEN = "cms"  # busqueda_evento.origen
LONGITUD_NOMBRE = 40  # busqueda.nombre (0001)


def alta(nombre: str, perfil: str, alias: str) -> None:
    with conectar() as conn:
        busquedas.alta(conn, nombre, perfil, alias, origen=ORIGEN)


def activar(nombre: str) -> busquedas.Resultado:
    """Activa una búsqueda si no hay otra activa.

    Una sola a la vez (CLAUDE.md): cada búsqueda abre sus propias sesiones y F5 limita las
    sesiones nuevas por IP. Hasta que exista el límite global de sesiones nuevas (tarea
    aparte), el CMS no deja activar una segunda; la CLI sí, para quien sabe lo que hace.
    """
    with conectar() as conn:
        fila = conn.execute("SELECT activa FROM busqueda WHERE nombre = %s", (nombre,)).fetchone()
        if fila is None or fila[0]:  # no existe o ya activa: lo dice busquedas.activar
            return busquedas.activar(conn, nombre, origen=ORIGEN)
        otras = [f[0] for f in conn.execute(
            "SELECT nombre FROM busqueda WHERE activa AND nombre <> %s ORDER BY nombre", (nombre,)
        ).fetchall()]
        if otras:
            raise ErrorUsuario(
                f"no se puede activar {nombre}: ya está activa {', '.join(otras)}. De momento, una sola "
                "búsqueda activa a la vez (F5 limita las sesiones nuevas por IP); pausa la otra antes"
            )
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
