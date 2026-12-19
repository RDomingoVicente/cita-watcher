"""Motores (etapa 4, fase 4a, migración 0032): cada uno es un sitio con su IP de salida.

- Se dan de alta a mano (`motor alta`, desde el NAS); el del NAS nace con la migración.
  `vigilar` no arranca si su `CITA_MOTOR` (config.motor) no está dado de alta.
- `vigilar` registra su arranque y su versión, y late en cada vuelta del coordinador.
- La comprobación de salida (recorrido y reconocer) pasa por `comprobar_salida`: usa el
  ASN esperado del motor (o el de `asn.esperado`), guarda la IP y el ASN vistos y, si otro
  motor con latido reciente sale por la misma IP, lanza PreviaFallida: no se toca ICP (los
  límites frente a F5 se cuentan por motor y dos motores en la misma IP los duplicarían).
- `etiqueta`: con más de un motor dado de alta, los avisos que dependen de la IP llevan su
  nombre («ICP bloqueado · NAS»); con uno solo, como antes de la 4a.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

import psycopg

from cita_watcher.config import PATRON_MOTOR
from cita_watcher.errores import ErrorConfiguracion, ErrorUsuario
from cita_watcher.salida import PreviaFallida, Salida

log = logging.getLogger(__name__)

# Un motor con el latido más viejo no cuenta para la IP duplicada (decisión del 19/12/2026).
LATIDO_RECIENTE = timedelta(minutes=3)


@dataclass(frozen=True)
class Motor:
    nombre: str
    sitio: str | None
    asn_esperado: int | None
    alta: datetime
    arranque: datetime | None
    latido: datetime | None
    version: str | None
    ip_salida: str | None
    asn: int | None
    salida_vista: datetime | None
    busquedas: int = 0  # activas asignadas


_COLUMNAS = (
    "m.nombre, m.sitio, m.asn_esperado, m.alta, m.arranque, m.latido, m.version, host(m.ip_salida), m.asn, "
    "m.salida_vista, (SELECT count(*) FROM busqueda b WHERE b.motor = m.nombre AND b.activa)"
)


def normalizar(nombre: str) -> str:
    """Mayúsculas y validado (como config.motor)."""
    valor = nombre.strip().upper()
    if not PATRON_MOTOR.match(valor):
        raise ErrorUsuario(f"nombre de motor no válido ({valor}): letras, cifras y guiones, empezando por letra, hasta 40")
    return valor


def alta(conn: psycopg.Connection, nombre: str, sitio: str | None = None, asn: int | None = None) -> str:
    """Da de alta un motor. Devuelve su nombre normalizado. El rol de base para un motor
    remoto llega en la 4e."""
    valor = normalizar(nombre)
    if asn is not None and asn <= 0:
        raise ErrorUsuario("el ASN tiene que ser un número positivo")
    with conn.transaction():
        if conn.execute("SELECT 1 FROM motor WHERE nombre = %s", (valor,)).fetchone():
            raise ErrorUsuario(f"ya existe el motor {valor}")
        conn.execute("INSERT INTO motor (nombre, sitio, asn_esperado) VALUES (%s, %s, %s)", (valor, sitio, asn))
    log.info("motor %s dado de alta (sitio %s)", valor, sitio or "-")
    return valor


def listar(conn: psycopg.Connection) -> list[Motor]:
    return [Motor(*f) for f in conn.execute(f"SELECT {_COLUMNAS} FROM motor m ORDER BY m.nombre").fetchall()]


def ver(conn: psycopg.Connection, nombre: str) -> Motor:
    fila = conn.execute(f"SELECT {_COLUMNAS} FROM motor m WHERE m.nombre = %s", (normalizar(nombre),)).fetchone()
    if fila is None:
        raise ErrorUsuario(f"no existe el motor {normalizar(nombre)}")
    return Motor(*fila)


def existe(conn: psycopg.Connection, nombre: str) -> bool:
    return conn.execute("SELECT 1 FROM motor WHERE nombre = %s", (nombre,)).fetchone() is not None


def arrancar(conn: psycopg.Connection, nombre: str, version: str) -> None:
    """Al arrancar vigilar: el motor tiene que estar dado de alta (si no, no arranca)."""
    fila = conn.execute(
        "UPDATE motor SET arranque = clock_timestamp(), latido = clock_timestamp(), version = %s "
        "WHERE nombre = %s RETURNING nombre",
        (version, nombre),
    ).fetchone()
    if fila is None:
        raise ErrorConfiguracion(
            f"el motor {nombre} (CITA_MOTOR) no está dado de alta: `python -m cita_watcher motor alta {nombre}` en el NAS"
        )


def latir(conn: psycopg.Connection, nombre: str) -> None:
    """Latido del coordinador. Un fallo se registra y no para la vigilancia."""
    try:
        conn.execute("UPDATE motor SET latido = clock_timestamp() WHERE nombre = %s", (nombre,))
    except psycopg.Error as exc:
        log.error("no se pudo registrar el latido del motor %s: %s", nombre, type(exc).__name__)


def etiqueta(conn: psycopg.Connection, nombre: str) -> str:
    """« · NOMBRE» si hay más de un motor dado de alta; si no, nada (avisos como antes)."""
    try:
        fila = conn.execute("SELECT count(*) FROM motor").fetchone()
    except psycopg.Error:
        return ""
    return f" · {nombre}" if fila and fila[0] > 1 else ""


def asn_esperado(conn: psycopg.Connection, nombre: str, por_defecto: int) -> int:
    fila = conn.execute("SELECT asn_esperado FROM motor WHERE nombre = %s", (nombre,)).fetchone()
    return fila[0] if fila and fila[0] is not None else por_defecto


def comprobar_salida(
    conn: psycopg.Connection, nombre: str, comprobar: Callable[[int], Salida], asn_por_defecto: int
) -> Salida:
    """Comprueba la salida con el ASN del motor, la registra y comprueba que ningún otro
    motor vivo sale por la misma IP. PreviaFallida si algo falla: no se toca ICP."""
    salida = comprobar(asn_esperado(conn, nombre, asn_por_defecto))
    otro = conn.execute(
        """
        SELECT nombre FROM motor
        WHERE nombre <> %s AND ip_salida = %s::inet AND latido > clock_timestamp() - %s
        ORDER BY nombre LIMIT 1
        """,
        (nombre, salida.ip, LATIDO_RECIENTE),
    ).fetchone()
    conn.execute(
        "UPDATE motor SET ip_salida = %s::inet, asn = %s, salida_vista = clock_timestamp() WHERE nombre = %s",
        (salida.ip, salida.asn, nombre),
    )
    if otro is not None:
        raise PreviaFallida(
            f"el motor {otro[0]} sale por la misma IP ({salida.ip}): dos motores en una IP duplicarían "
            "los límites frente a F5"
        )
    return salida
