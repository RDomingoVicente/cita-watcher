"""Tests contra un PostgreSQL real.

Se ejecutan solo si PGHOST está definido (variables estándar de libpq). Cada
sesión crea una base de datos temporal, aplica las migraciones y la borra al
terminar. El usuario de PG* debe poder crear bases de datos y roles.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path

import psycopg
import pytest

from cita_watcher import db
from cita_watcher.datos import CANAL_BUSQUEDAS, titulares
from cita_watcher.datos.nie import letra_control

RAIZ = Path(__file__).resolve().parents[2]
MIGRACIONES = RAIZ / "db" / "migrations"
PERFILES = RAIZ / "perfiles"
CLAVE = "clave-de-pruebas-0123456789"

# Titular ficticio: sus datos no deben aparecer en logs, listados ni columnas en claro.
NIE_FICTICIO = "Y7654321" + letra_control("Y7654321")
NOMBRE_FICTICIO = "Zacarías Quintanilla Ébano"
NACIONALIDAD_FICTICIA = "MARRUECOS"
MOVIL_FICTICIO = "612345678"
EMAIL_FICTICIO = "ficticio@ejemplo.test"

TABLAS_DATOS = [
    "cita_reservada", "sesion_reserva", "cita_ofertada", "consulta", "busqueda_horario",
    "busqueda_evento", "busqueda", "titular", "breaker_evento", "icp_recorrido", "aviso_problema",
    "aviso", "provincia", "catalogo_rechazo",  # 0023 (provincia_tramite, por CASCADE)
    "reconocimiento",  # 0027
    "log_motor",  # 0034
    "justificante",  # 0035
]


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    for item in items:
        if Path(str(item.fspath)).is_relative_to(Path(__file__).parent):
            item.add_marker(pytest.mark.integration)
            if not os.environ.get("PGHOST"):
                item.add_marker(pytest.mark.skip(reason="PGHOST no definido: sin PostgreSQL"))


@pytest.fixture(scope="session")
def nombre_bd() -> Iterator[str]:
    nombre = f"cw_test_{uuid.uuid4().hex[:10]}"
    with psycopg.connect(autocommit=True) as admin:
        admin.execute(f'CREATE DATABASE "{nombre}"')
    try:
        yield nombre
    finally:
        with psycopg.connect(autocommit=True) as admin:
            admin.execute(f'DROP DATABASE IF EXISTS "{nombre}" WITH (FORCE)')


@pytest.fixture(scope="session")
def migraciones_aplicadas(nombre_bd: str) -> list[str]:
    with psycopg.connect(dbname=nombre_bd) as conn:
        return db.migrar(conn, MIGRACIONES)


@pytest.fixture
def entorno(nombre_bd: str, migraciones_aplicadas: list[str], monkeypatch: pytest.MonkeyPatch) -> str:
    """Variables de entorno de la CLI apuntando a la base de pruebas."""
    monkeypatch.setenv("PGDATABASE", nombre_bd)
    monkeypatch.setenv("MIGRATIONS_DIR", str(MIGRACIONES))
    monkeypatch.setenv("CITA_CLAVE_DATOS", CLAVE)
    monkeypatch.setenv("CITA_MOTOR", "NAS")  # 0032: el motor de la migración
    return nombre_bd


@pytest.fixture
def conn(entorno: str) -> Iterator[psycopg.Connection]:
    with psycopg.connect(dbname=entorno, autocommit=True) as c:
        c.execute(f"TRUNCATE {', '.join(TABLAS_DATOS)} RESTART IDENTITY CASCADE")
        # Motores (0032): solo el NAS de la migración, sin latido ni salida vistos.
        c.execute("DELETE FROM motor WHERE nombre <> 'NAS'")
        c.execute(
            "UPDATE motor SET sitio = 'NAS', asn_esperado = NULL, arranque = NULL, latido = NULL, version = NULL,"
            " ip_salida = NULL, asn = NULL, salida_vista = NULL"
        )
        yield c


@pytest.fixture
def oyente(entorno: str) -> Iterator[Callable[[], int]]:
    """Conexión que escucha cita_busquedas. Llamarla devuelve los avisos pendientes."""
    with psycopg.connect(dbname=entorno, autocommit=True) as c:
        c.execute(f"LISTEN {CANAL_BUSQUEDAS}")

        def pendientes() -> int:
            return len(list(c.notifies(timeout=0.5)))

        yield pendientes


def respuestas(*valores: str) -> Callable[[str], str]:
    """Sustituto de input(): devuelve las respuestas en orden."""
    pendientes = list(valores)

    def preguntar(_: str) -> str:
        if not pendientes:
            raise AssertionError("se pidió más de lo previsto")
        return pendientes.pop(0)

    return preguntar


def alta_titular(
    conn: psycopg.Connection,
    alias: str = "tf",
    nie: str = NIE_FICTICIO,
    nombre: str = NOMBRE_FICTICIO,
    nacionalidad: str = NACIONALIDAD_FICTICIA,
    movil: str = MOVIL_FICTICIO,
    email: str = EMAIL_FICTICIO,
) -> str:
    return titulares.alta_interactiva(
        conn,
        CLAVE,
        respuestas(alias, "", nie, nombre, nacionalidad, "", "", movil, email, "", "si"),  # "": NIE, sin año ni caducidad, consentimiento hoy
        escribir=lambda _: None,
    )
