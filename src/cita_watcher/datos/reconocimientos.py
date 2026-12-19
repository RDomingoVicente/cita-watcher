"""Peticiones de reconocimiento de perfiles (migración 0027, fase 2f-3, 15/12/2026).

El CMS o la CLI piden el reconocimiento de un perfil «sin_reconocer» (`pedir`) y `vigilar`
lo atiende cuando le toca (`reconocer.atender`): recorre ICP hasta acEntrada sin escribir
nada y compara el formulario con el perfil. Ciclo de una petición:

    pendiente → en_curso → coincide | no_coincide | fallo
    pendiente → cancelado (a mano, o porque el perfil cambió de versión)

Como mucho una abierta (pendiente o en curso) por perfil. Sin datos personales.

Cada petición es de un motor (0032, fase 4a): se elige al pedirla (por defecto NAS) y solo
la atiende el `vigilar` de ese motor.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime

import psycopg

from cita_watcher.datos import catalogo, notificar_cambio
from cita_watcher.datos import perfiles as datos_perfiles
from cita_watcher.errores import ErrorUsuario
from cita_watcher.perfiles import validar_id

log = logging.getLogger(__name__)

PENDIENTE, EN_CURSO, COINCIDE, NO_COINCIDE, FALLO, CANCELADO = (
    "pendiente", "en_curso", "coincide", "no_coincide", "fallo", "cancelado")
ABIERTOS = (PENDIENTE, EN_CURSO)
RESULTADOS = (COINCIDE, NO_COINCIDE, FALLO, CANCELADO)
ORIGENES = ("cli", "cms")
MAX_MENSAJE = 1000

_COLUMNAS = """
    r.id, r.perfil_id, r.perfil_version_id, r.origen, r.pedido, r.estado, r.empezado, r.terminado,
    r.paso, r.estado_icp, r.diferencias, r.mensaje, r.html_ref, r.motor
