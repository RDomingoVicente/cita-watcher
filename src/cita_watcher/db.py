"""Conexión a PostgreSQL (variables estándar de libpq) y migraciones.

Las migraciones no se aplican al arrancar: se lanzan a mano con `migrar` tras la
copia de seguridad (deploy/README.md). El resto de órdenes y `vigilar` comprueban
antes de nada que el esquema es exactamente el que espera la imagen.

Dos listas («pistas», 02/12/2026), para que un cambio del CMS no obligue a publicar un
motor nuevo (que reinicia `vigilar`):

- **motor** (`db/migrations`, tabla `schema_migrations`): tablas, vistas y parámetros. El
  motor solo comprueba esta.
- **cms** (`db/migrations-cms`, tabla `schema_migrations_cms`): solo permisos de
  `cita_cms` y objetos del esquema `cms`; nunca cambia el esquema `public` (hay un test).
  La comprueba el CMS, que además exige la del motor exacta (`comprobar_cms`).
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

import psycopg
from psycopg import sql

from cita_watcher.errores import ErrorMigracion

log = logging.getLogger(__name__)

PATRON_MIGRACION = re.compile(r"^(\d{4})_[a-z0-9_]+\.sql$")
# Identificador arbitrario del advisory lock que serializa las migraciones.
LOCK_MIGRACIONES = 2_481_126_001
ROL_RO = "cita_ro"
ROL_CMS = "cita_cms"  # CMS (etapa 2, migración 0013)
# Rol → variable de entorno con su contraseña (las asigna `migrar`).
ROLES_LOGIN = {ROL_RO: "CITA_RO_PASSWORD", ROL_CMS: "CITA_CMS_PASSWORD"}


@dataclass(frozen=True)
class Pista:
    nombre: str
    tabla: str  # en public
    variable: str  # variable de entorno con el directorio
    por_defecto: str
    orden: str  # cómo se aplica (para los mensajes de error)


MOTOR = Pista("motor", "schema_migrations", "MIGRATIONS_DIR", "db/migrations",
              "docker compose run --rm watcher python -m cita_watcher migrar")
CMS = Pista("cms", "schema_migrations_cms", "MIGRATIONS_CMS_DIR", "db/migrations-cms",
            "./actualizar cms <versión> (a mano: deploy/README.md, «Migraciones del CMS a mano»)")


def directorio_migraciones(pista: Pista = MOTOR) -> Path:
    return Path(os.environ.get(pista.variable, pista.por_defecto))


def conectar(**kwargs: object) -> psycopg.Connection:
    """Conexión con PGHOST, PGPORT, PGDATABASE, PGUSER y PGPASSWORD.

    En autocommit: cada operación que lo necesita abre su propia transacción.
    """
    kwargs.setdefault("autocommit", True)
    kwargs.setdefault("application_name", "cita-watcher")
    return psycopg.connect(**kwargs)  # type: ignore[arg-type]


def ficheros_migracion(directorio: Path) -> list[Path]:
    if not directorio.is_dir():
        return []  # la imagen del motor no lleva la lista del CMS
    ficheros = sorted(p for p in directorio.iterdir() if PATRON_MIGRACION.match(p.name))
    versiones = [p.name[:4] for p in ficheros]
    if len(versiones) != len(set(versiones)):
        raise ErrorMigracion(f"versiones de migración duplicadas en {directorio}")
    return ficheros


def hash_migracion(fichero: Path) -> str:
    """sha256 del contenido con finales de línea normalizados a LF."""
    contenido = fichero.read_bytes().replace(b"\r\n", b"\n")
    return hashlib.sha256(contenido).hexdigest()


@dataclass
class EstadoMigraciones:
    pendientes: list[str] = field(default_factory=list)
    modificadas: list[str] = field(default_factory=list)
    desconocidas: list[str] = field(default_factory=list)

    @property
    def al_dia(self) -> bool:
        return not (self.pendientes or self.modificadas or self.desconocidas)

    def describir(self) -> str:
        partes = []
        if self.pendientes:
            partes.append("pendientes: " + ", ".join(self.pendientes))
        if self.modificadas:
            partes.append("modificadas tras aplicarse: " + ", ".join(self.modificadas))
        if self.desconocidas:
            partes.append("aplicadas en la base pero ausentes en la imagen: " + ", ".join(self.desconocidas))
        return "; ".join(partes) or "al día"


def _crear_tabla_migraciones(conn: psycopg.Connection, pista: Pista = MOTOR) -> None:
    conn.execute(
        sql.SQL(
            """
            CREATE TABLE IF NOT EXISTS {} (
                version  text PRIMARY KEY,
                nombre   text NOT NULL,
                hash     text NOT NULL,
                aplicada timestamptz NOT NULL DEFAULT now()
            )
            """
        ).format(sql.Identifier(pista.tabla))
    )
    if pista is CMS:
        # El CMS comprueba su lista con su rol; cita_ro lee todo menos titular.
        for rol in (ROL_CMS, ROL_RO):
            if conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (rol,)).fetchone():
                conn.execute(sql.SQL("GRANT SELECT ON {} TO {}").format(sql.Identifier(pista.tabla), sql.Identifier(rol)))


def _aplicadas(conn: psycopg.Connection, pista: Pista = MOTOR) -> dict[str, str] | None:
    """{version: hash} o None si la tabla no existe (base sin migrar)."""
    existe = conn.execute("SELECT to_regclass(%s) IS NOT NULL", (f"public.{pista.tabla}",)).fetchone()
    if not existe or not existe[0]:
        return None
    return dict(conn.execute(sql.SQL("SELECT version, hash FROM {}").format(sql.Identifier(pista.tabla))).fetchall())


def estado_migraciones(
    conn: psycopg.Connection, directorio: Path | None = None, pista: Pista = MOTOR
) -> EstadoMigraciones:
    directorio = directorio or directorio_migraciones(pista)
    ficheros = ficheros_migracion(directorio)
    aplicadas = _aplicadas(conn, pista) or {}
    estado = EstadoMigraciones()
    en_imagen = set()
    for fichero in ficheros:
        version = fichero.name[:4]
        en_imagen.add(version)
        if version not in aplicadas:
            estado.pendientes.append(fichero.name)
        elif aplicadas[version] != hash_migracion(fichero):
            estado.modificadas.append(fichero.name)
    estado.desconocidas = sorted(v for v in aplicadas if v not in en_imagen)
    return estado


def comprobar_migraciones(conn: psycopg.Connection, directorio: Path | None = None, pista: Pista = MOTOR) -> None:
    """Lanza ErrorMigracion si el esquema no es exactamente el de la imagen (en esa pista)."""
    estado = estado_migraciones(conn, directorio, pista)
    if not estado.al_dia:
        cual = "el esquema de la base" if pista is MOTOR else "el esquema del CMS en la base"
        raise ErrorMigracion(
            f"{cual} no es el que espera esta imagen ({estado.describir()}). "
            f"Haz la copia de seguridad y lanza: {pista.orden}"
        )


def comprobar_cms(
    conn: psycopg.Connection, dir_motor: Path | None = None, dir_cms: Path | None = None
) -> None:
    """Lo que exige el CMS: la lista del motor exacta (si no, hay que actualizar el motor
    con el modo completo de ./actualizar) y la suya también."""
    estado = estado_migraciones(conn, dir_motor, MOTOR)
    if not estado.al_dia:
        raise ErrorMigracion(
            f"el motor de la base no es el que espera este CMS ({estado.describir()}): "
            "actualiza los dos con el modo completo, ./actualizar <versión>"
        )
    comprobar_migraciones(conn, dir_cms, CMS)


def migrar(conn: psycopg.Connection, directorio: Path | None = None, pista: Pista = MOTOR,
           dir_motor: Path | None = None) -> list[str]:
    """Aplica en orden las migraciones pendientes, cada una en su transacción.

    Antes comprueba que ninguna migración aplicada ha cambiado (las publicadas son
    inmutables) y que la base no tiene migraciones que la imagen no conoce.
    Devuelve los nombres de las migraciones aplicadas.

    Con `pista=CMS`, antes exige la lista del motor exacta (`dir_motor`): las del CMS dan
    permisos sobre lo que crea el motor y se escriben para una versión concreta de él.
    """
    directorio = directorio or directorio_migraciones(pista)
    aplicadas: list[str] = []
    conn.autocommit = True
    conn.execute("SELECT pg_advisory_lock(%s)", (LOCK_MIGRACIONES,))
    try:
        if pista is CMS:
            motor = estado_migraciones(conn, dir_motor, MOTOR)
            if not motor.al_dia:
                raise ErrorMigracion(
                    f"no se migra el CMS: el motor de la base no es el que espera esta imagen "
                    f"({motor.describir()}); actualiza los dos con ./actualizar <versión>"
                )
        _crear_tabla_migraciones(conn, pista)
        estado = estado_migraciones(conn, directorio, pista)
        if estado.modificadas or estado.desconocidas:
            raise ErrorMigracion(f"no se migra: {estado.describir()}")
        for fichero in ficheros_migracion(directorio):
            if fichero.name not in estado.pendientes:
                continue
            log.info("aplicando migración %s", fichero.name)
            with conn.transaction():
                # Sin parámetros: psycopg envía el fichero tal cual y admite
                # varias sentencias.
                conn.execute(fichero.read_text(encoding="utf-8"))  # type: ignore[arg-type]
                conn.execute(
                    sql.SQL("INSERT INTO {} (version, nombre, hash) VALUES (%s, %s, %s)").format(
                        sql.Identifier(pista.tabla)
                    ),
                    (fichero.name[:4], fichero.name, hash_migracion(fichero)),
                )
            aplicadas.append(fichero.name)
    finally:
        conn.execute("SELECT pg_advisory_unlock(%s)", (LOCK_MIGRACIONES,))
    return aplicadas


def configurar_rol(conn: psycopg.Connection, rol: str, password: str) -> None:
    """Habilita el login de un rol de las migraciones (cita_ro, cita_cms) con su contraseña."""
    if rol not in ROLES_LOGIN:
        raise ValueError(f"rol desconocido: {rol}")
    if not password:
        raise ValueError(f"contraseña vacía para {rol}")
    conn.execute(
        sql.SQL("ALTER ROLE {} WITH LOGIN PASSWORD {}").format(sql.Identifier(rol), sql.Literal(password))
    )


def configurar_rol_ro(conn: psycopg.Connection, password: str) -> None:
    """Habilita el login de cita_ro (0001) con la contraseña de CITA_RO_PASSWORD."""
    configurar_rol(conn, ROL_RO, password)
