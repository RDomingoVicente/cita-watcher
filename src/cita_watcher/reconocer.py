"""Reconocer un perfil desde el motor (fase 2f-3, plan aprobado el 15/12/2026).

Lo llama `vigilar` cuando hay una petición pendiente (datos/reconocimientos.py, 0027) y le
toca: con el breaker cerrado, sin relevo de CAPTCHA en curso, cumplido el suelo global y
`sesion.nueva_min_s`. Lo mismo que `catalogo.sh reconocer` del HP, pero con el perfil de
verdad y en el NAS:

1. Comprueba que la versión del perfil es la que se pidió y que sigue «sin_reconocer»;
   si no, la petición queda cancelada (no se toca ICP).
2. Comprobación de salida (ASN). Si falla, fallo y no se toca ICP.
3. Turno: intervalo.reservar(..., "reconocer", sesion_nueva=True). Si no toca, sube
   IntervaloNoCumplido y la petición sigue pendiente.
4. Navegador nuevo; index → citar → acInfo → acEntrada, **y para ahí**: no escribe ni
   envía nada, sin datos de ningún titular. Después se cierra.
5. HTML ofuscado de cada página en capturas/reconocimiento/.
6. Llegó a acEntrada: compara el formulario con el perfil (perfiles.diferencias_acentrada).
   Si coincide, la versión sube a «acentrada»; si no, se guardan las diferencias.
7. WAF_RECHAZO abre el breaker como en vigilar; CAPTCHA, DESCONOCIDO o un error del
   navegador, la pausa corta (`breaker.desconocido_s`). Sin reintentos: un fallo se
   vuelve a pedir a mano.

Avisos (decisión del 15/12/2026): solo «no coincide» y los fallos, en el tema de estado.
Sin datos personales: el tramo no lleva datos de titulares.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import psycopg

from cita_watcher import avisos, breaker, config, motores, problemas
from cita_watcher.datos import perfiles as datos_perfiles
from cita_watcher.datos import reconocimientos as rec
from cita_watcher.datos.parametros import Parametros
from cita_watcher.errores import ErrorUsuario
from cita_watcher.icp import clasificador as cl
from cita_watcher.icp import intervalo
from cita_watcher.icp import sesion as sesion_icp
from cita_watcher.icp.ofuscar import Ofuscador
from cita_watcher.perfiles import Perfil, diferencias_acentrada
from cita_watcher.recorrido import directorio_capturas
from cita_watcher.salida import PreviaFallida, Salida, comprobar_salida
from cita_watcher.tiempo import local

log = logging.getLogger(__name__)

HASTA = "acEntrada"

# avisos.enviar o un sustituto en los tests: (titulo, cuerpo, prioridad, canal, *, abrir, ofuscador).
Notificar = Callable[..., bool]
CrearSesion = Callable[[Perfil], Any]


def _avisar(notificar: Notificar, titulo: str, cuerpo: str, prioridad: int = 3) -> bool:
    """Un aviso fallido se registra y no para nada. True si se envió."""
    try:
        return bool(notificar(titulo, cuerpo, prioridad, avisos.ESTADO, abrir=False, ofuscador=Ofuscador.de(None)))
    except Exception as exc:  # noqa: BLE001
        log.error("aviso fallido (%s): %s", avisos.ESTADO, type(exc).__name__)
        return False


def _guardar_html(html: dict[str, str], perfil_id: str, instante: datetime) -> str | None:
    if not html:
        return None
    sello = instante.astimezone(UTC)
    directorio = directorio_capturas() / "reconocimiento" / f"{sello:%Y/%m/%d}" / f"{sello:%H%M%S}-{perfil_id}"
    try:
        directorio.mkdir(parents=True, exist_ok=True)
        for paso, contenido in html.items():
            nombre = paso if paso.endswith(".html") else f"{paso}.html"
            (directorio / nombre).write_text(contenido, encoding="utf-8")
    except OSError as exc:  # sin disco no se pierde el resultado
        log.error("no se pudo guardar el HTML del reconocimiento de %s: %s", perfil_id, exc)
        return None
    return str(directorio)


def atender(
    conn: psycopg.Connection,
    peticion: rec.Reconocimiento,
    params: Parametros,
    *,
    abrir_contexto: sesion_icp.AbrirContexto | None = None,
    crear_sesion: CrearSesion | None = None,
    comprobar: Callable[[int], Salida] = comprobar_salida,
    notificar: Notificar = avisos.enviar,
    motor: str | None = None,
) -> str:
    """Atiende una petición pendiente. Devuelve el estado en que queda (o «pendiente» si
    no le tocaba: entonces sube IntervaloNoCumplido). Turno, breaker, salida y WAF, los
    del motor (0032; sin él, CITA_MOTOR)."""
    pid = peticion.perfil_id
    motor = motor if motor is not None else config.motor()

    def fallo(mensaje: str, *, paso: str | None = None, estado_icp: str | None = None,
              html_ref: str | None = None, avisar: bool = True) -> str:
        rec.terminar(conn, peticion.id, rec.FALLO, paso=paso, estado_icp=estado_icp, mensaje=mensaje,
                     html_ref=html_ref)
        log.warning("reconocimiento de %s: fallo (%s)", pid, mensaje)
        if avisar:
            _avisar(notificar, f"Reconocimiento fallido · {pid}", f"{mensaje}. Vuelve a pedirlo desde el CMS.")
        return rec.FALLO

    # 1. La versión pedida sigue vigente y sin reconocer.
    try:
        perfil = datos_perfiles.cargar(conn, pid)
    except ErrorUsuario as exc:
        rec.terminar(conn, peticion.id, rec.CANCELADO, mensaje=str(exc))
        log.warning("reconocimiento de %s cancelado: %s", pid, exc)
        return rec.CANCELADO
    if perfil.version_id != peticion.perfil_version_id:
        rec.terminar(conn, peticion.id, rec.CANCELADO,
                     mensaje="el perfil cambió de versión antes de su turno; pídelo de nuevo")
        log.info("reconocimiento de %s cancelado: el perfil cambió de versión", pid)
        return rec.CANCELADO
    if perfil.verificacion != "sin_reconocer":
        rec.terminar(conn, peticion.id, rec.CANCELADO,
                     mensaje=f"el perfil ya estaba verificado (hasta {perfil.verificacion})")
        log.info("reconocimiento de %s cancelado: ya verificado (%s)", pid, perfil.verificacion)
        return rec.CANCELADO

    # 2. Salida (antes del turno: si falla, no se gasta).
    try:
        salida = motores.comprobar_salida(conn, motor, comprobar, params.asn_esperado,
                                          al_cambiar=lambda t, c: _avisar(notificar, t, c, 4))
    except PreviaFallida as exc:
        return fallo(f"salida no verificada ({exc}); no se tocó ICP")

    # 3. Turno: IntervaloNoCumplido sube a vigilar y la petición sigue pendiente.
    permiso = intervalo.reservar(conn, "reconocer", sesion_nueva=True, motor=motor)
    if not rec.empezar(conn, peticion.id):  # cancelada entre medias
        intervalo.terminar(conn, permiso)
        log.info("reconocimiento de %s cancelado antes de abrir el navegador", pid)
        return rec.CANCELADO
    log.info("reconocimiento de %s: %s en %s (código %s), hasta acEntrada sin enviar nada; salida AS%s",
             pid, perfil.tramite.texto, perfil.provincia, perfil.tramite.codigo, salida.asn)

    # 4. Recorrido hasta acEntrada en un navegador nuevo, que se cierra siempre.
    inicio = datetime.now(UTC)
    if crear_sesion is not None:
        sesion = crear_sesion(perfil)
    else:
        if abrir_contexto is None:
            raise ValueError("hace falta abrir_contexto (o crear_sesion)")
        sesion = sesion_icp.Sesion(
            abrir_contexto, perfil, None, max_consultas=1, max_s=params.sesion_max_s, guardar_html=True,
            espera_challenge_s=params.icp_espera_challenge_s,
        )
    try:
        r = sesion.consultar(permiso, HASTA)
    except Exception as exc:  # noqa: BLE001 (fallo no previsto del navegador)
        primera = (str(exc).strip().splitlines() or [""])[0][:300]
        hasta_b = breaker.abrir(conn, cl.DESCONOCIDO, params.breaker_desconocido_s, motor=motor)
        return fallo(f"error inesperado del navegador ({type(exc).__name__}: {primera}); "
                     f"pausa hasta {local(hasta_b)}", estado_icp=cl.DESCONOCIDO)
    finally:
        try:
            sesion.cerrar()
        except Exception as exc:  # noqa: BLE001
            log.error("no se pudo cerrar el navegador del reconocimiento: %s", type(exc).__name__)
        intervalo.terminar(conn, permiso)  # su plaza queda libre (0031)

    # 5. HTML ofuscado (lo ofusca el flujo; sin datos de titulares en este tramo).
    html_ref = _guardar_html(r.html, pid, inicio)

    # 6 y 7. Resultado.
    if r.estado == cl.WAF_RECHAZO:
        hasta_b = breaker.abrir(
            conn, cl.WAF_RECHAZO, params.breaker_espera_s, params.breaker_factor, params.breaker_max_s,
            memoria_s=params.breaker_memoria_s, motor=motor,
        )
        # El mismo problema que en vigilar (deduplicado): una consulta con éxito lo cierra.
        texto = f"WAF_RECHAZO al reconocer {pid}. Sin consultas hasta {local(hasta_b)}."
        try:
            activo = problemas.activar(conn, problemas.WAF, params.avisos_recordatorio_s,
                                       {"reconocimiento": pid, "support_id": r.support_id}, motor=motor)
            if activo.accion != problemas.NADA:
                titulo = ("ICP bloqueado" + motores.etiqueta(conn, motor)
                          + (" (sigue)" if activo.accion == problemas.RECORDAR else ""))
                if _avisar(notificar, titulo, texto, 4):
                    problemas.avisado(conn, activo.id)
        except psycopg.Error as exc:
            log.error("no se pudo registrar el problema %s: %s", problemas.WAF, type(exc).__name__)
        return fallo(f"WAF_RECHAZO en {r.paso_alcanzado or 'index'}; breaker abierto hasta {local(hasta_b)}",
                     paso=r.paso_alcanzado, estado_icp=r.estado, html_ref=html_ref, avisar=False)
    if r.estado in (cl.CAPTCHA, cl.DESCONOCIDO):
        hasta_b = breaker.abrir(conn, r.estado, params.breaker_desconocido_s, motor=motor)
        return fallo(f"{r.estado} en {r.paso_alcanzado}; pausa hasta {local(hasta_b)}",
                     paso=r.paso_alcanzado, estado_icp=r.estado, html_ref=html_ref)
    if r.estado is not None:
        # Sin datos personales en este tramo: el mensaje de ICP se puede guardar tal cual.
        motivo = r.mensaje or (r.detalle.get("motivo") if isinstance(r.detalle, dict) else None)
        return fallo(f"{r.estado} en {r.paso_alcanzado or 'index'}" + (f": {motivo}" if motivo else ""),
                     paso=r.paso_alcanzado, estado_icp=r.estado, html_ref=html_ref)
    html = r.html.get(HASTA)
    if r.paso_alcanzado != HASTA or not html:
        return fallo(f"no llegó a acEntrada (paso {r.paso_alcanzado or '-'})", paso=r.paso_alcanzado,
                     html_ref=html_ref)

    diferencias = diferencias_acentrada(perfil, html)
    if diferencias:
        rec.terminar(conn, peticion.id, rec.NO_COINCIDE, paso=HASTA, diferencias=diferencias,
                     mensaje="el formulario de acEntrada no coincide con el perfil", html_ref=html_ref)
        log.warning("reconocimiento de %s: NO coincide con acEntrada: %s", pid, "; ".join(diferencias))
        _avisar(notificar, f"Perfil no coincide · {pid}",
                "acEntrada no coincide con el perfil: " + "; ".join(diferencias)
                + ". Corrige el perfil en el CMS y vuelve a pedir el reconocimiento.")
        return rec.NO_COINCIDE
    assert perfil.version_id is not None
    datos_perfiles.subir_verificacion(conn, perfil.version_id, "acentrada")
    rec.terminar(conn, peticion.id, rec.COINCIDE, paso=HASTA,
                 mensaje="coincide con acEntrada: verificado hasta acEntrada", html_ref=html_ref)
    log.info("reconocimiento de %s: coincide con acEntrada; verificado hasta acEntrada", pid)
    return rec.COINCIDE
