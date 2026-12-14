"""Perfiles de trámite en la base (migración 0025, fase 2f-1, 14/12/2026).

Un perfil tiene versiones con vigencia [desde, hasta), como los horarios: cambiarlo cierra
la vigente y abre otra, y una búsqueda activa toma la nueva al abrir su siguiente sesión.
Cada versión sabe hasta dónde se ha visto contra ICP real (`verificacion`): una búsqueda
no se activa ni se vigila con un perfil «sin_reconocer»; `catalogo.sh reconocer` lo sube a
«acentrada» y una consulta que llega a acCitar, a «accitar». Nunca baja: una versión nueva
(otro contenido) vuelve a empezar.

Las reglas del contenido son las de `perfiles.validar`, aquí y en los CHECK de la tabla.
Datos públicos de ICP: sin datos personales.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, replace
from datetime import datetime

import psycopg

from cita_watcher.datos import notificar_cambio
from cita_watcher.errores import ErrorUsuario
from cita_watcher.perfiles import VERIFICACIONES, Opcion, Perfil, validar_id

log = logging.getLogger(__name__)

ORIGENES = ("cli", "cms")

_COLUMNAS = """
    v.perfil_id, v.provincia, v.oficina_codigo, v.oficina_texto, v.grupo, v.tramite_codigo,
    v.tramite_texto, v.documento, v.campos, v.id, v.verificacion
"""


def _perfil(fila: tuple) -> Perfil:
    return Perfil(
        id=fila[0], provincia=fila[1], oficina=Opcion(fila[2], fila[3]), grupo_tramite=fila[4],
        tramite=Opcion(fila[5], fila[6]), documento=fila[7], campos=tuple(fila[8]),
        version_id=fila[9], verificacion=fila[10],
    )


def cargar(conn: psycopg.Connection, perfil_id: str) -> Perfil:
    """La versión vigente del perfil. ErrorUsuario si no existe o no tiene versión vigente."""
    validar_id(perfil_id)
    fila = conn.execute(
        f"SELECT {_COLUMNAS} FROM perfil_version v WHERE v.perfil_id = %s AND v.vigencia @> now()",
        (perfil_id,),
    ).fetchone()
    if fila is not None:
        return _perfil(fila)
    if conn.execute("SELECT 1 FROM perfil WHERE id = %s", (perfil_id,)).fetchone():
        raise ErrorUsuario(f"el perfil {perfil_id} no tiene versión vigente")
    raise ErrorUsuario(f"no existe el perfil {perfil_id} (perfil listar)")


def listar(conn: psycopg.Connection, provincia: str | None = None) -> list[Perfil]:
    """Versión vigente de cada perfil (los que no tienen ninguna no salen), por provincia e id."""
    filas = conn.execute(
        f"""
        SELECT {_COLUMNAS} FROM perfil_version v
        WHERE v.vigencia @> now() AND (%(p)s::text IS NULL OR v.provincia = %(p)s)
        ORDER BY v.provincia, v.perfil_id
        """,
        {"p": provincia},
    ).fetchall()
    return [_perfil(f) for f in filas]


def sin_version(conn: psycopg.Connection) -> list[str]:
    """Perfiles sin versión vigente: no se pueden usar (búsquedas de antes de la 0025 con
    un perfil que ya no estaba en perfiles/)."""
    return [i for (i,) in conn.execute(
        "SELECT p.id FROM perfil p WHERE NOT EXISTS "
        "(SELECT 1 FROM perfil_version v WHERE v.perfil_id = p.id AND v.vigencia @> now()) ORDER BY p.id"
    )]


@dataclass(frozen=True)
class Version:
    id: int
    desde: datetime
    hasta: datetime | None
    perfil: Perfil
    verificacion: str
    verificado: datetime | None
    origen: str


def historial(conn: psycopg.Connection, perfil_id: str) -> list[Version]:
    """Todas las versiones del perfil, de la más reciente a la más antigua."""
    validar_id(perfil_id)
    if not conn.execute("SELECT 1 FROM perfil WHERE id = %s", (perfil_id,)).fetchone():
        raise ErrorUsuario(f"no existe el perfil {perfil_id} (perfil listar)")
    filas = conn.execute(
        f"""
        SELECT {_COLUMNAS}, lower(v.vigencia), upper(v.vigencia), v.verificado, v.origen
        FROM perfil_version v WHERE v.perfil_id = %s ORDER BY lower(v.vigencia) DESC
        """,
        (perfil_id,),
    ).fetchall()
    return [Version(f[9], f[11], f[12], _perfil(f[:11]), f[10], f[13], f[14]) for f in filas]


def _mismo_contenido(a: Perfil, b: Perfil) -> bool:
    quitar = {"id": "", "version_id": None, "verificacion": None}
    return replace(a, **quitar) == replace(b, **quitar)  # type: ignore[arg-type]


def guardar(conn: psycopg.Connection, perfil: Perfil, origen: str = "cli") -> str:
    """Da de alta el perfil o le abre una versión nueva (cierra la vigente), siempre
    «sin_reconocer». Devuelve «alta», «version» o «sin_cambios» (mismo contenido: no se
    toca nada y conserva su verificación)."""
    if origen not in ORIGENES:
        raise ValueError(f"origen no válido: {origen}")
    validar_id(perfil.id)
    with conn.transaction():
        existe = conn.execute("SELECT 1 FROM perfil WHERE id = %s FOR UPDATE", (perfil.id,)).fetchone()
        if existe is None:
            conn.execute("INSERT INTO perfil (id) VALUES (%s)", (perfil.id,))
            resultado = "alta"
        else:
            vigente = conn.execute(
                f"SELECT {_COLUMNAS} FROM perfil_version v WHERE v.perfil_id = %s AND upper_inf(v.vigencia)",
                (perfil.id,),
            ).fetchone()
            if vigente is not None and _mismo_contenido(_perfil(vigente), perfil):
                return "sin_cambios"
            resultado = "version"
        instante = conn.execute("SELECT clock_timestamp()").fetchone()[0]  # type: ignore[index]
        conn.execute(
            "UPDATE perfil_version SET vigencia = tstzrange(lower(vigencia), %s, '[)') "
            "WHERE perfil_id = %s AND upper_inf(vigencia)",
            (instante, perfil.id),
        )
        conn.execute(
            """
            INSERT INTO perfil_version (perfil_id, vigencia, provincia, grupo, oficina_codigo, oficina_texto,
                                        tramite_codigo, tramite_texto, documento, campos, origen)
            VALUES (%s, tstzrange(%s, NULL, '[)'), %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (perfil.id, instante, perfil.provincia, perfil.grupo_tramite, perfil.oficina.codigo,
             perfil.oficina.texto, perfil.tramite.codigo, perfil.tramite.texto, perfil.documento,
             list(perfil.campos), origen),
        )
        notificar_cambio(conn)  # vigilar replanifica (una búsqueda en pausa por su perfil vuelve)
    log.info("perfil %s: %s (sin reconocer)", perfil.id, "dado de alta" if resultado == "alta" else "versión nueva")
    return resultado


