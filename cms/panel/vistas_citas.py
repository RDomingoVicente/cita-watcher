"""Vistas de la fase 2d-1: citas e intentos de reserva (§6.7), la cita (§6.8) con su
justificante, y lo que se registra a mano (anulación, asistencia, cerrar una reserva
parada, y pasar a pausada o archivar la búsqueda de una cita anulada).

El justificante (PNG y el PDF que se genera de él) es la única excepción de datos
personales en claro del CMS (principio 4): se sirve con no-store y nunca se escribe en
disco ni en logs. Desde la 4d (0035) sale de la tabla `justificante` si la reserva lo
tiene `en_base`; si no (los anteriores a la 4d, o uno aún pendiente), de citas/.
El resto de pantallas, como siempre: alias y datos sin personas.
"""

from __future__ import annotations

import io
import logging
import os
import re
from datetime import time, timedelta
from pathlib import Path

from django.contrib import messages
from django.http import FileResponse, Http404, HttpRequest, HttpResponse, HttpResponseRedirect, QueryDict
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from cita_watcher.datos import citas as datos_citas
from cita_watcher.errores import ErrorUsuario
from panel import lecturas, servicios
from panel.vistas import _volver
from panel.bd import conectar
from panel.filtros import controles_pagina, fecha_iso, leer_pagina, opciones_filtro

log = logging.getLogger(__name__)

# Carpeta de un justificante: <AAAAMMDD-HHMMSS>-<búsqueda> (icp/reserva.py).
PATRON_CARPETA = re.compile(r"^\d{8}-\d{6}-[a-z0-9][a-z0-9-]{0,39}$")


def _ver_otra(url: str) -> HttpResponseRedirect:
    respuesta = HttpResponseRedirect(url)
    respuesta.status_code = 303
    return respuesta


def _mayuscula(texto: str) -> str:
    return texto[:1].upper() + texto[1:]


@require_GET
def citas(request: HttpRequest) -> HttpResponse:
    request.seccion = "citas"  # type: ignore[attr-defined]
    get = request.GET
    hoy = lecturas.ahora_madrid().date()
    with conectar() as conn:
        filas = lecturas.citas_listado(conn)
    periodos = [c for c, _ in lecturas.PERIODOS_CITA]
    pedido = lecturas.ALIAS_PERIODO_CITA.get(get.get("periodo", ""), get.get("periodo", ""))
    if not pedido and (get.get("desde") or get.get("hasta")):
        pedido = "rango"
    periodo = pedido if pedido in (*periodos, "todas") else "proximas"
    # Rango: fechas de la cita (o del hueco visto), pasadas o futuras; vacías o mal
    # escritas, un mes a cada lado de hoy.
    desde = fecha_iso(get.get("desde")) or hoy - timedelta(days=lecturas.RECIENTES_DIAS)
    hasta = fecha_iso(get.get("hasta")) or hoy + timedelta(days=lecturas.RECIENTES_DIAS)
    if desde > hasta:
        desde, hasta = hasta, desde
    claves = [c for c, _ in lecturas.FILTROS_CITA]
    filtro = get.get("estado") if get.get("estado") in claves else "todos"
    busquedas = sorted({f.busqueda for f in filas})
    busqueda = get.get("busqueda") if get.get("busqueda") in busquedas else ""
    # Enlaces solo con parámetros validados.
    limpio = QueryDict(mutable=True)
    for clave, valor in (("periodo", periodo if periodo != "proximas" else ""),
                         ("desde", desde.isoformat() if periodo == "rango" else ""),
                         ("hasta", hasta.isoformat() if periodo == "rango" else ""),
                         ("estado", filtro if filtro != "todos" else ""), ("busqueda", busqueda)):
        if valor:
            limpio[clave] = valor
    for clave in ("r_tam", "r_pag"):
        if get.get(clave, "").isdigit():
            limpio[clave] = get[clave]

    def en_periodo(f: lecturas.FilaCita, p: str) -> bool:
        if p == "todas":
            return True
        if p == "rango":
            return desde <= f.fecha_ref <= hasta
        return lecturas.periodo_cita(f, hoy) == p

    de_busqueda = [f for f in filas if not busqueda or f.busqueda == busqueda]
    por_periodo = {p: sum(1 for f in de_busqueda if en_periodo(f, p)) for p in periodos}
    base = [f for f in de_busqueda if en_periodo(f, periodo)]
    cuentas = {c: sum(1 for f in base if c == "todos" or f.filtro == c) for c in claves}
    visibles = [f for f in base if filtro == "todos" or f.filtro == filtro]
    # Próximas: la más cercana primero; el resto, la más reciente primero.
    visibles.sort(key=lambda f: (f.fecha_ref, f.cita.hora if f.cita and f.cita.hora else time(0)),
                  reverse=periodo != "proximas")
    # Al pasar a «Rango» desde otro periodo, el mes a cada lado de hoy.
    sin_rango = QueryDict(mutable=True)
    sin_rango.update({k: v for k, v in limpio.items() if k not in ("desde", "hasta")})
    pagina = leer_pagina(limpio, "r", len(visibles))
    contexto = {
        "ruta": "citas reservadas",
        "indicadores": lecturas.indicadores_citas(filas, hoy),
        "periodos": opciones_filtro(sin_rango, "periodo", lecturas.PERIODOS_CITA,
                                    por_periodo, periodo, quitar=("r_pag",)),
        "desde": desde,
        "hasta": hasta,
        "recientes_dias": lecturas.RECIENTES_DIAS,
        "filtros": opciones_filtro(limpio, "estado", lecturas.FILTROS_CITA, cuentas, filtro, quitar=("r_pag",)),
        "busquedas": busquedas,
        "busqueda": busqueda,
        "periodo": periodo,
        "filtro": filtro,
        "filas": visibles[pagina.offset : pagina.offset + pagina.tam],
        "paginacion": controles_pagina(limpio, "r", pagina),
        "hoy": hoy,
    }
    return render(request, "panel/citas.html", contexto)


