"""Actividad del sistema, pestaña Resumen (fase 2d-3a, docs/cms-maquetas.md §6.10;
decisiones del usuario, 04/12/2026).

Solo lectura de la base: breaker (`breaker_evento`), problemas avisados
(`aviso_problema`), búsquedas (`busqueda_evento`), versiones de parámetros (`parametro`),
avisos de ntfy (`aviso`, motor 0021) y la salida (`consulta`). Los eventos de clientes
(`titular_evento`) no salen aquí: ya están en su ficha.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any

import psycopg

from cita_watcher import breaker
from cita_watcher.tiempo import MADRID

from panel import lecturas_parametros

DIAS_BREAKER = 7
HORAS_AVISOS = 24  # un aviso no entregado pide atención durante este tiempo (como lecturas.cabecera)

TIPOS = (
    ("todos", "Todos"), ("breaker", "Breaker"), ("busquedas", "Búsquedas"), ("parametros", "Parámetros"),
    ("salida", "Salida"), ("problemas", "Problemas"), ("avisos", "Avisos ntfy"),
)
ORIGENES = (("todos", "Todos"), ("motor", "Motor"), ("cli", "CLI"), ("cms", "CMS"))

TEXTO_EVENTO_BUSQUEDA = {
    "alta": "alta", "activada": "activada", "desactivada": "pausada", "titular_baja": "baja del cliente",
    "cita_anulada": "cita anulada: búsqueda ANULADA", "reabierta": "pasada a pausada", "archivada": "borrada (archivada)",
    "modo_reservar": "ante una cita: reservar", "modo_detectar": "ante una cita: solo avisar",  # 0029
    "motor": "cambio de motor",  # 0032
}
TEXTO_PROBLEMA = {"salida": "salida no verificada", "waf": "ICP bloqueado (WAF)",
                  "pagina": "página inesperada", "racha": "racha de errores de ICP",
                  "trabajador": "fallo interno del motor", "parado": "motor parado",  # parado: 0033
                  "justificante": "justificante sin subir a la base"}  # 0035 (4d)


# --- Indicadores ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Indicadores:
    breaker_hasta: datetime | None
    ultimo_cierre: datetime | None
    aperturas: int  # últimos 7 días
    minutos_bloqueados: int
    problemas_abiertos: int
    avisos_fallidos: int  # últimas 24 h
    asn: int | None
    asn_esperado: int | None
    salida_instante: datetime | None
    salida_ok: bool | None
    fallos_salida_hoy: int

    @property
    def atencion(self) -> int:
        return (1 if self.breaker_hasta else 0) + self.problemas_abiertos + self.avisos_fallidos \
            + (1 if self.salida_ok is False else 0)


def avisos_fallidos(conn: psycopg.Connection) -> int:
    fila = conn.execute(
        "SELECT count(*) FROM aviso WHERE NOT entregado AND instante > now() - make_interval(hours => %s)",
        (HORAS_AVISOS,),
    ).fetchone()
    return int(fila[0]) if fila else 0


def _inicio_dia(d: date) -> datetime:
    return datetime.combine(d, time(0), MADRID)


def indicadores(conn: psycopg.Connection, ahora: datetime, asn_esperado: int | None,
                salida: tuple[int | None, datetime | None, bool | None]) -> Indicadores:
    desde = ahora - timedelta(days=DIAS_BREAKER)
    aperturas, segundos = conn.execute(
        """
        SELECT count(*) FILTER (WHERE abierto >= %(desde)s),
               coalesce(sum(extract(epoch FROM
                   least(abierto + espera, coalesce(cerrado, 'infinity'), %(ahora)s) - greatest(abierto, %(desde)s)
               )) FILTER (WHERE least(abierto + espera, coalesce(cerrado, 'infinity')) > %(desde)s), 0)
        FROM breaker_evento
        """,
        {"desde": desde, "ahora": ahora},
    ).fetchone()  # type: ignore[misc]
    ultimo_cierre = conn.execute(
        "SELECT max(least(abierto + espera, coalesce(cerrado, 'infinity'))) FROM breaker_evento "
        "WHERE least(abierto + espera, coalesce(cerrado, 'infinity')) <= %s", (ahora,),
    ).fetchone()[0]  # type: ignore[index]
    problemas = conn.execute("SELECT count(*) FROM aviso_problema WHERE resuelto IS NULL").fetchone()[0]  # type: ignore[index]
    fallos = conn.execute(
        "SELECT count(*) FROM consulta WHERE estado = 'PREVIA_FALLIDA' AND inicio >= %s",
        (_inicio_dia(ahora.astimezone(MADRID).date()),),
    ).fetchone()[0]  # type: ignore[index]
    asn, instante, ok = salida
    return Indicadores(
        breaker.abierto_hasta(conn), ultimo_cierre, int(aperturas), round(float(segundos) / 60),
        int(problemas), avisos_fallidos(conn), asn, asn_esperado, instante, ok, int(fallos),
    )


# --- Breaker de 7 días, como tramos sobre 24 h ----------------------------------------------

@dataclass(frozen=True)
class Tramo:
    x: str  # % del día
    w: str
    titulo: str


@dataclass(frozen=True)
class DiaBreaker:
    dia: date
    tramos: list[Tramo]
    minutos: int


def _hhmm(t: datetime) -> str:
    return f"{t.astimezone(MADRID):%H:%M}"


def breaker_dias(conn: psycopg.Connection, ahora: datetime) -> list[DiaBreaker]:
    """Los últimos 7 días (hoy el último) con el tiempo bloqueado de cada uno."""
    hoy = ahora.astimezone(MADRID).date()
    dias = [hoy - timedelta(days=i) for i in range(DIAS_BREAKER - 1, -1, -1)]
    inicio = _inicio_dia(dias[0])
    pausas = conn.execute(
        """
        SELECT abierto, least(abierto + espera, coalesce(cerrado, 'infinity'), %(ahora)s), causa
        FROM breaker_evento
        WHERE least(abierto + espera, coalesce(cerrado, 'infinity')) > %(inicio)s AND abierto <= %(ahora)s
        ORDER BY abierto
        """,
        {"inicio": inicio, "ahora": ahora},
    ).fetchall()
    salida = []
    for d in dias:
        a, b = _inicio_dia(d), _inicio_dia(d + timedelta(days=1))
        total = (b - a).total_seconds()  # 23 o 25 h en los cambios de hora
        tramos, segundos = [], 0.0
        for abierto, fin, causa in pausas:
            ini, fin_dia = max(abierto, a), min(fin, b)
            if fin_dia <= ini:
                continue
            segundos += (fin_dia - ini).total_seconds()
            x = (ini - a).total_seconds() / total * 100
            w = max((fin_dia - ini).total_seconds() / total * 100, 0.4)  # que se vea aunque sea 1 min
            tramos.append(Tramo(f"{x:.2f}%", f"{w:.2f}%", f"{causa} · {_hhmm(ini)}–{_hhmm(fin_dia)}"))
        salida.append(DiaBreaker(d, tramos, round(segundos / 60)))
    return salida


# --- Eventos unificados ---------------------------------------------------------------------

@dataclass(frozen=True)
class Evento:
    instante: datetime
    tipo: str
    quien: str
    texto: str
    origen: str  # motor | cli | cms
    grave: bool = False


# Una sola consulta: (instante, tipo, quien, evento, detalle, origen, grave). Los textos se
# componen en Python. La clave de los problemas de una búsqueda lleva su id: se cambia por
# el nombre (nunca datos personales: el nombre de la búsqueda ya sale en los logs).
_EVENTOS = """
WITH varios AS (SELECT count(*) > 1 AS si FROM motor),  -- 4b: con más de un motor, se dice cuál
ev AS (
    SELECT abierto AS instante, 'breaker' AS tipo,
           causa || CASE WHEN (SELECT si FROM varios) THEN ' · ' || motor ELSE '' END AS quien, 'abierto' AS evento,
           extract(epoch FROM espera)::text AS detalle, 'motor' AS origen, true AS grave
    FROM breaker_evento
    UNION ALL
    SELECT least(abierto + espera, coalesce(cerrado, 'infinity')), 'breaker',
           causa || CASE WHEN (SELECT si FROM varios) THEN ' · ' || motor ELSE '' END,
           CASE WHEN cerrado IS NOT NULL AND cerrado < abierto + espera THEN 'cerrado' ELSE 'fin de la pausa' END,
           NULL, 'motor', false
    FROM breaker_evento WHERE least(abierto + espera, coalesce(cerrado, 'infinity')) <= now()
    UNION ALL
    SELECT e.instante, 'busquedas', b.nombre, e.evento, NULL,
           CASE e.origen WHEN 'cms' THEN 'cms' WHEN 'cli' THEN 'cli' ELSE 'motor' END, false
    FROM busqueda_evento e JOIN busqueda b ON b.id = e.busqueda_id
    UNION ALL
    SELECT lower(p.vigencia), 'parametros', p.nombre, 'nueva versión', p.valor::text,
           coalesce(p.origen, 'cli'), false
    FROM parametro p
    UNION ALL
    SELECT a.desde, CASE WHEN a.clave = 'salida' THEN 'salida' ELSE 'problemas' END,
           coalesce(b.nombre, CASE WHEN (SELECT si FROM varios) OR a.clave IN ('parado', 'justificante')
                              THEN a.motor END, ''),
           split_part(a.clave, ':', 1), 'abierto', 'motor', true
    FROM aviso_problema a LEFT JOIN busqueda b
        ON b.id = CASE WHEN a.clave ~ ':' THEN split_part(a.clave, ':', 2)::int END
    UNION ALL
    SELECT a.resuelto, CASE WHEN a.clave = 'salida' THEN 'salida' ELSE 'problemas' END,
           coalesce(b.nombre, CASE WHEN (SELECT si FROM varios) OR a.clave IN ('parado', 'justificante')
                              THEN a.motor END, ''),
           split_part(a.clave, ':', 1), 'resuelto', 'motor', false
    FROM aviso_problema a LEFT JOIN busqueda b
        ON b.id = CASE WHEN a.clave ~ ':' THEN split_part(a.clave, ':', 2)::int END
    WHERE a.resuelto IS NOT NULL
    UNION ALL
    SELECT instante, 'avisos', canal, titulo, error, 'motor', NOT entregado
    FROM aviso
)
"""


def _filtro(tipo: str, origen: str) -> tuple[str, dict[str, Any]]:
    return (
        "instante >= %(inicio)s AND instante < %(fin)s"
        " AND (%(origen)s = 'todos' OR origen = %(origen)s)"
        + (" AND tipo = %(tipo)s" if tipo != "todos" else ""),
        {"tipo": tipo, "origen": origen},
    )


def cuentas_eventos(conn: psycopg.Connection, inicio: datetime, fin: datetime, origen: str) -> dict[str, int]:
    """Recuento por tipo (respeta el periodo y el origen), con el total en «todos»."""
    where, args = _filtro("todos", origen)
    cuentas = {t: 0 for t, _ in TIPOS}
    for tipo, n in conn.execute(
        _EVENTOS + f"SELECT tipo, count(*) FROM ev WHERE {where} GROUP BY tipo",
        {**args, "inicio": inicio, "fin": fin},
    ):
        cuentas[tipo] = int(n)
    cuentas["todos"] = sum(n for t, n in cuentas.items() if t != "todos")
    return cuentas


def _duracion(segundos: float) -> str:
    if segundos >= 3600:
        return f"{segundos / 3600:g} h".replace(".", ",")
    if segundos >= 60:
        return f"{segundos / 60:g} min".replace(".", ",")
    return f"{segundos:g} s"


def _texto(tipo: str, quien: str, evento: str, detalle: str | None) -> tuple[str, str]:
    """(quién, qué) legibles."""
    if tipo == "breaker":
        if evento == "abierto" and detalle:
            return quien, f"abierto · pausa de {_duracion(float(detalle))}"
        return quien, evento
    if tipo == "busquedas":
        return quien, TEXTO_EVENTO_BUSQUEDA.get(evento, evento)
    if tipo == "parametros":
        try:
            valor = lecturas_parametros.valor_legible(quien, json.loads(detalle or "null"))
        except ValueError:
            valor = ""
        return quien, f"nueva versión: {valor[:80]}" if valor else "nueva versión"
    if tipo in ("salida", "problemas"):
        que = TEXTO_PROBLEMA.get(evento, evento)
        return quien or "—", f"{que}: {'se abre' if detalle == 'abierto' else 'resuelto'}"
    if tipo == "avisos":
        return quien, evento + (f" · no entregado ({detalle})" if detalle else "")
    return quien, evento


def eventos(conn: psycopg.Connection, inicio: datetime, fin: datetime, tipo: str, origen: str,
            limite: int, offset: int) -> list[Evento]:
    where, args = _filtro(tipo, origen)
    filas = conn.execute(
        _EVENTOS + f"SELECT * FROM ev WHERE {where} ORDER BY instante DESC, tipo LIMIT %(l)s OFFSET %(o)s",
        {**args, "inicio": inicio, "fin": fin, "l": limite, "o": offset},
    ).fetchall()
    salida = []
    for instante, t, quien, evento, detalle, ori, grave in filas:
        q, texto = _texto(t, quien, evento, detalle)
        salida.append(Evento(instante, t, q, texto, ori, bool(grave)))
    return salida
