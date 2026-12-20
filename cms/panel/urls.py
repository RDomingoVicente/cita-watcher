from django.urls import path

from panel import (
    vistas, vistas_actividad, vistas_catalogo, vistas_citas, vistas_logs, vistas_motores, vistas_parametros,
    vistas_perfiles,
)

app_name = "panel"
urlpatterns = [
    path("", vistas.busquedas, name="busquedas"),
    path("busquedas/nueva", vistas.nueva, name="nueva"),
    path("busquedas/<slug:nombre>/consultas", vistas.consultas, name="consultas"),
    path("busquedas/<slug:nombre>/activar", vistas.activar, name="activar"),
    path("busquedas/<slug:nombre>/pausar", vistas.pausar, name="pausar"),
    path("busquedas/<slug:nombre>/accion", vistas.accion, name="accion"),
    path("busquedas/<slug:nombre>/motor", vistas.motor, name="motor"),  # 4b
    path("busquedas/<slug:nombre>/horario", vistas.horario, name="horario"),
    path("busquedas/<slug:nombre>/horario/cancelar", vistas.cancelar_programado, name="cancelar_programado"),
    path("clientes", vistas.clientes, name="clientes"),
    path("clientes/nuevo", vistas.cliente_nuevo, name="cliente_nuevo"),
    path("clientes/<slug:alias>", vistas.cliente, name="cliente"),
    path("clientes/<slug:alias>/datos", vistas.cliente_datos, name="cliente_datos"),
    path("clientes/<slug:alias>/editar", vistas.cliente_editar, name="cliente_editar"),
    path("clientes/<slug:alias>/baja", vistas.cliente_baja, name="cliente_baja"),
    # Fase 2d-1: citas e intentos de reserva.
    path("citas", vistas_citas.citas, name="citas"),
    path("citas/<int:consulta_id>", vistas_citas.cita, name="cita"),
    path("citas/<int:consulta_id>/justificante.<str:formato>", vistas_citas.justificante, name="cita_justificante"),
    path("citas/<int:consulta_id>/anular", vistas_citas.anular, name="cita_anular"),
    path("citas/<int:consulta_id>/asistencia", vistas_citas.asistencia, name="cita_asistencia"),
    path("citas/<int:consulta_id>/cerrar", vistas_citas.cerrar, name="cita_cerrar"),
    path("busquedas/<slug:nombre>/reabrir", vistas_citas.reabrir, name="reabrir"),
    path("busquedas/<slug:nombre>/borrar", vistas_citas.borrar, name="borrar"),
    # Fase 2d-2: parámetros.
    path("parametros", vistas_parametros.parametros_vista, name="parametros"),
    path("parametros/<str:nombre>", vistas_parametros.parametro, name="parametro"),
    # Fase 2d-3: actividad del sistema.
    path("actividad", vistas_actividad.actividad, name="actividad"),
    path("actividad/logs", vistas_logs.logs, name="actividad_logs"),
    path("actividad/logs/directo", vistas_logs.directo, name="actividad_logs_directo"),
    path("actividad/logs/descargar", vistas_logs.descargar, name="actividad_logs_descargar"),
    # Fase 4b: motores (solo lectura).
    path("motores", vistas_motores.motores, name="motores"),
    # Fase 2e-3: catálogo de trámites. «nuevo» e «importar», antes que el alias (reservados).
    path("tramites", vistas_catalogo.tramites, name="tramites"),
    path("tramites/nuevo", vistas_catalogo.tramite_nuevo, name="tramite_nuevo"),
    path("tramites/importar", vistas_catalogo.importar, name="catalogo_importar"),
    path("tramites/<slug:alias>", vistas_catalogo.tramite, name="tramite"),
    # Fase 2f-2: plantilla del trámite y sus perfiles en lote.
    path("tramites/<slug:alias>/plantilla", vistas_perfiles.tramite_plantilla, name="tramite_plantilla"),
    path("tramites/<slug:alias>/perfiles", vistas_perfiles.tramite_perfiles, name="tramite_perfiles"),
    path("provincias", vistas_catalogo.provincias, name="provincias"),
    path("provincias/<str:nombre>", vistas_catalogo.provincia, name="provincia"),
    path("provincias/<str:nombre>/objetivo", vistas_catalogo.provincia_objetivo, name="provincia_objetivo"),
    # Fase 2f-2: perfiles. «nuevo», antes que el id (los que crea el CMS son
    # «<provincia>-<alias>»: siempre llevan guion).
    path("perfiles", vistas_perfiles.perfiles, name="perfiles"),
    path("perfiles/nuevo", vistas_perfiles.perfil_nuevo, name="perfil_nuevo"),
    path("perfiles/reconocer", vistas_perfiles.perfiles_reconocer, name="perfiles_reconocer"),  # 2f-3
    path("perfiles/<slug:perfil_id>", vistas_perfiles.perfil, name="perfil"),
    path("perfiles/<slug:perfil_id>/reconocer", vistas_perfiles.perfil_reconocer, name="perfil_reconocer"),
    path("perfiles/<slug:perfil_id>/cancelar", vistas_perfiles.perfil_cancelar, name="perfil_cancelar"),
]