def _cita_o_404(consulta_id: int) -> lecturas.FilaCita:
    with conectar() as conn:
        fila = lecturas.cita(conn, consulta_id)
    if fila is None:
        raise Http404("no existe esa cita ni ese intento de reserva")
    return fila


def _justificante(fila: lecturas.FilaCita) -> bool:
    """Si hay PNG del justificante, en la base (4d) o en citas/."""
    if fila.justificante == "en_base":
        with conectar() as conn:
            if lecturas.hay_png_en_base(conn, fila.consulta_id):
                return True
    return _png_en_citas(fila) is not None


def _png(fila: lecturas.FilaCita) -> bytes | None:
    """Los bytes del PNG (en memoria): de la base si está, si no de citas/."""
    if fila.justificante == "en_base":
        with conectar() as conn:
            datos = lecturas.png_en_base(conn, fila.consulta_id)
        if datos is not None:
            return datos
    png = _png_en_citas(fila)
    return png.read_bytes() if png is not None else None


def _png_en_citas(fila: lecturas.FilaCita) -> Path | None:
    """El PNG del justificante en citas/, si existe. Solo el nombre de la carpeta sale de la
    base (y con su patrón): nunca se sigue una ruta arbitraria."""
    if not fila.dir_capturas:
        return None
    carpeta = Path(fila.dir_capturas).name
    if not PATRON_CARPETA.match(carpeta):
        return None
    png = Path(os.environ.get("CITA_CITAS_DIR", "/citas")) / carpeta / "justificante.png"
    # Sin permiso de lectura (dueño o ACL de citas/ mal puestos), la ficha se ve igual, sin
    # justificante, y queda un aviso en el log: nunca un error 500.
    try:
        if _legible(png):
            return png
    except OSError:
        log.warning("el CMS no puede leer el justificante de la carpeta %s (permisos de citas/)", carpeta)
    return None


def _legible(png: Path) -> bool:
    """True si el PNG existe y el CMS lo puede leer; False si no existe. PermissionError si
    existe pero no se puede leer (o la carpeta no se puede recorrer)."""
    if png.is_file() and os.access(png, os.R_OK):
        return True
    if png.exists():
        raise PermissionError(13, "sin permiso de lectura")
    return False


@require_GET
def cita(request: HttpRequest, consulta_id: int) -> HttpResponse:
    request.seccion = "citas"  # type: ignore[attr-defined]
    fila = _cita_o_404(consulta_id)
    contexto = {
        "ruta": f"citas / {fila.busqueda}",
        "f": fila,
        "justificante": _justificante(fila),
        "motivos": list(datos_citas.MOTIVOS_ANULACION.items()),
        "motivo_texto": datos_citas.MOTIVOS_ANULACION.get(fila.motivo_anulacion or "", ""),
        "asistencias": list(datos_citas.ASISTENCIAS.items()),
        "asistencia_texto": datos_citas.ASISTENCIAS.get(fila.asistencia or "", ""),
        "puede_asistencia": fila.estado == "RESERVADA" and fila.cita is not None
                            and fila.cita.fecha <= lecturas.ahora_madrid().date(),
        "confirmar_con": fila.cliente or fila.busqueda,
    }
    return render(request, "panel/cita.html", contexto)


