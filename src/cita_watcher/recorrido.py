"""Una consulta a ICP de principio a fin (paso 1c). La usan `vigilar` y `probar`.

1. Comprobación de salida (ASN de `parametro`): al abrir sesión y cada
   `salida.revalidar_s`. Si falla: fila PREVIA_FALLIDA y no se toca ICP.
2. Perfil (versión vigente en la base, 0025) y datos del titular (antes del turno: un
   error de configuración no gasta turno). `vigilar` no usa un perfil «sin_reconocer».
3. Turno: intervalo.reservar (suelo global en la base). IntervaloNoCumplido sube a quien
   llama, que espera.
4. Consulta en la sesión de la búsqueda (icp/sesion.py): la abre o la reutiliza.
5. Registro en `consulta` (+ `cita_ofertada`, con la versión del perfil) y, si conviene,
   el HTML ofuscado. Llegar a acCitar (SIN_CITA o HAY_CITA) verifica el perfil hasta ahí.
6. Reacción: breaker, aviso por rachas de ERROR_ICP/ERROR_RED, cerrar o mantener sesión.
   Ante HAY_CITA, reserva automática (icp/reserva.py, decisión del 25/11/2026) si
   `reserva.automatica` está activo: un titular a la vez y nunca si ya tiene cita. En el
   paso 3 (CAPTCHA) se avisa a la persona y la reserva la espera (relevo, 27/11/2026).
   Con `en_segundo_plano` (vigilar con reserva.vigilar_durante, 0028, fase 3a), lo que
   sigue al HAY_CITA se entrega al gancho: en vigilar (fase 3b), la `Pantalla`, que lo
   corre en el hilo del trabajador mientras el coordinador sigue con las demás búsquedas;
   si ya hay otra reserva en curso, no se reserva y se avisa.
   Búsqueda en modo `detectar` (0029, fase 3d): ante HAY_CITA nunca se reserva ni se deja
   la sesión a la persona; se avisa, se cierra el navegador y la búsqueda sigue vigilándose.
7. Avisos por ntfy (avisos.py): HAY_CITA y reserva (tema de citas); en el tema de estado,
   salida no verificada, WAF_RECHAZO, página inesperada (CAPTCHA, DESCONOCIDO) y rachas de
   errores, deduplicados (problemas.py, 0009): uno al aparecer, otro al resolverse y un
   recordatorio al día si sigue. Sin datos personales; un fallo no para nada.

Una consulta por llamada y sin reintentos: quien llama decide cuándo es la siguiente.

Motores (0032, fase 4a): turno, breaker y los problemas de salida y WAF son los del motor
(`motor`; sin él, CITA_MOTOR). La salida se comprueba con su ASN y, si otro motor vivo sale
por la misma IP, PREVIA_FALLIDA (motores.comprobar_salida).
"""

from __future__ import annotations

import json
import logging
import os
import random
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from cita_watcher import avisos, breaker, config, motores, problemas
from cita_watcher.datos import busquedas, citas, consultas, justificantes, titulares
from cita_watcher.datos import perfiles as datos_perfiles
from cita_watcher.datos.horarios import Horario
from cita_watcher.datos.parametros import Parametros
from cita_watcher.errores import ErrorConfiguracion, ErrorUsuario
from cita_watcher.icp import clasificador as cl
from cita_watcher.icp import intervalo
from cita_watcher.icp import reserva as reserva_icp
from cita_watcher.icp import sesion as sesion_icp
from cita_watcher.icp.flujo import PASOS_SIN_DATOS, DatosEntrada, Resultado
from cita_watcher.icp.ofuscar import Ofuscador
from cita_watcher.perfiles import Perfil
from cita_watcher.salida import PreviaFallida, Salida, comprobar_salida
from cita_watcher.tiempo import local

log = logging.getLogger(__name__)

# avisos.enviar o un sustituto en los tests: (titulo, cuerpo, prioridad, canal, *, abrir, ofuscador).
Notificar = Callable[..., bool]
# Lo que sigue a un HAY_CITA, para el gancho: recibe la conexión y el `notificar` con que correr.
TareaReserva = Callable[[psycopg.Connection, Notificar], Any]
# Gancho de vigilar (fase 3a): True si se encarga de la tarea; False si ya hay otra reserva
# en curso (la pantalla de Xvfb y el CAPTCHA son de una sola).
EnSegundoPlano = Callable[[TareaReserva], bool]

# Estados en los que vigilar guarda el HTML (ofuscado) de la última página.
GUARDAR_HTML_EN = {cl.HAY_CITA, cl.DESCONOCIDO, cl.CAPTCHA, cl.SESION_CADUCADA, cl.ERROR_ICP}


@dataclass(frozen=True)
class Objetivo:
    """Una búsqueda tal como la necesita la vigilancia."""

    busqueda_id: int
    nombre: str
    perfil: str
    titular: str | None
    horario_id: int | None
    horario: Horario | None
    accion: str = busquedas.RESERVAR  # ante un HAY_CITA (0029): reservar | detectar


