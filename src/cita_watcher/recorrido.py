"""Una consulta a ICP de principio a fin (paso 1c). La usan `vigilar` y `probar`.

1. Comprobación de salida (ASN de `parametro`): al abrir sesión y cada
   `salida.revalidar_s`. Si falla: fila PREVIA_FALLIDA y no se toca ICP.
2. Perfil y datos del titular (antes del turno: un error de configuración no gasta turno).
3. Turno: intervalo.reservar (suelo global en la base). IntervaloNoCumplido sube a quien
   llama, que espera.
4. Consulta en la sesión de la búsqueda (icp/sesion.py): la abre o la reutiliza.
5. Registro en `consulta` (+ `cita_ofertada`) y, si conviene, el HTML ofuscado.
6. Reacción: breaker, aviso por rachas de ERROR_ICP/ERROR_RED, cerrar o mantener sesión.

Una consulta por llamada y sin reintentos: quien llama decide cuándo es la siguiente.
"""

from __future__ import annotations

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

from cita_watcher import breaker, config, perfiles
from cita_watcher.datos import consultas, titulares
from cita_watcher.datos.horarios import Horario
from cita_watcher.datos.parametros import Parametros
from cita_watcher.errores import ErrorUsuario
from cita_watcher.icp import clasificador as cl
from cita_watcher.icp import intervalo
from cita_watcher.icp import sesion as sesion_icp
from cita_watcher.icp.flujo import PASOS_SIN_DATOS, DatosEntrada, Resultado
from cita_watcher.perfiles import Perfil
from cita_watcher.salida import PreviaFallida, Salida, comprobar_salida

log = logging.getLogger(__name__)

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


@dataclass
class EstadoBusqueda:
    """Lo que vigilar recuerda de una búsqueda entre consultas (en memoria)."""

    sesion: Any = None  # icp.sesion.Sesion
    salida: Salida | None = None
    salida_desde: float | None = None
    u: float = 0.5  # fracción de jitter de la próxima consulta
    en_manos_de_persona: bool = False  # tras HAY_CITA
    pausada: bool = False  # error de configuración: hasta el próximo aviso


@dataclass(frozen=True)
class Consulta:
    estado: str | None
    consulta_id: int | None
    resultado: Resultado | None
    aviso: str | None = None
    html_ref: str | None = None


def objetivos(
    conn: psycopg.Connection, nombre: str | None = None, solo_activas: bool = True
) -> list[Objetivo]:
    filas = conn.execute(
        """
        SELECT b.id, b.nombre, b.perfil, t.alias,
               h.id, h.dias, h.desde, h.hasta, h.intervalo_min, h.jitter_min
        FROM busqueda b
        LEFT JOIN titular t ON t.id = b.titular_id
        LEFT JOIN busqueda_horario h ON h.busqueda_id = b.id AND h.vigencia @> now()
        WHERE (NOT %(solo)s OR b.activa) AND (%(nombre)s::text IS NULL OR b.nombre = %(nombre)s)
        ORDER BY b.nombre
        """,
        {"solo": solo_activas, "nombre": nombre},
    ).fetchall()
    return [
        Objetivo(f[0], f[1], f[2], f[3], f[4], Horario(tuple(f[5]), f[6], f[7], f[8], f[9]) if f[4] else None)
        for f in filas
    ]


def datos_entrada(conn: psycopg.Connection, alias: str | None) -> DatosEntrada:
    if alias is None:
        raise ErrorUsuario("la búsqueda no tiene titular")
    t = titulares.descifrar(conn, config.clave_datos(), alias)
    codigo = titulares.codigo_pais(conn, t.nacionalidad)
    if codigo is None:
        raise ErrorUsuario(f"la nacionalidad del titular {alias} no figura en pais_icp")
    return DatosEntrada(t.nie, t.nombre, codigo, t.nacionalidad)


def cerrar(estado: EstadoBusqueda) -> None:
    """Cierra la sesión (si la hay) y olvida la comprobación de salida."""
    if estado.sesion is not None:
        try:
            estado.sesion.cerrar()
        finally:
            estado.sesion = None
    estado.salida = None
    estado.salida_desde = None


