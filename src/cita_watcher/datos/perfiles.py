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
import re
import unicodedata
from dataclasses import dataclass, replace
from datetime import datetime

import psycopg

from cita_watcher.datos import catalogo, notificar_cambio
from cita_watcher.errores import ErrorUsuario
from cita_watcher.perfiles import OFICINA_PRESELECCIONADA, VERIFICACIONES, Opcion, Perfil, validar_id

log = logging.getLogger(__name__)

ORIGENES = ("cli", "cms")
# Primera clave del advisory lock de `guardar` (la segunda, el hash del id del perfil).
CLAVE_PERFIL = 0x9E2F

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


def guardar(conn: psycopg.Connection, perfil: Perfil, origen: str = "cli", solo_alta: bool = False) -> str:
    """Da de alta el perfil o le abre una versión nueva (cierra la vigente), siempre
    «sin_reconocer». Devuelve «alta», «version» o «sin_cambios» (mismo contenido: no se
    toca nada y conserva su verificación). Con `solo_alta`, ErrorUsuario si ya existe."""
    if origen not in ORIGENES:
        raise ValueError(f"origen no válido: {origen}")
    validar_id(perfil.id)
    with conn.transaction():
        # Un advisory lock por perfil y no SELECT … FOR UPDATE: el CMS (CMS 0009) no tiene
        # UPDATE en `perfil`, que es lo que pide FOR UPDATE.
        conn.execute("SELECT pg_advisory_xact_lock(%s, hashtext(%s))", (CLAVE_PERFIL, perfil.id))
        existe = conn.execute("SELECT 1 FROM perfil WHERE id = %s", (perfil.id,)).fetchone()
        if existe is not None and solo_alta:
            raise ErrorUsuario(f"ya existe el perfil {perfil.id}")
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
        if resultado == "version":
            # La petición de reconocimiento pendiente era de la versión que se cierra (0027).
            conn.execute(
                "UPDATE reconocimiento SET estado = 'cancelado', terminado = clock_timestamp(), "
                "mensaje = 'el perfil cambió de versión antes de su turno; pídelo de nuevo' "
                "WHERE perfil_id = %s AND estado = 'pendiente'",
                (perfil.id,),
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


# --- Perfiles desde el catálogo (fase 2f-2, plan aprobado el 14/12/2026) -----------------
# Provincia, grupo, código y texto, del catálogo (`catalogo.resolver`); documento y campos,
# de la plantilla del trámite (0026). Nacen «sin_reconocer», como todo lo que se guarda.

def id_para(provincia: str, alias: str) -> str:
    """«<provincia>-<alias>» en minúsculas, sin acentos (decisión del 14/12/2026: los 16
    perfiles anteriores conservan su id, como burgos-huella-tie)."""
    base = unicodedata.normalize("NFKD", f"{provincia}-{alias}").encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", base).strip("-")[:64].rstrip("-")


# Qué pasaría al crear el perfil del trámite en una provincia (clave, texto).
CREAR, YA_TIENE, NO_LO_TIENE, NO_VIGILABLE, ID_OCUPADO = (
    "crear", "ya_tiene", "no_lo_tiene", "no_vigilable", "id_ocupado")
ESTADOS_CANDIDATO = {
    CREAR: "se puede crear",
    YA_TIENE: "ya tiene perfil",
    NO_LO_TIENE: "no tiene el trámite",
    NO_VIGILABLE: "no se puede vigilar",
    ID_OCUPADO: "el id ya es de otro perfil",
}


@dataclass(frozen=True)
class Candidato:
    provincia: str
    id: str  # el que tendría el perfil nuevo
    estado: str  # clave de ESTADOS_CANDIDATO
    resuelto: catalogo.Resuelto | None
    existentes: tuple[str, ...]  # perfiles vigentes de esa provincia con un código del trámite

    @property
    def etiqueta(self) -> str:
        return ESTADOS_CANDIDATO[self.estado]


def _tramite(conn: psycopg.Connection, alias: str) -> catalogo.FilaTramite:
    tramite = next((t for t in catalogo.tramites(conn) if t.alias == alias), None)
    if tramite is None:
        raise ErrorUsuario(f"no existe el trámite {alias}")
    return tramite


def _candidato(conn: psycopg.Connection, tramite: catalogo.FilaTramite, nombre: str, base_path: str,
               vigentes: list[Perfil], ids: set[str]) -> Candidato:
    r = catalogo.resolver(conn, tramite.alias, nombre)
    existentes = tuple(p.id for p in vigentes if p.provincia == nombre and p.grupo_tramite == tramite.grupo
                       and p.tramite.codigo in tramite.codigos)
    nuevo = id_para(nombre, tramite.alias)
    if r is None:
        estado = NO_LO_TIENE
    elif not catalogo.vigilable(base_path):
        estado = NO_VIGILABLE
    elif existentes:
        estado = YA_TIENE
    elif nuevo in ids:
        estado = ID_OCUPADO
    else:
        estado = CREAR
    return Candidato(nombre, nuevo, estado, r, existentes)


def _ids(conn: psycopg.Connection) -> set[str]:
    return {i for (i,) in conn.execute("SELECT id FROM perfil")}


def candidatos(conn: psycopg.Connection, alias: str) -> list[Candidato]:
    """Cada provincia con captura y si se le puede crear el perfil de ese trámite, por nombre."""
    tramite = _tramite(conn, alias)
    vigentes, ids = listar(conn), _ids(conn)
    return [
        _candidato(conn, tramite, f.nombre, f.base_path, vigentes, ids)
        for f in catalogo.provincias(conn) if f.capturada is not None
    ]


def candidato(conn: psycopg.Connection, alias: str, provincia: str) -> Candidato | None:
    """El de una provincia; None si no está en el catálogo o no tiene captura."""
    tramite = _tramite(conn, alias)
    f = catalogo.provincia(conn, provincia)
    if f is None or f.capturada is None:
        return None
    return _candidato(conn, tramite, f.nombre, f.base_path, listar(conn, provincia), _ids(conn))


def desde_catalogo(conn: psycopg.Connection, provincia: str, alias: str) -> Perfil:
    """El perfil que se crearía (sin guardar). ErrorUsuario si no se puede crear."""
    c = candidato(conn, alias, provincia)
    if c is None:
        raise ErrorUsuario(f"{provincia} no está en el catálogo o no tiene captura")
    if c.estado != CREAR:
        detalle = f" ({', '.join(c.existentes)})" if c.existentes else ""
        raise ErrorUsuario(f"{alias} en {provincia}: {c.etiqueta}{detalle}")
    assert c.resuelto is not None
    plantilla = catalogo.plantilla(conn, alias)
    return Perfil(
        id=c.id, provincia=provincia, oficina=Opcion(*OFICINA_PRESELECCIONADA), grupo_tramite=c.resuelto.grupo,
        tramite=Opcion(c.resuelto.codigo, c.resuelto.texto), documento=plantilla.documento, campos=plantilla.campos,
    )


def alta_lote(conn: psycopg.Connection, alias: str, provincias: list[str], origen: str = "cli") -> list[str]:
    """Crea el perfil del trámite en cada provincia: todos o ninguno (si una no se puede,
    ErrorUsuario y no se guarda nada). Devuelve los ids, en el orden recibido."""
    if not provincias:
        raise ErrorUsuario("elige al menos una provincia")
    if len(set(provincias)) != len(provincias):
        raise ErrorUsuario("provincias repetidas")
    ids = []
    with conn.transaction():
        for provincia in provincias:
            perfil = desde_catalogo(conn, provincia, alias)
            guardar(conn, perfil, origen=origen, solo_alta=True)
            ids.append(perfil.id)
    return ids


def editar(conn: psycopg.Connection, perfil_id: str, documento: str, campos: list[str],
           texto_del_catalogo: bool = False, origen: str = "cli") -> str:
    """Versión nueva con otro documento o campos y, si se pide, el texto que tiene hoy su
    código en el catálogo de la provincia. Devuelve lo mismo que `guardar`."""
    vigente = cargar(conn, perfil_id)
    ordenados = catalogo.validar_documento_campos(documento, campos)
    tramite = vigente.tramite
    if texto_del_catalogo:
        fila = conn.execute(
            "SELECT pt.grupo, pt.texto FROM provincia_tramite pt JOIN provincia p ON p.id = pt.provincia_id "
            "WHERE p.nombre = %s AND pt.codigo = %s AND NOT pt.ausente",
            (vigente.provincia, tramite.codigo),
        ).fetchone()
        if fila is None:
            raise ErrorUsuario(f"el código {tramite.codigo} no está en el catálogo actual de {vigente.provincia}")
        if fila[0] != vigente.grupo_tramite:
            raise ErrorUsuario(f"el código {tramite.codigo} es de otro grupo en el catálogo de {vigente.provincia}")
        tramite = Opcion(tramite.codigo, fila[1])
    nuevo = replace(vigente, documento=documento, campos=ordenados, tramite=tramite, version_id=None, verificacion=None)
    return guardar(conn, nuevo, origen=origen)


def busquedas_de(conn: psycopg.Connection, perfil_id: str) -> list[tuple[str, bool]]:
    """(nombre, activa) de las búsquedas sin archivar que usan el perfil."""
    return conn.execute(
        "SELECT nombre, activa FROM busqueda WHERE perfil = %s AND archivada IS NULL ORDER BY nombre", (perfil_id,)
    ).fetchall()