@dataclass
class EstadoBusqueda:
    """Lo que vigilar recuerda de una búsqueda entre consultas (en memoria)."""

    sesion: Any = None  # icp.sesion.Sesion
    salida: Salida | None = None
    salida_desde: float | None = None
    u: float = 0.5  # fracción de jitter de la próxima consulta
    en_manos_de_persona: bool = False  # tras HAY_CITA
    en_manos_desde: datetime | None = None  # lo fija vigilar; plazo: reserva.relevo_max_s (0014)
    consulta_relevo: int | None = None  # la consulta del HAY_CITA (su sesion_reserva, si la hay)
    pausada: bool = False  # error de configuración: hasta el próximo aviso
    perfil_version_id: int | None = None  # versión del perfil con la que se abrió la sesión (0025)


@dataclass(frozen=True)
class Consulta:
    estado: str | None
    consulta_id: int | None
    resultado: Resultado | None
    aviso: str | None = None
    html_ref: str | None = None
    reserva: Any = None  # icp.reserva.ResultadoReserva, tras HAY_CITA con reserva automática
    reserva_en_curso: bool = False  # lo que sigue al HAY_CITA corre en otro hilo (fase 3a)


def objetivos(
    conn: psycopg.Connection, nombre: str | None = None, solo_activas: bool = True, *, motor: str | None = None
) -> list[Objetivo]:
    """Búsquedas (activas, por defecto); con `motor` (0032), solo las asignadas a él."""
    filas = conn.execute(
        """
        SELECT b.id, b.nombre, b.perfil, t.alias,
               h.id, h.dias, h.desde, h.hasta, h.intervalo_min, h.jitter_min, b.accion
        FROM busqueda b
        LEFT JOIN titular t ON t.id = b.titular_id
        LEFT JOIN busqueda_horario h ON h.busqueda_id = b.id AND h.vigencia @> now()
        WHERE (NOT %(solo)s OR b.activa) AND (%(nombre)s::text IS NULL OR b.nombre = %(nombre)s)
          AND (%(motor)s::text IS NULL OR b.motor = %(motor)s)
        ORDER BY b.nombre
        """,
        {"solo": solo_activas, "nombre": nombre, "motor": motor},
    ).fetchall()
    return [
        Objetivo(
            f[0], f[1], f[2], f[3], f[4], Horario(tuple(f[5]), f[6], f[7], f[8], f[9]) if f[4] else None, f[10]
        )
        for f in filas
    ]


def datos_entrada(conn: psycopg.Connection, alias: str | None, perfil: Perfil | None = None) -> DatosEntrada:
    if alias is None:
        raise ErrorUsuario("la búsqueda no tiene titular")
    # Antes de abrir sesión: si el titular no sirve para el trámite (tipo de documento o un
    # dato que falta, 0024), no se toca ICP (vigilar deja la búsqueda en pausa).
    if perfil is not None:
        faltan = titulares.faltan_para(conn, alias, perfil)
        if faltan:
            raise ErrorUsuario(f"el titular {alias} no sirve para {perfil.id}: " + "; ".join(faltan))
    t = titulares.descifrar(conn, config.clave_datos(), alias)
    codigo = titulares.codigo_pais(conn, t.nacionalidad)
    if codigo is None:
        raise ErrorUsuario(f"la nacionalidad del titular {alias} no figura en pais_icp")
    return DatosEntrada(t.nie, t.nombre, codigo, t.nacionalidad, t.anno_nacimiento, t.caducidad_tarjeta)


def cerrar(estado: EstadoBusqueda) -> None:
    """Cierra la sesión (si la hay) y olvida la comprobación de salida."""
    if estado.sesion is not None:
        try:
            estado.sesion.cerrar()
        finally:
            estado.sesion = None
    estado.perfil_version_id = None
    estado.salida = None
    estado.salida_desde = None


def liberar(
    conn: psycopg.Connection,
    objetivo: Objetivo,
    estado: EstadoBusqueda,
    plazo_s: float,
    notificar: Notificar = avisos.enviar,
) -> str:
    """Plazo de la persona agotado tras HAY_CITA (`reserva.relevo_max_s`, 0014).

    Cierra el navegador. Si la reserva había empezado y seguía abierta, la persona pudo
    terminarla a mano: se cierra sin resultado y se pausan las búsquedas del titular (para
    no reservar dos veces). Si no, la búsqueda vuelve a vigilarse. Devuelve el aviso."""
    minutos = round(plazo_s / 60)
    cid = estado.consulta_relevo
    if cid is not None and citas.cerrar_por_plazo(conn, cid):
        if objetivo.titular is not None:
            busquedas.desactivar(conn, alias=objetivo.titular, origen="reserva")
        else:
            busquedas.desactivar(conn, objetivo.nombre, origen="reserva")
        titulo = f"PLAZO AGOTADO · {objetivo.nombre} · revisa"
        aviso = (
            f"Sesión de la reserva cerrada tras {minutos} min. Las búsquedas del titular quedan "
            "en pausa: revisa si hay cita y reactívalas cuando lo sepas."
        )
    else:
        titulo = f"PLAZO AGOTADO · {objetivo.nombre}"
        aviso = (
            f"Sesión del HAY_CITA cerrada tras {minutos} min; vuelvo a vigilar {objetivo.nombre}. "
            "Si reservaste tú, pausa la búsqueda."
        )
    log.warning("%s: %s", objetivo.nombre, aviso)
    # Antes de cerrar: el aviso se comprueba con el NIE y el nombre que guarda la sesión.
    _notificar(notificar, estado, titulo, aviso, 4, avisos.CITA)
    cerrar(estado)
    estado.en_manos_de_persona = False
    estado.en_manos_desde = None
    estado.consulta_relevo = None
    return aviso


