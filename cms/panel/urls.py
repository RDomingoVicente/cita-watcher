from django.urls import path

from panel import vistas

app_name = "panel"
urlpatterns = [
    path("", vistas.busquedas, name="busquedas"),
    path("busquedas/nueva", vistas.nueva, name="nueva"),
    path("busquedas/<slug:nombre>/consultas", vistas.consultas, name="consultas"),
    path("busquedas/<slug:nombre>/activar", vistas.activar, name="activar"),
    path("busquedas/<slug:nombre>/pausar", vistas.pausar, name="pausar"),
    path("busquedas/<slug:nombre>/horario", vistas.horario, name="horario"),
    path("busquedas/<slug:nombre>/horario/cancelar", vistas.cancelar_programado, name="cancelar_programado"),
    path("clientes", vistas.clientes, name="clientes"),
    path("clientes/nuevo", vistas.cliente_nuevo, name="cliente_nuevo"),
    path("clientes/<slug:alias>", vistas.cliente, name="cliente"),
    path("clientes/<slug:alias>/datos", vistas.cliente_datos, name="cliente_datos"),
    path("clientes/<slug:alias>/editar", vistas.cliente_editar, name="cliente_editar"),
    path("clientes/<slug:alias>/baja", vistas.cliente_baja, name="cliente_baja"),
]
