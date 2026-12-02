"""Páginas de error propias: sin la excepción, la petición ni nada de la base.

La de 500 no usa el marco (sus chips leen la base, que puede ser la causa del error).
"""

from __future__ import annotations

from django.http import HttpRequest, HttpResponse
from django.template.loader import render_to_string


def no_encontrado(request: HttpRequest, exception: Exception | None = None) -> HttpResponse:
    return HttpResponse(render_to_string("panel/error.html", {"codigo": 404, "texto": "No existe esa página."}),
                        status=404)


def error_servidor(request: HttpRequest) -> HttpResponse:
    return HttpResponse(
        render_to_string("panel/error.html", {"codigo": 500, "texto": "Error interno. El detalle queda en el log del CMS."}),
        status=500,
    )