def directorio_capturas() -> Path:
    return Path(os.environ.get("CITA_CAPTURAS_DIR", "capturas"))


def directorio_citas() -> Path:
    """Justificantes (datos personales): 0700/0600, fuera de copias que salgan del NAS."""
    return Path(os.environ.get("CITA_CITAS_DIR", "citas"))


def _guardar_html(r: Resultado, directorio: Path) -> str | None:
    if not r.html:
        return None
    directorio.mkdir(parents=True, exist_ok=True)
    for paso, html in r.html.items():
        nombre = paso if paso.endswith(".html") else f"{paso}.html"
        (directorio / nombre).write_text(html, encoding="utf-8")
    return str(directorio)


def ejecutar(
    conn: psycopg.Connection,
    objetivo: Objetivo,
    estado: EstadoBusqueda,
    params: Parametros,
    *,
    abrir_contexto: sesion_icp.AbrirContexto | None = None,
    origen: str = "vigilar",
    hasta: str = "acCitar",
    dir_html: Path | None = None,
    comprobar: Callable[[int], Salida] = comprobar_salida,
    crear_sesion: Callable[[Perfil, DatosEntrada | None], Any] | None = None,
    azar: random.Random | None = None,
    reloj: Callable[[], float] = time.monotonic,
    notificar: Notificar | None = None,
    en_segundo_plano: EnSegundoPlano | None = None,
    motor: str | None = None,
) -> Consulta:
    """Una consulta. `dir_html` (probar): guarda todas las páginas ahí. `notificar`: por
    defecto avisos.enviar (sin NTFY_TEMA no envía nada).

    `en_segundo_plano` (vigilar, fases 3a y 3b): tras HAY_CITA, la reserva y los avisos que
    la siguen se le entregan como tarea. Desde ese momento el `estado` es de la reserva:
    aquí ya no se toca."""
    azar = azar or random.Random()
    notificar = notificar or avisos.enviar
    motor = motor if motor is not None else config.motor()
    inicio = datetime.now(UTC)

    # 1. Comprobación de salida (al abrir sesión y cada salida.revalidar_s).
    sesion_viva = estado.sesion is not None and estado.sesion.abierta and not estado.sesion.agotada()
    if (
        not sesion_viva
        or estado.salida is None
        or estado.salida_desde is None
        or reloj() - estado.salida_desde >= params.salida_revalidar_s
    ):
        try:
            estado.salida = motores.comprobar_salida(
                conn, motor, comprobar, params.asn_esperado,
                al_cambiar=lambda t, c: _notificar(notificar, estado, t, c, 4, avisos.ESTADO),
            )
            estado.salida_desde = reloj()
        except PreviaFallida as exc:
            cerrar(estado)
            cid = consultas.registrar(
                conn, busqueda_id=objetivo.busqueda_id, horario_id=objetivo.horario_id,
                estado=cl.PREVIA_FALLIDA, inicio=inicio, fin=datetime.now(UTC), detalle={"motivo": str(exc)},
            )
            estado.u = azar.random()
            log.warning("%s: comprobación previa fallida (%s); no se toca ICP", objetivo.nombre, exc)
            _problema(
                conn, notificar, estado, params, cid, problemas.SALIDA, "Salida no verificada",
                f"{exc}. No se consulta ICP hasta verificarla.", 4, {"motivo": str(exc)}, motor=motor,
            )
            return Consulta(cl.PREVIA_FALLIDA, cid, None)
        verificada = estado.salida
        _resueltos(
            conn, notificar, estado, problemas.SALIDA, motor=motor,
            cuerpo=lambda desde: f"IP {verificada.ip}, AS{verificada.asn} (fallaba desde {local(desde)}).",
        )

    # 2. Sesión: se cierra si está agotada; si no hay, se prepara (perfil y datos).
    if estado.sesion is not None and (not estado.sesion.abierta or estado.sesion.agotada()):
        salida, salida_desde = estado.salida, estado.salida_desde
        cerrar(estado)
        estado.salida, estado.salida_desde = salida, salida_desde  # recién comprobada arriba
    if estado.sesion is None:
        perfil = datos_perfiles.cargar(conn, objetivo.perfil)
        if origen == "vigilar" and perfil.verificacion == "sin_reconocer":
            raise ErrorUsuario(
                f"el perfil {perfil.id} está sin reconocer: pide su reconocimiento (CMS o perfil reconocer)"
            )
        datos = None if hasta in PASOS_SIN_DATOS else datos_entrada(conn, objetivo.titular, perfil)
        if crear_sesion is not None:
            estado.sesion = crear_sesion(perfil, datos)
        else:
            if abrir_contexto is None:
                raise ValueError("hace falta abrir_contexto (o crear_sesion)")
            estado.sesion = sesion_icp.Sesion(
                abrir_contexto, perfil, datos,
                max_consultas=params.sesion_max_consultas, max_s=params.sesion_max_s,
                guardar_html=dir_html is not None, espera_challenge_s=params.icp_espera_challenge_s,
                repetir_sin_aceptar=params.sesion_repetir_sin_aceptar,
            )
        estado.perfil_version_id = perfil.version_id
    version = estado.perfil_version_id  # cerrar() la olvida: se apunta antes

    # 3. Turno (suelo global y, si se abre navegador, mínimo entre sesiones nuevas, 0015).
    # Si no toca, sube IntervaloNoCumplido sin tocar ICP.
    nueva = not getattr(estado.sesion, "abierta", False)
    permiso = intervalo.reservar(conn, origen, objetivo.busqueda_id, sesion_nueva=nueva, motor=motor)

    # 4. Consulta. Al acabar (bien o mal) deja libre su plaza (0031), antes de la reserva.
    try:
        r = estado.sesion.consultar(permiso, hasta)
    except Exception as exc:  # noqa: BLE001 (fallo no previsto del navegador)
        intervalo.terminar(conn, permiso)
        # Primera línea del mensaje, sin NIE ni nombre (como flujo.py con ERROR_RED): sin
        # ella no hay forma de saber qué falló.
        datos = getattr(estado.sesion, "datos", None)
        ofuscador = Ofuscador.de(datos)
        primera = (str(exc).strip().splitlines() or [""])[0][:300]
        texto = ofuscador.texto(primera)
        cerrar(estado)
        cid = consultas.registrar(
            conn, busqueda_id=objetivo.busqueda_id, horario_id=objetivo.horario_id, perfil_version_id=version,
            estado=cl.DESCONOCIDO, inicio=inicio, fin=datetime.now(UTC),
            detalle={"motivo": "error inesperado", "error": type(exc).__name__, "mensaje_error": texto},
        )
        hasta_b = breaker.abrir(conn, cl.DESCONOCIDO, params.breaker_desconocido_s, motor=motor)
        estado.u = azar.random()
        log.error("%s: error inesperado en la consulta (%s: %s)", objetivo.nombre, type(exc).__name__, texto)
        _problema(
            conn, notificar, estado, params, cid, problemas.pagina(objetivo.busqueda_id),
            f"Página inesperada · {objetivo.nombre}",
            f"Error inesperado ({type(exc).__name__}: {texto}). Pausa hasta {local(hasta_b)}.", 4,
            {"estado": cl.DESCONOCIDO, "error": type(exc).__name__},
        )
        return Consulta(cl.DESCONOCIDO, cid, None, aviso=f"error inesperado: {type(exc).__name__}: {texto}")
    except BaseException:
        intervalo.terminar(conn, permiso)
        raise
    intervalo.terminar(conn, permiso)

    if r.estado is None:  # se llegó a `hasta` sin clasificar (probar --hasta acInfo)
        html_ref = _guardar_html(r, dir_html) if dir_html else None
        cerrar(estado)
        return Consulta(None, None, r, html_ref=html_ref)

    # 5. Registro.
    html_ref = None
    if dir_html is not None:
        html_ref = _guardar_html(r, dir_html)
    elif r.estado in GUARDAR_HTML_EN:
        sello = r.inicio.astimezone(UTC)
        html_ref = _guardar_html(
            r, directorio_capturas() / f"{sello:%Y/%m/%d}" / f"{sello:%H%M%S}-{objetivo.nombre}-{r.estado}"
        )
    salida = estado.salida
    cid = consultas.registrar(
        conn, busqueda_id=objetivo.busqueda_id, horario_id=objetivo.horario_id, perfil_version_id=version,
        estado=r.estado, inicio=r.inicio, fin=r.fin, paso=r.paso_alcanzado,
        ip=salida.ip if salida else None, asn=salida.asn if salida else None,
        support_id=r.support_id, mensaje=r.mensaje, html_ref=html_ref, detalle=r.detalle, ofertas=r.ofertas,
    )

    # 6. Reacción.
    aviso = None
    resultado_reserva = None
    if r.estado in (cl.SIN_CITA, cl.HAY_CITA):
        # Solo un breaker anterior a esta consulta: con consultas solapadas (0031), otra
        # pudo abrirlo mientras esta seguía en curso.
        breaker.cerrar(conn, antes_de=permiso.inicio, motor=motor)
        if version is not None:  # llegó a acCitar con esta versión del perfil
            datos_perfiles.subir_verificacion(conn, version, "accitar")
    diferida = False
    if r.estado == cl.HAY_CITA and objetivo.accion == busquedas.DETECTAR:
        aviso = _detectado(objetivo, estado, r, notificar)
    elif r.estado == cl.HAY_CITA:
        estado.en_manos_de_persona = True  # si la reserva para, la sesión queda para la persona
        estado.consulta_relevo = cid
        log.warning("%s: HAY_CITA (%s)", objetivo.nombre, ", ".join(r.ofertas))
        if en_segundo_plano is None:
            aviso, resultado_reserva = _tras_hay_cita(conn, objetivo, estado, params, cid, r, dir_html, notificar)
        else:
            diferida = True  # al final: antes se termina con todo lo que toca `estado`
    elif r.estado == cl.SIN_CITA and hasta == "acCitar":
        # Se mantiene para la siguiente consulta, salvo que no se pueda repetir en ella
        # (acCitar sin «Aceptar» y sesion.repetir_sin_aceptar apagado): entonces se cierra
        # ya, sin dejar Firefox parado.
        if not getattr(estado.sesion, "repetible", True):
            cerrar(estado)
    else:
        cerrar(estado)
        if r.estado == cl.WAF_RECHAZO:
            hasta_b = breaker.abrir(
                conn, cl.WAF_RECHAZO, params.breaker_espera_s, params.breaker_factor, params.breaker_max_s,
                memoria_s=params.breaker_memoria_s, motor=motor,
            )
            # Una reapertura escalada del breaker no vuelve a avisar (decisión del 30/11/2026).
            _problema(
                conn, notificar, estado, params, cid, problemas.WAF, "ICP bloqueado",
                f"WAF_RECHAZO en {objetivo.nombre}. Sin consultas hasta {local(hasta_b)}.", 4,
                {"busqueda": objetivo.nombre, "support_id": r.support_id}, motor=motor,
            )
        elif r.estado in (cl.CAPTCHA, cl.DESCONOCIDO):
            hasta_b = breaker.abrir(conn, r.estado, params.breaker_desconocido_s, motor=motor)
            _problema(
                conn, notificar, estado, params, cid, problemas.pagina(objetivo.busqueda_id),
                f"Página inesperada · {objetivo.nombre}",
                f"{r.estado} en {r.paso_alcanzado}. Pausa hasta {local(hasta_b)}."
                + (f" HTML: {html_ref}" if html_ref else ""), 4,
                {"estado": r.estado, "paso": r.paso_alcanzado},
            )
        elif r.estado in (cl.ERROR_ICP, cl.ERROR_RED):
            _, n = consultas.racha(conn, objetivo.busqueda_id)
            if n >= params.error_icp_umbral:
                texto = f"{n} {r.estado} seguidos en {objetivo.nombre}"
                if n == params.error_icp_umbral:
                    aviso = texto
                    log.warning(texto)
                _problema(
                    conn, notificar, estado, params, cid, problemas.racha(objetivo.busqueda_id),
                    "Sin respuesta de ICP", texto, 3, {"estado": r.estado, "seguidos": n},
                )
    def resueltos(c: psycopg.Connection, n: Notificar) -> None:
        if r.estado in (cl.SIN_CITA, cl.HAY_CITA):  # después de la reserva: no la retrasa
            _resueltos(
                c, n, estado, problemas.WAF, problemas.pagina(objetivo.busqueda_id),
                problemas.racha(objetivo.busqueda_id), nombre=objetivo.nombre, antes_de=permiso.inicio, motor=motor,
                cuerpo=lambda desde: f"{objetivo.nombre}: {r.estado} (problema desde {local(desde)}).",
            )

    estado.u = azar.random()
    log.info("%s: %s en %s (%.1f s)", objetivo.nombre, r.estado, r.paso_alcanzado, r.duracion_s)
    if not diferida:
        resueltos(conn, notificar)
        return Consulta(r.estado, cid, r, aviso=aviso, html_ref=html_ref, reserva=resultado_reserva)

    def tarea(c: psycopg.Connection, n: Notificar) -> None:
        """En el hilo de la reserva, con su conexión y su registro de avisos."""
        _tras_hay_cita(c, objetivo, estado, params, cid, r, dir_html, n)
        resueltos(c, n)

    if en_segundo_plano is not None and en_segundo_plano(tarea):  # diferida: nunca None
        return Consulta(r.estado, cid, r, html_ref=html_ref, reserva_en_curso=True)
    # Otra reserva espera a la persona: esta no se reserva y su sesión queda para ella.
    aviso = f"HAY_CITA en {objetivo.nombre}: otra reserva espera a la persona; no se reserva"
    log.warning(aviso)
    _notificar(
        notificar, estado, f"HAY CITA · {objetivo.nombre}",
        "Otra reserva espera a la persona: esta no la reservo. Sesión abierta: termina tú "
        f"(tienes {round(params.reserva_relevo_max_s / 60)} min).",
        5, avisos.CITA, abrir=True,
    )
    resueltos(conn, notificar)
    return Consulta(r.estado, cid, r, aviso=aviso, html_ref=html_ref)