@never_cache
@require_GET
def justificante(request: HttpRequest, consulta_id: int, formato: str) -> HttpResponse:
    """PNG tal cual o PDF generado al pedirlo (en memoria). Datos personales: no-store."""
    if formato not in ("png", "pdf"):
        raise Http404("formato no disponible")
    png = _png(_cita_o_404(consulta_id))
    if png is None:
        raise Http404("esta cita no tiene justificante")
    if formato == "png":
        return HttpResponse(png, content_type="image/png")
    from PIL import Image  # solo en la imagen del CMS

    salida = io.BytesIO()
    with Image.open(io.BytesIO(png)) as imagen:
        imagen.convert("RGB").save(salida, "PDF", resolution=96.0)
    salida.seek(0)
    return FileResponse(salida, content_type="application/pdf", as_attachment=True,
                        filename=f"justificante-{consulta_id}.pdf")


def _accion(request: HttpRequest, consulta_id: int, hacer, ok: str) -> HttpResponse:  # type: ignore[no-untyped-def]
    try:
        hacer()
    except ErrorUsuario as exc:
        messages.error(request, _mayuscula(str(exc)) + ".")
    else:
        messages.success(request, ok)
    return _ver_otra(reverse("panel:cita", args=[consulta_id]))


@require_POST
def anular(request: HttpRequest, consulta_id: int) -> HttpResponse:
    fila = _cita_o_404(consulta_id)
    if not fila.se_puede_anular:
        messages.error(request, "Esta cita no se puede anular.")
        return _ver_otra(reverse("panel:cita", args=[consulta_id]))
    if request.POST.get("confirmacion", "").strip() != (fila.cliente or fila.busqueda):
        messages.error(request, "Para registrar la anulación, escribe el alias tal cual: no se ha cambiado nada.")
        return _ver_otra(reverse("panel:cita", args=[consulta_id]))
    assert fila.cita_id is not None
    cita_id = fila.cita_id
    return _accion(request, consulta_id, lambda: servicios.anular_cita(cita_id, request.POST.get("motivo", "")),
                   f"Cita anulada. La búsqueda {fila.busqueda} queda ANULADA: pásala a pausada o bórrala.")


@require_POST
def asistencia(request: HttpRequest, consulta_id: int) -> HttpResponse:
    fila = _cita_o_404(consulta_id)
    if fila.cita_id is None:
        raise Http404("sin cita")
    valor = request.POST.get("asistencia") or None
    cita_id = fila.cita_id
    return _accion(request, consulta_id, lambda: servicios.marcar_asistencia(cita_id, valor), "Asistencia guardada.")


@require_POST
def cerrar(request: HttpRequest, consulta_id: int) -> HttpResponse:
    _cita_o_404(consulta_id)
    with conectar() as conn:
        plazo = lecturas.plazo_reserva_s(conn)
    return _accion(request, consulta_id, lambda: servicios.cerrar_reserva(consulta_id, plazo),
                   "Reserva cerrada en la base (no cambia nada en ICP).")


@require_POST
def reabrir(request: HttpRequest, nombre: str) -> HttpResponse:
    """Una búsqueda ANULADA pasa a pausada (nunca a activa)."""
    try:
        servicios.pasar_a_pausada(nombre)
    except ErrorUsuario as exc:
        messages.error(request, _mayuscula(str(exc)) + ".")
    else:
        messages.success(request, f"{nombre}: pausada. Actívala cuando quieras volver a buscar.")
    return _ver_otra(_volver(request, reverse("panel:busquedas")))


@require_http_methods(["GET", "POST"])
def borrar(request: HttpRequest, nombre: str) -> HttpResponse:
    """«Borrar» = archivar (decisión del 03/12/2026), escribiendo el nombre de la búsqueda."""
    request.seccion = "busquedas"  # type: ignore[attr-defined]
    with conectar() as conn:
        fila = conn.execute(
            "SELECT activa, archivada IS NOT NULL FROM busqueda WHERE nombre = %s", (nombre,)
        ).fetchone()
    if fila is None or fila[1]:
        raise Http404("no existe esa búsqueda")
    error = None
    if request.method == "POST":
        if request.POST.get("confirmacion", "").strip() != nombre:
            error = "Escribe el nombre de la búsqueda tal cual: no se ha borrado nada."
        else:
            try:
                servicios.archivar(nombre)
            except ErrorUsuario as exc:
                error = _mayuscula(str(exc)) + "."
            else:
                messages.success(request, f"Búsqueda {nombre} borrada (archivada; su historial se conserva).")
                return _ver_otra(reverse("panel:busquedas"))
    contexto = {"ruta": f"búsquedas / {nombre} / borrar", "nombre": nombre, "activa": fila[0], "error": error}
    return render(request, "panel/busqueda_borrar.html", contexto, status=422 if error else 200)
