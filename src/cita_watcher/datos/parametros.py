"""Parámetros de funcionamiento con vigencia (tabla `parametro`, migración 0004).

Cadencia por franja horaria, suelo global entre consultas, breaker, sesión reutilizada,
ASN esperado, reserva automática (0005), espaciado del crawler del catálogo (0008) y
plazo del recordatorio de los avisos de estado (0009), espera del challenge de F5 (0010) y
plazo de la persona tras HAY_CITA (0014), mínimo entre sesiones nuevas (0015), retención
de los logs JSON (0022), vigilancia durante la reserva (0028) y supervisión del motor
(0030: navegadores abiertos y duración máxima de una consulta; 0031: consultas a la vez). El valor es JSON. `fijar` (CLI) y `fijar_varios` (CMS, 2d-2: varios a la vez) cierran el
vigente y abren el nuevo en el mismo instante (se conserva el histórico, con su origen
desde la 0020) y avisan por NOTIFY para que `vigilar` los relea.

ASN esperado: manda la tabla; si no se puede leer, ASN_ESPERADO del `.env`.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from cita_watcher.datos import notificar_cambio
from cita_watcher.errores import ErrorConfiguracion, ErrorUsuario
from cita_watcher.planificador import Franja, franja_desde_json

# Suelo duro de `intervalo.minimo_s` (decisión del usuario, 01/12/2026): ni la CLI ni el
# CMS pueden bajarlo de aquí. Es un freno contra ráfagas entre consultas; el ritmo frente
# a F5 (sesiones nuevas por IP) lo marcan las franjas y, más adelante, su propio límite.
# Se valida también al cargar: el NAS tenía 20 el 01/12/2026.
INTERVALO_MINIMO_S = 20

NOMBRES = (
    "asn.esperado",
    "intervalo.minimo_s",
    "frecuencia.franjas",
    "frecuencia.por_defecto",
    "sesion.max_consultas",
    "sesion.max_s",
    "salida.revalidar_s",
    "breaker.espera_s",
    "breaker.factor",
    "breaker.max_s",
    "breaker.desconocido_s",
    "breaker.memoria_s",
    "error_icp.umbral",
    "reserva.automatica",
    "reserva.max_s",
    "reserva.espera_persona_s",
    "reserva.captcha_quieto_s",
    "reserva.captcha_min_caracteres",
    "catalogo.espera_s",
    "catalogo.pausa_rechazo_s",
    "avisos.recordatorio_s",
    "icp.espera_challenge_s",
    "sesion.repetir_sin_aceptar",
    "reserva.relevo_max_s",
    "sesion.nueva_min_s",
    "logs.retencion_dias",
    "reserva.vigilar_durante",
    "motor.navegadores_max",
    "motor.consulta_max_s",
    "motor.concurrencia_max",
    "motor.parado_aviso_s",
)


@dataclass(frozen=True)
class Parametros:
    asn_esperado: int
    intervalo_minimo_s: float
    franjas: tuple[Franja, ...]
    por_defecto: Franja
    sesion_max_consultas: int
    sesion_max_s: float
    salida_revalidar_s: float
    breaker_espera_s: float
    breaker_factor: float
    breaker_max_s: float
    breaker_desconocido_s: float
    error_icp_umbral: int
    reserva_automatica: bool
    reserva_max_s: float
    reserva_espera_persona_s: float
    reserva_captcha_quieto_s: float
    reserva_captcha_min_caracteres: int
    catalogo_espera_s: float  # herramientas/catalogo_tramites.py, entre provincias (0008)
    catalogo_pausa_rechazo_s: float  # sin tocar ICP tras un WAF_RECHAZO del crawler (0008)
    avisos_recordatorio_s: float  # un problema que sigue activo se recuerda cada tanto (0009)
    icp_espera_challenge_s: float  # máximo que se espera a que pase el challenge de F5 (0010)
    breaker_memoria_s: float  # un WAF_RECHAZO en esta ventana escala el siguiente (0011)
    sesion_repetir_sin_aceptar: bool  # acCitar sin «Aceptar»: volver a index en la sesión (0012)
    reserva_relevo_max_s: float  # tras HAY_CITA, la sesión queda para la persona como mucho esto (0014)
    sesion_nueva_min_s: float  # entre dos navegadores nuevos, todas las búsquedas y probar (0015)
    logs_retencion_dias: int  # vigilar borra los logs JSON de más días que esto (0022)
    reserva_vigilar_durante: bool  # la reserva en su hilo y vigilar sigue con las demás (0028)
    motor_navegadores_max: int  # navegadores abiertos a la vez en vigilar (0030)
    motor_consulta_max_s: float  # una consulta más larga se da por colgada (0030)
    motor_concurrencia_max: int  # consultas a ICP en curso a la vez, de 1 a 5 (0031)
    motor_parado_aviso_s: float  # sin latido de otro motor tanto tiempo: aviso (0033)

    @classmethod
    def desde(cls, valores: dict[str, Any]) -> Parametros:
        """Valida el conjunto completo; ErrorConfiguracion con el nombre del que falla."""

        def leer(nombre: str) -> Any:
            if nombre not in valores:
                raise ErrorConfiguracion(f"falta el parámetro {nombre} (¿falta migrar?)")
            return valores[nombre]

        def numero(nombre: str, minimo: float, entero: bool = False, maximo: float | None = None) -> Any:
            v = leer(nombre)
            if isinstance(v, bool) or not isinstance(v, int | float) or (entero and not isinstance(v, int)):
                raise ErrorConfiguracion(f"{nombre}: debe ser un número{' entero' if entero else ''}")
            if v < minimo:
                raise ErrorConfiguracion(f"{nombre}: debe ser ≥ {minimo}")
            if maximo is not None and v > maximo:
                raise ErrorConfiguracion(f"{nombre}: debe ser ≤ {maximo}")
            return v

        def booleano(nombre: str) -> bool:
            v = leer(nombre)
            if not isinstance(v, bool):
                raise ErrorConfiguracion(f"{nombre}: debe ser true o false")
            return v

        franjas = leer("frecuencia.franjas")
        if not isinstance(franjas, list):
            raise ErrorConfiguracion("frecuencia.franjas: debe ser una lista de franjas")
        espera = numero("breaker.espera_s", 1)
        maximo = numero("breaker.max_s", 1)
        if maximo < espera:
            raise ErrorConfiguracion("breaker.max_s: debe ser ≥ breaker.espera_s")
        return cls(
            asn_esperado=numero("asn.esperado", 0, entero=True),  # 0: cualquiera (19/12/2026)
            intervalo_minimo_s=numero("intervalo.minimo_s", INTERVALO_MINIMO_S),
            franjas=tuple(franja_desde_json(f) for f in franjas),
            por_defecto=franja_desde_json(leer("frecuencia.por_defecto"), con_horario=False),
            sesion_max_consultas=numero("sesion.max_consultas", 1, entero=True),
            sesion_max_s=numero("sesion.max_s", 1),
            salida_revalidar_s=numero("salida.revalidar_s", 1),
            breaker_espera_s=espera,
            breaker_factor=numero("breaker.factor", 1),
            breaker_max_s=maximo,
            breaker_desconocido_s=numero("breaker.desconocido_s", 1),
            error_icp_umbral=numero("error_icp.umbral", 1, entero=True),
            reserva_automatica=booleano("reserva.automatica"),
            reserva_max_s=numero("reserva.max_s", 30),
            reserva_espera_persona_s=numero("reserva.espera_persona_s", 60),
            reserva_captcha_quieto_s=numero("reserva.captcha_quieto_s", 1),
            reserva_captcha_min_caracteres=numero("reserva.captcha_min_caracteres", 1, entero=True),
            catalogo_espera_s=numero("catalogo.espera_s", 30),
            catalogo_pausa_rechazo_s=numero("catalogo.pausa_rechazo_s", 3600),
            avisos_recordatorio_s=numero("avisos.recordatorio_s", 3600),
            icp_espera_challenge_s=numero("icp.espera_challenge_s", 5),
            breaker_memoria_s=numero("breaker.memoria_s", 0),
            sesion_repetir_sin_aceptar=booleano("sesion.repetir_sin_aceptar"),
            reserva_relevo_max_s=numero("reserva.relevo_max_s", 60),
            sesion_nueva_min_s=numero("sesion.nueva_min_s", 60),
            logs_retencion_dias=numero("logs.retencion_dias", 1, entero=True),
            reserva_vigilar_durante=booleano("reserva.vigilar_durante"),
            motor_navegadores_max=numero("motor.navegadores_max", 1, entero=True),
            motor_consulta_max_s=numero("motor.consulta_max_s", 60),
            motor_concurrencia_max=numero("motor.concurrencia_max", 1, entero=True, maximo=5),
            motor_parado_aviso_s=numero("motor.parado_aviso_s", 180, maximo=3600),
        )


def _asn_entorno() -> int | None:
    texto = os.environ.get("ASN_ESPERADO", "").strip()
    return int(texto) if texto.isdigit() else None


def vigentes(conn: psycopg.Connection) -> dict[str, Any]:
    filas = conn.execute(
        "SELECT nombre, valor FROM parametro WHERE vigencia @> clock_timestamp()"
    ).fetchall()
    return dict(filas)


def cargar(conn: psycopg.Connection) -> Parametros:
    valores = vigentes(conn)
    if "asn.esperado" not in valores and (asn := _asn_entorno()) is not None:
        valores["asn.esperado"] = asn  # .env como respaldo
    return Parametros.desde(valores)


def asn_esperado(conn: psycopg.Connection | None) -> int | None:
    """ASN de la tabla; si no se puede leer (sin conexión o sin fila), el del `.env`."""
    if conn is not None:
        try:
            fila = conn.execute(
                "SELECT valor FROM parametro WHERE nombre = 'asn.esperado' AND vigencia @> clock_timestamp()"
            ).fetchone()
        except psycopg.Error:
            fila = None
        if fila and isinstance(fila[0], int) and not isinstance(fila[0], bool):
            return fila[0]
    return _asn_entorno()


@dataclass(frozen=True)
class FilaParametro:
    nombre: str
    valor: Any
    desde: datetime


def listar(conn: psycopg.Connection) -> list[FilaParametro]:
    filas = conn.execute(
        """
        SELECT nombre, valor, lower(vigencia) FROM parametro
        WHERE vigencia @> clock_timestamp() ORDER BY nombre
        """
    ).fetchall()
    return [FilaParametro(*f) for f in filas]


def fijar(conn: psycopg.Connection, nombre: str, valor_texto: str, origen: str = "cli") -> Any:
    """Nuevo valor desde ahora (cierra el vigente). Valida el conjunto antes de guardar."""
    if nombre not in NOMBRES:
        raise ErrorUsuario(f"parámetro desconocido: {nombre} (disponibles: {', '.join(NOMBRES)})")
    try:
        valor = json.loads(valor_texto)
    except json.JSONDecodeError:
        raise ErrorUsuario(f"{nombre}: el valor debe ser JSON (números tal cual, textos entre comillas)") from None
    fijar_varios(conn, {nombre: valor}, origen=origen)
    return valor


# Lo que el CMS puede cambiar (fase 2d-2, decisión del usuario del 03/12/2026): las franjas.
# El resto, solo lectura en el CMS (incluido intervalo.minimo_s, el freno de 20 s).
EDITABLES_CMS = ("frecuencia.franjas", "frecuencia.por_defecto")


def fijar_varios(
    conn: psycopg.Connection,
    cambios: dict[str, Any],
    *,
    origen: str,
    solo: tuple[str, ...] | None = None,
    base: dict[str, datetime] | None = None,
) -> datetime | None:
    """Varios parámetros en una transacción: valida el conjunto entero, cierra los vigentes
    y abre los nuevos en el mismo instante, y avisa una sola vez a `vigilar`.

    `cambios`: valores ya decodificados (no texto JSON). Los que no cambian no crean versión.
    `solo`: los nombres que este origen puede tocar (el CMS, EDITABLES_CMS).
    `base`: desde cuándo regía cada uno al empezar a editar (todos los del conjunto, cambien o
    no); si otro cambió alguno entre medias, ErrorUsuario y no se guarda nada. Devuelve el instante, o None si no había cambios."""
    if origen not in ("cli", "cms"):
        raise ValueError(f"origen no válido: {origen}")
    for nombre in cambios:
        if nombre not in NOMBRES:
            raise ErrorUsuario(f"parámetro desconocido: {nombre} (disponibles: {', '.join(NOMBRES)})")
        if solo is not None and nombre not in solo:
            raise ErrorUsuario(f"{nombre}: no se puede cambiar desde aquí")
    with conn.transaction():
        # Con `base`, se comprueban todos los que se editaban juntos (las franjas y el por
        # defecto son un conjunto), aunque alguno no cambie.
        nombres = sorted(set(cambios) | set(base or {}))
        filas = conn.execute(
            "SELECT nombre, valor, lower(vigencia) FROM parametro "
            "WHERE nombre = ANY(%s) AND vigencia @> clock_timestamp() ORDER BY nombre FOR UPDATE",
            (nombres,),
        ).fetchall()
        actuales = {n: (v, d) for n, v, d in filas}
        if base is not None:
            for nombre in nombres:
                desde = actuales.get(nombre, (None, None))[1]
                if base.get(nombre) != desde:
                    raise ErrorUsuario(f"{nombre} ha cambiado mientras lo editabas: vuelve a cargar la página")
        nuevos = {n: v for n, v in cambios.items() if n not in actuales or actuales[n][0] != v}
        try:
            Parametros.desde({**vigentes(conn), **cambios})
        except ErrorConfiguracion as exc:
            raise ErrorUsuario(f"valor no válido: {exc}") from None
        if not nuevos:
            return None
        instante = conn.execute("SELECT clock_timestamp()").fetchone()[0]  # type: ignore[index]
        for nombre, valor in sorted(nuevos.items()):
            conn.execute(
                """
                UPDATE parametro SET vigencia = tstzrange(lower(vigencia), %(t)s, '[)')
                WHERE nombre = %(n)s AND vigencia @> %(t)s
                """,
                {"n": nombre, "t": instante},
            )
            conn.execute(
                "INSERT INTO parametro (nombre, vigencia, valor, origen) VALUES (%s, tstzrange(%s, NULL, '[)'), %s, %s)",
                (nombre, instante, Jsonb(valor), origen),
            )
        notificar_cambio(conn)
    return instante


@dataclass(frozen=True)
class Version:
    valor: Any
    desde: datetime
    hasta: datetime | None  # None: la vigente
    origen: str | None  # cli | cms | None (anterior a la 0020)


def historial(conn: psycopg.Connection, nombre: str) -> list[Version]:
    """Versiones de un parámetro, de la más reciente a la más antigua (sin las futuras)."""
    return [
        Version(*f)
        for f in conn.execute(
            """
            SELECT valor, lower(vigencia), upper(vigencia), origen FROM parametro
            WHERE nombre = %s AND lower(vigencia) <= clock_timestamp()
            ORDER BY lower(vigencia) DESC
            """,
            (nombre,),
        )
    ]