def _detectado(objetivo: Objetivo, estado: EstadoBusqueda, r: Resultado, notificar: Notificar) -> str:
    """HAY_CITA en una búsqueda `detectar` (0029, fase 3d): los huecos ya están en
    `cita_ofertada`; se avisa (sin noVNC: no hay nada que terminar) y se cierra el navegador.
    La sesión nunca pasa a la persona, así que no ocupa la pantalla de Xvfb."""
    huecos = ", ".join(r.ofertas) or "sin detalle"
    aviso = f"HAY_CITA en {objetivo.nombre} (solo aviso): no se reserva"
    log.warning(aviso)
    # Antes de cerrar: el aviso se comprueba con el NIE y el nombre que guarda la sesión.
    _notificar(
        notificar, estado, f"HAY CITA · {objetivo.nombre} (solo aviso)",
        f"Huecos: {huecos}. Modo detectar: no reservo; sigo vigilando.", 5, avisos.CITA,
    )
    cerrar(estado)
    return aviso


def _tras_hay_cita(
    conn: psycopg.Connection,
    objetivo: Objetivo,
    estado: EstadoBusqueda,
    params: Parametros,
    consulta_id: int,
    r: Resultado,
    dir_html: Path | None,
    notificar: Notificar,
) -> tuple[str | None, Any]:
    """Reacción a un HAY_CITA: la reserva automática o, si no se intenta, el aviso de que la
    sesión queda para la persona. En línea (probar) o en el hilo de la reserva (vigilar)."""
    aviso, resultado_reserva = _reservar(conn, objetivo, estado, params, consulta_id, r, dir_html, notificar)
    if resultado_reserva is None:  # no se intentó reservar: la sesión queda para la persona
        _notificar(
            notificar, estado, f"HAY CITA · {objetivo.nombre}",
            (aviso or "Reserva automática desactivada")
            + f". Sesión abierta: termina tú (tienes {round(params.reserva_relevo_max_s / 60)} min).",
            5, avisos.CITA, abrir=True,
        )
    return aviso, resultado_reserva


