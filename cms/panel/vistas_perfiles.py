"""Perfiles en el CMS (fase 2f-2, plan aprobado el 14/12/2026; motor 0025 y 0026, CMS 0009).

- /perfiles: resumen por provincia y, con el desplegable, los perfiles de una provincia y
  los trámites que aún no tienen perfil allí.
- /perfiles/nuevo?provincia=…&tramite=…: el perfil que saldría del catálogo y la plantilla;
  «Crear» lo guarda (sin reconocer).
- /perfiles/<id>: ficha, historial y edición (documento, campos y el texto del catálogo):
  versión nueva, sin reconocer.
- /tramites/<alias>/plantilla y /tramites/<alias>/perfiles: plantilla del trámite y alta en
  lote con vista previa (todo o nada).
- Reconocimientos (2f-3, plan aprobado el 15/12/2026): /perfiles/<id>/reconocer y
  /perfiles/<id>/cancelar ponen en cola o cancelan la petición; /perfiles/reconocer, todos
  los sin reconocer de una provincia. Los atiende `vigilar` en el NAS.

Escrituras solo con cita_watcher.datos (panel/servicios.py). El CMS no toca ICP.
Datos públicos de ICP.
"""

from __future__ import annotations

import logging

from django.contrib import messages
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.utils.http import urlencode
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from cita_watcher.datos import catalogo
from cita_watcher.datos import perfiles as datos_perfiles
from cita_watcher.datos import reconocimientos
from cita_watcher.errores import ErrorUsuario
from panel import lecturas_perfiles as lp
from panel import servicios
from panel.bd import conectar

log = logging.getLogger(__name__)

MAX_LOTE = 60  # provincias en un alta en lote (hay 52)


def _ver_otra(url: str) -> HttpResponseRedirect:
    respuesta = HttpResponseRedirect(url)
    respuesta.status_code = 303
    return respuesta


def _mayuscula(texto: str) -> str:
    return texto[:1].upper() + texto[1:]


def _url_perfiles(provincia: str | None = None) -> str:
    url = reverse("panel:perfiles")
    return f"{url}?{urlencode({'provincia': provincia})}" if provincia else url


def opciones_campos(elegidos: tuple[str, ...] | list[str]) -> list[dict[str, object]]:
    """Las casillas de los campos de acEntrada: nie y nombre, siempre (fijas)."""
    return [
        {"valor": c, "texto": lp.NOMBRES_CAMPO[c], "marcado": c in elegidos, "fijo": c in ("nie", "nombre")}
        for c in catalogo.ORDEN_CAMPOS
    ]


def leer_campos(request: HttpRequest) -> tuple[str, list[str]]:
    """Documento y campos del formulario: nie y nombre van siempre (las casillas fijas no
    se envían). Lo que no es de la lista lo rechaza datos (validar_documento_campos)."""
    documento = request.POST.get("documento", "")[:20]
    campos = [c[:30] for c in request.POST.getlist("campos")[:10]]
    return documento, ["nie", "nombre", *(c for c in campos if c not in ("nie", "nombre"))]


# --- /perfiles ----------------------------------------------------------------------------


@require_GET
def perfiles(request: HttpRequest) -> HttpResponse:
    request.seccion = "catalogo"  # type: ignore[attr-defined]
    with conectar() as conn:
        elegibles = lp.provincias_elegibles(conn)
        # Solo una provincia de la lista: lo que se escriba a mano en la URL no vuelve a la página.
        provincia = request.GET.get("provincia") if request.GET.get("provincia") in elegibles else None
        contexto: dict[str, object] = {
            "ruta": "catálogo / perfiles" + (f" / {provincia}" if provincia else ""),
            "provincias": elegibles,
            "provincia": provincia,
        }
        if provincia:
            contexto["filas"] = lp.filas(conn, provincia)
            contexto["sin_perfil"] = lp.sin_perfil(conn, provincia)
            contexto["por_reconocer"] = reconocimientos.por_pedir(conn, provincia)
        else:
            resumen = lp.resumen(conn)
            contexto["resumen"] = resumen
            con_perfiles = {r.provincia for r in resumen}
            contexto["sin_perfiles"] = [p for p in elegibles if p not in con_perfiles]
            contexto["invalidos"] = datos_perfiles.sin_version(conn)
    contexto["niveles"] = [(clave, texto, clase) for clave, (texto, clase) in lp.VERIFICACION.items()]
    return render(request, "panel/perfiles.html", contexto)


# --- /perfiles/nuevo ------------------------------------------------------------------------


