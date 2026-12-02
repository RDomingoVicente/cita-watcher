"""Horarios de las búsquedas, con vigencia [desde, hasta) en tstzrange.

Cambiar un horario es una transacción: cerrar el vigente en el instante efectivo y
abrir el nuevo desde ese instante. Solo puede haber un horario programado (futuro)
a la vez; `--cancelar-programado` lo borra (es el único caso en que se borra una
fila de horario) y reabre el que regía antes.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import datetime, time

import psycopg

from cita_watcher.datos import notificar_cambio
from cita_watcher.errores import ErrorUsuario
from cita_watcher.tiempo import local

log = logging.getLogger(__name__)

# Lo que exige la tabla busqueda_horario (0001). Desde el paso 1c el horario solo marca la
# ventana de actividad: la cadencia la deciden las franjas de la tabla `parametro`.
INTERVALO_MINIMO = 5
INTERVALO_MAXIMO = 24 * 60
# Legado (decisión del 02/12/2026): las columnas siguen en la tabla, pero nadie las usa;
# el CMS no las pide y en la CLI son opcionales. Valores que se guardan si no se dan.
INTERVALO_LEGADO = 5
JITTER_LEGADO = 0
AVISO_CADENCIA = (
    "el intervalo y el jitter del horario ya no marcan la cadencia: la deciden las franjas "
    "de la tabla parametro (python -m cita_watcher parametro listar); el horario solo "
    "marca la ventana de actividad"
)
PATRON_HORA = re.compile(r"^(\d{1,2}):(\d{2})$")


@dataclass(frozen=True)
class Horario:
    dias: tuple[int, ...]
    desde: time
    hasta: time
    intervalo_min: int = INTERVALO_LEGADO
    jitter_min: int = JITTER_LEGADO

    def __post_init__(self) -> None:
        if not self.dias or any(d < 1 or d > 7 for d in self.dias):
            raise ErrorUsuario("días no válidos: ISO 1 (lunes) a 7 (domingo)")
        if self.desde >= self.hasta:
            raise ErrorUsuario("--desde debe ser anterior a --hasta (sin cruzar la medianoche)")
        if not INTERVALO_MINIMO <= self.intervalo_min <= INTERVALO_MAXIMO:
            raise ErrorUsuario(f"--intervalo debe estar entre {INTERVALO_MINIMO} y {INTERVALO_MAXIMO} minutos")
        if not 0 <= self.jitter_min < self.intervalo_min:
            raise ErrorUsuario("--jitter debe ser 0 o mayor y menor que --intervalo")

    @property
    def avisos(self) -> list[str]:
        return [AVISO_CADENCIA]

    def ventana(self) -> str:
        """Días y horas de actividad (lo único que cuenta del horario: AVISO_CADENCIA)."""
        return f"días {formatear_dias(self.dias)}, {self.desde:%H:%M}–{self.hasta:%H:%M}"

    def describir(self) -> str:
        return f"{self.ventana()}, cada {self.intervalo_min}±{self.jitter_min} min"


def analizar_dias(texto: str) -> tuple[int, ...]:
    """«1-5», «1,3,5», «6-7», «1-3,6» → (1, 2, 3, 6)."""
    dias: set[int] = set()
    for parte in texto.replace(" ", "").split(","):
        m = re.fullmatch(r"([1-7])(?:-([1-7]))?", parte)
        if not m:
            raise ErrorUsuario("--dias no válido: rangos y listas ISO 1–7, como 1-5, 1,3,5 o 6-7")
        inicio = int(m.group(1))
        fin = int(m.group(2) or inicio)
        if fin < inicio:
            raise ErrorUsuario("--dias no válido: rango invertido")
        dias.update(range(inicio, fin + 1))
    return tuple(sorted(dias))


def formatear_dias(dias: tuple[int, ...] | list[int]) -> str:
    """(1, 2, 3, 6) → «1-3,6»."""
    partes: list[str] = []
    ordenados = sorted(set(dias))
    i = 0
    while i < len(ordenados):
        j = i
        while j + 1 < len(ordenados) and ordenados[j + 1] == ordenados[j] + 1:
            j += 1
        partes.append(str(ordenados[i]) if i == j else f"{ordenados[i]}-{ordenados[j]}")
        i = j + 1
    return ",".join(partes)


def analizar_hora(texto: str, opcion: str) -> time:
    m = PATRON_HORA.match(texto.strip())
    if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
        raise ErrorUsuario(f"{opcion} no válido: usa HH:MM entre 00:00 y 23:59")
    return time(int(m.group(1)), int(m.group(2)))


def _bloquear_busqueda(conn: psycopg.Connection, nombre: str) -> tuple[int, bool]:
    fila = conn.execute("SELECT id, activa FROM busqueda WHERE nombre = %s FOR UPDATE", (nombre,)).fetchone()
    if not fila:
        raise ErrorUsuario(f"no existe la búsqueda {nombre}")
    return fila[0], fila[1]


def _programado(conn: psycopg.Connection, busqueda_id: int) -> tuple[int, datetime] | None:
    fila = conn.execute(
        "SELECT id, lower(vigencia) FROM busqueda_horario WHERE busqueda_id = %s AND lower(vigencia) > now()",
        (busqueda_id,),
    ).fetchone()
    return (fila[0], fila[1]) if fila else None


def establecer(
    conn: psycopg.Connection, nombre: str, horario: Horario, efectivo: datetime | None = None
) -> datetime:
    """Cierra el horario vigente y abre el nuevo desde `efectivo` (o desde ahora).

    Devuelve el instante efectivo.
    """
    with conn.transaction():
        busqueda_id, _ = _bloquear_busqueda(conn, nombre)
        if efectivo is not None:
            fila = conn.execute("SELECT %s::timestamptz > now()", (efectivo,)).fetchone()
            if not fila or not fila[0]:
                raise ErrorUsuario("el instante efectivo ya ha pasado: usa uno futuro o quita --efectivo")
        programado = _programado(conn, busqueda_id)
        if programado:
            raise ErrorUsuario(
                f"la búsqueda {nombre} ya tiene un horario programado desde {local(programado[1])}; "
                f"cancélalo antes con: busqueda horario {nombre} --cancelar-programado"
            )
        fila = conn.execute("SELECT coalesce(%s::timestamptz, now())", (efectivo,)).fetchone()
        assert fila is not None
        instante: datetime = fila[0]
        conn.execute(
            """
            UPDATE busqueda_horario SET vigencia = tstzrange(lower(vigencia), %s, '[)')
            WHERE busqueda_id = %s AND upper_inf(vigencia)
            """,
            (instante, busqueda_id),
        )
        conn.execute(
            """
            INSERT INTO busqueda_horario (busqueda_id, vigencia, dias, desde, hasta, intervalo_min, jitter_min)
            VALUES (%s, tstzrange(%s, NULL, '[)'), %s::smallint[], %s, %s, %s, %s)
            """,
            (
                busqueda_id,
                instante,
                list(horario.dias),
                horario.desde,
                horario.hasta,
                horario.intervalo_min,
                horario.jitter_min,
            ),
        )
        notificar_cambio(conn)
    log.info("búsqueda %s: horario %s desde %s", nombre, horario.describir(), local(instante))
    return instante


def cancelar_programado(conn: psycopg.Connection, nombre: str) -> datetime:
    """Borra el horario futuro que nunca llegó a regir y reabre el anterior.

    Devuelve el instante desde el que estaba programado.
    """
    with conn.transaction():
        busqueda_id, activa = _bloquear_busqueda(conn, nombre)
        programado = _programado(conn, busqueda_id)
        if not programado:
            raise ErrorUsuario(f"la búsqueda {nombre} no tiene ningún horario programado")
        horario_id, desde = programado
        anterior = conn.execute(
            "SELECT id FROM busqueda_horario WHERE busqueda_id = %s AND upper(vigencia) = %s",
            (busqueda_id, desde),
        ).fetchone()
        if anterior is None and activa:
            raise ErrorUsuario(
                f"la búsqueda {nombre} está activa y ese es su único horario: desactívala antes"
            )
        conn.execute("DELETE FROM busqueda_horario WHERE id = %s", (horario_id,))
        if anterior is not None:
            conn.execute(
                "UPDATE busqueda_horario SET vigencia = tstzrange(lower(vigencia), NULL, '[)') WHERE id = %s",
                (anterior[0],),
            )
        notificar_cambio(conn)
    log.info("búsqueda %s: cancelado el horario programado desde %s", nombre, local(desde))
    return desde


def tiene_vigente_o_programado(conn: psycopg.Connection, busqueda_id: int) -> bool:
    fila = conn.execute(
        """
        SELECT EXISTS (SELECT 1 FROM busqueda_horario
                       WHERE busqueda_id = %s AND (upper_inf(vigencia) OR upper(vigencia) > now()))
        """,
        (busqueda_id,),
    ).fetchone()
    return bool(fila and fila[0])


@dataclass(frozen=True)
class FilaHorario:
    desde: datetime
    hasta: datetime | None
    estado: str  # vigente | programado | histórico
    horario: Horario


def historial(conn: psycopg.Connection, nombre: str) -> list[FilaHorario]:
    fila = conn.execute("SELECT id FROM busqueda WHERE nombre = %s", (nombre,)).fetchone()
    if not fila:
        raise ErrorUsuario(f"no existe la búsqueda {nombre}")
    filas = conn.execute(
        """
        SELECT lower(vigencia), upper(vigencia),
               CASE WHEN lower(vigencia) > now() THEN 'programado'
                    WHEN vigencia @> now() THEN 'vigente'
                    ELSE 'histórico' END,
               dias, desde, hasta, intervalo_min, jitter_min
        FROM busqueda_horario WHERE busqueda_id = %s ORDER BY lower(vigencia)
        """,
        (fila[0],),
    ).fetchall()
    return [FilaHorario(f[0], f[1], f[2], Horario(tuple(f[3]), f[4], f[5], f[6], f[7])) for f in filas]