def _reservar(
    conn: psycopg.Connection,
    objetivo: Objetivo,
    estado: EstadoBusqueda,
    params: Parametros,
    consulta_id: int,
    r: Resultado,
    dir_html: Path | None,
    notificar: Notificar = avisos.enviar,
) -> tuple[str | None, Any]:
    """Reserva automática tras HAY_CITA. Devuelve (aviso, ResultadoReserva o None).

    Avisa ella misma cuando hay ResultadoReserva (y en el paso 3, al esperar a la
    persona); si devuelve None, avisa quien llama."""
    if not params.reserva_automatica:
        log.warning("%s: reserva automática desactivada; la sesión queda para la persona", objetivo.nombre)
        return None, None
    sesion = estado.sesion
    if sesion is None or not hasattr(sesion, "reservar"):
        return None, None
    id_titular = citas.titular_id(conn, objetivo.busqueda_id)
    if id_titular is None or objetivo.titular is None:
        return f"HAY_CITA en {objetivo.nombre} sin titular: no se reserva", None
    with citas.bloqueo_titular(conn, id_titular) as obtenido:
        if not obtenido:
            aviso = f"HAY_CITA en {objetivo.nombre}: otra búsqueda del titular está reservando"
            log.warning(aviso)
            return aviso, None
        if citas.tiene_cita(conn, id_titular):
            aviso = f"HAY_CITA en {objetivo.nombre}: el titular ya tiene cita; no se reserva otra"
            log.warning(aviso)
            return aviso, None
        t = titulares.descifrar(conn, config.clave_datos(), objetivo.titular)
        if not t.movil or not t.email:
            aviso = f"HAY_CITA en {objetivo.nombre}: el titular no tiene móvil o correo; no se puede reservar"
            log.warning(aviso)
            return aviso, None
        citas.abrir_sesion(conn, consulta_id, "automatica")
        oficina = (r.detalle.get("oficinas") or [None])[0]
        espera_min = round(params.reserva_espera_persona_s / 60)

        def avisar_persona(parcial: Any) -> None:
            """Paso 3: hueco marcado; falta el CAPTCHA (corre en el hilo de la sesión). Se
            vuelve a llamar si ICP rechaza el CAPTCHA (`captchas_rechazados`), con la zona
            medida de nuevo."""
            _escribir_zona(getattr(parcial, "zona_captcha", None))
            if getattr(parcial, "captchas_rechazados", 0):
                _notificar(
                    notificar, estado, f"CAPTCHA INCORRECTO · {objetivo.nombre} · escribe el nuevo",
                    "ICP no aceptó el CAPTCHA y ha puesto otro. Abre, pulsa «Ampliar», borra la caja "
                    f"y escribe el nuevo; Siguiente y Sí los pulso yo. El plazo de {espera_min} min "
                    "cuenta desde el primer aviso.",
                    5, avisos.CITA, abrir=True,
                )
                return
            _notificar(
                notificar, estado, f"CITA · {objetivo.nombre} · escribe el CAPTCHA",
                f"{parcial.hueco or 'Hueco'} en {parcial.oficina or 'oficina no reconocida'}. "
                f"Tienes {espera_min} min: abre, pulsa «Ampliar», toca la caja de abajo y escribe solo "
                "el CAPTCHA; Siguiente y Sí los pulso yo.",
                5, avisos.CITA, abrir=True,
            )

        try:
            rr = sesion.reservar(
                reserva_icp.Contacto(t.movil, t.email), directorio_citas(), oficina,
                nombre=objetivo.nombre, max_s=params.reserva_max_s,
                espera_persona_s=params.reserva_espera_persona_s,
                captcha_quieto_s=params.reserva_captcha_quieto_s,
                captcha_min_caracteres=params.reserva_captcha_min_caracteres,
                avisar=avisar_persona,
            )
        except Exception as exc:  # noqa: BLE001 (fallo no previsto: la sesión queda para la persona)
            citas.cerrar_sesion(
                conn, consulta_id, resultado=None, paso=None,
                detalle={"motivo": "error inesperado", "error": type(exc).__name__}, dir_capturas=None, cerrar=False,
            )
            aviso = f"HAY_CITA en {objetivo.nombre}: la reserva falló ({type(exc).__name__}); sesión abierta"
            log.error(aviso)
            return aviso, None
        finally:
            _escribir_zona(None)

        if dir_html is not None:
            ref = _guardar_html(rr, dir_html / "reserva")
        else:
            sello = rr.inicio.astimezone(UTC)
            ref = _guardar_html(
                rr, directorio_capturas() / f"{sello:%Y/%m/%d}" / f"{sello:%H%M%S}-{objetivo.nombre}-RESERVA-{rr.estado}"
            )
        detalle = {
            **rr.detalle, "estado": rr.estado, "motivo": rr.motivo, "hueco": rr.hueco, "oficina": rr.oficina,
            "localizador": rr.localizador, "duracion_s": round(rr.duracion_s, 1), "html": ref,
        }
        cuando = " ".join(str(x) for x in (rr.fecha, rr.hora) if x) or "fecha no reconocida"
        # La sesión se cierra después del aviso: el aviso se comprueba con el NIE y el
        # nombre que guarda la sesión (_notificar).
        cerrar_sesion = False
        if rr.estado == reserva_icp.RESERVADA:
            citas.cerrar_sesion(
                conn, consulta_id, resultado="confirmada", paso=rr.paso, detalle=detalle, dir_capturas=rr.justificante
            )
            subir_justificante(conn, consulta_id, rr.justificante)
            if rr.fecha is not None:
                citas.registrar_cita(
                    conn, consulta_id, fecha=rr.fecha, hora=rr.hora, oficina=rr.oficina, localizador=rr.localizador
                )
            else:
                log.warning("%s: cita reservada sin fecha reconocida; no se registra en cita_reservada", objetivo.nombre)
            busquedas.desactivar(conn, alias=objetivo.titular, origen="reserva")
            cerrar_sesion = True
            aviso = f"CITA RESERVADA en {objetivo.nombre}: {cuando}, {rr.oficina or 'oficina no reconocida'}"
        elif rr.estado == reserva_icp.SIN_CONFIRMACION:
            # Se pulsó «Confirmar»: la cita puede existir. Se pausan las búsquedas del
            # titular para no reservar dos veces y la sesión queda abierta.
            citas.cerrar_sesion(
                conn, consulta_id, resultado="sin_confirmacion", paso=rr.paso, detalle=detalle,
                dir_capturas=rr.justificante, cerrar=False,
            )
            subir_justificante(conn, consulta_id, rr.justificante)
            busquedas.desactivar(conn, alias=objetivo.titular, origen="reserva")
            aviso = (
                f"REVISAR {objetivo.nombre}: se confirmó la cita pero la página final no se reconoce "
                f"({rr.motivo}); justificante en {rr.justificante}"
            )
        elif _cita_perdida(rr):
            # Nadie escribió el CAPTCHA a tiempo: ICP ya ha soltado el hueco y no hay nada
            # que terminar a mano. Se cierra la sesión (su Firefox no tapa a las demás) y la
            # búsqueda vuelve a vigilarse (27/11/2026).
            citas.cerrar_sesion(
                conn, consulta_id, resultado="cancelada", paso=rr.paso, detalle=detalle, dir_capturas=None
            )
            cerrar_sesion = True
            estado.en_manos_de_persona = False
            aviso = f"CITA PERDIDA en {objetivo.nombre}: nadie escribió el CAPTCHA a tiempo; sesión cerrada"
        else:
            citas.cerrar_sesion(
                conn, consulta_id, resultado=None, paso=rr.paso, detalle=detalle, dir_capturas=None, cerrar=False
            )
            donde = rr.detalle.get("parada_en") or rr.paso
            aviso = f"HAY_CITA en {objetivo.nombre}: reserva parada en {donde} ({rr.motivo}); sesión abierta"
        log.warning(aviso)
        _avisar_reserva(notificar, estado, objetivo, rr, cuando)
        if cerrar_sesion:
            cerrar(estado)
        return aviso, rr


