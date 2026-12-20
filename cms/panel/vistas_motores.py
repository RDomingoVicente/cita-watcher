"""Motores (fase 4b de la etapa 4): una ficha por motor, solo lectura. El alta sigue en la
CLI (`motor alta`, en el NAS); el cambio de motor de una búsqueda está en Búsquedas."""

from __future__ import annotations

from django.http import HttpRequest, HttpResponse
from django.shortcuts import render
from django.views.decorators.http import require_GET

import cita_watcher
from panel import lecturas_motores as lm
from panel.bd import conectar


@require_GET
def motores(request: HttpRequest) -> HttpResponse:
    request.seccion = "motores"  # type: ignore[attr-defined]
    with conectar() as conn:
        fichas = lm.fichas(conn)
    return render(request, "panel/motores.html", {
        "ruta": "motores", "fichas": fichas, "version_cms": cita_watcher.__version__,
    })
