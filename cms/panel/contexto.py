"""Marco común de todas las páginas: barra lateral, cabecera con chips y barra inferior del
móvil (docs/cms-maquetas.md §4)."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta

import psycopg
from django.conf import settings
from django.http import HttpRequest
from django.urls import reverse

import cita_watcher
from panel import lecturas
from panel.bd import conectar
from panel.formato import hora_o_fecha

log = logging.getLogger(__name__)

# (clave, texto, ruta con nombre o None si aún no existe, fase en que llega; None: pendiente)
SECCIONES = (
    ("busquedas", "Búsquedas", "panel:busquedas", None),
    ("clientes", "Clientes", "panel:clientes", None),
    ("tramites", "Trámites", "panel:tramites", None),
    ("citas", "Citas reservadas", "panel:citas", None),
    ("relevo", "Relevo", None, "2g"),
    ("consultas", "Consultas (todas)", None, None),  # sin decidir (09/12/2026)
    ("actividad", "Actividad del sistema", "panel:actividad", None),
    ("motores", "Motores", "panel:motores", None),  # 4b
    ("parametros", "Parámetros", "panel:parametros", None),
    ("catalogo", "Catálogo y perfiles", "panel:perfiles", None),
)
NAV_MOVIL = (
    ("busquedas", "Búsquedas", "panel:busquedas", None),
    ("citas", "Citas", "panel:citas", None),
    ("consultas", "Consultas", None, None),
    ("relevo", "Relevo", None, "2g"),
    ("parametros", "Ajustes", "panel:parametros", None),
)
# Sin un recorrido en este tiempo, con búsquedas en su ventana, el chip pasa a aviso.
RECORRIDO_VIEJO = timedelta(minutes=30)


def _enlaces(secciones: tuple[tuple[str, str, str | None, str | None], ...], activa: str) -> list[dict[str, object]]:
    return [
        {"clave": c, "texto": t, "url": reverse(r) if r else None, "fase": f, "on": c == activa}
        for c, t, r, f in secciones
    ]


def _chips(cab: lecturas.Cabecera, ahora: datetime) -> list[dict[str, str]]:
    chips: list[dict[str, str]] = []
    if cab.ultimo_recorrido is None:
        chips.append({"clase": "", "punto": "gris", "texto": "sin recorridos"})
    else:
        viejo = cab.proximo is not None and ahora - cab.ultimo_recorrido > RECORRIDO_VIEJO
        chips.append({"clase": "aviso" if viejo else "", "punto": "aviso" if viejo else "ok",
                      "texto": f"último recorrido {hora_o_fecha(cab.ultimo_recorrido, ahora)}",
                      "titulo": "Último recorrido contra ICP (icp_recorrido)"})
    if len(cab.motores) > 1:  # 4b: salida, breaker y parados de cada motor
        return chips + _chips_motores(cab, ahora)
    if cab.salida_ok is None:
        chips.append({"clase": "", "punto": "gris", "texto": "salida sin datos"})
    elif cab.salida_ok:
        chips.append({"clase": "", "punto": "ok",
                      "texto": f"AS{cab.asn} · {hora_o_fecha(cab.salida_instante, ahora)}"})
    else:
        chips.append({"clase": "error", "punto": "error", "texto": "salida no verificada"})
    if cab.breaker_hasta is not None:
        chips.append({"clase": "error", "punto": "error",
                      "texto": f"breaker abierto hasta {hora_o_fecha(cab.breaker_hasta, ahora)}"})
    else:
        chips.append({"clase": "", "punto": "ok", "texto": "breaker cerrado"})
    return chips + _chips_comunes(cab, ahora)


def _chips_comunes(cab: lecturas.Cabecera, ahora: datetime) -> list[dict[str, str]]:
    chips: list[dict[str, str]] = []
    if cab.franja:
        chips.append({"clase": "", "punto": "", "texto": f"franja {cab.franja}"})
    if cab.proximo is not None:
        chips.append({"clase": "", "punto": "",
                      "texto": f"próximo no antes de {hora_o_fecha(max(cab.proximo, ahora), ahora)}",
                      "titulo": "Calculado desde la base: el instante exacto lo sortea vigilar"})
    return chips


def _chips_motores(cab: lecturas.Cabecera, ahora: datetime) -> list[dict[str, str]]:
    """Con más de un motor (4b): cada chip dice de qué motor es; lo que va bien, en uno."""
    chips: list[dict[str, str]] = []
    for m in cab.parados:
        chips.append({"clase": "error", "punto": "error", "texto": f"motor {m} parado"})
    for m in cab.salida_mal:
        chips.append({"clase": "error", "punto": "error", "texto": f"salida no verificada · {m}"})
    if not cab.salida_mal:
        chips.append({"clase": "", "punto": "ok", "texto": f"salida · {len(cab.motores)} motores",
                      "titulo": "Ningún motor con la salida sin verificar"})
    for m, hasta in sorted(cab.breakers.items()):
        chips.append({"clase": "error", "punto": "error",
                      "texto": f"breaker {m} abierto hasta {hora_o_fecha(hasta, ahora)}"})
    if not cab.breakers:
        chips.append({"clase": "", "punto": "ok", "texto": "breaker cerrado"})
    return chips + _chips_comunes(cab, ahora)


def version_estaticos() -> str:
    """Versión del motor más la última modificación de los estáticos (?v= de las hojas):
    al cambiar un CSS, el navegador no sigue con la copia en caché."""
    fechas = [f.stat().st_mtime_ns for f in settings.ESTATICOS.iterdir() if f.is_file()]
    return f"{cita_watcher.__version__}-{max(fechas, default=0) // 1_000_000_000}"


def marco(request: HttpRequest) -> dict[str, object]:
    activa = getattr(request, "seccion", "busquedas")
    datos: dict[str, object] = {
        "version": cita_watcher.__version__,
        "version_estaticos": version_estaticos(),
        "secciones": _enlaces(SECCIONES, activa),
        "nav_movil": _enlaces(NAV_MOVIL, activa),
        "chips": [],
        "atencion": 0,
        "motores": [],
        "base_ok": True,
    }
    if not request.user.is_authenticated:
        return datos
    ahora = lecturas.ahora_madrid()
    try:
        with conectar() as conn:
            cab = lecturas.cabecera(conn, ahora)
    except psycopg.Error as exc:
        log.error("cabecera: base de datos no accesible (%s)", type(exc).__name__)
        datos["base_ok"] = False
        datos["chips"] = [{"clase": "error", "punto": "error", "texto": "postgres"}]
        return datos
    datos["chips"] = _chips(cab, ahora)
    varios = len(cab.motores) > 1
    datos["atencion"] = (cab.problemas_abiertos + cab.avisos_fallidos
                         + (len(cab.breakers) if varios else (1 if cab.breaker_hasta else 0))
                         + (0 if varios else (1 if cab.salida_ok is False else 0)))
    datos["motores"] = list(cab.motores)  # 4b: las plantillas enseñan el motor con más de uno
    datos["proximo_corto"] = hora_o_fecha(cab.proximo, ahora) if cab.proximo else None
    return datos
