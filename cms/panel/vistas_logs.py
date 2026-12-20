"""Pestaña Logs de Actividad (fase 2d-3b, docs/cms-maquetas.md §6.10; decisiones del usuario,
04/12/2026: solo los logs del motor, retención de 30 días). Desde la 4c de la etapa 4, de
la tabla `log_motor` (todos los motores), en solo lectura.

- /actividad/logs: el día elegido, con filtros sin JavaScript (motor si hay más de uno,
  nivel mínimo, componente, búsqueda y texto), lo más reciente arriba y paginado.
- /actividad/logs/directo: SSE con las líneas nuevas del día de hoy. El id de cada evento
  es el de la fila: al reconectar, el navegador manda `Last-Event-ID` y se sigue desde
  ahí. Cada conexión dura DURACION_S; el navegador vuelve a conectar solo.
- /actividad/logs/descargar: lo filtrado de la última hora, del día elegido o de 7 días,
  en `.log` (texto) o `.jsonl.gz` (las claves del JSON del motor, con `motor`).
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import time
from collections.abc import AsyncIterator, Mapping
from datetime import date

from django.http import Http404, HttpRequest, HttpResponse, StreamingHttpResponse
from django.shortcuts import render
from django.views.decorators.http import require_GET

from panel import lecturas
from panel import lecturas_logs as ll
from panel import lecturas_motores
from panel.bd import conectar
from panel.filtros import controles_pagina, enlace, leer_pagina

PREFIJO = "l"
DURACION_S = 300.0  # cada conexión SSE; luego el navegador reconecta con Last-Event-ID
SONDEO_S = 1.0
LATIDO_S = 15.0
REINTENTO_MS = 3000


def _dia(get: Mapping[str, str], disponibles: list[date], hoy: date) -> date:
    texto = get.get("dia", "")
    try:
        d = date.fromisoformat(texto)
    except ValueError:
        return hoy
    return d if d in disponibles or d == hoy else hoy


def _parametros(filtro: ll.Filtro, dia: date | None, hoy: date) -> dict[str, str]:
    """Solo los parámetros validados vuelven a los enlaces."""
    p = {}
    if dia is not None and dia != hoy:
        p["dia"] = dia.isoformat()
    if filtro.motor:
        p["motor"] = filtro.motor
    if filtro.nivel != "todos":
        p["nivel"] = filtro.nivel
    if filtro.componente:
        p["componente"] = filtro.componente
    if filtro.busqueda:
        p["busqueda"] = filtro.busqueda
    if filtro.texto:
        p["q"] = filtro.texto
    return p


@require_GET
def logs(request: HttpRequest) -> HttpResponse:
    request.seccion = "actividad"  # type: ignore[attr-defined]
    hoy = ll.hoy()
    filtro, descartado = ll.leer_filtro(request.GET)
    get_tam = {k: request.GET[k] for k in (f"{PREFIJO}_tam", f"{PREFIJO}_pag")
               if k in request.GET and request.GET[k].isdigit()}
    with conectar() as conn:
        disponibles = ll.dias(conn, hoy)
        dia = _dia(request.GET, disponibles, hoy)
        motores = lecturas_motores.nombres(conn)
        # Primero las opciones del día (sin filtro), para validar el filtro con ellas.
        opciones = ll.del_dia(conn, dia, ll.Filtro(), 0, 0)
        # Motor, componente y búsqueda, solo si salen ese día: nada de la petición vuelve tal cual.
        filtro = dataclasses.replace(
            filtro, motor=filtro.motor if filtro.motor in opciones.motores else "",
            componente=filtro.componente if filtro.componente in opciones.componentes else "",
            busqueda=filtro.busqueda if filtro.busqueda in opciones.busquedas else "")
        get = {**_parametros(filtro, dia, hoy), **get_tam}
        total = ll.del_dia(conn, dia, filtro, 0, 0).total if filtro != ll.Filtro() else opciones.total_dia
        pagina = leer_pagina(get, PREFIJO, total)
        leido = ll.del_dia(conn, dia, filtro, pagina.offset, pagina.tam)
        desde = ll.ultimo_id(conn)
    directo = dia == hoy and pagina.numero == 1
    url_directo = None
    if directo:
        url_directo = enlace({**_parametros(filtro, None, hoy), "dia": hoy.isoformat(), "desde": str(desde)})
    dias_opciones = sorted({*disponibles, hoy}, reverse=True)
    contexto = {
        "ruta": "actividad del sistema / logs",
        "lineas": leido.lineas,
        "filtro": filtro,
        "descartado": descartado,
        "dia": dia,
        "hoy": hoy,
        "dias": dias_opciones,
        "niveles": ll.NIVELES,
        # El motor se ve y se filtra solo con más de uno (como en Búsquedas, 4b).
        "varios_motores": len(motores) > 1 or len(opciones.motores) > 1,
        "motores_dia": opciones.motores,
        "componentes": opciones.componentes,
        "busquedas": opciones.busquedas,
        "total_dia": opciones.total_dia,
        "url_directo": url_directo,
        "descargas": [
            {"etiqueta": etiqueta, "enlaces": [
                {"formato": f, "url": enlace({**_parametros(filtro, dia, hoy), "rango": r, "formato": f})}
                for f in ll.FORMATOS]}
            for r, etiqueta in ll.RANGOS
        ],
        "con_filtros": filtro != ll.Filtro(),
        "sin_filtros": enlace(_parametros(ll.Filtro(), dia, hoy)),
        "paginacion": controles_pagina(get, PREFIJO, pagina),  # type: ignore[arg-type]
    }
    return render(request, "panel/logs.html", contexto)


def _evento(datos: dict[str, object] | None, id_: int, tipo: str | None = None) -> str:
    partes = []
    if tipo:
        partes.append(f"event: {tipo}")
    partes.append(f"id: {id_}")
    if datos is not None:
        partes.append("data: " + json.dumps(datos, ensure_ascii=False))
    return "\n".join(partes) + "\n\n"


@require_GET
async def directo(request: HttpRequest) -> StreamingHttpResponse:
    filtro, _ = ll.leer_filtro(request.GET)
    try:
        dia = date.fromisoformat(request.GET.get("dia", ""))
    except ValueError:
        raise Http404("día no válido") from None
    origen = request.headers.get("Last-Event-ID") or request.GET.get("desde", "0")
    pos = int(origen) if origen.isdigit() else 0

    async def flujo() -> AsyncIterator[str]:
        nonlocal pos
        yield f"retry: {REINTENTO_MS}\n\n"
        fin = time.monotonic() + DURACION_S
        latido = time.monotonic()
        conn = None
        try:
            while True:
                if dia != ll.hoy():
                    yield _evento({}, pos, "dia")  # otro día: la página se recarga
                    return
                if conn is None:
                    conn = await asyncio.to_thread(conectar)
                leidas = await asyncio.to_thread(ll.nuevas, conn, dia, pos, filtro)
                ultimo = pos
                for ln in leidas.lineas:
                    yield _evento(ln.para_directo(), ln.id)
                    ultimo = ln.id
                if leidas.hasta != pos:
                    if ultimo != leidas.hasta:
                        yield _evento(None, leidas.hasta)  # solo el id: al reconectar, desde aquí
                    pos = leidas.hasta
                    latido = time.monotonic()
                elif time.monotonic() - latido >= LATIDO_S:
                    yield ": latido\n\n"
                    latido = time.monotonic()
                if time.monotonic() >= fin:
                    return
                await asyncio.sleep(SONDEO_S)
        finally:
            if conn is not None:
                await asyncio.to_thread(conn.close)

    respuesta = StreamingHttpResponse(flujo(), content_type="text/event-stream; charset=utf-8")
    respuesta["X-Accel-Buffering"] = "no"
    return respuesta


@require_GET
def descargar(request: HttpRequest) -> HttpResponse:
    hoy = ll.hoy()
    filtro, _ = ll.leer_filtro(request.GET)
    rango = request.GET.get("rango", "dia")
    if rango not in {r for r, _ in ll.RANGOS}:
        rango = "dia"
    formato = request.GET.get("formato", "log")
    if formato not in ll.FORMATOS:
        formato = "log"
    ahora = lecturas.ahora_madrid()
    with conectar() as conn:
        dia = _dia(request.GET, ll.dias(conn, hoy), hoy)
        lineas = ll.para_descarga(conn, rango, dia, filtro, ahora)
        varios = (len(lecturas_motores.nombres(conn)) > 1 or bool(filtro.motor)
                  or len({ln.motor for ln in lineas}) > 1)
    nombre = {
        "hora": f"motor-{ahora:%Y-%m-%d-%H%M}-ultima-hora",
        "dia": f"motor-{dia.isoformat()}",
        "7d": f"motor-{ahora:%Y-%m-%d}-7-dias",
    }[rango] + ("-filtrado" if filtro != ll.Filtro() else "")
    if formato == "log":
        respuesta = HttpResponse(ll.como_log(lineas, varios), content_type="text/plain; charset=utf-8")
    else:
        respuesta = HttpResponse(ll.como_jsonl_gz(lineas), content_type="application/gzip")
    respuesta["Content-Disposition"] = f'attachment; filename="{nombre}.{formato}"'
    return respuesta
