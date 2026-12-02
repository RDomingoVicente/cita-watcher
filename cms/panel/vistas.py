"""Vistas de las fases 2a y 2b: búsquedas (§6.1), consultas de una búsqueda (móvil), nueva
búsqueda (§6.2), activar y pausar, y horario de una búsqueda (§6.3).

Formularios con POST + 303 (PRG); errores de validación con 422 y el formulario relleno.
Toda escritura va por panel.servicios (cita_watcher.datos).
"""

from __future__ import annotations

import logging
import mimetypes
import re
from datetime import datetime, time
from pathlib import Path

import psycopg
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_not_required
from django.http import FileResponse, Http404, HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from cita_watcher import db
from cita_watcher.datos.horarios import Horario
from cita_watcher.errores import ErrorMigracion, ErrorUsuario
from cita_watcher.tiempo import MADRID
from panel import formato, lecturas, servicios
from panel.bd import conectar
from panel.filtros import (
    Periodo,
    controles_pagina,
    enlace,
    leer_pagina,
    leer_periodo,
    opciones_filtro,
    opciones_periodo,
)

log = logging.getLogger(__name__)

PARAMETROS_PERIODO = ("periodo", "desde", "hasta")
# Mensajes de datos.busquedas.alta que son del campo «nombre».
ERRORES_NOMBRE = ("nombre de búsqueda no válido", "ya existe la búsqueda")


def _ver_otra(url: str) -> HttpResponseRedirect:
    """303 See Other: tras un POST, el navegador pide la siguiente página con GET (PRG)."""
    respuesta = HttpResponseRedirect(url)
    respuesta.status_code = 303
    return respuesta


def _volver(request: HttpRequest, por_defecto: str) -> str:
    """Destino tras un POST: la vista de la que venía (con sus filtros), si es del CMS."""
    destino = request.POST.get("volver", "")
    if destino.startswith("/") and url_has_allowed_host_and_scheme(destino, allowed_hosts={request.get_host()}):
        return destino
    return por_defecto


def _detalle(request: HttpRequest, conn: psycopg.Connection, fila: lecturas.FilaBusqueda,
             periodo: Periodo) -> dict[str, object]:
    """Panel de consultas de una búsqueda: filtros con recuento, tabla y paginación."""
    get = request.GET
    claves = [c for c, _ in lecturas.FILTROS_CONSULTA]
    filtro = get.get("c_estado") if get.get("c_estado") in claves else "todos"
    cuentas = lecturas.cuentas_consultas(conn, fila.nombre, periodo)
    pagina = leer_pagina(get, "c", cuentas[filtro])
    filas = lecturas.consultas(conn, fila.nombre, periodo, filtro, pagina.tam, pagina.offset)
    if fila.ultima_consulta is None:
        vacio = "Esta búsqueda no se ha consultado nunca" + (": no tiene horario." if fila.estado == "sin_horario" else ".")
    elif filtro == "todos":
        vacio = "Ninguna consulta en el periodo."
    else:
        vacio = "Ninguna consulta con este estado en el periodo."
    return {
        "fila": fila,
        "filtros": opciones_filtro(get, "c_estado", lecturas.FILTROS_CONSULTA, cuentas, filtro, quitar=("c_pag",)),
        "consultas": filas,
        "vacio": vacio,
        "paginacion": controles_pagina(get, "c", pagina),
    }


