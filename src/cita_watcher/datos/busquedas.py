"""Búsquedas: unen un titular (alias) con un perfil de trámite.

Nacen inactivas. Solo se activan si tienen titular, un horario vigente o programado y
un perfil con versión vigente que no esté «sin reconocer» (0025). Cada activación y pausa queda en busqueda_evento.

Cada búsqueda tiene su acción ante un HAY_CITA (0029, fase 3d): `reservar` (por defecto) o
`detectar` (solo avisa; nunca reserva ni deja la sesión a la persona). Cada cambio, también.

Cada búsqueda la vigila un solo motor (0032, fase 4a): `busqueda.motor`, NAS por defecto.
Solo la cambia una persona (`cambiar_motor`), nunca el motor por un rechazo de F5.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import datetime

import psycopg

from cita_watcher.datos import notificar_cambio
from cita_watcher.datos import perfiles, titulares
from cita_watcher.datos.horarios import Horario, tiene_vigente_o_programado
from cita_watcher.errores import ErrorUsuario

log = logging.getLogger(__name__)

PATRON_NOMBRE = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")

RESERVAR = "reservar"
DETECTAR = "detectar"
ACCIONES = (RESERVAR, DETECTAR)  # busqueda.accion (0029)


@dataclass(frozen=True)
class Resultado:
    """Resultado de activar o desactivar: qué cambió y qué se saltó (con motivo)."""

    cambiadas: list[str]
    sin_cambio: list[str]
    saltadas: list[tuple[str, str]]


@dataclass(frozen=True)
class FilaBusqueda:
    nombre: str
    perfil: str
    titular: str | None
    activa: bool
    vigente: Horario | None
    programado_desde: datetime | None
    ultima_consulta: datetime | None
    anulada: datetime | None = None  # su cita se anuló (0019): no se activa hasta «pasar a pausada»
    accion: str = RESERVAR  # ante un HAY_CITA (0029)
    motor: str = "NAS"  # quién la vigila (0032)


def _evento(conn: psycopg.Connection, busqueda_id: int, evento: str, origen: str, motor: str | None = None) -> None:
    if motor is None:
        conn.execute(
            "INSERT INTO busqueda_evento (busqueda_id, evento, origen) VALUES (%s, %s, %s)",
            (busqueda_id, evento, origen),
        )
    else:
        conn.execute(
            "INSERT INTO busqueda_evento (busqueda_id, evento, origen, motor) VALUES (%s, %s, %s, %s)",
            (busqueda_id, evento, origen, motor),
        )


def _motor_existente(conn: psycopg.Connection, motor: str) -> str:
    valor = motor.strip().upper()
    if not conn.execute("SELECT 1 FROM motor WHERE nombre = %s", (valor,)).fetchone():
        raise ErrorUsuario(f"no existe el motor {valor} (motor listar)")
    return valor


def _validar_accion(accion: str) -> None:
    if accion not in ACCIONES:
        raise ErrorUsuario(f"acción no válida: {accion} (reservar o detectar)")


def alta(
    conn: psycopg.Connection,
    nombre: str,
    perfil: str,
    alias: str,
    origen: str = "cli",
    accion: str = RESERVAR,
    motor: str | None = None,
) -> None:
    """Da de alta una búsqueda inactiva. `motor`: quién la vigilará (por defecto NAS)."""
    if not PATRON_NOMBRE.match(nombre):
        raise ErrorUsuario("nombre de búsqueda no válido: minúsculas, cifras y guiones, hasta 40 caracteres")
    _validar_accion(accion)
    datos_perfil = perfiles.cargar(conn, perfil)  # versión vigente en la base (0025)
    with conn.transaction():
        fila = conn.execute("SELECT id FROM titular WHERE alias = %s", (alias,)).fetchone()
        if not fila:
            raise ErrorUsuario(f"no existe el titular {alias}")
        # El titular tiene que servir para el trámite (0024): su tipo de documento y los
        # datos opcionales que pida el perfil. Sin descifrar nada.
        faltan = titulares.faltan_para(conn, alias, datos_perfil)
        if faltan:
            raise ErrorUsuario("no se puede crear la búsqueda: " + "; ".join(faltan))
        if conn.execute("SELECT 1 FROM busqueda WHERE nombre = %s", (nombre,)).fetchone():
            raise ErrorUsuario(f"ya existe la búsqueda {nombre}")
        elegido = _motor_existente(conn, motor) if motor is not None else None
        nueva = conn.execute(
            "INSERT INTO busqueda (nombre, perfil, titular_id, accion, motor)"
            " VALUES (%s, %s, %s, %s, coalesce(%s, 'NAS')) RETURNING id",
            (nombre, perfil, fila[0], accion, elegido),
        ).fetchone()
        assert nueva is not None
        _evento(conn, nueva[0], "alta", origen)
        notificar_cambio(conn)
    log.info("búsqueda %s dada de alta (perfil %s, titular %s, %s), inactiva", nombre, perfil, alias, accion)


def cambiar_accion(conn: psycopg.Connection, nombre: str, accion: str, origen: str = "cli") -> bool:
    """Qué hace la búsqueda ante un HAY_CITA (0029). Devuelve False si ya la tenía. Vigilar la
    aplica en la consulta siguiente; una reserva ya en curso sigue hasta terminar."""
    _validar_accion(accion)
    with conn.transaction():
        fila = conn.execute(
            "SELECT id, accion FROM busqueda WHERE nombre = %s AND archivada IS NULL FOR UPDATE", (nombre,)
        ).fetchone()
        if not fila:
            raise ErrorUsuario(f"no existe la búsqueda {nombre}")
        if fila[1] == accion:
            return False
        conn.execute("UPDATE busqueda SET accion = %s WHERE id = %s", (accion, fila[0]))
        _evento(conn, fila[0], f"modo_{accion}", origen)
        notificar_cambio(conn)
    log.info("búsqueda %s: ante una cita, %s", nombre, accion)
    return True


def cambiar_motor(conn: psycopg.Connection, nombre: str, motor: str, origen: str = "cli") -> bool:
    """Asigna la búsqueda a otro motor (0032). Devuelve False si ya era suyo. El motor que la
    pierde cierra su trabajador como con una pausa; el que la gana lo abre (aviso por
    cita_busquedas). Una reserva en curso sigue en el motor que la empezó."""
    with conn.transaction():
        valor = _motor_existente(conn, motor)
        fila = conn.execute(
            "SELECT id, motor FROM busqueda WHERE nombre = %s AND archivada IS NULL FOR UPDATE", (nombre,)
        ).fetchone()
        if not fila:
            raise ErrorUsuario(f"no existe la búsqueda {nombre}")
        if fila[1] == valor:
            return False
        conn.execute("UPDATE busqueda SET motor = %s WHERE id = %s", (valor, fila[0]))
        _evento(conn, fila[0], "motor", origen, valor)
        notificar_cambio(conn)
    log.info("búsqueda %s: pasa del motor %s al %s", nombre, fila[1], valor)
    return True


def _seleccion(
    conn: psycopg.Connection, nombre: str | None, alias: str | None
) -> list[tuple[int, str, bool, int | None]]:
    """(id, nombre, activa, titular_id) de la búsqueda o de todas las del alias, bloqueadas."""
    if (nombre is None) == (alias is None):
        raise ErrorUsuario("indica una búsqueda o --titular <alias>, no ambos")
    if nombre is not None:
        filas = conn.execute(
            "SELECT id, nombre, activa, titular_id FROM busqueda WHERE nombre = %s FOR UPDATE", (nombre,)
        ).fetchall()
        if not filas:
            raise ErrorUsuario(f"no existe la búsqueda {nombre}")
        return filas
    if not conn.execute("SELECT 1 FROM titular WHERE alias = %s", (alias,)).fetchone():
        raise ErrorUsuario(f"no existe el titular {alias}")
    return conn.execute(
        """
        SELECT b.id, b.nombre, b.activa, b.titular_id FROM busqueda b
        JOIN titular t ON t.id = b.titular_id WHERE t.alias = %s AND b.archivada IS NULL
        ORDER BY b.nombre FOR UPDATE OF b
        """,
        (alias,),
    ).fetchall()


def _motivo_perfil(conn: psycopg.Connection, busqueda_id: int) -> str | None:
    """Una búsqueda no se activa sin versión vigente de su perfil ni con un perfil «sin
    reconocer» (0025, decisión del usuario del 14/12/2026)."""
    fila = conn.execute(
        """
        SELECT b.perfil, v.verificacion FROM busqueda b
        LEFT JOIN perfil_version v ON v.perfil_id = b.perfil AND v.vigencia @> now()
        WHERE b.id = %s
        """,
        (busqueda_id,),
    ).fetchone()
    assert fila is not None
    if fila[1] is None:
        return f"su perfil {fila[0]} no tiene versión vigente"
    if fila[1] == "sin_reconocer":
        return f"su perfil {fila[0]} está sin reconocer (pide su reconocimiento en el CMS o con perfil reconocer)"
    return None


def activar(
    conn: psycopg.Connection, nombre: str | None = None, alias: str | None = None, origen: str = "cli"
) -> Resultado:
    """Activa una búsqueda (o todas las de un alias que tengan horario).

    Con un nombre concreto, una búsqueda que no se puede activar es un error. Con
    --titular, las que no se pueden se saltan con su motivo.
    """
    cambiadas: list[str] = []
    sin_cambio: list[str] = []
    saltadas: list[tuple[str, str]] = []
    with conn.transaction():
        for busqueda_id, nombre_b, activa, titular_id in _seleccion(conn, nombre, alias):
            if activa:
                sin_cambio.append(nombre_b)
                continue
            anulada, archivada = conn.execute(
                "SELECT anulada, archivada FROM busqueda WHERE id = %s", (busqueda_id,)
            ).fetchone()  # type: ignore[misc]
            if archivada is not None:
                motivo = "está archivada"
            elif anulada is not None:
                motivo = "su cita se anuló: pásala antes a pausada"
            elif titular_id is None:
                motivo = "no tiene titular (dado de baja)"
            elif not tiene_vigente_o_programado(conn, busqueda_id):
                motivo = "no tiene horario vigente ni programado"
            else:
                motivo = _motivo_perfil(conn, busqueda_id)
            if motivo:
                if nombre is not None:
                    raise ErrorUsuario(f"no se puede activar {nombre_b}: {motivo}")
                saltadas.append((nombre_b, motivo))
                continue
            conn.execute("UPDATE busqueda SET activa = true WHERE id = %s", (busqueda_id,))
            _evento(conn, busqueda_id, "activada", origen)
            cambiadas.append(nombre_b)
        if cambiadas:
            notificar_cambio(conn)
    for n in cambiadas:
        log.info("búsqueda %s activada", n)
    return Resultado(cambiadas, sin_cambio, saltadas)


def desactivar(
    conn: psycopg.Connection, nombre: str | None = None, alias: str | None = None, origen: str = "cli"
) -> Resultado:
    """Pausa una búsqueda (o todas las de un alias). Conserva titular y horario."""
    cambiadas: list[str] = []
    sin_cambio: list[str] = []
    with conn.transaction():
        for busqueda_id, nombre_b, activa, _ in _seleccion(conn, nombre, alias):
            if not activa:
                sin_cambio.append(nombre_b)
                continue
            conn.execute("UPDATE busqueda SET activa = false WHERE id = %s", (busqueda_id,))
            _evento(conn, busqueda_id, "desactivada", origen)
            cambiadas.append(nombre_b)
        if cambiadas:
            notificar_cambio(conn)
    for n in cambiadas:
        log.info("búsqueda %s desactivada", n)
    return Resultado(cambiadas, sin_cambio, [])


def listar(conn: psycopg.Connection, alias: str | None = None) -> list[FilaBusqueda]:
    if alias is not None and not conn.execute("SELECT 1 FROM titular WHERE alias = %s", (alias,)).fetchone():
        raise ErrorUsuario(f"no existe el titular {alias}")
    filas = conn.execute(
        """
        SELECT b.nombre, b.perfil, t.alias, b.activa,
               h.dias, h.desde, h.hasta, h.intervalo_min, h.jitter_min,
               (SELECT lower(p.vigencia) FROM busqueda_horario p
                WHERE p.busqueda_id = b.id AND lower(p.vigencia) > now()),
               b.ultima_consulta, b.anulada, b.accion, b.motor
        FROM busqueda b
        LEFT JOIN titular t ON t.id = b.titular_id
        LEFT JOIN busqueda_horario h ON h.busqueda_id = b.id AND h.vigencia @> now()
        WHERE (%(alias)s::text IS NULL OR t.alias = %(alias)s) AND b.archivada IS NULL
        ORDER BY b.nombre
        """,
        {"alias": alias},
    ).fetchall()
    resultado = []
    for f in filas:
        vigente = Horario(tuple(f[4]), f[5], f[6], f[7], f[8]) if f[4] is not None else None
        resultado.append(FilaBusqueda(f[0], f[1], f[2], f[3], vigente, f[9], f[10], f[11], f[12], f[13]))
    return resultado


def _bloquear(conn: psycopg.Connection, nombre: str) -> tuple[int, bool, datetime | None, datetime | None]:
    fila = conn.execute(
        "SELECT id, activa, anulada, archivada FROM busqueda WHERE nombre = %s FOR UPDATE", (nombre,)
    ).fetchone()
    if not fila:
        raise ErrorUsuario(f"no existe la búsqueda {nombre}")
    return fila  # type: ignore[return-value]


def pasar_a_pausada(conn: psycopg.Connection, nombre: str, origen: str = "cli") -> None:
    """Saca una búsqueda del estado ANULADA (su cita se anuló): queda pausada y ya se puede
    activar a mano. Nunca la activa (decisión del usuario, 03/12/2026)."""
    with conn.transaction():
        busqueda_id, _, anulada, archivada = _bloquear(conn, nombre)
        if archivada is not None:
            raise ErrorUsuario(f"la búsqueda {nombre} está archivada")
        if anulada is None:
            raise ErrorUsuario(f"la búsqueda {nombre} no está anulada")
        conn.execute("UPDATE busqueda SET anulada = NULL WHERE id = %s", (busqueda_id,))
        _evento(conn, busqueda_id, "reabierta", origen)
        notificar_cambio(conn)
    log.info("búsqueda %s pasada a pausada", nombre)


def archivar(conn: psycopg.Connection, nombre: str, origen: str = "cli") -> None:
    """«Borrar» una búsqueda que no está activa: desaparece de los listados y no se puede
    reactivar; su historial (consultas, reservas, citas y justificante) se conserva y el
    nombre queda ocupado (decisión del usuario, 03/12/2026)."""
    with conn.transaction():
        busqueda_id, activa, _, archivada = _bloquear(conn, nombre)
        if archivada is not None:
            raise ErrorUsuario(f"la búsqueda {nombre} ya está archivada")
        if activa:
            raise ErrorUsuario(f"la búsqueda {nombre} está activa: páusala antes de borrarla")
        conn.execute("UPDATE busqueda SET archivada = clock_timestamp() WHERE id = %s", (busqueda_id,))
        _evento(conn, busqueda_id, "archivada", origen)
        notificar_cambio(conn)
    log.info("búsqueda %s archivada", nombre)
