"""Planificador de consultas: franja horaria, cadencia y a quién le toca (sin E/S).

- La cadencia la marcan las franjas del parámetro `frecuencia.franjas` (hora de Madrid):
  la primera franja que contiene el instante manda; si ninguna, `frecuencia.por_defecto`.
- `busqueda_horario` solo dice si una búsqueda está dentro de su **ventana de
  actividad** (días y horas en que se vigila); su intervalo/jitter ya no se usan.
- El jitter se sortea **una vez por consulta** como una fracción `u` en [0, 1) y se
  aplica a la franja **vigente en cada momento**: si a las 07:58 empieza la franja
  caliente, la siguiente consulta no espera la cadencia de valle de la anterior.
- El suelo global entre consultas (`intervalo.minimo_s`) lo impone además
  icp/intervalo.py en la base de datos; aquí solo se respeta para no pedir turno en balde.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from cita_watcher.datos.horarios import Horario
from cita_watcher.errores import ErrorConfiguracion
from cita_watcher.tiempo import MADRID

FIN_DIA = 24 * 60
PATRON_HORA = re.compile(r"^(\d{2}):(\d{2})$")


@dataclass(frozen=True)
class Franja:
    nombre: str
    min_s: float
    max_s: float
    dias: tuple[int, ...] = ()
    desde: int = 0  # minuto del día (hora de Madrid), incluido
    hasta: int = FIN_DIA  # minuto del día, excluido

    def contiene(self, instante: datetime) -> bool:
        local = instante.astimezone(MADRID)
        minuto = local.hour * 60 + local.minute
        return local.isoweekday() in self.dias and self.desde <= minuto < self.hasta

    def cadencia_s(self, u: float) -> float:
        """Segundos hasta la siguiente consulta para la fracción sorteada `u` ∈ [0, 1)."""
        return self.min_s + u * (self.max_s - self.min_s)


def _minutos(texto: Any, campo: str) -> int:
    m = PATRON_HORA.match(str(texto))
    if not m:
        raise ErrorConfiguracion(f"franja: «{campo}» debe ser HH:MM")
    horas, minutos = int(m.group(1)), int(m.group(2))
    total = horas * 60 + minutos
    if minutos > 59 or total > FIN_DIA:
        raise ErrorConfiguracion(f"franja: «{campo}» fuera de rango (00:00–24:00)")
    return total


def franja_desde_json(datos: Any, con_horario: bool = True) -> Franja:
    """Valida una franja del parámetro. `con_horario=False` para `frecuencia.por_defecto`."""
    if not isinstance(datos, dict):
        raise ErrorConfiguracion("franja: debe ser un objeto JSON")
    nombre = datos.get("nombre")
    if not isinstance(nombre, str) or not nombre:
        raise ErrorConfiguracion("franja: falta «nombre»")
    try:
        min_s, max_s = float(datos["min_s"]), float(datos["max_s"])
    except (KeyError, TypeError, ValueError):
        raise ErrorConfiguracion(f"franja {nombre}: «min_s» y «max_s» deben ser números") from None
    if min_s <= 0 or max_s < min_s:
        raise ErrorConfiguracion(f"franja {nombre}: hace falta 0 < min_s ≤ max_s")
    if not con_horario:
        return Franja(nombre, min_s, max_s)
    dias = datos.get("dias")
    if (
        not isinstance(dias, list)
        or not dias
        or any(not isinstance(d, int) or isinstance(d, bool) or not 1 <= d <= 7 for d in dias)
    ):
        raise ErrorConfiguracion(f"franja {nombre}: «dias» debe ser una lista de días ISO 1–7")
    desde, hasta = _minutos(datos.get("desde"), "desde"), _minutos(datos.get("hasta"), "hasta")
    if desde >= hasta:
        raise ErrorConfiguracion(f"franja {nombre}: «desde» debe ser anterior a «hasta»")
    return Franja(nombre, min_s, max_s, tuple(sorted(set(dias))), desde, hasta)


def franja_actual(instante: datetime, franjas: Iterable[Franja], por_defecto: Franja) -> Franja:
    for franja in franjas:
        if franja.contiene(instante):
            return franja
    return por_defecto


def en_ventana(horario: Horario | None, instante: datetime) -> bool:
    """¿Está la búsqueda dentro de su ventana de actividad? Sin horario vigente, no."""
    if horario is None:
        return False
    local = instante.astimezone(MADRID)
    return local.isoweekday() in horario.dias and horario.desde <= local.time() < horario.hasta


def proxima(ultima: datetime | None, franja: Franja, u: float) -> datetime | None:
    """Instante de la siguiente consulta de una búsqueda; None = ya (no ha consultado nunca)."""
    if ultima is None:
        return None
    return ultima + timedelta(seconds=franja.cadencia_s(u))


@dataclass(frozen=True)
class Candidata:
    busqueda_id: int
    horario: Horario | None
    ultima: datetime | None  # última consulta de esta búsqueda
    u: float  # fracción de jitter sorteada tras esa consulta
    # Si necesita navegador nuevo: no antes del mínimo entre sesiones nuevas (0015). Así no
    # tapa a otra búsqueda que puede consultar ya con su sesión abierta.
    no_antes: datetime | None = None


def siguiente(
    candidatas: Iterable[Candidata],
    franja: Franja,
    ahora: datetime,
    ultima_global: datetime | None,
    minimo_s: float,
) -> tuple[int, datetime] | None:
    """La búsqueda a la que le toca antes y cuándo (puede ser `ahora`); None si ninguna
    está en su ventana. El instante nunca es anterior al suelo global."""
    suelo = ultima_global + timedelta(seconds=minimo_s) if ultima_global else ahora
    mejor: tuple[int, datetime] | None = None
    for c in candidatas:
        if not en_ventana(c.horario, ahora):
            continue
        instante = max(proxima(c.ultima, franja, c.u) or ahora, suelo, ahora, c.no_antes or ahora)
        if mejor is None or instante < mejor[1]:
            mejor = (c.busqueda_id, instante)
    return mejor


# Por qué espera una candidata (log de espera de vigilar, fase 3a): el término que manda en
# el instante de `siguiente`.
YA = "ya"
POR_FRANJA = "franja"
POR_SUELO = "suelo global"
POR_NAVEGADOR_NUEVO = "mínimo entre navegadores nuevos"


def motivo(
    c: Candidata,
    franja: Franja,
    ahora: datetime,
    ultima_global: datetime | None,
    minimo_s: float,
) -> str:
    """El término que manda en el instante de `c` (el mismo `max()` que `siguiente`). Con
    empate gana el navegador nuevo, luego el suelo: son los que no dependen de la franja."""
    suelo = ultima_global + timedelta(seconds=minimo_s) if ultima_global else ahora
    terminos = (
        (c.no_antes or ahora, POR_NAVEGADOR_NUEVO),
        (suelo, POR_SUELO),
        (proxima(c.ultima, franja, c.u) or ahora, POR_FRANJA),
    )
    instante, cual = max(terminos, key=lambda t: t[0])  # el primero en caso de empate
    return YA if instante <= ahora else cual