@require_GET
def busquedas(request: HttpRequest) -> HttpResponse:
    request.seccion = "busquedas"  # type: ignore[attr-defined]
    get = request.GET
    ahora = lecturas.ahora_madrid()
    periodo = leer_periodo(get, ahora.date())
    with conectar() as conn:
        filas = lecturas.busquedas_del_periodo(conn, periodo, ahora)
        indicadores = lecturas.indicadores(conn, periodo)
        claves = [c for c, _ in lecturas.FILTROS_BUSQUEDA]
        filtro = get.get("estado") if get.get("estado") in claves else "todas"
        cuentas = {c: sum(1 for f in filas if c == "todas" or f.estado == c) for c in claves}
        visibles = [f for f in filas if filtro == "todas" or f.estado == filtro]
        pagina = leer_pagina(get, "b", len(visibles))
        en_pagina = visibles[pagina.offset : pagina.offset + pagina.tam]
        por_nombre = {f.nombre: f for f in filas}
        seleccion = por_nombre.get(get.get("busqueda", "")) or (en_pagina[0] if en_pagina else None)
        detalle = _detalle(request, conn, seleccion, periodo) if seleccion else None
    solo_periodo = {k: v for k, v in get.items() if k in PARAMETROS_PERIODO}
    for f in en_pagina:
        f.url_sel = enlace(get, busqueda=f.nombre, c_estado=None, c_pag=None)  # type: ignore[attr-defined]
        f.url_movil = reverse("panel:consultas", args=[f.nombre]) + enlace(solo_periodo)  # type: ignore[attr-defined]
    contexto = {
        "ruta": "búsquedas",
        "periodo": periodo,
        "periodos": opciones_periodo(get, periodo, quitar=("b_pag", "c_pag")),
        "ocultos_periodo": [(k, v) for k, v in sorted(get.items()) if k not in (*PARAMETROS_PERIODO, "b_pag", "c_pag")],
        "indicadores": indicadores,
        "filtros": opciones_filtro(get, "estado", lecturas.FILTROS_BUSQUEDA, cuentas, filtro, quitar=("b_pag",)),
        "filas": en_pagina,
        "seleccion": seleccion,
        "detalle": detalle,
        "paginacion": controles_pagina(get, "b", pagina),
        "volver": request.get_full_path(),
    }
    return render(request, "panel/busquedas.html", contexto)


@require_GET
def consultas(request: HttpRequest, nombre: str) -> HttpResponse:
    """Consultas de una búsqueda en pantalla propia (móvil, §6.1)."""
    request.seccion = "busquedas"  # type: ignore[attr-defined]
    get = request.GET
    ahora = lecturas.ahora_madrid()
    periodo = leer_periodo(get, ahora.date())
    with conectar() as conn:
        fila = next((f for f in lecturas.busquedas_del_periodo(conn, periodo, ahora) if f.nombre == nombre), None)
        if fila is None:
            raise Http404("no existe esa búsqueda")
        detalle = _detalle(request, conn, fila, periodo)
    solo_periodo = {k: v for k, v in get.items() if k in PARAMETROS_PERIODO}
    contexto = {
        "ruta": f"búsquedas / {nombre}",
        "periodo": periodo,
        "periodos": opciones_periodo(get, periodo, quitar=("c_pag",)),
        "ocultos_periodo": [(k, v) for k, v in sorted(get.items()) if k not in (*PARAMETROS_PERIODO, "c_pag")],
        "detalle": detalle,
        "url_volver": reverse("panel:busquedas") + enlace({**solo_periodo, "busqueda": nombre}),
    }
    return render(request, "panel/consultas.html", contexto)


def _opciones_nueva(conn: psycopg.Connection) -> dict[str, object]:
    clientes = lecturas.clientes(conn)
    por_provincia: dict[str, list[lecturas.Tramite]] = {}
    for t in sorted(lecturas.tramites().values(), key=lambda t: (t.provincia, t.perfil)):
        por_provincia.setdefault(t.provincia, []).append(t)
    return {
        "sin_busqueda": [c for c in clientes if c.busquedas == 0],
        "con_busqueda": [c for c in clientes if c.busquedas > 0],
        "provincias": sorted(por_provincia.items()),
    }


@require_http_methods(["GET", "POST"])
def nueva(request: HttpRequest) -> HttpResponse:
    request.seccion = "busquedas"  # type: ignore[attr-defined]
    valores = {"cliente": "", "perfil": "", "nombre": ""}
    errores: dict[str, str] = {}
    general: str | None = None
    with conectar() as conn:
        opciones = _opciones_nueva(conn)
    alias_validos = {c.alias for c in (*opciones["sin_busqueda"], *opciones["con_busqueda"])}  # type: ignore[misc]
    perfiles_validos = {t.perfil for _, ts in opciones["provincias"] for t in ts}  # type: ignore[attr-defined]
    if request.method == "POST":
        valores = {k: request.POST.get(k, "").strip() for k in valores}
        if valores["cliente"] not in alias_validos:
            errores["cliente"] = "Elige un cliente de la lista."
        if valores["perfil"] not in perfiles_validos:
            errores["perfil"] = "Elige un trámite de la lista."
        if not errores:
            nombre = valores["nombre"] or servicios.nombre_sugerido(valores["perfil"], valores["cliente"])
            try:
                servicios.alta(nombre, valores["perfil"], valores["cliente"])
            except ErrorUsuario as exc:
                texto = str(exc)
                if texto.startswith(ERRORES_NOMBRE):
                    errores["nombre"] = texto[0].upper() + texto[1:] + "."
                else:
                    general = texto[0].upper() + texto[1:] + "."
            else:
                messages.success(request, f"Búsqueda {nombre} creada, inactiva y sin horario: define su ventana.")
                return _ver_otra(reverse("panel:horario", args=[nombre]))
    elif request.GET.get("cliente") in alias_validos:
        valores["cliente"] = request.GET["cliente"]
    # Solo con valores de la lista: lo que se escribe en otro campo (un NIE en «cliente»)
    # nunca vuelve a la página dentro del nombre sugerido.
    sugerido = (
        servicios.nombre_sugerido(valores["perfil"], valores["cliente"])
        if valores["perfil"] in perfiles_validos and valores["cliente"] in alias_validos else None
    )
    contexto = {
        "ruta": "búsquedas / nueva",
        **opciones,
        "valores": valores,
        "errores": errores,
        "general": general,
        "sugerido": sugerido,
        "cliente_con_busqueda": valores["cliente"] in {c.alias for c in opciones["con_busqueda"]},  # type: ignore[attr-defined]
    }
    estado = 422 if request.method == "POST" else 200
    return render(request, "panel/busqueda_nueva.html", contexto, status=estado)