"""


@dataclass(frozen=True)
class Reconocimiento:
    id: int
    perfil_id: str
    perfil_version_id: int
    origen: str
    pedido: datetime
    estado: str
    empezado: datetime | None
    terminado: datetime | None
    paso: str | None
    estado_icp: str | None
    diferencias: tuple[str, ...]
    mensaje: str | None
    html_ref: str | None
    motor: str = "NAS"  # 0032

    @property
    def abierto(self) -> bool:
        return self.estado in ABIERTOS


def _fila(f: tuple) -> Reconocimiento:
    return Reconocimiento(*f[:10], tuple(f[10] or ()), f[11], f[12], f[13])  # type: ignore[arg-type]


def _recortar(texto: str | None) -> str | None:
    if texto is None:
        return None
    return texto if len(texto) <= MAX_MENSAJE else texto[: MAX_MENSAJE - 1] + "…"


def _comprobar_perfil(conn: psycopg.Connection, perfil_id: str) -> int:
    """Versión vigente del perfil si se puede pedir su reconocimiento; si no, ErrorUsuario."""
    perfil = datos_perfiles.cargar(conn, perfil_id)
    if perfil.verificacion != "sin_reconocer":
        raise ErrorUsuario(f"el perfil {perfil_id} ya está verificado (hasta {perfil.verificacion})")
    prov = catalogo.provincia(conn, perfil.provincia)
    if prov is None or not catalogo.vigilable(prov.base_path):
        raise ErrorUsuario(f"el perfil {perfil_id} es de una provincia que no se puede vigilar ({perfil.provincia})")
    abierto = conn.execute(
        "SELECT estado FROM reconocimiento WHERE perfil_id = %s AND estado IN ('pendiente', 'en_curso')",
        (perfil_id,),
    ).fetchone()
    if abierto is not None:
        raise ErrorUsuario(f"el perfil {perfil_id} ya tiene un reconocimiento {_TEXTO_ABIERTO[abierto[0]]}")
    assert perfil.version_id is not None
    return perfil.version_id


_TEXTO_ABIERTO = {PENDIENTE: "en cola", EN_CURSO: "en curso"}


def _motor(conn: psycopg.Connection, motor: str | None) -> str | None:
    """El motor elegido, que tiene que existir; None: el de por defecto de la tabla (NAS)."""
    if motor is None:
        return None
    valor = motor.strip().upper()
    if not conn.execute("SELECT 1 FROM motor WHERE nombre = %s", (valor,)).fetchone():
        raise ErrorUsuario(f"no existe el motor {valor} (motor listar)")
    return valor


def _insertar(conn: psycopg.Connection, perfil_id: str, origen: str, motor: str | None = None) -> int:
    version = _comprobar_perfil(conn, perfil_id)
    try:
        with conn.transaction():
            # Sin motor elegido, la columna no se nombra (el CMS solo puede escribir
            # perfil_id, perfil_version_id y origen hasta la 4b): vale el de la tabla, NAS.
            if motor is None:
                fila = conn.execute(
                    "INSERT INTO reconocimiento (perfil_id, perfil_version_id, origen) VALUES (%s, %s, %s) RETURNING id",
                    (perfil_id, version, origen),
                ).fetchone()
            else:
                fila = conn.execute(
                    "INSERT INTO reconocimiento (perfil_id, perfil_version_id, origen, motor)"
                    " VALUES (%s, %s, %s, %s) RETURNING id",
                    (perfil_id, version, origen, motor),
                ).fetchone()
    except psycopg.errors.UniqueViolation:  # otra petición a la vez
        raise ErrorUsuario(f"el perfil {perfil_id} ya tiene un reconocimiento en cola") from None
    assert fila is not None
    return int(fila[0])


def pedir(conn: psycopg.Connection, perfil_id: str, origen: str = "cli", motor: str | None = None) -> int:
    """Pone en cola el reconocimiento de un perfil «sin_reconocer» en el motor elegido
    (por defecto NAS). Devuelve su id."""
    if origen not in ORIGENES:
        raise ValueError(f"origen no válido: {origen}")
    with conn.transaction():
        rid = _insertar(conn, perfil_id, origen, _motor(conn, motor))
        notificar_cambio(conn)  # vigilar se despierta y lo planifica
    log.info("perfil %s: reconocimiento en cola (%s, petición %s, motor %s)", perfil_id, origen, rid, motor or "NAS")
    return rid


def por_pedir(conn: psycopg.Connection, provincia: str) -> list[str]:
    """Perfiles de la provincia que se pueden poner en cola ahora (sin reconocer, sin
    petición abierta), por id."""
    filas = conn.execute(
        """
        SELECT v.perfil_id FROM perfil_version v
        WHERE v.vigencia @> now() AND v.provincia = %s AND v.verificacion = 'sin_reconocer'
          AND NOT EXISTS (SELECT 1 FROM reconocimiento r
                          WHERE r.perfil_id = v.perfil_id AND r.estado IN ('pendiente', 'en_curso'))
        ORDER BY v.perfil_id
        """,
        (provincia,),
    ).fetchall()
    prov = catalogo.provincia(conn, provincia)
    if prov is None or not catalogo.vigilable(prov.base_path):
        return []
    return [f[0] for f in filas]


def pedir_provincia(
    conn: psycopg.Connection, provincia: str, origen: str = "cli", motor: str | None = None
) -> list[str]:
    """Pone en cola todos los de `por_pedir` (todos o ninguno) en el motor elegido.
    Devuelve sus ids."""
    if origen not in ORIGENES:
        raise ValueError(f"origen no válido: {origen}")
    with conn.transaction():
        elegido = _motor(conn, motor)
        ids = por_pedir(conn, provincia)
        if not ids:
            raise ErrorUsuario(f"{provincia} no tiene perfiles sin reconocer por poner en cola")
        for perfil_id in ids:
            _insertar(conn, perfil_id, origen, elegido)
        notificar_cambio(conn)
    log.info("%s: %d reconocimientos en cola (%s)", provincia, len(ids), origen)
    return ids


def cancelar(conn: psycopg.Connection, perfil_id: str, origen: str = "cli") -> None:
    """Cancela la petición pendiente del perfil (la que está en curso no se puede parar)."""
    if origen not in ORIGENES:
        raise ValueError(f"origen no válido: {origen}")
    validar_id(perfil_id)
    if not conn.execute("SELECT 1 FROM perfil WHERE id = %s", (perfil_id,)).fetchone():
        raise ErrorUsuario(f"no existe el perfil {perfil_id} (perfil listar)")
    fila = conn.execute(
        """
        UPDATE reconocimiento SET estado = 'cancelado', terminado = clock_timestamp(), mensaje = %s
        WHERE perfil_id = %s AND estado = 'pendiente' RETURNING id
        """,
        (f"cancelado a mano ({origen})", perfil_id),
    ).fetchone()
    if fila is None:
        en_curso = conn.execute(
            "SELECT 1 FROM reconocimiento WHERE perfil_id = %s AND estado = 'en_curso'", (perfil_id,)
        ).fetchone()
        if en_curso:
            raise ErrorUsuario(f"el reconocimiento de {perfil_id} ya está en curso: no se puede cancelar")
        raise ErrorUsuario(f"el perfil {perfil_id} no tiene ningún reconocimiento en cola")
    log.info("perfil %s: reconocimiento %s cancelado (%s)", perfil_id, fila[0], origen)


# --- Lo que usa el motor (vigilar) ---------------------------------------------------------

def siguiente(conn: psycopg.Connection, motor: str | None = None) -> Reconocimiento | None:
    """La petición pendiente más antigua (con `motor`, de ese motor)."""
    fila = conn.execute(
        f"SELECT {_COLUMNAS} FROM reconocimiento r WHERE r.estado = 'pendiente'"
        " AND (%(m)s::text IS NULL OR r.motor = %(m)s) ORDER BY r.pedido, r.id LIMIT 1",
        {"m": motor},
    ).fetchone()
    return _fila(fila) if fila else None


def empezar(conn: psycopg.Connection, rid: int) -> bool:
    """Pendiente → en curso. False si ya no estaba pendiente (cancelada entre medias)."""
    fila = conn.execute(
        "UPDATE reconocimiento SET estado = 'en_curso', empezado = clock_timestamp() "
        "WHERE id = %s AND estado = 'pendiente' RETURNING id",
        (rid,),
    ).fetchone()
    return fila is not None


def terminar(
    conn: psycopg.Connection,
    rid: int,
    estado: str,
    *,
    paso: str | None = None,
    estado_icp: str | None = None,
    diferencias: list[str] | tuple[str, ...] = (),
    mensaje: str | None = None,
    html_ref: str | None = None,
) -> bool:
    """Pone el resultado a una petición abierta. False si ya estaba cerrada."""
    if estado not in RESULTADOS:
        raise ValueError(f"resultado no válido: {estado}")
    fila = conn.execute(
        """
        UPDATE reconocimiento
        SET estado = %s, terminado = clock_timestamp(), paso = %s, estado_icp = %s, diferencias = %s,
            mensaje = %s, html_ref = %s
        WHERE id = %s AND estado IN ('pendiente', 'en_curso') RETURNING perfil_id
        """,
        (estado, paso, estado_icp, list(diferencias), _recortar(mensaje), html_ref, rid),
    ).fetchone()
    if fila is not None:
        notificar_cambio(conn)  # el CMS lo ve al recargar; vigilar replanifica
    return fila is not None


def abandonar(conn: psycopg.Connection, motor: str | None = None) -> int:
    """Al arrancar vigilar: la que estaba en curso no terminó (reinicio a mitad). Queda
    como fallo y se puede volver a pedir. Con `motor`, solo las de ese motor. Devuelve cuántas."""
    filas = conn.execute(
        """
        UPDATE reconocimiento SET estado = 'fallo', terminado = clock_timestamp(),
               mensaje = 'vigilar se reinició a mitad del reconocimiento; vuelve a pedirlo'
        WHERE estado = 'en_curso' AND (%(m)s::text IS NULL OR motor = %(m)s) RETURNING perfil_id
        """,
        {"m": motor},
    ).fetchall()
    for (perfil_id,) in filas:
        log.warning("perfil %s: reconocimiento a medias al arrancar vigilar; queda como fallo", perfil_id)
    return len(filas)


# --- Lecturas (CLI y CMS) ------------------------------------------------------------------

def listar(conn: psycopg.Connection, perfil_id: str | None = None, limite: int = 50) -> list[Reconocimiento]:
    """Las más recientes primero (de un perfil o de todos)."""
    filas = conn.execute(
        f"""
        SELECT {_COLUMNAS} FROM reconocimiento r
        WHERE %(p)s::text IS NULL OR r.perfil_id = %(p)s
        ORDER BY r.pedido DESC, r.id DESC LIMIT %(n)s
        """,
        {"p": perfil_id, "n": limite},
    ).fetchall()
    return [_fila(f) for f in filas]


def ultimo(conn: psycopg.Connection, perfil_id: str) -> Reconocimiento | None:
    filas = listar(conn, perfil_id, limite=1)
    return filas[0] if filas else None


def ultimos(conn: psycopg.Connection) -> dict[str, Reconocimiento]:
    """La última petición de cada perfil."""
    filas = conn.execute(
        f"SELECT DISTINCT ON (r.perfil_id) {_COLUMNAS} FROM reconocimiento r "
        "ORDER BY r.perfil_id, r.pedido DESC, r.id DESC"
    ).fetchall()
    return {f[1]: _fila(f) for f in filas}


def en_cola(conn: psycopg.Connection, motor: str | None = None) -> int:
    """Peticiones pendientes (para el plan de vigilar; con `motor`, de ese motor)."""
    return int(conn.execute(  # type: ignore[index]
        "SELECT count(*) FROM reconocimiento WHERE estado = 'pendiente' AND (%(m)s::text IS NULL OR motor = %(m)s)",
        {"m": motor},
    ).fetchone()[0])
