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
- Motor parado (4b, 0033): el `vigia` (el primer motor que late) revisa en su coordinador
  los motores con búsquedas activas que no laten desde `motor.parado_aviso_s` y avisa
  («Motor parado · X»); sus búsquedas no se mueven. Un motor solo no se vigila a sí mismo.
- Motores remotos (4e, 0036): `dar_acceso` crea (o renueva) su usuario de base
  `cita_motor_<nombre>`, miembro del grupo `cita_motor` (permisos justos, sin DDL), y
  devuelve la contraseña, que no se guarda en ninguna parte; `quitar_acceso` le quita el
  login y corta sus conexiones. Lo ejecuta el dueño de la base, en el NAS. Al arrancar,
  `arrancar` comprueba que un usuario `cita_motor_*` es el de su CITA_MOTOR.
- Purga de log_motor (4c): solo el motor que puede borrar en ella, el del NAS (decisión
  del usuario, 20/12/2026): `puede_purgar`.
"""

from __future__ import annotations

import logging
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

import psycopg
from psycopg import sql

from cita_watcher.config import PATRON_MOTOR
from cita_watcher.errores import ErrorConfiguracion, ErrorUsuario
from cita_watcher.salida import PreviaFallida, Salida

log = logging.getLogger(__name__)

# Usuarios de base de los motores remotos (0036): cita_motor_<nombre en minúsculas, con _>.
GRUPO_MOTOR = "cita_motor"
PREFIJO_ROL = GRUPO_MOTOR + "_"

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
    """Da de alta un motor. Devuelve su nombre normalizado. El usuario de base de un motor
    remoto lo crea después `dar_acceso`."""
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


def rol_de(nombre: str) -> str:
    """Usuario de base del motor remoto: cita_motor_tpv_bar_restaurante (sin comillas)."""
    return PREFIJO_ROL + normalizar(nombre).lower().replace("-", "_")


def dar_acceso(conn: psycopg.Connection, nombre: str) -> tuple[str, str]:
    """Crea el usuario de base del motor remoto, o le pone contraseña nueva si ya existía
    (también vuelve a darle el login). Devuelve (usuario, contraseña): se enseña una sola
    vez y no se guarda. Solo el dueño de la base (en el NAS) puede hacerlo."""
    valor = normalizar(nombre)
    if not existe(conn, valor):
        raise ErrorUsuario(f"no existe el motor {valor}: primero `motor alta {valor}`")
    rol = rol_de(valor)
    clave = secrets.token_urlsafe(24)
    with conn.transaction():
        if conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (rol,)).fetchone():
            conn.execute(sql.SQL("ALTER ROLE {} WITH LOGIN PASSWORD {}").format(sql.Identifier(rol), sql.Literal(clave)))
        else:
            conn.execute(
                sql.SQL("CREATE ROLE {} WITH LOGIN PASSWORD {} IN ROLE {}").format(
                    sql.Identifier(rol), sql.Literal(clave), sql.Identifier(GRUPO_MOTOR)
                )
            )
        conn.execute(sql.SQL("GRANT {} TO {}").format(sql.Identifier(GRUPO_MOTOR), sql.Identifier(rol)))
    log.info("motor %s: acceso a la base con el usuario %s", valor, rol)
    return rol, clave


def quitar_acceso(conn: psycopg.Connection, nombre: str) -> bool:
    """Quita el login al usuario del motor remoto y corta sus conexiones. El motor y su
    historial se conservan. False si no tenía usuario."""
    rol = rol_de(nombre)
    if not conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (rol,)).fetchone():
        return False
    conn.execute(sql.SQL("ALTER ROLE {} WITH NOLOGIN").format(sql.Identifier(rol)))
    conn.execute(
        "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE usename = %s AND pid <> pg_backend_pid()",
        (rol,),
    )
    log.info("motor %s: sin acceso a la base (usuario %s sin login)", normalizar(nombre), rol)
    return True


def tiene_acceso(conn: psycopg.Connection, nombre: str) -> bool | None:
    """True/False si el motor tiene usuario remoto con o sin login; None si no tiene."""
    fila = conn.execute("SELECT rolcanlogin FROM pg_roles WHERE rolname = %s", (rol_de(nombre),)).fetchone()
    return None if fila is None else bool(fila[0])


def comprobar_rol(conn: psycopg.Connection, nombre: str) -> None:
    """Un usuario cita_motor_* solo puede arrancar como su motor (un .env mal copiado no
    puede hacerse pasar por otro). El dueño de la base (el NAS) puede ser cualquiera."""
    fila = conn.execute("SELECT current_user").fetchone()
    usuario = fila[0] if fila else ""
    if usuario.startswith(PREFIJO_ROL) and usuario != rol_de(nombre):
        raise ErrorConfiguracion(
            f"el usuario de base {usuario} no es el del motor {nombre} ({rol_de(nombre)}): revisa CITA_MOTOR y PGUSER"
        )


def puede_purgar(conn: psycopg.Connection) -> bool:
    """Si este motor puede purgar log_motor: solo el que entra como dueño (el del NAS)."""
    fila = conn.execute("SELECT has_table_privilege('log_motor', 'DELETE')").fetchone()
    return bool(fila and fila[0])


def arrancar(conn: psycopg.Connection, nombre: str, version: str) -> None:
    """Al arrancar vigilar: el motor tiene que estar dado de alta (si no, no arranca) y,
    con un usuario de motor remoto, ser el suyo (4e)."""
    comprobar_rol(conn, nombre)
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
    conn: psycopg.Connection,
    nombre: str,
    comprobar: Callable[[int], Salida],
    asn_por_defecto: int,
    al_cambiar: Callable[[str, str], object] | None = None,
) -> Salida:
    """Comprueba la salida con el ASN del motor, la registra y comprueba que ningún otro
    motor vivo sale por la misma IP. PreviaFallida si algo falla: no se toca ICP.

    Si el ASN no es el de la comprobación anterior del motor (con `asn.esperado = 0` se
    admite cualquiera), llama a `al_cambiar(titulo, cuerpo)` y sigue: «Salida cambiada».
    Un cambio de IP con el mismo ASN solo se registra (las líneas con IP dinámica)."""
    salida = comprobar(asn_esperado(conn, nombre, asn_por_defecto))
    antes = conn.execute("SELECT asn, host(ip_salida) FROM motor WHERE nombre = %s", (nombre,)).fetchone()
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
    if antes is not None and antes[0] is not None and antes[0] != salida.asn:
        log.warning("motor %s: la salida cambia de AS%s a AS%s", nombre, antes[0], salida.asn)
        if al_cambiar is not None:
            try:
                al_cambiar(f"Salida cambiada · {nombre}",
                           f"Sale por AS{salida.asn} (antes AS{antes[0]}). Sigue consultando: si no es el "
                           "proveedor de ese sitio (VPN, móvil, nodo de salida), páralo.")
            except Exception as exc:  # noqa: BLE001 (un aviso fallido no para nada)
                log.error("aviso de salida cambiada fallido: %s", type(exc).__name__)
    elif antes is not None and antes[1] is not None and antes[1] != salida.ip:
        log.info("motor %s: IP de salida nueva (mismo AS%s)", nombre, salida.asn)
    if otro is not None:
        raise PreviaFallida(
            f"el motor {otro[0]} sale por la misma IP ({salida.ip}): dos motores en una IP duplicarían "
            "los límites frente a F5"
        )
    return salida


# --- Motor parado (fase 4b, migración 0033) --------------------------------------------------


@dataclass(frozen=True)
class Parado:
    nombre: str
    latido: datetime | None  # None: nunca ha arrancado
    activas: int


def vigia(conn: psycopg.Connection) -> str | None:
    """El motor que revisa a los demás: el primero por nombre de los que laten (latido
    reciente). Así avisa uno solo aunque haya varios vivos."""
    fila = conn.execute(
        "SELECT min(nombre) FROM motor WHERE latido > clock_timestamp() - %s", (LATIDO_RECIENTE,)
    ).fetchone()
    return fila[0] if fila else None


def parados(conn: psycopg.Connection, plazo_s: float) -> list[Parado]:
    """Motores con búsquedas activas y sin latir desde hace más de `plazo_s` (o que nunca
    han arrancado y se dieron de alta antes)."""
    filas = conn.execute(
        """
        SELECT m.nombre, m.latido, count(b.id)
        FROM motor m JOIN busqueda b ON b.motor = m.nombre AND b.activa
        WHERE coalesce(m.latido, m.alta) < clock_timestamp() - make_interval(secs => %s)
        GROUP BY m.nombre, m.latido ORDER BY m.nombre
        """,
        (plazo_s,),
    ).fetchall()
    return [Parado(*f) for f in filas]


def con_aviso_de_parado(conn: psycopg.Connection) -> list[str]:
    """Motores con el problema `parado` abierto."""
    return [f[0] for f in conn.execute(
        "SELECT motor FROM aviso_problema WHERE clave = 'parado' AND resuelto IS NULL ORDER BY motor"
    )]


def late(conn: psycopg.Connection, nombre: str) -> bool:
    fila = conn.execute(
        "SELECT latido > clock_timestamp() - %s FROM motor WHERE nombre = %s", (LATIDO_RECIENTE, nombre)
    ).fetchone()
    return bool(fila and fila[0])
