"""Presentación es-ES en hora de Madrid, 24 h, coma decimal (docs/cms-maquetas.md §2)."""

from __future__ import annotations

from datetime import date, datetime

from cita_watcher.tiempo import MADRID

DIAS_CORTOS = ("lun", "mar", "mié", "jue", "vie", "sáb", "dom")


def fecha_corta(instante: datetime | None) -> str:
    """«mar 01/12 16:02»."""
    if instante is None:
        return "—"
    local = instante.astimezone(MADRID)
    return f"{DIAS_CORTOS[local.weekday()]} {local:%d/%m %H:%M}"


def hora_o_fecha(instante: datetime | None, ahora: datetime) -> str:
    """«16:02» si es hoy (Madrid); «ayer 14:24»; si no, «30/11 14:24»."""
    if instante is None:
        return "—"
    local, hoy = instante.astimezone(MADRID), ahora.astimezone(MADRID).date()
    if local.date() == hoy:
        return f"{local:%H:%M}"
    if (hoy - local.date()).days == 1:
        return f"ayer {local:%H:%M}"
    return f"{local:%d/%m %H:%M}"


def hora_segundos(instante: datetime) -> str:
    """«01/12 16:02:11»."""
    return f"{instante.astimezone(MADRID):%d/%m %H:%M:%S}"


def duracion(segundos: float | None) -> str:
    if segundos is None:
        return "—"
    if segundos < 60:
        return f"{segundos:.0f} s"
    minutos, resto = divmod(round(segundos), 60)
    return f"{minutos} min {resto:02d} s"


def dia_corto(d: date) -> str:
    return f"{d:%d/%m}"


def entero(n: int) -> str:
    """Separador de miles con punto (es-ES)."""
    return f"{n:,}".replace(",", ".")