def _cambiar(request: HttpRequest, nombre: str, activar: bool) -> HttpResponse:
    try:
        r = servicios.activar(nombre) if activar else servicios.pausar(nombre)
    except ErrorUsuario as exc:
        messages.error(request, f"{exc}.")
    else:
        if r.cambiadas:
            messages.success(request, f"{nombre}: {'activada' if activar else 'pausada'}.")
        else:
            messages.info(request, f"{nombre}: ya estaba {'activa' if activar else 'pausada'}.")
    return _ver_otra(_volver(request, reverse("panel:busquedas")))


@require_POST
def activar(request: HttpRequest, nombre: str) -> HttpResponse:
    return _cambiar(request, nombre, activar=True)


@require_POST
def pausar(request: HttpRequest, nombre: str) -> HttpResponse:
    return _cambiar(request, nombre, activar=False)


PATRON_HORA = re.compile(r"(\d{1,2}):(\d{2})(?::\d{2})?")
DIAS_FORMULARIO = [(d, lecturas.DIAS_LETRA[d], lecturas.DIAS_NOMBRE[d]) for d in range(1, 8)]


def _hora(texto: str) -> time | None:
    m = PATRON_HORA.fullmatch(texto.strip())
    if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
        return None
    return time(int(m.group(1)), int(m.group(2)))


def _instante(texto: str) -> datetime | None:
    """`datetime-local` («2026-12-09T08:00») como hora de Madrid."""
    try:
        local = datetime.fromisoformat(texto.strip())
    except ValueError:
        return None
    return local.replace(tzinfo=MADRID) if local.tzinfo is None else None


def _mayuscula(texto: str) -> str:
    return texto[:1].upper() + texto[1:]


