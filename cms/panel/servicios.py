"""Escrituras del CMS: siempre con las funciones de cita_watcher.datos, como la CLI.

Así hay un solo sitio con las reglas (validación, busqueda_evento y el NOTIFY
cita_busquedas que escucha `vigilar`). El CMS no escribe SQL propio ni habla con ICP.
"""

from __future__ import annotations

import re
from datetime import datetime

from cita_watcher import config
from cita_watcher.datos import busquedas, catalogo, citas, horarios, parametros, titulares
from cita_watcher.datos import perfiles as datos_perfiles
from cita_watcher.datos import reconocimientos
from cita_watcher.errores import ErrorUsuario

from panel.bd import conectar

ORIGEN = "cms"  # busqueda_evento.origen
LONGITUD_NOMBRE = 40  # busqueda.nombre (0001)


def alta(nombre: str, perfil: str, alias: str, accion: str = busquedas.RESERVAR, motor: str | None = None) -> None:
    """`motor`: el que la vigilará (4b); None, NAS."""
    with conectar() as conn:
        busquedas.alta(conn, nombre, perfil, alias, origen=ORIGEN, accion=accion, motor=motor)


def cambiar_motor(nombre: str, motor: str) -> bool:
    """La pasa a otro motor (fase 4b, motor 0032; CMS 0012). False si ya era suyo. El que
    la tenía cierra su trabajador como en una pausa; el nuevo la vigila en su próxima vuelta."""
    with conectar() as conn:
        return busquedas.cambiar_motor(conn, nombre, motor, origen=ORIGEN)


def cambiar_accion(nombre: str, accion: str) -> bool:
    """Reservar o solo avisar ante una cita (fase 3d, motor 0029; CMS 0011). False si ya la tenía."""
    with conectar() as conn:
        return busquedas.cambiar_accion(conn, nombre, accion, origen=ORIGEN)


def activar(nombre: str) -> busquedas.Resultado:
    """Varias búsquedas activas a la vez: el motor limita las sesiones nuevas frente a F5
    entre todas ellas (sesion.nueva_min_s, 0015)."""
    with conectar() as conn:
        return busquedas.activar(conn, nombre, origen=ORIGEN)


def pausar(nombre: str) -> busquedas.Resultado:
    with conectar() as conn:
        return busquedas.desactivar(conn, nombre, origen=ORIGEN)


def establecer_horario(nombre: str, horario: horarios.Horario, efectivo: datetime | None) -> datetime:
    """Ventana nueva desde ahora o programada (fase 2b). Devuelve el instante efectivo."""
    with conectar() as conn:
        return horarios.establecer(conn, nombre, horario, efectivo)


def cancelar_programado(nombre: str) -> datetime:
    """Borra la ventana programada que no llegó a regir. Devuelve desde cuándo iba a regir."""
    with conectar() as conn:
        return horarios.cancelar_programado(conn, nombre)


def validar_cliente(campos: dict[str, str]) -> tuple[titulares.DatosTitular | None, dict[str, str]]:
    """Las reglas del alta de la CLI (fase 2c): un error por campo, sin repetir valores."""
    with conectar() as conn:
        return titulares.validar_alta(conn, config.clave_datos(), campos)


def alta_cliente(datos: titulares.DatosTitular) -> str:
    with conectar() as conn:
        return titulares.guardar(conn, config.clave_datos(), datos)


def validar_edicion_cliente(alias: str, campos: dict[str, str]) -> tuple[dict[str, object], dict[str, str]]:
    with conectar() as conn:
        return titulares.validar_edicion(conn, config.clave_datos(), alias, campos)


def editar_cliente(alias: str, cambios: dict[str, object]) -> list[str]:
    with conectar() as conn:
        return titulares.editar(conn, config.clave_datos(), alias, cambios, origen=ORIGEN)


def baja_cliente(alias: str) -> list[str]:
    """Borra el cliente y desactiva sus búsquedas (la confirmación la pide la vista)."""
    with conectar() as conn:
        return titulares.borrar(conn, alias, origen=ORIGEN)


def nombre_sugerido(perfil: str, alias: str) -> str:
    """«<perfil>-<cliente>», recortado a 40 caracteres sin guion al final.

    Hasta la 2e el perfil hace de trámite y ya lleva la provincia (burgos-huella-tie).
    """
    nombre = re.sub(r"[^a-z0-9-]+", "-", f"{perfil}-{alias}".lower()).strip("-")
    return nombre[:LONGITUD_NOMBRE].rstrip("-")


# --- Citas (fase 2d-1) ----------------------------------------------------------------------


