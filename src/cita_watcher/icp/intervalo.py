"""Suelo global entre consultas a ICP (parámetro `intervalo.minimo_s`, dinámico).

Sustituye al intervalo fijo de 5 minutos (decisión del 24/11/2026). El suelo sale de la
tabla `parametro` en cada reserva; si no hay fila vigente, INTERVALO_POR_DEFECTO. La
cadencia de cada franja horaria (más lenta) la decide el planificador; esto solo impide
que dos consultas, de cualquier proceso, salgan más juntas que el suelo.

Se comprueba en PostgreSQL (tabla icp_recorrido) y no en memoria, porque `vigilar` y
`probar` son procesos distintos. La reserva se hace antes de tocar ICP, bajo un
advisory lock de transacción, con el reloj de la base.

Además, entre dos **sesiones nuevas** (navegador nuevo; F5 limita estas por IP) tiene que
pasar `sesion.nueva_min_s` (0015), contando todas las búsquedas y `probar`:
`icp_recorrido.sesion_nueva`. Se comprueba en la misma reserva, bajo el mismo lock.

Desde la 0031 (fase 3c) es también la última barrera del motor concurrente, bajo el mismo
lock: con el breaker abierto no se reserva (`BreakerAbierto`), y no puede haber más
recorridos en curso (`icp_recorrido.fin` NULL) que `motor.concurrencia_max`
(`ConcurrenciaNoCumplida`). Quien reserva marca el fin con `terminar` al acabar la
consulta (antes de la reserva, que no ocupa plaza). Un recorrido sin fin de hace más de
`motor.consulta_max_s` (motor caído, trabajador colgado) no cuenta.

Desde la 0032 (fase 4a, motores distribuidos) todo esto se cuenta **por motor** (cada uno
es una IP de salida): `icp_recorrido.motor` y `breaker_evento.motor`. Sin `motor`, el de
este proceso (`CITA_MOTOR`, config.motor). El lock sigue siendo uno solo: dura
milisegundos y así los turnos no cambian.

`PermisoRecorrido` solo se obtiene con `reservar` y vale para **una** consulta; el
cliente de ICP lo exige para abrir la sesión y para cada consulta que repite dentro de
ella. Un test comprueba que ningún otro módulo de src/ lo construye.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from datetime import datetime, timedelta

import psycopg

from cita_watcher import config
from cita_watcher.errores import ErrorUsuario

# Si la tabla `parametro` no tiene `intervalo.minimo_s` vigente, y también suelo duro: un
# valor menor (metido a mano con SQL, sin pasar por `parametro fijar`) no lo baja. Igual
# que datos.parametros.INTERVALO_MINIMO_S (decisión del 01/12/2026; lo comprueba un test).
INTERVALO_POR_DEFECTO = timedelta(seconds=20)
# Si la tabla `parametro` no tiene `sesion.nueva_min_s` vigente (0015).
SESION_NUEVA_POR_DEFECTO = timedelta(seconds=600)
# Si la tabla `parametro` no tiene los del motor concurrente (0030, 0031).
CONCURRENCIA_POR_DEFECTO = 1
CONSULTA_MAX_POR_DEFECTO = timedelta(seconds=180)
log = logging.getLogger(__name__)

LOCK_RECORRIDO = 2_481_126_002
ORIGENES = ("vigilar", "probar", "reconocer")  # reconocer: 0027 (2f-3)


class IntervaloNoCumplido(ErrorUsuario):
    """Aún no ha pasado el suelo global desde la última consulta. No se toca ICP."""

    def __init__(self, restante: timedelta) -> None:
        self.restante = restante
        segundos = max(1, math.ceil(restante.total_seconds()))
        super().__init__(
            f"intervalo mínimo global: faltan {segundos} s para el siguiente recorrido contra ICP"
        )


class SesionNuevaNoCumplida(IntervaloNoCumplido):
    """Aún no ha pasado `sesion.nueva_min_s` desde la última sesión nueva. No se toca ICP."""

    def __init__(self, restante: timedelta) -> None:
        super().__init__(restante)
        segundos = max(1, math.ceil(restante.total_seconds()))
        self.args = (
            f"sesiones nuevas frente a F5: faltan {segundos} s para abrir otro navegador en ICP "
            "(sesion.nueva_min_s)",
        )

    def __str__(self) -> str:
        return str(self.args[0])


class BreakerAbierto(IntervaloNoCumplido):
    """El breaker está abierto (0031: también lo comprueba la base). No se toca ICP."""

    def __init__(self, restante: timedelta) -> None:
        super().__init__(restante)
        segundos = max(1, math.ceil(restante.total_seconds()))
        self.args = (f"breaker abierto: faltan {segundos} s para volver a tocar ICP",)

    def __str__(self) -> str:
        return str(self.args[0])


class ConcurrenciaNoCumplida(IntervaloNoCumplido):
    """Ya hay `motor.concurrencia_max` recorridos en curso (0031). No se toca ICP."""

    def __init__(self, restante: timedelta, en_curso: int) -> None:
        super().__init__(restante)
        self.en_curso = en_curso
        self.args = (f"{en_curso} consulta(s) en curso contra ICP (motor.concurrencia_max): espera",)

    def __str__(self) -> str:
        return str(self.args[0])


@dataclass(frozen=True)
class PermisoRecorrido:
    id: int
    inicio: datetime
    origen: str
    motor: str = ""


def minimo(conn: psycopg.Connection) -> timedelta:
    """Suelo vigente (`intervalo.minimo_s` de la tabla `parametro`), nunca menor de 20 s."""
    fila = conn.execute(
        """
        SELECT valor FROM parametro
        WHERE nombre = 'intervalo.minimo_s' AND vigencia @> clock_timestamp()
        """
    ).fetchone()
    if fila is None or isinstance(fila[0], bool) or not isinstance(fila[0], int | float) or fila[0] <= 0:
        return INTERVALO_POR_DEFECTO
    return max(timedelta(seconds=fila[0]), INTERVALO_POR_DEFECTO)


def _numero(conn: psycopg.Connection, nombre: str) -> float | None:
    fila = conn.execute(
        "SELECT valor FROM parametro WHERE nombre = %s AND vigencia @> clock_timestamp()", (nombre,)
    ).fetchone()
    if fila is None or isinstance(fila[0], bool) or not isinstance(fila[0], int | float) or fila[0] <= 0:
        return None
    return fila[0]


def concurrencia_max(conn: psycopg.Connection) -> int:
    """`motor.concurrencia_max` vigente (0031); 1 si no hay."""
    v = _numero(conn, "motor.concurrencia_max")
    return int(v) if v is not None else CONCURRENCIA_POR_DEFECTO


def consulta_max(conn: psycopg.Connection) -> timedelta:
    """`motor.consulta_max_s` vigente (0030): un recorrido sin fin más viejo no cuenta."""
    v = _numero(conn, "motor.consulta_max_s")
    return timedelta(seconds=v) if v is not None else CONSULTA_MAX_POR_DEFECTO


def _motor(motor: str | None) -> str:
    return motor if motor is not None else config.motor()


def en_curso(conn: psycopg.Connection, motor: str | None = None) -> int:
    """Recorridos en curso del motor: sin fin y más recientes que `motor.consulta_max_s`."""
    fila = conn.execute(
        "SELECT count(*) FROM icp_recorrido WHERE motor = %s AND fin IS NULL AND inicio > clock_timestamp() - %s",
        (_motor(motor), consulta_max(conn)),
    ).fetchone()
    return int(fila[0]) if fila else 0


def _breaker_restante(conn: psycopg.Connection, motor: str) -> timedelta:
    # Como breaker.abierto_hasta (sin importarlo: icp/ no depende del resto del motor).
    fila = conn.execute(
        """
        SELECT max(abierto + espera) - clock_timestamp() FROM breaker_evento
        WHERE motor = %s AND cerrado IS NULL AND abierto + espera > clock_timestamp()
        """,
        (motor,),
    ).fetchone()
    falta = fila[0] if fila else None
    return falta if falta is not None and falta > timedelta(0) else timedelta(0)


def minimo_sesion_nueva(conn: psycopg.Connection) -> timedelta:
    """`sesion.nueva_min_s` vigente (0015)."""
    fila = conn.execute(
        """
        SELECT valor FROM parametro
        WHERE nombre = 'sesion.nueva_min_s' AND vigencia @> clock_timestamp()
        """
    ).fetchone()
    if fila is None or isinstance(fila[0], bool) or not isinstance(fila[0], int | float) or fila[0] <= 0:
        return SESION_NUEVA_POR_DEFECTO
    return timedelta(seconds=fila[0])


def ultima_sesion_nueva(conn: psycopg.Connection, motor: str | None = None) -> datetime | None:
    fila = conn.execute(
        "SELECT max(inicio) FROM icp_recorrido WHERE motor = %s AND sesion_nueva", (_motor(motor),)
    ).fetchone()
    return fila[0] if fila else None


def ultimo_inicio(conn: psycopg.Connection, motor: str | None = None) -> datetime | None:
    """Inicio del último recorrido del motor (para el suelo entre consultas)."""
    fila = conn.execute("SELECT max(inicio) FROM icp_recorrido WHERE motor = %s", (_motor(motor),)).fetchone()
    return fila[0] if fila else None


def restante_sesion_nueva(conn: psycopg.Connection, motor: str | None = None) -> timedelta:
    """Tiempo que falta para poder abrir otro navegador en el motor (cero si ya se puede)."""
    fila = conn.execute(
        "SELECT max(inicio) + %s - clock_timestamp() FROM icp_recorrido WHERE motor = %s AND sesion_nueva",
        (minimo_sesion_nueva(conn), _motor(motor)),
    ).fetchone()
    falta = fila[0] if fila else None
    return falta if falta is not None and falta > timedelta(0) else timedelta(0)


def restante(conn: psycopg.Connection, motor: str | None = None) -> timedelta:
    """Tiempo que falta para poder hacer otra consulta en el motor (cero si ya se puede)."""
    fila = conn.execute(
        "SELECT max(inicio) + %s - clock_timestamp() FROM icp_recorrido WHERE motor = %s",
        (minimo(conn), _motor(motor)),
    ).fetchone()
    falta = fila[0] if fila else None
    return falta if falta is not None and falta > timedelta(0) else timedelta(0)


def reservar(
    conn: psycopg.Connection,
    origen: str,
    busqueda_id: int | None = None,
    *,
    sesion_nueva: bool = False,
    motor: str | None = None,
) -> PermisoRecorrido:
    """Registra un recorrido nuevo o lanza IntervaloNoCumplido sin registrar nada.

    `sesion_nueva`: el recorrido abre un navegador; además del suelo entre consultas,
    exige `sesion.nueva_min_s` desde la última sesión nueva (SesionNuevaNoCumplida).
    Con el breaker abierto, BreakerAbierto; con `motor.concurrencia_max` recorridos en
    curso, ConcurrenciaNoCumplida (0031). El recorrido nace en curso: `terminar` al acabar.

    Un registro con fecha futura (reloj de la base cambiado) también bloquea: cuenta
    desde su inicio, sea el que sea.

    Todo se cuenta con los recorridos y el breaker de `motor` (0032); sin él, el de este
    proceso (CITA_MOTOR).
    """
    if origen not in ORIGENES:
        raise ValueError(f"origen no válido: {origen}")
    motor = _motor(motor)
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK_RECORRIDO,))
        falta = _breaker_restante(conn, motor)
        if falta > timedelta(0):
            raise BreakerAbierto(falta)
        falta = restante(conn, motor)
        if falta > timedelta(0):
            raise IntervaloNoCumplido(falta)
        if sesion_nueva:
            falta = restante_sesion_nueva(conn, motor)
            if falta > timedelta(0):
                raise SesionNuevaNoCumplida(falta)
        n = en_curso(conn, motor)
        if n >= concurrencia_max(conn):
            raise ConcurrenciaNoCumplida(minimo(conn), n)
        fila = conn.execute(
            "INSERT INTO icp_recorrido (origen, busqueda_id, sesion_nueva, fin, motor)"
            " VALUES (%s, %s, %s, NULL, %s) RETURNING id, inicio",
            (origen, busqueda_id, sesion_nueva, motor),
        ).fetchone()
    assert fila is not None
    return PermisoRecorrido(id=fila[0], inicio=fila[1], origen=origen, motor=motor)


def terminar(conn: psycopg.Connection, permiso: PermisoRecorrido) -> None:
    """La consulta contra ICP terminó (bien o mal): deja libre su plaza (0031). Nunca lanza
    por la base: un fallo aquí solo retrasa la plaza hasta `motor.consulta_max_s`."""
    try:
        conn.execute(
            "UPDATE icp_recorrido SET fin = clock_timestamp() WHERE id = %s AND fin IS NULL", (permiso.id,)
        )
    except psycopg.Error as exc:
        log.error("no se pudo marcar el fin del recorrido %s: %s", permiso.id, type(exc).__name__)


def abandonar(conn: psycopg.Connection, motor: str | None = None) -> int:
    """Al arrancar vigilar: los recorridos de vigilar y reconocer de su motor que quedaron
    en curso al pararse se dan por terminados (los de otros motores siguen). Devuelve cuántos."""
    return conn.execute(
        "UPDATE icp_recorrido SET fin = clock_timestamp()"
        " WHERE motor = %s AND fin IS NULL AND origen IN ('vigilar', 'reconocer')",
        (_motor(motor),),
    ).rowcount