@require_http_methods(["GET", "POST"])
def horario(request: HttpRequest, nombre: str) -> HttpResponse:
    """Ventana de una búsqueda (§6.3): ver, establecer ahora o programar, e historial.

    Solo la ventana (días y horas): intervalo y jitter son legado y no se piden.
    """
    request.seccion = "busquedas"  # type: ignore[attr-defined]
    ahora = lecturas.ahora_madrid()
    with conectar() as conn:
        pantalla = lecturas.horario(conn, nombre)
    if pantalla is None:
        raise Http404("no existe esa búsqueda")
    errores: dict[str, str] = {}
    general: str | None = None
    if request.method == "POST":
        post = request.POST
        valores = {
            "dias": [d for d in post.getlist("dias") if d in {"1", "2", "3", "4", "5", "6", "7"}],
            "desde": post.get("desde", "").strip(),
            "hasta": post.get("hasta", "").strip(),
            "efectiva": "programar" if post.get("efectiva") == "programar" else "ahora",
            "cuando": post.get("cuando", "").strip(),
        }
        dias = tuple(sorted({int(d) for d in valores["dias"]}))
        if not dias:
            errores["dias"] = "Elige al menos un día."
        desde, hasta = _hora(valores["desde"]), _hora(valores["hasta"])
        if desde is None:
            errores["desde"] = "Hora no válida: HH:MM entre 00:00 y 23:59."
        if hasta is None:
            errores["hasta"] = "Hora no válida: HH:MM entre 00:00 y 23:59."
        elif desde is not None and desde >= hasta:
            errores["hasta"] = "Tiene que ser posterior a «desde»: la ventana no cruza la medianoche."
        efectivo = None
        if valores["efectiva"] == "programar":
            efectivo = _instante(valores["cuando"])
            if efectivo is None:
                errores["cuando"] = "Indica la fecha y la hora (de Madrid) en que empieza a regir."
            elif efectivo <= ahora:
                errores["cuando"] = "Tiene que ser una fecha futura; para que rija ya, elige «Ahora»."
        # Solo vuelve a la página lo que es válido: lo escrito en un campo equivocado (un NIE,
        # un nombre) nunca se repite en el formulario de error.
        valores["desde"] = f"{desde:%H:%M}" if desde else ""
        valores["hasta"] = f"{hasta:%H:%M}" if hasta else ""
        cuando = _instante(valores["cuando"])
        valores["cuando"] = f"{cuando:%Y-%m-%dT%H:%M}" if cuando else ""
        if pantalla.programado is not None:
            general = (f"Ya hay un cambio programado para el {formato.fecha_corta(pantalla.programado.desde)}: "
                       "cancélalo antes de guardar otra ventana.")
        if not errores and general is None:
            assert desde is not None and hasta is not None
            nueva = Horario(dias, desde, hasta)
            try:
                instante = servicios.establecer_horario(nombre, nueva, efectivo)
            except ErrorUsuario as exc:
                general = _mayuscula(str(exc)) + "."
            else:
                cuando = "desde ahora" if efectivo is None else f"desde el {formato.fecha_corta(instante)}"
                messages.success(request, f"{nombre}: ventana {lecturas.describir_ventana(nueva)} {cuando}.")
                return _ver_otra(reverse("panel:horario", args=[nombre]))
    else:
        h = pantalla.vigente.horario if pantalla.vigente else None
        valores = {
            "dias": [str(d) for d in (h.dias if h else (1, 2, 3, 4, 5))],
            "desde": f"{h.desde:%H:%M}" if h else "08:00",
            "hasta": f"{h.hasta:%H:%M}" if h else "14:00",
            "efectiva": "ahora",
            "cuando": "",
        }
    contexto = {
        "ruta": f"búsquedas / {nombre} / horario",
        "p": pantalla,
        "valores": valores,
        "errores": errores,
        "general": general,
        "dias_formulario": DIAS_FORMULARIO,
        "minimo_cuando": f"{ahora:%Y-%m-%dT%H:%M}",
        "url_volver": reverse("panel:busquedas") + enlace({"busqueda": nombre}),
    }
    estado = 422 if request.method == "POST" else 200
    return render(request, "panel/horario.html", contexto, status=estado)


@require_POST
def cancelar_programado(request: HttpRequest, nombre: str) -> HttpResponse:
    with conectar() as conn:
        if not lecturas.existe(conn, nombre):
            raise Http404("no existe esa búsqueda")
    try:
        desde = servicios.cancelar_programado(nombre)
    except ErrorUsuario as exc:
        messages.error(request, _mayuscula(str(exc)) + ".")
    else:
        messages.success(request, f"{nombre}: cancelado el cambio programado para el {formato.fecha_corta(desde)}.")
    return _ver_otra(reverse("panel:horario", args=[nombre]))


@login_not_required
@require_GET
def salud(request: HttpRequest) -> HttpResponse:
    """Base accesible y esquema igual al de la imagen. Sin datos: solo el resultado."""
    try:
        with conectar() as conn:
            db.comprobar_cms(conn)  # las dos listas: motor y CMS
    except ErrorMigracion:
        return HttpResponse("error: el esquema de la base no es el de esta imagen\n", status=503,
                            content_type="text/plain; charset=utf-8")
    except psycopg.Error:
        return HttpResponse("error: base de datos no accesible\n", status=503, content_type="text/plain; charset=utf-8")
    return HttpResponse("ok: base de datos accesible y esquema al día\n", content_type="text/plain; charset=utf-8")


@login_not_required
@require_GET
def estatico(request: HttpRequest, ruta: str) -> FileResponse:
    """CSS, favicon: solo ficheros del directorio de estáticos, sin subdirectorios."""
    base: Path = settings.ESTATICOS
    fichero = (base / ruta).resolve()
    if fichero.parent != base.resolve() or not fichero.is_file():
        raise Http404("no existe")
    tipo = mimetypes.guess_type(fichero.name)[0] or "application/octet-stream"
    respuesta = FileResponse(fichero.open("rb"), content_type=tipo)
    respuesta["Cache-Control"] = "public, max-age=3600"
    return respuesta
