"""Lecturas del CMS. Solo SELECT, con el rol cita_cms; donde ya hay una función del motor
(busquedas.listar, parametros.cargar, breaker.abierto_hasta…) se usa esa.

Las columnas cifradas de `titular` solo se leen con datos.titulares.listar (fase 2c), que
descifra y enmascara dentro de la base: el dato en claro no llega a Python.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta

import psycopg

from cita_watcher import breaker, planificador
from cita_watcher.datos import busquedas, parametros, perfiles, titulares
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
FILTROS_BUSQUEDA = (
    ("todas", "Todas"), ("activa", "Activas"), ("pausada", "Pausadas"), ("sin_horario", "Sin horario"),
    ("anulada", "Anuladas"),
)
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
    """El perfil hace de trámite (decisión del 01/12/2026). En la base desde la 2f-1 (0025)."""

    perfil: str
    codigo: str
    texto: str
    provincia: str
    oficina: str
    verificacion: str | None = None  # 2f-2: «Nueva búsqueda» marca los sin reconocer

    @property
    def etiqueta(self) -> str:
        return f"{self.perfil} · {self.codigo}"

    @property
    def sin_reconocer(self) -> bool:
        return self.verificacion == "sin_reconocer"


def tramites(conn: psycopg.Connection) -> dict[str, Tramite]:
    """Versión vigente de cada perfil (motor 0025; CMS 0008 para leerlos)."""
    return {
        p.id: Tramite(p.id, p.tramite.codigo, p.tramite.texto, p.provincia, p.oficina.texto, p.verificacion)
        for p in perfiles.listar(conn)
    }


@dataclass
class FilaBusqueda:
    id: int
    nombre: str
    cliente: str | None
    perfil: str
    tramite: Tramite | None
    activa: bool
    estado: str  # activa | pausada | sin_horario | anulada (su cita se anuló, 0019)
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
    accion: str = busquedas.RESERVAR  # ante un HAY_CITA (motor 0029): reservar | detectar
    motor: str = "NAS"  # qué motor la vigila (motor 0032; se ve con más de un motor, 4b)


def _ids(conn: psycopg.Connection) -> dict[str, int]:
    return dict(conn.execute("SELECT nombre, id FROM busqueda").fetchall())


def busquedas_del_periodo(conn: psycopg.Connection, periodo: Periodo, ahora: datetime) -> list[FilaBusqueda]:
    """Todas las búsquedas con su ventana, la franja que rige ahora y sus consultas del periodo."""
    try:
        params = parametros.cargar(conn)
    except ErrorConfiguracion:
        params = None
    catalogo = tramites(conn)
    ids = _ids(conn)
    filas: list[FilaBusqueda] = []
    for b in busquedas.listar(conn):
        bid = ids[b.nombre]
        # Vigente o programado: lo mismo que exige busquedas.activar.
        con_horario = b.vigente is not None or b.programado_desde is not None
        estado = "activa" if b.activa else ("anulada" if b.anulada else ("pausada" if con_horario else "sin_horario"))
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
            accion=b.accion, motor=b.motor,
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
    avisos_fallidos: int = 0  # avisos de ntfy no entregados en 24 h (tabla aviso, 0021)
    # Fase 4b: los motores dados de alta; con más de uno, breaker, salida y parados por motor.
    motores: tuple[str, ...] = ("NAS",)
    breakers: dict[str, datetime] = field(default_factory=dict)  # motor → fin de su pausa
    salida_mal: tuple[str, ...] = ()  # motores con el problema de salida abierto
    parados: tuple[str, ...] = ()  # motores con el aviso «Motor parado» abierto (0033)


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
        # asn.esperado = 0 (19/12/2026): cualquier ASN vale si la salida se pudo verificar.
        salida_ok = salida[2] != "PREVIA_FALLIDA" and (asn_esperado == 0 or salida[0] == asn_esperado)
    breakers = breaker.abiertos(conn)
    hasta = max(breakers.values()) if breakers else None
    motores = tuple(f[0] for f in conn.execute("SELECT nombre FROM motor ORDER BY nombre"))
    franja = proximo = None
    if params is not None:
        franja = planificador.franja_actual(ahora, params.franjas, params.por_defecto)
        # Cada motor con su suelo y su breaker (0032): el próximo, el más temprano.
        ultimos = dict(conn.execute("SELECT motor, max(inicio) FROM icp_recorrido GROUP BY motor").fetchall())
        por_motor: dict[str, list[planificador.Candidata]] = defaultdict(list)
        for b, i in _activas(conn):
            por_motor[b.motor].append(planificador.Candidata(i, b.vigente, b.ultima_consulta, 0.0))  # u = 0: lo antes posible
        for motor, candidatas in por_motor.items():
            siguiente = planificador.siguiente(candidatas, franja, ahora, ultimos.get(motor), params.intervalo_minimo_s)
            if siguiente is None:
                continue
            fin_breaker = breakers.get(motor)
            instante = max(siguiente[1], fin_breaker) if fin_breaker else siguiente[1]
            proximo = instante if proximo is None else min(proximo, instante)
    abiertos_motor = conn.execute(
        "SELECT clave, motor FROM aviso_problema WHERE resuelto IS NULL AND clave IN ('salida', 'parado') ORDER BY motor"
    ).fetchall()
    abiertos = conn.execute("SELECT count(*) FROM aviso_problema WHERE resuelto IS NULL").fetchone()[0]  # type: ignore[index]
    fallidos = conn.execute(
        "SELECT count(*) FROM aviso WHERE NOT entregado AND instante > now() - interval '24 hours'"
    ).fetchone()[0]  # type: ignore[index]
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
        avisos_fallidos=fallidos,
        motores=motores,
        breakers=breakers,
        salida_mal=tuple(m for c, m in abiertos_motor if c == "salida"),
        parados=tuple(m for c, m in abiertos_motor if c == "parado"),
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


# --- Horario de una búsqueda (fase 2b, §6.3) -----------------------------------------------

DIAS_NOMBRE = {1: "lunes", 2: "martes", 3: "miércoles", 4: "jueves", 5: "viernes", 6: "sábado", 7: "domingo"}
FIN_DIA = 24 * 60
ANCHO_NOMBRE = 80  # minutos: tramo con sitio para su nombre dentro de la barra…
ANCHO_LETRA = 14  # …y al menos esto por letra (02/12/2026: con 10, «templada» se salía)
SEPARACION_MARCAS = 45  # minutos: dos horas del eje más juntas se solapan; se salta la segunda
# Color de cada franja en la barra (cita.css, colores de la maqueta). Otro nombre: «otra».
CLASES_FRANJA = ("caliente", "templada", "valle")


@dataclass(frozen=True)
class FilaVentana:
    id: int
    desde: datetime
    hasta: datetime | None
    estado: str  # vigente | programado | histórico
    horario: Horario
    consultas: int
    hay_cita: int

    @property
    def ventana(self) -> str:
        return describir_ventana(self.horario)

    @property
    def dias(self) -> str:
        return describir_dias(self.horario.dias)

    @property
    def horas(self) -> str:
        return f"{self.horario.desde:%H:%M}–{self.horario.hasta:%H:%M}"


@dataclass(frozen=True)
class Tramo:
    """Un tramo de un día, al minuto: dentro de la ventana con su franja, o fuera."""

    desde: int  # minuto del día (hora de Madrid), incluido
    hasta: int  # excluido
    clase: str  # caliente | templada | valle | otra | defecto | ventana | fuera
    nombre: str  # «caliente», «templada (por defecto)», «fuera de la ventana»
    cadencia: str  # «cada 5–8 min»; vacío fuera de la ventana o sin franjas

    @property
    def ancho(self) -> int:
        return self.hasta - self.desde

    @property
    def horas(self) -> str:
        return f"{_hhmm(self.desde)}–{_hhmm(self.hasta)}"

    @property
    def nombre_corto(self) -> str:
        """Dentro de la barra, sin «(por defecto)» (la tabla y el title lo dicen)."""
        return self.nombre.split(" (")[0]

    @property
    def con_nombre(self) -> bool:
        return self.clase != "fuera" and self.ancho >= max(ANCHO_NOMBRE, ANCHO_LETRA * len(self.nombre_corto))

    # Posiciones en % para el SVG de la barra (texto: Django pondría coma decimal).
    @property
    def x(self) -> str:
        return _pct(self.desde)

    @property
    def w(self) -> str:
        return _pct(self.ancho)

    @property
    def centro(self) -> str:
        return _pct(self.desde + self.ancho / 2)


@dataclass(frozen=True)
class GrupoVentana:
    """Días con el mismo reparto de tramos (p. ej. L–V y S–D): una barra cada uno."""

    dias: str  # «L–V»
    tramos: list[Tramo]
    marcas: list[tuple[str, str, str, str]]  # (x en %, «07:58», text-anchor, borde|intermedia)
    resumen: str  # para lectores de pantalla


@dataclass(frozen=True)
class PantallaHorario:
    nombre: str
    activa: bool
    vigente: FilaVentana | None
    programado: FilaVentana | None
    historial: list[FilaVentana]
    grupos: list[GrupoVentana]
    leyenda: list[tuple[str, str]]  # (clase, nombre de la franja)
    franjas_ok: bool  # False si el parámetro de franjas no se puede leer


def _clase_franja(franja: planificador.Franja, por_defecto: bool) -> str:
    if franja.nombre in CLASES_FRANJA:
        return franja.nombre
    return "defecto" if por_defecto else "otra"


def _pct(minutos: float) -> str:
    return f"{100 * minutos / FIN_DIA:.3f}%"


def _hhmm(minuto: int) -> str:
    return f"{minuto // 60:02d}:{minuto % 60:02d}"


def _cadencia(f: planificador.Franja) -> str:
    if f.min_s % 60 == 0 and f.max_s % 60 == 0:
        return f"cada {int(f.min_s // 60)}–{int(f.max_s // 60)} min"
    return f"cada {int(f.min_s)}–{int(f.max_s)} s"


def _tramos_dia(d: int, horario: Horario | None, params: parametros.Parametros | None) -> list[Tramo]:
    """Tramos al minuto de un día: cortes en los bordes de la ventana y de cada franja."""
    if horario is None or d not in horario.dias:
        return [Tramo(0, FIN_DIA, "fuera", "fuera de la ventana", "")]
    v_desde = horario.desde.hour * 60 + horario.desde.minute
    v_hasta = horario.hasta.hour * 60 + horario.hasta.minute
    if v_hasta == FIN_DIA - 1:  # 23:59 es «hasta el final del día» (sin un tramo de 1 min)
        v_hasta = FIN_DIA
    franjas = [f for f in params.franjas if d in f.dias] if params else []
    cortes = sorted({0, FIN_DIA, v_desde, v_hasta, *(f.desde for f in franjas), *(f.hasta for f in franjas)})
    tramos: list[Tramo] = []
    for a, b in zip(cortes, cortes[1:]):
        if not v_desde <= a < v_hasta:
            t = Tramo(a, b, "fuera", "fuera de la ventana", "")
        elif params is None:
            t = Tramo(a, b, "ventana", "en la ventana", "")
        else:
            franja = next((f for f in franjas if f.desde <= a < f.hasta), None)
            defecto = franja is None
            franja = franja or params.por_defecto
            nombre = f"{franja.nombre} (por defecto)" if defecto else franja.nombre
            t = Tramo(a, b, _clase_franja(franja, defecto), nombre, _cadencia(franja))
        if tramos and (tramos[-1].clase, tramos[-1].nombre) == (t.clase, t.nombre):
            tramos[-1] = Tramo(tramos[-1].desde, b, t.clase, t.nombre, t.cadencia)
        else:
            tramos.append(t)
    return tramos


def _marcas(tramos: list[Tramo]) -> list[tuple[str, str, str, str]]:
    """Horas bajo la barra: el principio, el final y cada cambio, sin solaparse."""
    puntos = [0, *(t.desde for t in tramos[1:]), FIN_DIA]
    elegidos: list[int] = []
    for m in puntos:
        if m in (0, FIN_DIA) or (m - elegidos[-1] >= SEPARACION_MARCAS and FIN_DIA - m >= SEPARACION_MARCAS):
            elegidos.append(m)
    return [
        (_pct(m), _hhmm(m), "start" if m == 0 else "end" if m == FIN_DIA else "middle",
         "borde" if m in (0, FIN_DIA) else "intermedia")  # en el móvil solo se escriben los bordes
        for m in elegidos
    ]


def _grupos_ventana(
    horario: Horario | None, params: parametros.Parametros | None
) -> tuple[list[GrupoVentana], list[tuple[str, str]]]:
    por_dia = {d: _tramos_dia(d, horario, params) for d in range(1, 8)}
    grupos: list[tuple[list[int], list[Tramo]]] = []
    for d, tramos in por_dia.items():
        igual = next((g for g in grupos if g[1] == tramos), None)
        if igual:
            igual[0].append(d)
        else:
            grupos.append(([d], tramos))
    leyenda: dict[str, str] = {}
    for _, tramos in grupos:
        for t in tramos:
            if t.clase != "fuera":
                leyenda.setdefault(t.clase, t.nombre)
    orden = [*CLASES_FRANJA, "otra", "defecto", "ventana"]
    resultado = [
        GrupoVentana(
            describir_dias(tuple(dias)), tramos, _marcas(tramos),
            f"{describir_dias(tuple(dias))}: " + ", ".join(f"{t.nombre} {t.horas}" for t in tramos),
        )
        for dias, tramos in grupos
    ]
    return resultado, sorted(leyenda.items(), key=lambda kv: orden.index(kv[0]))


def existe(conn: psycopg.Connection, nombre: str) -> bool:
    return conn.execute("SELECT 1 FROM busqueda WHERE nombre = %s", (nombre,)).fetchone() is not None


def horario(conn: psycopg.Connection, nombre: str) -> PantallaHorario | None:
    """Ventanas de una búsqueda (vigente, programada e historial) con sus consultas."""
    fila = conn.execute("SELECT activa FROM busqueda WHERE nombre = %s", (nombre,)).fetchone()
    if fila is None:
        return None
    ventanas = [
        FilaVentana(f[0], f[1], f[2], f[3], Horario(tuple(f[4]), f[5], f[6], f[7], f[8]), f[9], f[10])
        for f in conn.execute(
            """
            SELECT h.id, lower(h.vigencia), upper(h.vigencia),
                   CASE WHEN lower(h.vigencia) > now() THEN 'programado'
                        WHEN h.vigencia @> now() THEN 'vigente'
                        ELSE 'histórico' END,
                   h.dias, h.desde, h.hasta, h.intervalo_min, h.jitter_min,
                   count(c.id), count(c.id) FILTER (WHERE c.estado = 'HAY_CITA')
            FROM busqueda b
            JOIN busqueda_horario h ON h.busqueda_id = b.id
            LEFT JOIN consulta c ON c.horario_id = h.id
            WHERE b.nombre = %s
            GROUP BY h.id
            ORDER BY lower(h.vigencia) DESC
            """,
            (nombre,),
        )
    ]
    vigente = next((v for v in ventanas if v.estado == "vigente"), None)
    programado = next((v for v in ventanas if v.estado == "programado"), None)
    try:
        params = parametros.cargar(conn)
    except ErrorConfiguracion:
        params = None
    grupos, leyenda = _grupos_ventana(vigente.horario if vigente else None, params)
    return PantallaHorario(nombre, fila[0], vigente, programado, ventanas, grupos, leyenda, params is not None)


# --- Clientes (fase 2c, §6.4) ----------------------------------------------------------------

FILTROS_CLIENTE = (
    ("todos", "Todos"), ("buscando", "Buscando"), ("con_cita", "Con cita"), ("sin_tramites", "Sin trámites"),
)
# Resultado de sesion_reserva → estado de la interfaz (decisión del 01/12/2026).
RESULTADO_RESERVA = {"confirmada": "RESERVADA", "sin_confirmacion": "REVISAR", "cancelada": "PERDIDA"}
FILTROS_TRAMITE = (
    ("todos", "Todos"), ("en_curso", "En curso"), ("reservadas", "Reservadas"), ("revisar", "Revisar o perdidas"),
    ("anuladas", "Anuladas"),
)


@dataclass(frozen=True)
class Cita:
    fecha: date
    hora: time | None
    oficina: str | None
    localizador: str | None = None


@dataclass
class FilaCliente:
    """Un cliente en el listado: alias y datos enmascarados (titulares.listar); del nombre,
    el de pila entero y los apellidos en inicial (decisión del 03/12/2026)."""

    alias: str
    nie: str
    nombre: str
    movil: str | None
    email: str | None
    nacionalidad: str
    nacionalidad_en_catalogo: bool
    consentimiento: date | None
    alta: datetime
    buscando: int = 0
    total: int = 0
    proxima: Cita | None = None
    # 0024: tipo de documento y si tiene año de nacimiento y caducidad (nunca el valor).
    tipo_documento: str = "nie"
    con_anno_nacimiento: bool = False
    con_caducidad_tarjeta: bool = False

    @property
    def filtros(self) -> set[str]:
        return {"todos"} | ({"buscando"} if self.buscando else set()) | (
            {"con_cita"} if self.proxima else set()) | (set() if self.total else {"sin_tramites"})


def _proximas_citas(conn: psycopg.Connection) -> dict[str, Cita]:
    """Primera cita reservada de hoy en adelante (Madrid) de cada cliente."""
    citas: dict[str, Cita] = {}
    for alias, fecha, hora, oficina, localizador in conn.execute(
        """
        SELECT DISTINCT ON (t.alias) t.alias, r.fecha_cita, r.hora_cita, r.oficina, r.localizador
        FROM cita_reservada r
        JOIN consulta c ON c.id = r.consulta_id
        JOIN busqueda b ON b.id = c.busqueda_id
        JOIN titular t ON t.id = b.titular_id
        WHERE r.fecha_cita >= (now() AT TIME ZONE 'Europe/Madrid')::date AND r.anulada IS NULL
        ORDER BY t.alias, r.fecha_cita, r.hora_cita NULLS LAST
        """
    ):
        citas[alias] = Cita(fecha, hora, oficina, localizador)
    return citas


def clientes_listado(conn: psycopg.Connection, clave: str) -> list[FilaCliente]:
    """Todos los clientes, enmascarados, con sus trámites y su próxima cita."""
    altas = dict(conn.execute("SELECT alias, creado FROM titular").fetchall())
    cuentas = {
        a: (buscando, total)
        for a, buscando, total in conn.execute(
            """
            SELECT t.alias, count(b.id) FILTER (WHERE b.activa), count(b.id)
            FROM titular t LEFT JOIN busqueda b ON b.titular_id = t.id AND b.archivada IS NULL GROUP BY t.alias
            """
        )
    }
    proximas = _proximas_citas(conn)
    filas = []
    for t in titulares.listar(conn, clave):
        buscando, total = cuentas.get(t.alias, (0, 0))
        filas.append(FilaCliente(
            t.alias, t.nie_mascara, t.nombre_parcial, t.movil_mascara, t.email_mascara, t.nacionalidad,
            t.nacionalidad_en_catalogo, t.consentimiento, altas[t.alias], buscando, total, proximas.get(t.alias),
            t.tipo_documento, t.con_anno_nacimiento, t.con_caducidad_tarjeta,
        ))
    return filas


@dataclass
class FilaTramite:
    """Una búsqueda del cliente con el resultado de su última reserva (si la hubo)."""

    busqueda: str
    perfil: str
    tramite: Tramite | None
    solicitado: datetime
    estado: str  # EN CURSO | PAUSADA | SIN HORARIO | RESERVADA | REVISAR | PERDIDA | PARADA | ANULADA
    cita: Cita | None = None
    reserva: datetime | None = None

    @property
    def filtro(self) -> str:
        if self.estado == "RESERVADA":
            return "reservadas"
        if self.estado in ("REVISAR", "PERDIDA", "PARADA"):
            return "revisar"
        if self.estado == "ANULADA":
            return "anuladas"
        return "en_curso" if self.estado == "EN CURSO" else "otros"

    @property
    def clase(self) -> str:
        return {"EN CURSO": "activa", "PAUSADA": "pausada", "SIN HORARIO": "sin-horario", "RESERVADA": "hay-cita",
                "REVISAR": "incidencia", "PARADA": "incidencia", "PERDIDA": "sin-cita", "ANULADA": "waf"}[self.estado]


@dataclass
class PantallaCliente:
    cliente: FilaCliente
    tramites: list[FilaTramite]


def cliente(conn: psycopg.Connection, clave: str, alias: str) -> PantallaCliente | None:
    """Ficha de un cliente (datos enmascarados) y los trámites que ha solicitado."""
    fila = next((f for f in clientes_listado(conn, clave) if f.alias == alias), None)
    if fila is None:
        return None
    catalogo = tramites(conn)
    creadas = dict(conn.execute(
        "SELECT b.nombre, b.creada FROM busqueda b JOIN titular t ON t.id = b.titular_id WHERE t.alias = %s", (alias,)
    ).fetchall())
    # Última reserva de cada búsqueda: su resultado y, si se confirmó, la cita.
    reservas = {
        nombre: (abierta, resultado, cerrada, Cita(fecha, hora, oficina, localizador) if fecha else None, anulada)
        for nombre, abierta, resultado, cerrada, fecha, hora, oficina, localizador, anulada in conn.execute(
            """
            SELECT DISTINCT ON (b.nombre) b.nombre, s.abierta, s.resultado, s.cerrada,
                   r.fecha_cita, r.hora_cita, r.oficina, r.localizador, r.anulada
            FROM sesion_reserva s
            JOIN consulta c ON c.id = s.consulta_id
            JOIN busqueda b ON b.id = c.busqueda_id
            JOIN titular t ON t.id = b.titular_id
            LEFT JOIN cita_reservada r ON r.consulta_id = s.consulta_id
            WHERE t.alias = %s
            ORDER BY b.nombre, s.abierta DESC
            """,
            (alias,),
        )
    }
    filas = []
    for b in busquedas.listar(conn, alias):
        if b.activa:
            estado = "EN CURSO"
        elif b.vigente is None and b.programado_desde is None:
            estado = "SIN HORARIO"
        else:
            estado = "PAUSADA"
        cita = reserva = None
        if b.nombre in reservas:
            abierta, resultado, cerrada, cita, anulada = reservas[b.nombre]
            reserva = abierta
            if b.activa:
                pass  # reactivada después de esa reserva: manda EN CURSO
            elif anulada is not None:
                estado = "ANULADA"
            elif resultado in RESULTADO_RESERVA:
                estado = RESULTADO_RESERVA[resultado]
            elif cerrada is not None or not b.activa:
                estado = "PARADA"  # cerrada sin resultado (plazo de la persona) o en curso a mano
        if b.anulada is not None:
            estado = "ANULADA"
        filas.append(FilaTramite(b.nombre, b.perfil, catalogo.get(b.perfil), creadas[b.nombre], estado, cita, reserva))
    filas.sort(key=lambda f: f.solicitado, reverse=True)
    return PantallaCliente(fila, filas)


# --- Citas e intentos de reserva (fase 2d-1, §6.7 y §6.8) ------------------------------------

FILTROS_CITA = (
    ("todos", "Todos"), ("reservada", "Reservadas"), ("revisar", "Por revisar"), ("en_curso", "En curso"),
    ("perdida", "Perdidas"), ("anulada", "Anuladas"),
)
# Listado de citas (decisión del usuario, 03/12/2026): nada se archiva a mano; lo viejo y
# lo de búsquedas archivadas pasa solo al histórico. «Rango» busca en todo, por fecha.
RECIENTES_DIAS = 30
PERIODOS_CITA = (("proximas", "Próximas"), ("recientes", f"Últimos {RECIENTES_DIAS} días"),
                 ("historico", "Histórico"), ("rango", "Rango"))
# Enlaces de antes de existir el histórico; «todas» sigue valiendo (sin botón).
ALIAS_PERIODO_CITA = {"pasadas": "recientes"}
CLASE_CITA = {"RESERVADA": "hay-cita", "REVISAR": "incidencia", "PARADA": "incidencia", "EN CURSO": "activa",
              "PERDIDA": "sin-cita", "ANULADA": "waf"}
FILTRO_DE_ESTADO = {"RESERVADA": "reservada", "REVISAR": "revisar", "PARADA": "revisar", "EN CURSO": "en_curso",
                    "PERDIDA": "perdida", "ANULADA": "anulada"}


def plazo_reserva_s(conn: psycopg.Connection) -> float:
    """Pasado esto desde `abierta`, una reserva sin cerrar ya no la lleva el motor: se ve
    como PARADA «sin cerrar» y se puede cerrar a mano (decisión del usuario, 03/12/2026)."""
    try:
        p = parametros.cargar(conn)
    except ErrorConfiguracion:
        return 3600.0
    return p.reserva_max_s + p.reserva_espera_persona_s + p.reserva_relevo_max_s


@dataclass
class FilaCita:
    """Un intento de reserva (sesion_reserva) o una cita (cita_reservada) de una consulta.
    Sin datos personales: alias del cliente, hueco ofuscado, oficina y localizador."""

    consulta_id: int
    busqueda: str
    perfil: str
    tramite: Tramite | None
    cliente: str | None
    visto: datetime  # cuándo se vio el hueco (inicio de la consulta)
    abierta: datetime | None
    cerrada: datetime | None
    resultado: str | None
    modo: str | None
    paso: str | None
    detalle: dict | None
    dir_capturas: str | None
    cita_id: int | None
    cita: Cita | None
    origen: str | None
    anulada: datetime | None
    motivo_anulacion: str | None
    asistencia: str | None
    busqueda_anulada: bool
    busqueda_archivada: bool
    estado: str = ""
    sin_cerrar: bool = False  # PARADA porque pasó el plazo sin que el motor la cerrara
    justificante: str | None = None  # 0035 (4d): 'pendiente', 'en_base' o None (solo en citas/)

    @property
    def clase(self) -> str:
        return CLASE_CITA[self.estado]

    @property
    def filtro(self) -> str:
        return FILTRO_DE_ESTADO[self.estado]

    @property
    def hueco(self) -> str | None:
        """Texto del hueco visto (ofuscado por el motor), para las que no llegaron a cita."""
        return (self.detalle or {}).get("hueco")

    @property
    def fecha_ref(self) -> date:
        """La fecha de la cita o, si no la hay, el día en que se vio el hueco."""
        return self.cita.fecha if self.cita else self.visto.astimezone(MADRID).date()

    @property
    def motivo_parada(self) -> str | None:
        d = self.detalle or {}
        return d.get("cierre") or d.get("motivo") or d.get("parada_en")

    @property
    def se_puede_cerrar(self) -> bool:
        return self.estado == "PARADA" and self.cerrada is None

    @property
    def se_puede_anular(self) -> bool:
        return self.cita_id is not None and self.anulada is None


def periodo_cita(f: FilaCita, hoy: date) -> str:
    """Próximas: de hoy en adelante y lo que pide atención (en curso o parada sin cerrar).
    Histórico: lo de búsquedas archivadas y lo de hace más de RECIENTES_DIAS días."""
    if f.busqueda_archivada:
        return "historico"
    if f.fecha_ref >= hoy or f.estado == "EN CURSO" or (f.estado == "PARADA" and f.cerrada is None):
        return "proximas"
    if f.fecha_ref >= hoy - timedelta(days=RECIENTES_DIAS):
        return "recientes"
    return "historico"


def _estado_cita(f: FilaCita, ahora: datetime, plazo_s: float) -> None:
    if f.anulada is not None:
        f.estado = "ANULADA"
    elif f.cita_id is not None or f.resultado == "confirmada":
        f.estado = "RESERVADA"
    elif f.resultado in RESULTADO_RESERVA:
        f.estado = RESULTADO_RESERVA[f.resultado]
    elif f.cerrada is not None or f.detalle is not None:
        f.estado = "PARADA"
    elif f.abierta is not None and (ahora - f.abierta).total_seconds() > plazo_s:
        f.estado, f.sin_cerrar = "PARADA", True
    else:
        f.estado = "EN CURSO"


SQL_CITAS = """
SELECT c.id, b.nombre, b.perfil, t.alias, c.inicio, s.abierta, s.cerrada, s.resultado, s.modo, s.paso,
       s.detalle, s.dir_capturas, r.id, r.fecha_cita, r.hora_cita, r.oficina, r.localizador, r.origen,
       r.anulada, r.motivo_anulacion, r.asistencia, b.anulada IS NOT NULL, b.archivada IS NOT NULL,
       s.justificante