def directorio_capturas() -> Path:
    return Path(os.environ.get("CITA_CAPTURAS_DIR", "capturas"))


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
) -> Consulta:
    """Una consulta. `dir_html` (probar): guarda todas las páginas ahí."""
    azar = azar or random.Random()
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
            estado.salida, estado.salida_desde = comprobar(params.asn_esperado), reloj()
        except PreviaFallida as exc:
            cerrar(estado)
            cid = consultas.registrar(
                conn, busqueda_id=objetivo.busqueda_id, horario_id=objetivo.horario_id,
                estado=cl.PREVIA_FALLIDA, inicio=inicio, fin=datetime.now(UTC), detalle={"motivo": str(exc)},
            )
            estado.u = azar.random()
            log.warning("%s: comprobación previa fallida (%s); no se toca ICP", objetivo.nombre, exc)
            return Consulta(cl.PREVIA_FALLIDA, cid, None)

    # 2. Sesión: se cierra si está agotada; si no hay, se prepara (perfil y datos).
    if estado.sesion is not None and (not estado.sesion.abierta or estado.sesion.agotada()):
        salida, salida_desde = estado.salida, estado.salida_desde
        cerrar(estado)
        estado.salida, estado.salida_desde = salida, salida_desde  # recién comprobada arriba
    if estado.sesion is None:
        perfil = perfiles.cargar(objetivo.perfil)
        datos = None if hasta in PASOS_SIN_DATOS else datos_entrada(conn, objetivo.titular)
        if crear_sesion is not None:
            estado.sesion = crear_sesion(perfil, datos)
        else:
            if abrir_contexto is None:
                raise ValueError("hace falta abrir_contexto (o crear_sesion)")
            estado.sesion = sesion_icp.Sesion(
                abrir_contexto, perfil, datos,
                max_consultas=params.sesion_max_consultas, max_s=params.sesion_max_s,
                guardar_html=dir_html is not None,
            )

    # 3. Turno (suelo global). Si no toca, sube IntervaloNoCumplido sin tocar ICP.
    permiso = intervalo.reservar(conn, origen, objetivo.busqueda_id)

    # 4. Consulta.
    try:
        r = estado.sesion.consultar(permiso, hasta)
    except Exception as exc:  # noqa: BLE001 (fallo no previsto del navegador)
        cerrar(estado)
        cid = consultas.registrar(
            conn, busqueda_id=objetivo.busqueda_id, horario_id=objetivo.horario_id,
            estado=cl.DESCONOCIDO, inicio=inicio, fin=datetime.now(UTC),
            detalle={"motivo": "error inesperado", "error": type(exc).__name__},
        )
        breaker.abrir(conn, cl.DESCONOCIDO, params.breaker_desconocido_s)
        estado.u = azar.random()
        log.error("%s: error inesperado en la consulta (%s)", objetivo.nombre, type(exc).__name__)
        return Consulta(cl.DESCONOCIDO, cid, None)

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
        conn, busqueda_id=objetivo.busqueda_id, horario_id=objetivo.horario_id, estado=r.estado,
        inicio=r.inicio, fin=r.fin, paso=r.paso_alcanzado,
        ip=salida.ip if salida else None, asn=salida.asn if salida else None,
        support_id=r.support_id, mensaje=r.mensaje, html_ref=html_ref, detalle=r.detalle, ofertas=r.ofertas,
    )

    # 6. Reacción.
    aviso = None
    if r.estado in (cl.SIN_CITA, cl.HAY_CITA):
        breaker.cerrar(conn)
    if r.estado == cl.HAY_CITA:
        estado.en_manos_de_persona = True  # la sesión se queda abierta para la persona (1d)
        log.warning("%s: HAY_CITA (%s); la sesión queda para la persona", objetivo.nombre, ", ".join(r.ofertas))
    elif r.estado == cl.SIN_CITA and hasta == "acCitar":
        pass  # se mantiene la sesión para la siguiente consulta
    else:
        cerrar(estado)
        if r.estado == cl.WAF_RECHAZO:
            breaker.abrir(conn, cl.WAF_RECHAZO, params.breaker_espera_s, params.breaker_factor, params.breaker_max_s)
        elif r.estado in (cl.CAPTCHA, cl.DESCONOCIDO):
            breaker.abrir(conn, r.estado, params.breaker_desconocido_s)
        elif r.estado in (cl.ERROR_ICP, cl.ERROR_RED):
            _, n = consultas.racha(conn, objetivo.busqueda_id)
            if n == params.error_icp_umbral:
                aviso = f"{n} {r.estado} seguidos en {objetivo.nombre}"
                log.warning(aviso)  # el aviso por ntfy llega en el paso 1d
    estado.u = azar.random()
    log.info("%s: %s en %s (%.1f s)", objetivo.nombre, r.estado, r.paso_alcanzado, r.duracion_s)
    return Consulta(r.estado, cid, r, aviso=aviso, html_ref=html_ref)
