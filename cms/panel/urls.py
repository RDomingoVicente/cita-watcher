from django.urls import path

from panel import vistas

app_name = "panel"
urlpatterns = [
    path("", vistas.busquedas, name="busquedas"),
    path("busquedas/nueva", vistas.nueva, name="nueva"),
    path("busquedas/<slug:nombre>/consultas", vistas.consultas, name="consultas"),
    path("busquedas/<slug:nombre>/activar", vistas.activar, name="activar"),
    path("busquedas/<slug:nombre>/pausar", vistas.pausar, name="pausar"),
]
