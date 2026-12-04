"""Parámetros (fase 2d-2, docs/cms-maquetas.md §6.9; decisiones del usuario, 03/12/2026).

- /parametros: franjas de frecuencia y por defecto en borrador (subir, bajar, quitar,
  añadir), «Validar» (qué cambia y la semana resultante) y «Aplicar». Debajo, el resto de
  parámetros, solo lectura.
- /parametros/<nombre>: historial de un parámetro.

Solo se escriben frecuencia.franjas y frecuencia.por_defecto, con
datos.parametros.fijar_varios (solo=EDITABLES_CMS, y la vigencia de partida para no pisar un
cambio hecho entre medias por la CLI u otra pestaña).
"""

from __future__ import annotations

from django.contrib import messages
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods

from cita_watcher.datos import parametros
from cita_watcher.errores import ErrorUsuario
from panel import lecturas_parametros as lp
from panel import servicios
from panel.bd import conectar


def _ver_otra(url: str) -> HttpResponseRedirect:
    respuesta = HttpResponseRedirect(url)
    respuesta.status_code = 303
    return respuesta


def _mayuscula(texto: str) -> str:
    return texto[:1].upper() + texto[1:]


@never_cache
@require_http_methods(["GET", "POST"])
def parametros_vista(request: HttpRequest) -> HttpResponse:
    request.seccion = "parametros"  # type: ignore[attr-defined]
    with conectar() as conn:
        p = lp.pantalla(conn)
    paso = "editar"
    general: str | None = None
    estado = 200
    base = p.base
    if request.method == "POST":
        post = request.POST
        borrador = lp.borrador_del_post(post, p.vigentes)
        base = lp.base_del_post(post)
        accion = post.get("accion", "")
        if accion in ("validar", "aplicar"):
            general = lp.validar(borrador, p.vigentes)
            if borrador.hay_errores or general:
                estado = 422
            elif accion == "validar":
                paso = "revisar"
            else:
                try:
                    instante = servicios.fijar_franjas(borrador.valores(), base)
                except ErrorUsuario as exc:
                    general, estado = _mayuscula(str(exc)) + ".", 409
                else:
                    messages.success(request, "Franjas aplicadas: vigilar las usa desde ahora."
                                     if instante else "No había cambios: nada que aplicar.")
                    return _ver_otra(reverse("panel:parametros"))
        elif accion != "editar":  # «Seguir editando» solo vuelve al formulario
            lp.mover(borrador, accion)
    else:
        borrador = lp.borrador_vigente(p.vigentes)
    # Semana y ritmo del borrador si se puede leer; si no, de lo vigente.
    valores = None
    if not borrador.hay_errores and all(f.min_s and f.max_s and f.nombre and f.dias and f.desde and f.hasta
                                        for f in borrador.filas) and borrador.defecto.min_s and borrador.defecto.max_s:
        valores = borrador.valores()
    semana = lp.semana(valores) if valores else None
    del_borrador = semana is not None
    if semana is None:
        valores = p.vigentes
        semana = lp.semana(p.vigentes)
    contexto = {
        "ruta": "parámetros",
        "p": p,
        "b": borrador,
        "paso": paso,
        "general": general,
        "base_franjas": base[lp.FRANJAS].isoformat() if lp.FRANJAS in base else "",
        "base_defecto": base[lp.DEFECTO].isoformat() if lp.DEFECTO in base else "",
        "semana": semana[0] if semana else [],
        "leyenda": semana[1] if semana else [],
        "semana_del_borrador": del_borrador,
        "es_post": request.method == "POST",
        "ritmo": lp.ritmo(valores, p.activas, p.intervalo_minimo_s,
                           p.duracion.mediana_s if p.duracion else None) if semana else [],
        "dias_formulario": lp.DIAS,
        "cambios": lp.cambios(p.vigentes, borrador) if paso == "revisar" else None,
        "editables": parametros.EDITABLES_CMS,
    }
    return render(request, "panel/parametros.html", contexto, status=estado)


@require_GET
def parametro(request: HttpRequest, nombre: str) -> HttpResponse:
    request.seccion = "parametros"  # type: ignore[attr-defined]
    if nombre not in parametros.NOMBRES:
        raise Http404("no existe ese parámetro")
    with conectar() as conn:
        versiones = lp.historial(conn, nombre)
    contexto = {
        "ruta": f"parámetros / {nombre}",
        "nombre": nombre,
        "descripcion": lp.DESCRIPCION.get(nombre, ""),
        "versiones": versiones,
        "editable": nombre in parametros.EDITABLES_CMS,
        "es_franjas": nombre == lp.FRANJAS,
    }
    return render(request, "panel/parametro.html", contexto)
