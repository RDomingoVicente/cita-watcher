"""Zona horaria de presentación y de las ventanas horarias. Todo se guarda en UTC."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from cita_watcher.errores import ErrorUsuario

MADRID = ZoneInfo("Europe/Madrid")
PATRON_INSTANTE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})[ T](\d{1,2}):(\d{2})$")


def instante_local(texto: str) -> datetime:
    """«AAAA-MM-DD HH:MM» en hora de Madrid → datetime con zona.

    Rechaza las horas que no existen o son ambiguas por el cambio de hora.
    """
    m = PATRON_INSTANTE.match(texto.strip())
    if not m:
        raise ErrorUsuario("instante no válido: usa «AAAA-MM-DD HH:MM» (hora de Madrid)")
    try:
        ingenuo = datetime(*(int(g) for g in m.groups()))  # type: ignore[misc]
    except ValueError as exc:
        raise ErrorUsuario(f"instante no válido: {exc}") from None
    local = ingenuo.replace(tzinfo=MADRID)
    if local.astimezone(UTC).astimezone(MADRID).replace(tzinfo=None) != ingenuo:
        raise ErrorUsuario("esa hora no existe en Madrid (cambio al horario de verano)")
    if local.utcoffset() != ingenuo.replace(tzinfo=MADRID, fold=1).utcoffset():
        raise ErrorUsuario("esa hora es ambigua en Madrid (cambio al horario de invierno); elige otra")
    return local


def local(instante: datetime | None) -> str:
    """Presentación en hora de Madrid, o «—»."""
    if instante is None:
        return "—"
    return instante.astimezone(MADRID).strftime("%Y-%m-%d %H:%M")