@never_cache
@require_http_methods(["GET", "POST"])
def perfil_nuevo(request: HttpRequest) -> HttpResponse:
    request.seccion = "catalogo"  # type: ignore[attr-defined]
    datos = request.POST if request.method == "POST" else request.GET
    provincia, alias = datos.get("provincia", "")[:60], datos.get("tramite", "")[:40]
    if request.method == "POST":
        try:
            perfil_id = servicios.alta_perfil(provincia, alias)
        except ErrorUsuario as exc:
            error, estado = _mayuscula(str(exc)) + ".", 422
        else:
            log.info("perfil %s dado de alta desde el CMS (sin reconocer)", perfil_id)
            messages.success(request, f"Perfil {perfil_id} creado, sin reconocer: reconócelo antes de activar sus búsquedas.")
            return _ver_otra(reverse("panel:perfil", args=[perfil_id]))
    else:
        error, estado = None, 200
    propuesto = None
    with conectar() as conn:
        elegibles = lp.provincias_elegibles(conn)
        try:
            propuesto = datos_perfiles.desde_catalogo(conn, provincia, alias)
        except ErrorUsuario as exc:
            error = error or _mayuscula(str(exc)) + "."
    contexto = {
        "ruta": "catálogo / perfiles / nuevo",
        # Solo valores reconocidos vuelven a la página (enlaces y campos ocultos).
        "provincia": provincia if provincia in elegibles else None,
        "propuesto": propuesto,
        "alias": alias if propuesto else None,
        "campos": opciones_campos(propuesto.campos) if propuesto else [],
        "documento": lp.NOMBRES_DOCUMENTO.get(propuesto.documento) if propuesto else None,
        "error": error,
    }
    return render(request, "panel/perfil_nuevo.html", contexto, status=estado)


# --- /perfiles/<id> -------------------------------------------------------------------------


@never_cache
@require_http_methods(["GET", "POST"])
def perfil(request: HttpRequest, perfil_id: str) -> HttpResponse:
    request.seccion = "catalogo"  # type: ignore[attr-defined]
    error: str | None = None
    estado = 200
    escrito: tuple[str, list[str], bool] | None = None
    if request.method == "POST":
        documento, campos = leer_campos(request)
        texto = request.POST.get("texto_catalogo") == "si"
        try:
            resultado = servicios.editar_perfil(perfil_id, documento, campos, texto)
        except ErrorUsuario as exc:
            if _no_existe(exc, perfil_id):
                raise Http404("no existe ese perfil") from None
            error, estado = _mayuscula(str(exc)) + ".", 422
            escrito = (documento, campos, texto)
        else:
            if resultado == "sin_cambios":
                messages.info(request, "Sin cambios: es igual que la versión vigente, que conserva su verificación.")
            else:
                log.info("perfil %s: versión nueva desde el CMS (sin reconocer)", perfil_id)
                messages.success(request, f"Versión nueva de {perfil_id}, sin reconocer.")
            return _ver_otra(reverse("panel:perfil", args=[perfil_id]))
    with conectar() as conn:
        f = lp.ficha(conn, perfil_id)
    if f is None:
        raise Http404("no existe ese perfil")
    p = f.fila.perfil
    documento, campos = (escrito[0], escrito[1]) if escrito else (p.documento, list(p.campos))
    contexto = {
        "ruta": f"catálogo / perfiles / {perfil_id}",
        "f": f,
        "p": p,
        "documento_actual": lp.NOMBRES_DOCUMENTO[p.documento],
        "campos_actuales": [lp.NOMBRES_CAMPO[c] for c in p.campos],
        "documentos": lp.NOMBRES_DOCUMENTO.items(),
        "documento": documento,
        "campos": opciones_campos(campos),
        "texto_catalogo": escrito[2] if escrito else False,
        "error": error,
        "historial": [(v, lp.verificacion(v.verificacion)) for v in f.historial],
        "reconocimientos": [(r, lp.estado_reconocimiento(r)) for r in f.reconocimientos],
    }
    return render(request, "panel/perfil.html", contexto, status=estado)


# --- Reconocimientos (2f-3) -----------------------------------------------------------------


def _no_existe(exc: ErrorUsuario, perfil_id: str) -> bool:
    return str(exc).startswith(("no existe el perfil", "id de perfil no válido", f"el perfil {perfil_id} no tiene versión"))


def _motor_elegido(request: HttpRequest) -> str | None:
    """El motor del formulario (4b); sin él, NAS. Uno que no existe lo rechaza la función de
    datos (no existe el motor)."""
    valor = request.POST.get("motor", "")[:40].strip().upper()
    return valor or None


@require_POST
def perfil_reconocer(request: HttpRequest, perfil_id: str) -> HttpResponse:
    motor = _motor_elegido(request)
    try:
        servicios.pedir_reconocimiento(perfil_id, motor)
    except ErrorUsuario as exc:
        if _no_existe(exc, perfil_id):
            raise Http404("no existe ese perfil") from None
        messages.error(request, f"No se ha pedido: {exc}.")
    else:
        log.info("perfil %s: reconocimiento pedido desde el CMS", perfil_id)
        messages.success(request, f"Reconocimiento de {perfil_id} en cola. Lo hace el motor {motor or 'NAS'} en "
                                  "cuanto pueda abrir un navegador nuevo (como mucho uno cada 10 minutos).")
    return _ver_otra(reverse("panel:perfil", args=[perfil_id]) + "#reconocimiento")


