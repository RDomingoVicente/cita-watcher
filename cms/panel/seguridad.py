"""Cabeceras de seguridad de todas las respuestas.

- CSP `default-src 'self'` (docs/cms-maquetas.md §2): ninguna fuente, script ni estilo
  externo y ningún estilo en línea; los formularios solo se envían al propio CMS.
- Las páginas no se guardan en caché (pueden enseñar datos de la base); los estáticos sí.
"""

from __future__ import annotations

from collections.abc import Callable

from django.http import HttpRequest, HttpResponse

CSP = "default-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'; object-src 'none'"


class CabecerasSeguridad:
    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        respuesta = self.get_response(request)
        respuesta.headers.setdefault("Content-Security-Policy", CSP)
        respuesta.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        if not request.path.startswith("/estatico/"):
            respuesta.headers["Cache-Control"] = "no-store"
        return respuesta