def subir_verificacion(conn: psycopg.Connection, version_id: int, nivel: str) -> bool:
    """Sube la verificación de una versión hasta `nivel` (nunca la baja). True si cambió."""
    if nivel not in VERIFICACIONES[1:]:
        raise ValueError(f"nivel no válido: {nivel}")
    orden = VERIFICACIONES.index(nivel)
    cambiada = conn.execute(
        """
        UPDATE perfil_version SET verificacion = %s, verificado = clock_timestamp()
        WHERE id = %s AND array_position(%s::text[], verificacion) - 1 < %s
        RETURNING perfil_id
        """,
        (nivel, version_id, list(VERIFICACIONES), orden),
    ).fetchone()
    if cambiada is not None:
        notificar_cambio(conn)
        log.info("perfil %s: verificado hasta %s (versión %s)", cambiada[0], nivel, version_id)
    return cambiada is not None


def fijar_verificacion(conn: psycopg.Connection, perfil_id: str, nivel: str) -> None:
    """A mano (CLI): fija la verificación de la versión vigente, también hacia abajo. Para
    lo que se ha comprobado fuera del motor, o para volver a exigir un reconocimiento."""
    if nivel not in VERIFICACIONES:
        raise ErrorUsuario(f"verificación no válida: {nivel} ({', '.join(VERIFICACIONES)})")
    vigente = cargar(conn, perfil_id)
    conn.execute(
        "UPDATE perfil_version SET verificacion = %s, "
        "verificado = CASE WHEN %s = 'sin_reconocer' THEN NULL ELSE clock_timestamp() END WHERE id = %s",
        (nivel, nivel, vigente.version_id),
    )
    notificar_cambio(conn)
    log.info("perfil %s: verificación fijada a mano en %s", perfil_id, nivel)
