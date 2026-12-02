"""Lecturas del CMS. Solo SELECT, con el rol cita_cms; donde ya hay una función del motor
(busquedas.listar, parametros.cargar, breaker.abierto_hasta…) se usa esa.

Nada de aquí lee columnas cifradas de `titular`: el rol ni siquiera puede.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime

import psycopg

from cita_watcher import breaker, perfiles, planificador
from cita_watcher.datos import busquedas, parametros
from cita_watcher.datos.horarios import Horario
from cita_watcher.errores import ErrorConfiguracion
from cita_watcher.tiempo import MADRID

from panel.filtros import Periodo

# Estados de consulta que se agrupan como «Incidencias» (docs/cms-maquetas.md §3).
INCIDENCIAS = ("CAPTCHA", "SESION_CADUCADA", "DESCONOCIDO", "ERROR_RED", "PREVIA_FALLIDA", "ERROR_ICP")
FILTROS_CONSULTA = (
    ("todos", "Todos"), ("SIN_CITA", "SIN_CITA"), ("HAY_CITA", "HAY_CITA"), ("inc", "Incidencias"),
    ("WAF_RECHAZO", "WAF_RECHAZO"),
)
FILTROS_BUSQUEDA = (("todas", "Todas"), ("activa", "Activas"), ("pausada", "Pausadas"), ("sin_horario", "Sin horario"))
DIAS_LETRA = {1: "L", 2: "M", 3: "X", 4: "J", 5: "V", 6: "S", 7: "D"}


def clase_estado(estado: str) -> str:
    """Clase CSS de un estado de consulta (cita.css)."""
    if estado == "HAY_CITA":
        return "hay-cita"
    if estado == "SIN_CITA":
        return "sin-cita"
    if estado == "WAF_RECHAZO":
        return "waf"
    return "incidencia"


def describir_dias(dias: tuple[int, ...]) -> str:
    """(1, 2, 3, 4, 5) → «L–V»; (1, 3, 5) → «L,X,V»; (1, 2, 3, 6) → «L–X,S»."""
    partes: list[str] = []
    orden = sorted(set(dias))
    i = 0
    while i < len(orden):
        j = i
        while j + 1 < len(orden) and orden[j + 1] == orden[j] + 1:
            j += 1
        if j - i >= 2:
            partes.append(f"{DIAS_LETRA[orden[i]]}–{DIAS_LETRA[orden[j]]}")
        else:
            partes.extend(DIAS_LETRA[d] for d in orden[i : j + 1])
        i = j + 1
    return ",".join(partes)


def describir_ventana(h: Horario) -> str:
    return f"{describir_dias(h.dias)} {h.desde:%H:%M}–{h.hasta:%H:%M}"


def describir_franja(f: planificador.Franja) -> str:
    """«caliente · 5–8 min» (o en segundos si no son minutos enteros)."""
    if f.min_s % 60 == 0 and f.max_s % 60 == 0:
        return f"{f.nombre} · {int(f.min_s // 60)}–{int(f.max_s // 60)} min"
    return f"{f.nombre} · {int(f.min_s)}–{int(f.max_s)} s"


@dataclass(frozen=True)
class Tramite:
    """Hasta la 2e, el perfil TOML hace de trámite (decisión del 01/12/2026)."""

    perfil: str
    codigo: str
    texto: str
    provincia: str
    oficina: str

    @property
    def etiqueta(self) -> str:
        return f"{self.perfil} · {self.codigo}"


def tramites() -> dict[str, Tramite]:
    return {
        p.id: Tramite(p.id, p.tramite.codigo, p.tramite.texto, p.provincia, p.oficina.texto)
        for p in perfiles.listar_validos()
    }


@dataclass
class FilaBusqueda:
    id: int
    nombre: str
    cliente: str | None
    perfil: str
    tramite: Tramite | None
    activa: bool
    estado: str  # activa | pausada | sin_horario
    ventana: str | None
    nota_ventana: str
    programado_desde: datetime | None
    ultima_consulta: datetime | None
    consultas: int = 0
    ultima_periodo: datetime | None = None
    por_dia: dict[date, int] = field(default_factory=dict)
    incidencia_dia: set[date] = field(default_factory=set)
    barras: list[dict[str, object]] = field(default_factory=list)
    resumen_barras: str = ""


def _ids(conn: psycopg.Connection) -> dict[str, int]:
    return dict(conn.execute("SELECT nombre, id FROM busqueda").fetchall())


def busquedas_del_periodo(conn: psycopg.Connection, periodo: Periodo, ahora: datetime) -> list[FilaBusqueda]:
    """Todas las búsquedas con su ventana, la franja que rige ahora y sus consultas del periodo."""
    try:
        params = parametros.cargar(conn)
    except ErrorConfiguracion:
        params = None
    catalogo = tramites()
    ids = _ids(conn)
    filas: list[FilaBusqueda] = []
    for b in busquedas.listar(conn):
        bid = ids[b.nombre]
        # Vigente o programado: lo mismo que exige busquedas.activar.
        con_horario = b.vigente is not None or b.programado_desde is not None
        estado = "activa" if b.activa else ("pausada" if con_horario else "sin_horario")
        nota = ""
        if b.vigente is not None:
            if not planificador.en_ventana(b.vigente, ahora):
                nota = "fuera de su ventana"
            elif params is not None:
                franja = planificador.franja_actual(ahora, params.franjas, params.por_defecto)
                nota = f"ahora: {describir_franja(franja)}"
        elif b.programado_desde is not None:
            nota = "programada"
        filas.append(FilaBusqueda(
            id=bid, nombre=b.nombre, cliente=b.titular, perfil=b.perfil, tramite=catalogo.get(b.perfil),
            activa=b.activa, estado=estado, ventana=describir_ventana(b.vigente) if b.vigente else None,
            nota_ventana=nota, programado_desde=b.programado_desde, ultima_consulta=b.ultima_consulta,
        ))
    _contar(conn, filas, periodo)
    return filas


def _contar(conn: psycopg.Connection, filas: list[FilaBusqueda], periodo: Periodo) -> None:
    por_id = {f.id: f for f in filas}
    for bid, dia, estado, n, ultima in conn.execute(
        """
        SELECT busqueda_id, dia, estado, n, ultima FROM v_consulta_dia
        WHERE dia BETWEEN %s AND %s
        """,
        (periodo.desde, periodo.hasta),
    ):
        fila = por_id.get(bid)
        if fila is None:
            continue
        fila.consultas += n
        fila.por_dia[dia] = fila.por_dia.get(dia, 0) + n
        if estado in INCIDENCIAS:
            fila.incidencia_dia.add(dia)
        if fila.ultima_periodo is None or ultima > fila.ultima_periodo:
            fila.ultima_periodo = ultima
    maximo = max((n for f in filas for n in f.por_dia.values()), default=0)
    for f in filas:
        f.barras = [
            {
                "dia": d,
                "alto": round(100 * f.por_dia.get(d, 0) / maximo) if maximo else 0,
                "cero": f.por_dia.get(d, 0) == 0,
                "inc": d in f.incidencia_dia,
            }
            for d in periodo.dias
        ]
        n_inc = len(f.incidencia_dia)
        f.resumen_barras = (
            f"{f.consultas} consultas en {periodo.n_dias} días; "
            + (f"incidencias en {n_inc} día{'s' if n_inc != 1 else ''}" if n_inc else "sin incidencias")
        )


@dataclass(frozen=True)
class Indicadores:
    consultas: int
    media_dia: str
    hay_cita: int
    ultima_hay_cita: datetime | None
    incidencias: int
    waf: int
    aperturas_breaker: int
    breaker_hasta: datetime | None


def indicadores(conn: psycopg.Connection, periodo: Periodo) -> Indicadores:
    cuentas: dict[str, int] = defaultdict(int)
    for estado, n in conn.execute(
        "SELECT estado, sum(n) FROM v_consulta_dia WHERE dia BETWEEN %s AND %s GROUP BY estado",
        (periodo.desde, periodo.hasta),
    ):
        cuentas[estado] = int(n)
    total = sum(cuentas.values())
    ultima_hay = conn.execute(
        "SELECT max(ultima) FROM v_consulta_dia WHERE estado = 'HAY_CITA'"
    ).fetchone()[0]  # type: ignore[index]
    inicio, fin = periodo.limites()
    aperturas = conn.execute(
        "SELECT count(*) FROM breaker_evento WHERE abierto >= %s AND abierto < %s", (inicio, fin)
    ).fetchone()[0]  # type: ignore[index]
    media = total / periodo.n_dias
    return Indicadores(
        consultas=total,
        media_dia=f"{media:.1f}".replace(".", ",") if media % 1 else f"{int(media)}",
        hay_cita=cuentas.get("HAY_CITA", 0),
        ultima_hay_cita=ultima_hay,
        incidencias=sum(cuentas.get(e, 0) for e in INCIDENCIAS),
        waf=cuentas.get("WAF_RECHAZO", 0),
        aperturas_breaker=aperturas,
        breaker_hasta=breaker.abierto_hasta(conn),
    )


def cuentas_consultas(conn: psycopg.Connection, busqueda: str, periodo: Periodo) -> dict[str, int]:
    """Recuento de cada filtro de consultas de una búsqueda en el periodo."""
    cuentas: dict[str, int] = defaultdict(int)
    for estado, n in conn.execute(
        "SELECT estado, sum(n) FROM v_consulta_dia WHERE busqueda = %s AND dia BETWEEN %s AND %s GROUP BY estado",
        (busqueda, periodo.desde, periodo.hasta),
    ):
        cuentas[estado] = int(n)
    return {
        "todos": sum(cuentas.values()),
        "SIN_CITA": cuentas.get("SIN_CITA", 0),
        "HAY_CITA": cuentas.get("HAY_CITA", 0),
        "inc": sum(cuentas.get(e, 0) for e in INCIDENCIAS),
        "WAF_RECHAZO": cuentas.get("WAF_RECHAZO", 0),
    }


def _estados_filtro(filtro: str) -> list[str] | None:
    if filtro == "todos":
        return None
    if filtro == "inc":
        return list(INCIDENCIAS)
    return [filtro]


@dataclass(frozen=True)
class FilaConsulta:
    id: int
    inicio: datetime
    estado: str
    clase: str
    paso: str | None
    duracion_s: float | None
    mensaje: str | None


def consultas(
    conn: psycopg.Connection, busqueda: str, periodo: Periodo, filtro: str, limite: int, offset: int
) -> list[FilaConsulta]:
    inicio, fin = periodo.limites()
    estados = _estados_filtro(filtro)
    filas = conn.execute(
        """
        SELECT id, inicio, estado, paso_alcanzado, duracion_s, mensaje FROM v_consulta
        WHERE busqueda = %(b)s AND inicio >= %(i)s AND inicio < %(f)s
          AND (%(e)s::text[] IS NULL OR estado = ANY(%(e)s::text[]))
        ORDER BY inicio DESC, id DESC
        LIMIT %(l)s OFFSET %(o)s
        """,
        {"b": busqueda, "i": inicio, "f": fin, "e": estados, "l": limite, "o": offset},
    ).fetchall()
    return [
        FilaConsulta(f[0], f[1], f[2], clase_estado(f[2]), f[3], float(f[4]) if f[4] is not None else None, f[5])
        for f in filas
    ]


@dataclass(frozen=True)
class Cabecera:
    """Chips de la cabecera (docs/cms-maquetas.md §4). Todo sale de la base: el CMS no ve
    el proceso `vigilar`, así que se enseña el último recorrido y el próximo posible."""

    ultimo_recorrido: datetime | None
    asn: int | None
    asn_esperado: int | None
    salida_instante: datetime | None
    salida_ok: bool | None
    breaker_hasta: datetime | None
    franja: str | None
    proximo: datetime | None  # no antes de; None si nada en ventana
    problemas_abiertos: int


def cabecera(conn: psycopg.Connection, ahora: datetime) -> Cabecera:
    ultimo = conn.execute("SELECT max(inicio) FROM icp_recorrido").fetchone()[0]  # type: ignore[index]
    salida = conn.execute(
        """
        SELECT asn, inicio, estado FROM consulta
        WHERE asn IS NOT NULL OR estado = 'PREVIA_FALLIDA'
        ORDER BY inicio DESC, id DESC LIMIT 1
        """
    ).fetchone()
    try:
        params = parametros.cargar(conn)
    except ErrorConfiguracion:
        params = None
    asn_esperado = params.asn_esperado if params else parametros.asn_esperado(conn)
    salida_ok = None
    if salida is not None:
        salida_ok = salida[2] != "PREVIA_FALLIDA" and salida[0] == asn_esperado
    hasta = breaker.abierto_hasta(conn)
    franja = proximo = None
    if params is not None:
        franja = planificador.franja_actual(ahora, params.franjas, params.por_defecto)
        candidatas = [
            planificador.Candidata(i, b.vigente, b.ultima_consulta, 0.0)  # u = 0: lo antes posible
            for b, i in _activas(conn)
        ]
        siguiente = planificador.siguiente(candidatas, franja, ahora, ultimo, params.intervalo_minimo_s)
        if siguiente is not None:
            proximo = max(siguiente[1], hasta) if hasta else siguiente[1]
    abiertos = conn.execute("SELECT count(*) FROM aviso_problema WHERE resuelto IS NULL").fetchone()[0]  # type: ignore[index]
    return Cabecera(
        ultimo_recorrido=ultimo,
        asn=salida[0] if salida else None,
        asn_esperado=asn_esperado,
        salida_instante=salida[1] if salida else None,
        salida_ok=salida_ok,
        breaker_hasta=hasta,
        franja=franja.nombre if franja else None,
        proximo=proximo,
        problemas_abiertos=abiertos,
    )


def _activas(conn: psycopg.Connection) -> list[tuple[busquedas.FilaBusqueda, int]]:
    ids = _ids(conn)
    return [(b, ids[b.nombre]) for b in busquedas.listar(conn) if b.activa]


@dataclass(frozen=True)
class ClienteOpcion:
    alias: str
    busquedas: int


def clientes(conn: psycopg.Connection) -> list[ClienteOpcion]:
    """Alias y nº de búsquedas. Solo alias: el NIE enmascarado llega con la 2c."""
    return [
        ClienteOpcion(a, n)
        for a, n in conn.execute(
            """
            SELECT t.alias, count(b.id) FROM titular t LEFT JOIN busqueda b ON b.titular_id = t.id
            GROUP BY t.alias ORDER BY count(b.id) > 0, t.alias
            """
        )
    ]


def ahora_madrid() -> datetime:
    return datetime.now(MADRID)