FROM consulta c
JOIN busqueda b ON b.id = c.busqueda_id
LEFT JOIN titular t ON t.id = b.titular_id
LEFT JOIN sesion_reserva s ON s.consulta_id = c.id
LEFT JOIN cita_reservada r ON r.consulta_id = c.id
WHERE (s.consulta_id IS NOT NULL OR r.id IS NOT NULL) {filtro}
ORDER BY coalesce(s.abierta, r.reservada) DESC
"""


def hay_png_en_base(conn: psycopg.Connection, consulta_id: int) -> bool:
    """Fase 4d (0035): si la tabla `justificante` tiene el PNG de esa reserva (sin leerlo)."""
    fila = conn.execute(
        "SELECT png IS NOT NULL FROM justificante WHERE consulta_id = %s", (consulta_id,)
    ).fetchone()
    return bool(fila and fila[0])


def png_en_base(conn: psycopg.Connection, consulta_id: int) -> bytes | None:
    """El PNG del justificante desde la base (datos personales en claro: solo en memoria)."""
    fila = conn.execute("SELECT png FROM justificante WHERE consulta_id = %s", (consulta_id,)).fetchone()
    return bytes(fila[0]) if fila and fila[0] is not None else None


def _filas_citas(conn: psycopg.Connection, filtro: str = "", args: tuple = ()) -> list[FilaCita]:
    catalogo = tramites(conn)
    ahora = datetime.now(MADRID)
    plazo = plazo_reserva_s(conn)
    filas = []
    for (cid, nombre, perfil, alias, inicio, abierta, cerrada, resultado, modo, paso, detalle, dir_capturas,
         rid, fecha, hora, oficina, localizador, origen, anulada, motivo, asistencia, b_anulada,
         b_archivada, justificante) in conn.execute(SQL_CITAS.format(filtro=filtro), args):
        f = FilaCita(
            cid, nombre, perfil, catalogo.get(perfil), alias, inicio, abierta, cerrada, resultado, modo, paso,
            detalle, dir_capturas, rid, Cita(fecha, hora, oficina, localizador) if fecha else None, origen,
            anulada, motivo, asistencia, b_anulada, b_archivada, justificante=justificante,
        )
        _estado_cita(f, ahora, plazo)
        filas.append(f)
    return filas


def citas_listado(conn: psycopg.Connection) -> list[FilaCita]:
    return _filas_citas(conn)


def cita(conn: psycopg.Connection, consulta_id: int) -> FilaCita | None:
    filas = _filas_citas(conn, "AND c.id = %s", (consulta_id,))
    return filas[0] if filas else None


def indicadores_citas(filas: list[FilaCita], hoy: date) -> dict[str, int]:
    reservadas = [f for f in filas if f.estado == "RESERVADA" and f.cita]
    return {
        "semana": sum(1 for f in reservadas if hoy <= f.cita.fecha <= hoy.fromordinal(hoy.toordinal() + 7)),
        "pendientes": sum(1 for f in reservadas if f.cita.fecha >= hoy),
        "total": len(reservadas),
        "revisar": sum(1 for f in filas if f.estado == "REVISAR" or (f.estado == "PARADA" and f.cerrada is None)),
        "perdidas": sum(1 for f in filas if f.estado == "PERDIDA"),
    }
