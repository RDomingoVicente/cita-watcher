"""Filtros de plantilla con el formato de panel.formato."""

from __future__ import annotations

from datetime import date, datetime

from django import template

from panel import formato
from panel.lecturas import ahora_madrid

register = template.Library()


@register.filter
def fecha_corta(instante: datetime | None) -> str:
    return formato.fecha_corta(instante)


@register.filter
def relativa(instante: datetime | None) -> str:
    return formato.hora_o_fecha(instante, ahora_madrid())


@register.filter
def hora_segundos(instante: datetime) -> str:
    return formato.hora_segundos(instante)


@register.filter
def duracion(segundos: float | None) -> str:
    return formato.duracion(segundos)


@register.filter
def dia(d: date) -> str:
    return formato.dia_corto(d)


@register.filter
def miles(n: int) -> str:
    return formato.entero(n)


# Iconos de trazo (24×24), de las maquetas. Contenido fijo: nada viene de la petición.
ICONOS = {
    "logo": '<rect x="3" y="5" width="18" height="16" rx="2"/><path d="M3 10h18M8 3v4M16 3v4"/>',
    "busquedas": '<circle cx="11" cy="11" r="7"/><path d="m20 20-4-4"/>',
    "clientes": '<circle cx="9" cy="8" r="4"/><path d="M2 21c0-4 3-7 7-7s7 3 7 7M17 11a3 3 0 1 0 0-6M22 21c0-3-2-5-4-6"/>',
    "tramites": '<path d="M6 3h9l4 4v14H6z"/><path d="M14 3v5h5M9 13h7M9 17h7"/>',
    "citas": '<rect x="3" y="5" width="18" height="16" rx="2"/><path d="M3 10h18M8 3v4M16 3v4m-7 9 2 2 4-4"/>',
    "relevo": '<rect x="3" y="4" width="18" height="13" rx="2"/><path d="M8 21h8M12 17v4"/>',
    "consultas": '<path d="M4 6h16M4 12h16M4 18h10"/>',
    "actividad": '<path d="M3 12h4l3-8 4 16 3-8h4"/>',
    "parametros": '<path d="M4 7h10M18 7h2M4 17h4M12 17h8"/><circle cx="16" cy="7" r="2"/><circle cx="10" cy="17" r="2"/>',
    "ajustes": '<path d="M4 7h10M18 7h2M4 17h4M12 17h8"/><circle cx="16" cy="7" r="2"/><circle cx="10" cy="17" r="2"/>',
    "catalogo": '<path d="M4 5h6l2 2h8v12H4z"/>',
    "motores": '<rect x="3" y="4" width="18" height="7" rx="1.5"/><rect x="3" y="13" width="18" height="7" rx="1.5"/><path d="M7 7.5h.01M7 16.5h.01"/>',
    "grafana": '<path d="M4 20V10M10 20V4M16 20v-7M22 20H2"/>',
    "salud": '<path d="M20 8c0 5-8 11-8 11S4 13 4 8a4 4 0 0 1 8-1 4 4 0 0 1 8 1z"/>',
    "campana": '<path d="M6 8a6 6 0 1 1 12 0c0 7 3 8 3 8H3s3-1 3-8M10 21h4"/>',
    "info": '<circle cx="12" cy="12" r="9"/><path d="M12 11v6M12 7.5v.5"/>',
    "aviso": '<path d="M12 3 2 20h20z"/><path d="M12 10v4M12 17v.5"/>',
    "error": '<circle cx="12" cy="12" r="9"/><path d="m15 9-6 6M9 9l6 6"/>',
    "ok": '<circle cx="12" cy="12" r="9"/><path d="m8 12 3 3 5-6"/>',
    "flecha": '<path d="m9 6 6 6-6 6"/>',
    "salir": '<path d="M15 4h4v16h-4M10 8l-4 4 4 4M6 12h10"/>',
}


@register.simple_tag
def icono(nombre: str, tam: int = 18, clase: str = "") -> str:
    from django.utils.safestring import mark_safe

    extra = f' class="{clase}"' if clase else ""
    return mark_safe(  # noqa: S308 (trazados fijos de ICONOS)
        f'<svg{extra} width="{int(tam)}" height="{int(tam)}" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
        f'stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">{ICONOS[nombre]}</svg>'
    )
