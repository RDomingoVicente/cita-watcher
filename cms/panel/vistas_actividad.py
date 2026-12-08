"""Actividad del sistema (fase 2d-3, docs/cms-maquetas.md §6.10; decisiones del usuario,
04/12/2026).

- /actividad: pestaña Resumen (2d-3a). Indicadores, breaker de 7 días y eventos
  unificados con filtros por tipo y origen, periodo y paginación. Solo lectura.
- Pestaña Logs (2d-3b): vistas_logs.py (logs JSON del motor en el volumen `logs/`).
"""

from __future__ import annotations

from django.http import HttpRequest, HttpResponse
from django.shortcuts import render
from django.views.decorators.http import require_GET

from panel import lecturas
from panel import lecturas_actividad as la
from panel.bd import conectar
from panel.filtros import controles_pagina, enlace, leer_pagina, leer_periodo, opciones_filtro, opciones_periodo
from panel.vistas import PARAMETROS_PERIODO, _parametros_validos, _periodo_valido

PREFIJO = "e"


@require_GET
def actividad(request: HttpRequest) -> HttpResponse:
    request.seccion = "actividad"  # type: ignore[attr-defined]
    get = request.GET
    ahora = lecturas.ahora_madrid()
    periodo = leer_periodo(get, ahora.date())
    tipo = get.get("tipo", "") if get.get("tipo") in {t for t, _ in la.TIPOS} else "todos"
    origen = get.get("origen", "") if get.get("origen") in {o for o, _ in la.ORIGENES} else "todos"
    # Solo parámetros validados vuelven a la página (enlaces y formularios).
    get = _parametros_validos(get, (PREFIJO,), **_periodo_valido(get),
                              tipo="" if tipo == "todos" else tipo, origen="" if origen == "todos" else origen)
    inicio, fin = periodo.limites()
    with conectar() as conn:
        cab = lecturas.cabecera(conn, ahora)
        ind = la.indicadores(conn, ahora, cab.asn_esperado, (cab.asn, cab.salida_instante, cab.salida_ok))
        dias = la.breaker_dias(conn, ahora)
        cuentas = la.cuentas_eventos(conn, inicio, fin, origen)
        pagina = leer_pagina(get, PREFIJO, cuentas[tipo])
        lista = la.eventos(conn, inicio, fin, tipo, origen, pagina.tam, pagina.offset)
    reinicio = (f"{PREFIJO}_pag",)
    contexto = {
        "ruta": "actividad del sistema",
        "i": ind,
        "dias": dias,
        "eventos": lista,
        "filtros_tipo": opciones_filtro(get, "tipo", la.TIPOS, cuentas, tipo, quitar=reinicio),
        "filtros_origen": [
            {"clave": c, "etiqueta": e, "on": c == origen,
             "url": enlace(get, origen=None if c == "todos" else c, **{f"{PREFIJO}_pag": None})}
            for c, e in la.ORIGENES
        ],
        "paginacion": controles_pagina(get, PREFIJO, pagina),
        "periodo": periodo,
        "periodos": opciones_periodo(get, periodo, quitar=reinicio),
        "ocultos_periodo": [(k, v) for k, v in sorted(get.items()) if k not in (*PARAMETROS_PERIODO, *reinicio)],
        "vacio": "Ningún evento en este periodo con estos filtros.",
    }
    return render(request, "panel/actividad.html", contexto)
