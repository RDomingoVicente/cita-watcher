"""Componentes comunes leídos de la URL (docs/cms-maquetas.md §2 y §5).

Filtros, periodo, selección y paginación van en el GET: cada vista se puede enlazar y
recargar. Un valor que no se entiende vuelve al de por defecto (nunca un error): la URL
la puede haber escrito cualquiera.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from urllib.parse import urlencode

from django.http import QueryDict

from cita_watcher.tiempo import MADRID

PERIODOS = (("hoy", "Hoy"), ("7d", "7 días"), ("30d", "30 días"), ("rango", "Rango"))
PERIODO_DEFECTO = "7d"
MAX_RANGO_DIAS = 92
TAMANOS = (10, 25, 50, 100)
TAM_DEFECTO = 25


def hoy_madrid(ahora: datetime | None = None) -> date:
    return (ahora or datetime.now(MADRID)).astimezone(MADRID).date()


def dia_corto(d: date) -> str:
    return f"{d:%d/%m}"


@dataclass(frozen=True)
class Periodo:
    clave: str
    desde: date
    hasta: date  # incluido

    @property
    def n_dias(self) -> int:
        return (self.hasta - self.desde).days + 1

    @property
    def dias(self) -> list[date]:
        return [self.desde + timedelta(days=i) for i in range(self.n_dias)]

    @property
    def etiqueta(self) -> str:
        if self.n_dias == 1:
            return f"{dia_corto(self.desde)} · 1 día"
        return f"{dia_corto(self.desde)} – {dia_corto(self.hasta)} · {self.n_dias} días"

    @property
    def corto(self) -> str:
        if self.clave == "hoy":
            return "hoy"
        if self.n_dias == 1:
            return dia_corto(self.desde)
        return f"{dia_corto(self.desde)}–{dia_corto(self.hasta)}"

    def limites(self) -> tuple[datetime, datetime]:
        """[inicio, fin) en hora de Madrid, con zona (la base compara en UTC)."""
        inicio = datetime.combine(self.desde, time(0), MADRID)
        fin = datetime.combine(self.hasta + timedelta(days=1), time(0), MADRID)
        return inicio, fin


def _fecha(texto: str | None) -> date | None:
    try:
        return date.fromisoformat(texto) if texto else None
    except ValueError:
        return None


fecha_iso = _fecha  # para las vistas: valida un parámetro de fecha (AAAA-MM-DD)


def leer_periodo(get: Mapping[str, str], hoy: date) -> Periodo:
    clave = get.get("periodo") or ("rango" if get.get("desde") or get.get("hasta") else PERIODO_DEFECTO)
    if clave == "hoy":
        return Periodo("hoy", hoy, hoy)
    if clave == "30d":
        return Periodo("30d", hoy - timedelta(days=29), hoy)
    if clave == "rango":
        desde, hasta = _fecha(get.get("desde")), _fecha(get.get("hasta"))
        if desde or hasta:
            hasta = min(hasta or hoy, hoy)
            desde = min(desde or hasta, hasta)
            desde = max(desde, hasta - timedelta(days=MAX_RANGO_DIAS - 1))
            return Periodo("rango", desde, hasta)
        return Periodo("rango", hoy - timedelta(days=6), hoy)
    return Periodo("7d", hoy - timedelta(days=6), hoy)


def enlace(get: QueryDict | Mapping[str, str], **cambios: object) -> str:
    """`?…` con los parámetros actuales y los cambios (None quita el parámetro)."""
    valores = {k: v for k, v in get.items()}
    for clave, valor in cambios.items():
        if valor is None:
            valores.pop(clave, None)
        else:
            valores[clave] = str(valor)
    return "?" + urlencode(sorted(valores.items())) if valores else "?"


def opciones_periodo(get: QueryDict, periodo: Periodo, quitar: Iterable[str] = ()) -> list[dict[str, object]]:
    """Botones del selector de periodo. Cambiar de periodo vuelve a la primera página."""
    reinicio = {k: None for k in quitar}
    salida = []
    for clave, etiqueta in PERIODOS:
        if clave == "rango":
            url = enlace(get, periodo="rango", desde=periodo.desde.isoformat(), hasta=periodo.hasta.isoformat(),
                         **reinicio)
        else:
            url = enlace(get, periodo=clave, desde=None, hasta=None, **reinicio)
        salida.append({"clave": clave, "etiqueta": etiqueta, "on": clave == periodo.clave, "url": url})
    return salida


@dataclass(frozen=True)
class Pagina:
    tam: int
    numero: int  # desde 1
    total: int

    @property
    def offset(self) -> int:
        return (self.numero - 1) * self.tam

    @property
    def paginas(self) -> int:
        return max(1, -(-self.total // self.tam))

    @property
    def texto(self) -> str:
        if self.total == 0:
            return "0 de 0"
        fin = min(self.offset + self.tam, self.total)
        return f"{self.offset + 1}–{fin} de {self.total}"

    @property
    def hay_anterior(self) -> bool:
        return self.numero > 1

    @property
    def hay_siguiente(self) -> bool:
        return self.numero < self.paginas


def leer_pagina(get: Mapping[str, str], prefijo: str, total: int) -> Pagina:
    try:
        tam = int(get.get(f"{prefijo}_tam", TAM_DEFECTO))
    except ValueError:
        tam = TAM_DEFECTO
    if tam not in TAMANOS:
        tam = TAM_DEFECTO
    try:
        numero = int(get.get(f"{prefijo}_pag", 1))
    except ValueError:
        numero = 1
    pagina = Pagina(tam, 1, total)
    return Pagina(tam, min(max(numero, 1), pagina.paginas), total)


def controles_pagina(get: QueryDict, prefijo: str, pagina: Pagina) -> dict[str, object]:
    """Lo que necesita la plantilla _paginacion.html."""
    return {
        "prefijo": prefijo,
        "pagina": pagina,
        "tamanos": [{"valor": t, "on": t == pagina.tam} for t in TAMANOS],
        "anterior": enlace(get, **{f"{prefijo}_pag": pagina.numero - 1}) if pagina.hay_anterior else None,
        "siguiente": enlace(get, **{f"{prefijo}_pag": pagina.numero + 1}) if pagina.hay_siguiente else None,
        # El formulario de «Mostrar» reenvía el resto de parámetros como campos ocultos.
        "ocultos": [(k, v) for k, v in sorted(get.items()) if k not in (f"{prefijo}_tam", f"{prefijo}_pag")],
    }


def opciones_filtro(
    get: QueryDict, parametro: str, opciones: Iterable[tuple[str, str]], cuentas: Mapping[str, int],
    actual: str, quitar: Iterable[str] = (),
) -> list[dict[str, object]]:
    """Botones de filtro con su recuento. Cambiar de filtro vuelve a la primera página."""
    reinicio = {k: None for k in quitar}
    return [
        {"clave": clave, "etiqueta": etiqueta, "n": cuentas.get(clave, 0), "on": clave == actual,
         "url": enlace(get, **{parametro: clave}, **reinicio)}
        for clave, etiqueta in opciones
    ]