def subir_justificante(conn: psycopg.Connection, consulta_id: int, carpeta: str | None) -> bool:
    """Fase 4d (0035): sube el justificante recién guardado a la base. Si no se puede, queda
    `pendiente` y `vigilar` lo reintenta (con aviso); la reserva ya está hecha y no se toca."""
    if carpeta is None:
        return False
    try:
        justificantes.subir(
            conn, consulta_id, carpeta, config.motor(), directorio_citas(), justificantes.copia_local()
        )
    except (psycopg.Error, justificantes.SinJustificante, ErrorConfiguracion) as exc:
        log.warning(
            "justificante de la consulta %d sin subir a la base (%s); queda pendiente", consulta_id,
            type(exc).__name__,
        )
        return False
    return True


ZONA_CAPTCHA = "zona.json"


def _cita_perdida(rr: Any) -> bool:
    """Reserva parada porque nadie escribió el CAPTCHA a tiempo (sin llegar a confirmar)."""
    return rr.estado == reserva_icp.PARADA and rr.motivo == reserva_icp.MOTIVO_SIN_CAPTCHA and not rr.confirmada


def _escribir_zona(zona: dict[str, int] | None) -> None:
    """Deja (o borra, con None) la zona del CAPTCHA para la página del móvil
    (herramientas/novnc-captcha.html), en la carpeta web de noVNC (`CITA_NOVNC_WEB`, la
    exporta arranque-poc.sh). Solo números de posición. Un fallo se registra y no para nada."""
    web = os.environ.get("CITA_NOVNC_WEB", "").strip()
    if not web:
        return
    destino = Path(web) / ZONA_CAPTCHA
    try:
        if zona is None:
            destino.unlink(missing_ok=True)
            return
        datos = {k: int(zona[k]) for k in ("x", "y", "ancho", "alto")}
        temporal = destino.with_suffix(".tmp")
        temporal.write_text(json.dumps(datos), encoding="utf-8")
        temporal.replace(destino)
    except (OSError, KeyError, TypeError, ValueError) as exc:
        log.warning("no se pudo escribir la zona del CAPTCHA (%s)", type(exc).__name__)


