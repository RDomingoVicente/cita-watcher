"""Perfiles de trámite (perfiles/<id>.toml, E1.2).

En el paso 1a solo se comprueba que el perfil existe y que su `id` coincide con el
nombre del fichero; los campos los valida el flujo de ICP (paso 1b).
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path
from typing import Any

from cita_watcher.config import directorio_perfiles
from cita_watcher.errores import ErrorUsuario

PATRON_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")


def cargar(perfil_id: str, directorio: Path | None = None) -> dict[str, Any]:
    if not PATRON_ID.match(perfil_id):
        raise ErrorUsuario("id de perfil no válido: minúsculas, cifras y guiones")
    directorio = directorio or directorio_perfiles()
    fichero = directorio / f"{perfil_id}.toml"
    if not fichero.is_file():
        disponibles = ", ".join(sorted(p.stem for p in directorio.glob("*.toml"))) or "ninguno"
        raise ErrorUsuario(f"no existe el perfil {perfil_id} (disponibles: {disponibles})")
    try:
        datos = tomllib.loads(fichero.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise ErrorUsuario(f"perfil {perfil_id} con TOML inválido: {exc}") from None
    if datos.get("id") != perfil_id:
        raise ErrorUsuario(f"el perfil {fichero.name} declara id = {datos.get('id')!r}")
    return datos
