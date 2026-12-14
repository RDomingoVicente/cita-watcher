"""Catálogo de trámites (fase 2e-3, docs/cms-maquetas.md §6.6 adaptada al modelo de la 2e;
decisiones del usuario del 09/12/2026).

- /tramites: trámites con alias (códigos, provincias, búsquedas) y coherencia de los perfiles.
- /tramites/<alias>: cobertura por provincia y cambio de códigos; desde la 2f-2, su
  plantilla y sus perfiles por provincia (panel/vistas_perfiles.py los guarda).
- /tramites/nuevo: alta de un trámite.
- /tramites/importar: tramites.json con vista previa; «Aplicar» guarda el mismo contenido
  revisado (su huella queda en la sesión) y nunca borra.
- /provincias y /provincias/<nombre>: provincias, su desplegable y si las recorre el crawler.

Escrituras solo con cita_watcher.datos.catalogo (panel/servicios.py). Datos públicos de ICP.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re

from django.contrib import messages
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseRedirect, QueryDict
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from cita_watcher.datos import catalogo
from cita_watcher.datos import perfiles as datos_perfiles
from cita_watcher.errores import ErrorUsuario
from cita_watcher.perfiles import ETIQUETAS_GRUPO
from panel import lecturas_catalogo as lc
from panel import servicios
from panel.lecturas_perfiles import NOMBRES_DOCUMENTO
from panel.vistas_perfiles import opciones_campos
from panel.bd import conectar
from panel.filtros import opciones_filtro

log = logging.getLogger(__name__)

MAX_FICHERO = 2 * 1024 * 1024  # tramites.json ocupa ~120 KB con 44 provincias
CLAVE_HUELLA = "catalogo_huella"  # sesión: huella del contenido de la última vista previa
MAX_FILAS_PREVIA = 300  # por tipo de cambio; el resto, solo contado
ORDEN_CANDIDATO = (datos_perfiles.CREAR, datos_perfiles.YA_TIENE, datos_perfiles.ID_OCUPADO,
                   datos_perfiles.NO_VIGILABLE, datos_perfiles.NO_LO_TIENE)


def _ver_otra(url: str) -> HttpResponseRedirect:
    respuesta = HttpResponseRedirect(url)
    respuesta.status_code = 303
    return respuesta


def _mayuscula(texto: str) -> str:
    return texto[:1].upper() + texto[1:]


def _codigos(texto: str) -> list[str]:
    """«4031, 4096» o «4031 4096», en ese orden de preferencia."""
    return [c for c in re.split(r"[\s,;]+", texto.strip()) if c]


# --- Trámites ---------------------------------------------------------------------------


@require_GET
def tramites(request: HttpRequest) -> HttpResponse:
    request.seccion = "tramites"  # type: ignore[attr-defined]
    with conectar() as conn:
        p = lc.pantalla_tramites(conn)
    avisos = sum(1 for c in p.coherencia if c.estado != "ok")
    return render(request, "panel/tramites.html", {"ruta": "trámites", "p": p, "avisos": avisos})


@never_cache
@require_http_methods(["GET", "POST"])
def tramite(request: HttpRequest, alias: str) -> HttpResponse:
    request.seccion = "tramites"  # type: ignore[attr-defined]
    error: str | None = None
    estado = 200
    escrito: str | None = None
    if request.method == "POST":
        escrito = request.POST.get("codigos", "")[:200]
        try:
            servicios.fijar_codigos(alias, _codigos(escrito))
        except ErrorUsuario as exc:
            error, estado = _mayuscula(str(exc)) + ".", 422
        else:
            log.info("catálogo: códigos del trámite %s cambiados desde el CMS", alias)
            messages.success(request, f"Códigos de {alias} guardados. La cobertura de abajo ya los usa.")
            return _ver_otra(reverse("panel:tramite", args=[alias]))
    with conectar() as conn:
        c = lc.cobertura(conn, alias)
        if c is None:
            raise Http404("no existe ese trámite")
        # 2f-2: plantilla del trámite y sus perfiles por provincia (alta en lote).
        plantilla = catalogo.plantilla(conn, alias)
        candidatos = datos_perfiles.candidatos(conn, alias)
    contexto = {
        "ruta": f"trámites / {alias}",
        "c": c,
        "error": error,
        "codigos": escrito if escrito is not None else ", ".join(c.tramite.codigos),
        "documentos": NOMBRES_DOCUMENTO.items(),
        "documento": plantilla.documento,
        "campos": opciones_campos(plantilla.campos),
        # Primero las que se pueden crear; después, las que ya tienen perfil y el resto.
        "candidatos": sorted(candidatos, key=lambda k: (ORDEN_CANDIDATO.index(k.estado), k.provincia)),
        "por_crear": sum(1 for k in candidatos if k.estado == datos_perfiles.CREAR),
    }
    return render(request, "panel/tramite.html", contexto, status=estado)


@never_cache
@require_http_methods(["GET", "POST"])
def tramite_nuevo(request: HttpRequest) -> HttpResponse:
    request.seccion = "tramites"  # type: ignore[attr-defined]
    valores = {"alias": "", "nombre": "", "grupo": "policia", "codigos": ""}
    error: str | None = None
    estado = 200
    if request.method == "POST":
        valores = {
            "alias": request.POST.get("alias", "").strip().lower()[:40],
            "nombre": request.POST.get("nombre", "").strip()[:100],
            "grupo": request.POST.get("grupo", ""),
            "codigos": request.POST.get("codigos", "")[:200],
        }
        try:
            servicios.alta_tramite(valores["alias"], valores["nombre"], valores["grupo"], _codigos(valores["codigos"]))
        except ErrorUsuario as exc:
            error, estado = _mayuscula(str(exc)) + ".", 422
        else:
            log.info("catálogo: trámite %s dado de alta desde el CMS", valores["alias"])
            messages.success(request, f"Trámite {valores['alias']} dado de alta. Revisa en qué provincias está.")
            return _ver_otra(reverse("panel:tramite", args=[valores["alias"]]))
    contexto = {"ruta": "trámites / nuevo", "v": valores, "error": error, "grupos": ETIQUETAS_GRUPO.items()}
    return render(request, "panel/tramite_nuevo.html", contexto, status=estado)


# --- Importación ------------------------------------------------------------------------


def _huella(contenido: str) -> str:
    return hashlib.sha256(contenido.encode("utf-8")).hexdigest()


def _filas_previa(previa: catalogo.Previa) -> dict[str, object]:
    def tipo(t: str) -> dict[str, object]:
        filas = previa.de_tipo(t)
        return {"filas": filas[:MAX_FILAS_PREVIA], "mas": max(0, len(filas) - MAX_FILAS_PREVIA), "n": len(filas)}

    return {"nuevos": tipo(catalogo.NUEVO), "cambiados": tipo(catalogo.CAMBIADO),
            "ausentes": tipo(catalogo.AUSENTE), "sin_cambios": previa.cuenta(catalogo.SIN_CAMBIOS)}


def _leer_fichero(request: HttpRequest) -> str:
    fichero = request.FILES.get("fichero")
    if fichero is None:
        raise ErrorUsuario("elige el fichero tramites.json")
    if fichero.size > MAX_FICHERO:
        raise ErrorUsuario(f"el fichero ocupa más de {MAX_FICHERO // (1024 * 1024)} MB")
    try:
        return fichero.read().decode("utf-8")
    except UnicodeDecodeError:
        raise ErrorUsuario("el fichero no está en UTF-8") from None


@never_cache
@require_http_methods(["GET", "POST"])
def importar(request: HttpRequest) -> HttpResponse:
    request.seccion = "tramites"  # type: ignore[attr-defined]
    contexto: dict[str, object] = {"ruta": "trámites / importar", "max_mb": MAX_FICHERO // (1024 * 1024)}
    estado = 200
    paso = request.POST.get("paso") if request.method == "POST" else None
    if paso == "aplicar":
        contenido = request.POST.get("contenido", "")
        if not contenido or request.session.get(CLAVE_HUELLA) != _huella(contenido):
            contexto["error"] = "La vista previa ya no vale (otra pestaña o la sesión ha cambiado): sube el fichero otra vez."
            return render(request, "panel/catalogo_importar.html", contexto, status=409)
        try:
            p = servicios.importar_catalogo(contenido)
        except ErrorUsuario as exc:
            contexto["error"] = _mayuscula(str(exc)) + "."
            return render(request, "panel/catalogo_importar.html", contexto, status=422)
        request.session.pop(CLAVE_HUELLA, None)
        log.info("catálogo importado desde el CMS: %d provincias nuevas, %d trámites nuevos, %d cambiados, %d ausentes",
                 len(p.provincias_nuevas), p.cuenta(catalogo.NUEVO), p.cuenta(catalogo.CAMBIADO), p.cuenta(catalogo.AUSENTE))
        messages.success(
            request,
            f"Catálogo importado: {len(p.provincias_nuevas)} provincias nuevas, {p.cuenta(catalogo.NUEVO)} trámites "
            f"nuevos, {p.cuenta(catalogo.CAMBIADO)} cambiados y {p.cuenta(catalogo.AUSENTE)} que ya no aparecen"
            + (f"; {len(p.saltadas)} provincias saltadas (la base tenía una captura más reciente)." if p.saltadas else "."),
        )
        return _ver_otra(reverse("panel:provincias"))
    if paso == "previa":
        try:
            texto = _leer_fichero(request)
            with conectar() as conn:
                previa = lc.previa(conn, texto)
        except ErrorUsuario as exc:
            contexto["error"] = _mayuscula(str(exc)) + "."
            estado = 422
        else:
            # Lo que viaja con «Aplicar»: el mismo contenido, en una línea (sin saltos que el
            # navegador pueda cambiar), y su huella en la sesión.
            contenido = json.dumps(json.loads(texto), ensure_ascii=False, separators=(",", ":"), sort_keys=True)
            request.session[CLAVE_HUELLA] = _huella(contenido)
            contexto |= {"previa": previa, "contenido": contenido, "huella": _huella(contenido)[:12],
                         "nombre_fichero": request.FILES["fichero"].name[:100], **_filas_previa(previa)}
    return render(request, "panel/catalogo_importar.html", contexto, status=estado)


# --- Provincias -------------------------------------------------------------------------


@require_GET
def provincias(request: HttpRequest) -> HttpResponse:
    request.seccion = "tramites"  # type: ignore[attr-defined]
    with conectar() as conn:
        filas, rechazo = lc.provincias(conn)
    claves = [c for c, _ in lc.FILTROS_PROVINCIA]
    filtro = request.GET.get("filtro") if request.GET.get("filtro") in claves else "todas"
    por_fila = [(f, lc.filtros_de(f)) for f in filas]
    cuentas = {c: sum(1 for _, fs in por_fila if c in fs) for c in claves}
    # Enlaces solo con su propio parámetro: nada de la URL que no se conozca (un NIE puesto
    # a mano) vuelve a la página.
    contexto = {
        "ruta": "trámites / provincias",
        "filas": [{"f": f, "acceso": lc.acceso(f.base_path)} for f, fs in por_fila if filtro in fs],
        "total": len(filas),
        "filtro": filtro,
        "filtros": opciones_filtro(QueryDict(), "filtro", lc.FILTROS_PROVINCIA, cuentas, filtro),
        "rechazo": rechazo,
    }
    return render(request, "panel/provincias.html", contexto)


@require_GET
def provincia(request: HttpRequest, nombre: str) -> HttpResponse:
    request.seccion = "tramites"  # type: ignore[attr-defined]
    with conectar() as conn:
        f = catalogo.provincia(conn, nombre)
        if f is None:
            raise Http404("no existe esa provincia")
        filas = lc.desplegable(conn, nombre)
    claves = [c for c, _ in lc.FILTROS_GRUPO]
    grupo = request.GET.get("grupo") if request.GET.get("grupo") in claves else "todos"
    cuentas = {c: sum(1 for d in filas if c in ("todos", d.grupo)) for c in claves}
    contexto = {
        "ruta": f"trámites / provincias / {nombre}",
        "f": f,
        "acceso": lc.acceso(f.base_path),
        "filas": [d for d in filas if grupo in ("todos", d.grupo)],
        "total": len(filas),
        "filtros": opciones_filtro(QueryDict(), "grupo", lc.FILTROS_GRUPO, cuentas, grupo),
    }
    return render(request, "panel/provincia.html", contexto)


@require_POST
def provincia_objetivo(request: HttpRequest, nombre: str) -> HttpResponse:
    request.seccion = "tramites"  # type: ignore[attr-defined]
    valor = request.POST.get("objetivo")
    if valor not in ("si", "no"):
        messages.error(request, "Valor no válido: no se ha cambiado nada.")
        return _ver_otra(reverse("panel:provincia", args=[nombre]))
    try:
        servicios.fijar_objetivo(nombre, valor == "si")
    except ErrorUsuario:
        raise Http404("no existe esa provincia") from None
    log.info("catálogo: provincia %s %s objetivo del crawler (CMS)", nombre, "pasa a ser" if valor == "si" else "deja de ser")
    messages.success(request, f"{nombre}: el crawler {'la recorrerá' if valor == 'si' else 'ya no la recorrerá'} "
                              "en sus tandas.")
    return _ver_otra(reverse("panel:provincia", args=[nombre]))