def _avisar_reserva(notificar: Notificar, estado: EstadoBusqueda, objetivo: Objetivo, rr: Any, cuando: str) -> None:
    oficina = rr.oficina or "oficina no reconocida"
    if rr.estado == reserva_icp.RESERVADA:
        localizador = "localizador visto" if rr.localizador else "localizador no reconocido"
        _notificar(
            notificar, estado, f"CITA RESERVADA · {objetivo.nombre}",
            f"{cuando}, {oficina} ({localizador}). Justificante guardado.", 4, avisos.CITA,
        )
    elif rr.estado == reserva_icp.SIN_CONFIRMACION:
        _notificar(
            notificar, estado, f"REVISAR · {objetivo.nombre}",
            f"Se pulsó Confirmar pero la página final no se reconoce ({rr.motivo}). "
            "Mira la sesión: quizá falte pulsar Sí. Búsquedas del titular en pausa.",
            5, avisos.CITA, abrir=True,
        )
    elif _cita_perdida(rr):
        minutos = round((rr.espera_persona_s or 0) / 60)
        _notificar(
            notificar, estado, f"CITA PERDIDA · {objetivo.nombre}",
            f"Nadie escribió el CAPTCHA en {minutos} min; ICP ya ha soltado el hueco "
            f"{rr.hueco or cuando}. Sesión cerrada; sigo vigilando.",
            4, avisos.CITA,
        )
    else:
        donde = rr.detalle.get("parada_en") or rr.paso or "?"
        _notificar(
            notificar, estado, f"RESERVA PARADA · {objetivo.nombre}",
            f"Parada en {donde}: {rr.motivo}. Sesión abierta: termina tú.", 5, avisos.CITA, abrir=True,
        )


