"""Utilidades comunes de los tests del CMS."""

from __future__ import annotations

import logging
import os
from collections.abc import Iterator
from contextlib import contextmanager

import psycopg
from django.contrib.auth import get_user_model
from django.test import TransactionTestCase

USUARIO, PASSWORD = "admin", "clave-de-test-larga"


def admin() -> psycopg.Connection:
    """Conexión de superusuario a la base de test (para preparar y comprobar)."""
    return psycopg.connect(dbname=os.environ["CMS_BASE_TEST"], autocommit=True)


def busqueda(nombre: str) -> tuple | None:
    with admin() as c:
        return c.execute("SELECT activa, perfil FROM busqueda WHERE nombre = %s", (nombre,)).fetchone()


def eventos(nombre: str) -> list[tuple[str, str]]:
    with admin() as c:
        return c.execute(
            "SELECT e.evento, e.origen FROM busqueda_evento e JOIN busqueda b ON b.id = e.busqueda_id "
            "WHERE b.nombre = %s ORDER BY e.id", (nombre,)
        ).fetchall()


class CapturaLogs(logging.Handler):
    """Guarda el texto de cada registro (con la traza, si la hay) de todos los loggers."""

    def __init__(self) -> None:
        super().__init__(level=logging.DEBUG)
        self.textos: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.textos.append(logging.Formatter().format(record))


@contextmanager
def logs_capturados() -> Iterator[CapturaLogs]:
    captura = CapturaLogs()
    raiz = logging.getLogger()
    nivel = raiz.level
    raiz.addHandler(captura)
    raiz.setLevel(logging.DEBUG)
    # Los loggers de Django no propagan (settings.LOGGING): se les añade también.
    otros = [logging.getLogger(n) for n in ("django", "django.request", "django.security")]
    for lg in otros:
        lg.addHandler(captura)
    try:
        yield captura
    finally:
        raiz.removeHandler(captura)
        raiz.setLevel(nivel)
        for lg in otros:
            lg.removeHandler(captura)


class ConSesion(TransactionTestCase):
    def setUp(self) -> None:
        get_user_model().objects.create_user(USUARIO, password=PASSWORD)
        self.client.login(username=USUARIO, password=PASSWORD)