@require_POST
def perfil_cancelar(request: HttpRequest, perfil_id: str) -> HttpResponse:
    try:
        servicios.cancelar_reconocimiento(perfil_id)
    except ErrorUsuario as exc:
        if _no_existe(exc, perfil_id):
            raise Http404("no existe ese perfil") from None
        messages.error(request, f"No se ha cancelado: {exc}.")
    else:
        log.info("perfil %s: reconocimiento cancelado desde el CMS", perfil_id)
        messages.success(request, f"Reconocimiento de {perfil_id} cancelado.")
    return _ver_otra(reverse("panel:perfil", args=[perfil_id]) + "#reconocimiento")


@require_POST
def perfiles_reconocer(request: HttpRequest) -> HttpResponse:
    provincia = request.POST.get("provincia", "")[:60]
    with conectar() as conn:
        elegibles = lp.provincias_elegibles(conn)
    if provincia not in elegibles:
        messages.error(request, "Elige una provincia de la lista.")
        return _ver_otra(_url_perfiles())
    motor = _motor_elegido(request)
    try:
        ids = servicios.pedir_reconocimientos_provincia(provincia, motor)
    except ErrorUsuario as exc:
        messages.error(request, f"No se ha pedido ninguno: {exc}.")
    else:
        log.info("%s: %d reconocimientos pedidos desde el CMS", provincia, len(ids))
        messages.success(request, f"{len(ids)} reconocimiento{'s' if len(ids) != 1 else ''} en cola: "
                                  f"{', '.join(ids)}. El motor {motor or 'NAS'} los hace de uno en uno, cada 10 minutos como mínimo.")
    return _ver_otra(_url_perfiles(provincia))


# --- Desde un trámite: plantilla y alta en lote ---------------------------------------------


@require_POST
def tramite_plantilla(request: HttpRequest, alias: str) -> HttpResponse:
    request.seccion = "tramites"  # type: ignore[attr-defined]
    documento, campos = leer_campos(request)
    try:
        servicios.fijar_plantilla(alias, documento, campos)
    except ErrorUsuario as exc:
        if str(exc).startswith("no existe el trámite"):
            raise Http404("no existe ese trámite") from None
        messages.error(request, f"Plantilla sin cambiar: {exc}.")
    else:
        log.info("catálogo: plantilla del trámite %s cambiada desde el CMS", alias)
        messages.success(request, f"Plantilla de {alias} guardada. Vale para los perfiles que se creen a partir de ahora.")
    return _ver_otra(reverse("panel:tramite", args=[alias]) + "#plantilla")


@never_cache
@require_POST
def tramite_perfiles(request: HttpRequest, alias: str) -> HttpResponse:
    request.seccion = "tramites"  # type: ignore[attr-defined]
    provincias = [p[:60] for p in request.POST.getlist("provincias")[:MAX_LOTE]]
    if request.POST.get("paso") == "aplicar":
        try:
            ids = servicios.alta_perfiles_lote(alias, provincias)
        except ErrorUsuario as exc:
            if str(exc).startswith("no existe el trámite"):
                raise Http404("no existe ese trámite") from None
            messages.error(request, f"No se ha creado ningún perfil: {exc}.")
        else:
            log.info("catálogo: %d perfiles de %s dados de alta en lote desde el CMS", len(ids), alias)
            messages.success(request, f"{len(ids)} perfil{'es' if len(ids) != 1 else ''} de {alias} creado"
                                      f"{'s' if len(ids) != 1 else ''}, sin reconocer: {', '.join(ids)}.")
        return _ver_otra(reverse("panel:tramite", args=[alias]) + "#perfiles")
    # Vista previa: lo que se crearía en cada provincia elegida, sin guardar nada.
    with conectar() as conn:
        try:
            candidatos = {c.provincia: c for c in datos_perfiles.candidatos(conn, alias)}
            plantilla = catalogo.plantilla(conn, alias)
        except ErrorUsuario:
            raise Http404("no existe ese trámite") from None
    filas = [candidatos[p] for p in provincias if p in candidatos]
    validas = [c for c in filas if c.estado == datos_perfiles.CREAR]
    contexto = {
        "ruta": f"trámites / {alias} / perfiles",
        "alias": alias,
        "filas": filas,
        "validas": validas,
        "documento": lp.NOMBRES_DOCUMENTO[plantilla.documento],
        "campos": [lp.NOMBRES_CAMPO[c] for c in plantilla.campos],
        "desconocidas": len(provincias) - len(filas),
    }
    return render(request, "panel/tramite_perfiles.html", contexto, status=200 if validas else 422)