def _notificar(
    notificar: Notificar,
    estado: EstadoBusqueda,
    titulo: str,
    cuerpo: str,
    prioridad: int,
    canal: str,
    abrir: bool = False,
) -> bool:
    """Envía un aviso comprobando que no lleva el NIE ni el nombre del titular. Nunca
    lanza: un aviso fallido no puede parar la vigilancia ni la reserva. True si se envió."""
    datos = getattr(estado.sesion, "datos", None)
    ofuscador = Ofuscador.de(datos)
    try:
        return bool(notificar(titulo, cuerpo, prioridad, canal, abrir=abrir, ofuscador=ofuscador))
    except Exception as exc:  # noqa: BLE001
        log.error("aviso fallido (%s): %s", canal, type(exc).__name__)
        return False


# Aviso al resolverse, por clave (la parte variable de la clave se quita: pagina:7 → pagina).
TITULO_RESUELTO = {
    problemas.SALIDA: "Salida verificada",
    problemas.WAF: "ICP de nuevo accesible",
    "pagina": "Página esperada de nuevo",
    "racha": "ICP responde de nuevo",
}


def _problema(
    conn: psycopg.Connection,
    notificar: Notificar,
    estado: EstadoBusqueda,
    params: Parametros,
    consulta_id: int,
    clave: str,
    titulo: str,
    cuerpo: str,
    prioridad: int,
    detalle: dict[str, Any],
    *,
    motor: str | None = None,
) -> bool:
    """Problema activo (deduplicado, problemas.py): avisa si es nuevo o toca recordarlo.
    True si se envió un aviso. Un envío fallido queda en `consulta.detalle`. Los de salida
    y WAF son del motor (0032) y, con más de un motor, el título lleva su nombre."""
    try:
        activo = problemas.activar(conn, clave, params.avisos_recordatorio_s, detalle, motor=motor)
    except psycopg.Error as exc:  # la deduplicación no puede parar la vigilancia
        log.error("no se pudo registrar el problema %s: %s", clave, type(exc).__name__)
        return False
    if activo.accion == problemas.NADA:
        return False
    if clave in problemas.POR_MOTOR:
        titulo += motores.etiqueta(conn, motor if motor is not None else config.motor())
    if activo.accion == problemas.RECORDAR:
        titulo = f"{titulo} (sigue)"
    if _notificar(notificar, estado, titulo, cuerpo, prioridad, avisos.ESTADO):
        problemas.avisado(conn, activo.id)
        return True
    conn.execute(
        "UPDATE consulta SET detalle = detalle || %s WHERE id = %s",
        (Jsonb({"aviso_no_enviado": clave}), consulta_id),
    )
    return False


def _resueltos(
    conn: psycopg.Connection,
    notificar: Notificar,
    estado: EstadoBusqueda,
    *claves: str,
    cuerpo: Callable[[datetime], str],
    nombre: str | None = None,
    antes_de: datetime | None = None,
    motor: str | None = None,
) -> None:
    """Cierra los problemas de esas claves (abiertos antes de `antes_de`, si se da; los de
    salida y WAF, solo los del motor) y avisa de los que se habían avisado."""
    try:
        resueltos = problemas.resolver(conn, *claves, antes_de=antes_de, motor=motor)
    except psycopg.Error as exc:
        log.error("no se pudieron cerrar los problemas %s: %s", claves, type(exc).__name__)
        return
    for p in resueltos:
        log.info("problema resuelto: %s (desde %s)", p.clave, local(p.desde))
        if p.notificado:
            titulo = TITULO_RESUELTO[p.clave.split(":")[0]]
            if ":" in p.clave and nombre:
                titulo = f"{titulo} · {nombre}"
            elif p.clave in problemas.POR_MOTOR:
                titulo += motores.etiqueta(conn, motor if motor is not None else config.motor())
            _notificar(notificar, estado, titulo, cuerpo(p.desde), 2, avisos.ESTADO)
