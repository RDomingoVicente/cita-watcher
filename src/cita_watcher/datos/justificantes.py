"""Justificantes de reserva en la base (fase 4d de la etapa 4, migración 0035).

El motor que reserva guarda el justificante en su `citas/<sello>-<búsqueda>/` (como
siempre, `icp/reserva.py`) y después lo sube a la tabla `justificante`, para que el CMS
del NAS vea también los de los motores remotos. **Datos personales en claro**
(decisión del usuario, 19/12/2026): lo protegen los permisos de la tabla.

- `cerrar_sesion` (`datos/citas.py`) deja la sesión en `justificante = 'pendiente'`.
- `subir`: inserta el PNG y el HTML (`ON CONFLICT DO NOTHING`, sin columnas de conflicto:
  así no necesita leer la tabla; el rol del motor remoto, 0036, solo puede insertar) y marca la sesión `en_base`, en una
  transacción. Después, con `CITA_JUSTIFICANTE_LOCAL=borrar` (motor remoto), borra la
  copia local; por defecto (`conservar`, el NAS) la deja.
- `pendientes`: las sesiones de este motor que faltan por subir (reintento en `vigilar`).

Solo se lee la carpeta por su nombre dentro de `citas/` (con el patrón de
`icp/reserva.py`): nunca una ruta arbitraria sacada de la base. Los justificantes de
antes de la 4d no se suben (decisión del usuario, 20/12/2026): el CMS los lee de `citas/`.
"""

from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass
from pathlib import Path

import psycopg

from cita_watcher.errores import ErrorConfiguracion

log = logging.getLogger(__name__)

CONSERVAR = "conservar"
BORRAR = "borrar"
FICHEROS = ("justificante.png", "justificante.html")
MAX_BYTES = 32 * 1024 * 1024  # el CHECK de la 0035
# Carpeta que crea icp/reserva.py: <AAAAMMDD-HHMMSS>-<nombre de la búsqueda>.
PATRON_CARPETA = re.compile(r"^\d{8}-\d{6}-[a-z0-9][a-z0-9-]{0,39}$")


class SinJustificante(Exception):
    """La carpeta no existe, no es válida o no tiene ningún fichero del justificante."""


@dataclass(frozen=True)
class Pendiente:
    consulta_id: int
    carpeta: str | None


def copia_local() -> str:
    """`CITA_JUSTIFICANTE_LOCAL`: `conservar` (por defecto, el NAS) o `borrar` (motor
    remoto: la copia de su citas/ se borra cuando la base ha confirmado la subida)."""
    valor = os.environ.get("CITA_JUSTIFICANTE_LOCAL", "").strip().lower() or CONSERVAR
    if valor not in (CONSERVAR, BORRAR):
        raise ErrorConfiguracion(f"CITA_JUSTIFICANTE_LOCAL no válido ({valor}): conservar o borrar")
    return valor


def carpeta_local(carpeta: str | None, dir_citas: Path) -> Path:
    """La carpeta del justificante dentro de `dir_citas`, solo por su nombre."""
    nombre = Path(carpeta).name if carpeta else ""
    if not PATRON_CARPETA.match(nombre):
        raise SinJustificante("carpeta del justificante no válida")
    return dir_citas / nombre


def leer(destino: Path) -> tuple[bytes | None, bytes | None]:
    """(png, html) de la carpeta; el que falte, None. SinJustificante si no hay ninguno."""
    datos: list[bytes | None] = []
    for nombre in FICHEROS:
        fichero = destino / nombre
        try:
            contenido = fichero.read_bytes()
        except FileNotFoundError:
            contenido = None
        except OSError as exc:
            raise SinJustificante(f"no se puede leer {nombre} ({type(exc).__name__})") from None
        if contenido is not None and len(contenido) > MAX_BYTES:
            log.warning("justificante: %s de más de %d MB, no se sube", nombre, MAX_BYTES // (1024 * 1024))
            contenido = None
        datos.append(contenido or None)
    if datos[0] is None and datos[1] is None:
        raise SinJustificante("la carpeta no tiene el justificante")
    return datos[0], datos[1]


def subir(
    conn: psycopg.Connection, consulta_id: int, carpeta: str | None, motor: str, dir_citas: Path,
    copia: str = CONSERVAR,
) -> None:
    """Sube el justificante y marca la sesión `en_base`. Si se repite, no duplica nada.
    psycopg.Error si la base falla (la sesión sigue `pendiente`); SinJustificante si no
    hay nada que subir. Con `copia=BORRAR`, borra la copia local solo tras confirmar."""
    destino = carpeta_local(carpeta, dir_citas)
    png, html = leer(destino)
    with conn.transaction():
        conn.execute(
            """
            INSERT INTO justificante (consulta_id, motor, png, html) VALUES (%s, %s, %s, %s)
            ON CONFLICT DO NOTHING
            """,
            (consulta_id, motor, png, html),
        )
        conn.execute(
            "UPDATE sesion_reserva SET justificante = 'en_base' WHERE consulta_id = %s", (consulta_id,)
        )
    log.info("justificante de la consulta %d guardado en la base", consulta_id)
    if copia == BORRAR:
        borrar_copia(destino)


def borrar_copia(destino: Path) -> None:
    """Borra los ficheros del justificante y la carpeta (si queda vacía). Un fallo se
    registra y no para nada: el justificante ya está en la base."""
    try:
        for nombre in FICHEROS:
            (destino / nombre).unlink(missing_ok=True)
        destino.rmdir()
    except OSError as exc:
        log.warning("justificante: no se pudo borrar la copia local %s (%s)", destino.name, type(exc).__name__)
        return
    log.info("justificante: copia local %s borrada", destino.name)


def pendientes(conn: psycopg.Connection, motor: str) -> list[Pendiente]:
    """Sesiones de este motor con el justificante aún sin subir, de la más antigua."""
    filas = conn.execute(
        """
        SELECT consulta_id, dir_capturas FROM sesion_reserva
        WHERE justificante = 'pendiente' AND motor = %s ORDER BY consulta_id
        """,
        (motor,),
    ).fetchall()
    return [Pendiente(cid, carpeta) for cid, carpeta in filas]