def anular_cita(cita_id: int, motivo: str) -> str:
    with conectar() as conn:
        return citas.anular(conn, cita_id, motivo, origen=ORIGEN)


def marcar_asistencia(cita_id: int, asistencia: str | None) -> None:
    with conectar() as conn:
        citas.marcar_asistencia(conn, cita_id, asistencia)


def cerrar_reserva(consulta_id: int, plazo_s: float) -> None:
    with conectar() as conn:
        citas.cerrar_a_mano(conn, consulta_id, plazo_s)


def pasar_a_pausada(nombre: str) -> None:
    with conectar() as conn:
        busquedas.pasar_a_pausada(conn, nombre, origen=ORIGEN)


def archivar(nombre: str) -> None:
    with conectar() as conn:
        busquedas.archivar(conn, nombre, origen=ORIGEN)


def fijar_franjas(valores: dict, base: dict[str, datetime]) -> datetime | None:
    """Franjas y por defecto a la vez (fase 2d-2). Solo esos dos parámetros; si otro los
    cambió desde `base`, ErrorUsuario y nada se guarda. None si no había cambios."""
    with conectar() as conn:
        return parametros.fijar_varios(conn, valores, origen=ORIGEN, solo=parametros.EDITABLES_CMS, base=base)


# --- Catálogo de trámites (fase 2e-3) -------------------------------------------------------

# Rutas del CMS bajo /tramites/: un trámite con este alias no tendría página propia.
ALIAS_RESERVADOS = ("nuevo", "importar")


def importar_catalogo(texto: str) -> catalogo.Previa:
    """tramites.json, guardado (nunca borra). ErrorUsuario si el fichero no vale."""
    with conectar() as conn:
        return catalogo.importar(conn, catalogo.leer_json(texto), aplicar=True)


def alta_tramite(alias: str, nombre: str, grupo: str, codigos: list[str]) -> None:
    if alias in ALIAS_RESERVADOS:
        raise ErrorUsuario(f"el alias {alias} está reservado por el CMS")
    with conectar() as conn:
        catalogo.alta_tramite(conn, alias, nombre, grupo, codigos)


def fijar_codigos(alias: str, codigos: list[str]) -> None:
    with conectar() as conn:
        catalogo.fijar_codigos(conn, alias, codigos)


def fijar_objetivo(provincia: str, objetivo: bool) -> None:
    with conectar() as conn:
        catalogo.fijar_objetivo(conn, provincia, objetivo)


# --- Perfiles (fase 2f-2) -------------------------------------------------------------------


def alta_perfil(provincia: str, alias: str) -> str:
    """El perfil del trámite en esa provincia, desde el catálogo y la plantilla; nace sin
    reconocer. Devuelve su id."""
    with conectar() as conn:
        perfil = datos_perfiles.desde_catalogo(conn, provincia, alias)
        datos_perfiles.guardar(conn, perfil, origen=ORIGEN, solo_alta=True)
    return perfil.id


def alta_perfiles_lote(alias: str, provincias: list[str]) -> list[str]:
    """Todos o ninguno."""
    with conectar() as conn:
        return datos_perfiles.alta_lote(conn, alias, provincias, origen=ORIGEN)


def editar_perfil(perfil_id: str, documento: str, campos: list[str], texto_del_catalogo: bool) -> str:
    """«version» o «sin_cambios» (lo mismo que la vigente: no se toca)."""
    with conectar() as conn:
        return datos_perfiles.editar(conn, perfil_id, documento, campos, texto_del_catalogo, origen=ORIGEN)


def fijar_plantilla(alias: str, documento: str, campos: list[str]) -> None:
    with conectar() as conn:
        catalogo.fijar_plantilla(conn, alias, documento, campos)


# --- Reconocimientos (2f-3): el CMS los pide; los atiende vigilar (motor) -------------------

def pedir_reconocimiento(perfil_id: str, motor: str | None = None) -> int:
    """`motor`: el que lo hará (4b); None, NAS."""
    with conectar() as conn:
        return reconocimientos.pedir(conn, perfil_id, origen=ORIGEN, motor=motor)


def pedir_reconocimientos_provincia(provincia: str, motor: str | None = None) -> list[str]:
    """Todos los sin reconocer de la provincia (todos o ninguno)."""
    with conectar() as conn:
        return reconocimientos.pedir_provincia(conn, provincia, origen=ORIGEN, motor=motor)


def cancelar_reconocimiento(perfil_id: str) -> None:
    with conectar() as conn:
        reconocimientos.cancelar(conn, perfil_id, origen=ORIGEN)
