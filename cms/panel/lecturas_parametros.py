"""Parámetros (fase 2d-2, docs/cms-maquetas.md §6.9): las franjas de frecuencia, editables en
borrador, y el resto, solo lectura con su historial (decisiones del usuario, 03/12/2026).

El borrador viaja entero en cada envío del formulario (sin JavaScript ni nada guardado a
medias): subir, bajar, quitar o añadir una fila vuelve a dibujar la página. Solo vuelven
al formulario los valores que tienen la forma esperada. Se guarda con
`datos.parametros.fijar_varios`, que valida el conjunto y avisa a `vigilar`.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, time
from typing import Any

import psycopg

from cita_watcher import planificador
from cita_watcher.datos import busquedas, parametros
from cita_watcher.datos.horarios import Horario
from cita_watcher.errores import ErrorConfiguracion

from panel import lecturas

FRANJAS = "frecuencia.franjas"
DEFECTO = "frecuencia.por_defecto"
NOMBRES_FRANJA = ("caliente", "templada", "valle")
MAX_FILAS = 30
DIAS = (("1", "L", "lunes"), ("2", "M", "martes"), ("3", "X", "miércoles"), ("4", "J", "jueves"),
        ("5", "V", "viernes"), ("6", "S", "sábado"), ("7", "D", "domingo"))
PATRON_HORA = re.compile(r"^(\d{2}):(\d{2})$")
PATRON_SEGUNDOS = re.compile(r"^\d{1,6}$")
TODO_EL_DIA = Horario(tuple(range(1, 8)), time(0, 0), time(23, 59))

# El resto de parámetros, solo lectura, por grupos (título, [(nombre, qué es)]).
GRUPOS = (
    ("Ritmo y sesión", (
        ("intervalo.minimo_s", "suelo entre dos consultas, sumando todas las búsquedas (≥ 20 s)"),
        ("sesion.nueva_min_s", "mínimo entre dos navegadores nuevos: F5 los limita por IP"),
        ("sesion.max_consultas", "consultas como mucho con un mismo navegador"),
        ("sesion.max_s", "vida máxima de un navegador"),
        ("sesion.repetir_sin_aceptar", "volver a index en la misma sesión si acCitar no trae «Aceptar»"),
        ("icp.espera_challenge_s", "espera máxima al challenge de F5"),
    )),
    ("Salida", (
        ("asn.esperado", "sistema autónomo por el que debe salir el tráfico; 0: cualquiera, con aviso si cambia"),
        ("salida.revalidar_s", "cada cuánto se vuelve a comprobar la salida"),
    )),
    ("Breaker", (
        ("breaker.espera_s", "primera pausa tras un WAF_RECHAZO"),
        ("breaker.factor", "multiplica la pausa si se repite"),
        ("breaker.max_s", "pausa máxima"),
        ("breaker.memoria_s", "un WAF_RECHAZO dentro de este tiempo escala el siguiente"),
        ("breaker.desconocido_s", "pausa ante un estado DESCONOCIDO"),
        ("error_icp.umbral", "ERROR_ICP seguidos antes de avisar"),
    )),
    ("Reserva", (
        ("reserva.automatica", "reservar solo el primer hueco tras HAY_CITA"),
        ("reserva.max_s", "duración máxima de la parte automática"),
        ("reserva.espera_persona_s", "plazo para escribir el CAPTCHA"),
        ("reserva.relevo_max_s", "plazo de una sesión que queda para la persona"),
        ("reserva.vigilar_durante", "seguir vigilando las demás búsquedas mientras una reserva espera a la persona"),
        ("reserva.captcha_quieto_s", "el CAPTCHA debe estar quieto esto antes de pulsar «Siguiente»"),
        ("reserva.captcha_min_caracteres", "caracteres mínimos del CAPTCHA escrito"),
    )),
    ("Motor", (
        ("motor.concurrencia_max", "consultas a ICP a la vez (1 a 5); se cambia con la CLI: parametro fijar"),
        ("motor.parado_aviso_s", "otro motor sin latir este tiempo, con búsquedas activas: aviso «Motor parado» (180 a 3600)"),
        ("motor.navegadores_max", "navegadores abiertos a la vez; al llegar, se cierra el que lleva más sin usarse"),
        ("motor.consulta_max_s", "una consulta más larga se da por colgada: aviso y la búsqueda queda en pausa"),
    )),
    ("Avisos, catálogo y logs", (
        ("avisos.recordatorio_s", "un problema que sigue se recuerda cada tanto"),
        ("catalogo.espera_s", "crawler del catálogo: espera entre provincias"),
        ("catalogo.pausa_rechazo_s", "crawler del catálogo: pausa tras un WAF_RECHAZO"),
        ("logs.retencion_dias", "días que se guardan los logs del motor (vigilar borra los más viejos)"),
    )),
)
DESCRIPCION = {n: d for _, filas in GRUPOS for n, d in filas} | {
    FRANJAS: "franjas de frecuencia: la primera que contiene el momento manda",
    DEFECTO: "frecuencia fuera de todas las franjas",
}


# --- Presentación de valores ------------------------------------------------------------

def _duracion(s: float) -> str:
    if s >= 3600 and s % 3600 == 0:
        return f"{int(s // 3600)} h"
    if s >= 60 and s % 60 == 0:
        return f"{int(s // 60)} min"
    if s >= 60:
        return f"{s / 60:.1f} min".replace(".", ",")
    return ""


def valor_legible(nombre: str, valor: Any) -> str:
    if isinstance(valor, bool):
        return "sí" if valor else "no"
    if nombre.endswith("_s") and isinstance(valor, int | float):
        extra = _duracion(valor)
        return f"{valor:g} s" + (f" · {extra}" if extra else "")
    if nombre == DEFECTO and isinstance(valor, dict):
        return f"{valor.get('nombre')} · {valor.get('min_s')}–{valor.get('max_s')} s"
    if nombre == FRANJAS and isinstance(valor, list):
        return f"{len(valor)} filas"
    return str(valor)


# --- El borrador del formulario --------------------------------------------------------

@dataclass
class Fila:
    """Una fila del borrador. Solo lleva texto con la forma esperada (nunca lo que no cuadra)."""

    nombre: str = ""
    dias: list[str] = field(default_factory=list)
    desde: str = ""
    hasta: str = ""
    min_s: str = ""
    max_s: str = ""
    errores: dict[str, str] = field(default_factory=dict)

    def como_json(self) -> dict[str, Any]:
        return {"nombre": self.nombre, "dias": [int(d) for d in self.dias], "desde": self.desde,
                "hasta": self.hasta, "min_s": int(self.min_s), "max_s": int(self.max_s)}

    @property
    def minutos(self) -> str:
        """«≈ 0,4–0,7 min» para leer las esperas en segundos."""
        if not (self.min_s and self.max_s):
            return ""
        a, b = int(self.min_s) / 60, int(self.max_s) / 60
        return f"≈ {a:.1f}–{b:.1f} min".replace(".", ",")

    @property
    def dias_texto(self) -> str:
        return lecturas.describir_dias(tuple(int(d) for d in self.dias)) if self.dias else "—"


@dataclass
class Borrador:
    filas: list[Fila]
    defecto: Fila
    nombres: tuple[str, ...]  # nombres de franja que se ofrecen (los tres y los que ya hubiera)

    @property
    def hay_errores(self) -> bool:
        return any(f.errores for f in self.filas) or bool(self.defecto.errores)

    def valores(self) -> dict[str, Any]:
        return {FRANJAS: [f.como_json() for f in self.filas],
                DEFECTO: {"nombre": self.defecto.nombre, "min_s": int(self.defecto.min_s),
                          "max_s": int(self.defecto.max_s)}}


def _hora(texto: str) -> str:
    m = PATRON_HORA.match(texto.strip())
    if not m:
        return ""
    h, mi = int(m.group(1)), int(m.group(2))
    return texto.strip() if mi <= 59 and h * 60 + mi <= 24 * 60 else ""


def _segundos(texto: str) -> str:
    texto = texto.strip()
    return str(int(texto)) if PATRON_SEGUNDOS.match(texto) else ""


def _nombres(vigentes: Mapping[str, Any]) -> tuple[str, ...]:
    extra = []
    for f in [*(vigentes.get(FRANJAS) or []), vigentes.get(DEFECTO) or {}]:
        n = f.get("nombre") if isinstance(f, dict) else None
        if isinstance(n, str) and n and n not in NOMBRES_FRANJA and n not in extra and re.fullmatch(r"[a-z0-9_-]{1,20}", n):
            extra.append(n)
    return (*NOMBRES_FRANJA, *extra)


def _fila_de_json(f: Any) -> Fila:
    f = f if isinstance(f, dict) else {}
    return Fila(
        nombre=str(f.get("nombre", "")),
        dias=[str(d) for d in f.get("dias", []) if isinstance(d, int) and 1 <= d <= 7],
        desde=_hora(str(f.get("desde", ""))), hasta=_hora(str(f.get("hasta", ""))),
        min_s=_segundos(str(f.get("min_s", ""))), max_s=_segundos(str(f.get("max_s", ""))),
    )


def borrador_vigente(vigentes: Mapping[str, Any]) -> Borrador:
    return Borrador([_fila_de_json(f) for f in vigentes.get(FRANJAS) or []][:MAX_FILAS],
                    _fila_de_json(vigentes.get(DEFECTO)), _nombres(vigentes))


def borrador_del_post(post: Any, vigentes: Mapping[str, Any]) -> Borrador:
    nombres = _nombres(vigentes)
    try:
        total = min(int(post.get("filas", "0")), MAX_FILAS)
    except ValueError:
        total = 0

    def fila(prefijo: str) -> Fila:
        nombre = post.get(f"{prefijo}-nombre", "")
        return Fila(
            nombre=nombre if nombre in nombres else "",
            dias=sorted({d for d in post.getlist(f"{prefijo}-dias") if d in {"1", "2", "3", "4", "5", "6", "7"}}),
            desde=_hora(post.get(f"{prefijo}-desde", "")), hasta=_hora(post.get(f"{prefijo}-hasta", "")),
            min_s=_segundos(post.get(f"{prefijo}-min_s", "")), max_s=_segundos(post.get(f"{prefijo}-max_s", "")),
        )

    return Borrador([fila(f"f{i}") for i in range(max(total, 0))], fila("defecto"), nombres)


def mover(b: Borrador, accion: str) -> None:
    """subir-<i>, bajar-<i>, quitar-<i> o anadir. Lo que no se entiende, no hace nada."""
    if accion == "anadir":
        if len(b.filas) < MAX_FILAS:
            b.filas.append(Fila(nombre="templada", dias=["1", "2", "3", "4", "5"]))
        return
    op, _, indice = accion.partition("-")
    if not indice.isdigit() or int(indice) >= len(b.filas):
        return
    i = int(indice)
    if op == "subir" and i > 0:
        b.filas[i - 1], b.filas[i] = b.filas[i], b.filas[i - 1]
    elif op == "bajar" and i < len(b.filas) - 1:
        b.filas[i + 1], b.filas[i] = b.filas[i], b.filas[i + 1]
    elif op == "quitar":
        del b.filas[i]


def _validar_esperas(f: Fila) -> None:
    if not f.min_s:
        f.errores["min_s"] = "Segundos, número entero."
    if not f.max_s:
        f.errores["max_s"] = "Segundos, número entero."
    if f.min_s and int(f.min_s) <= 0:
        f.errores["min_s"] = "Tiene que ser mayor que 0."
    if f.min_s and f.max_s and int(f.max_s) < int(f.min_s):
        f.errores["max_s"] = "No puede ser menor que la mínima."


def validar(b: Borrador, vigentes: Mapping[str, Any]) -> str | None:
    """Errores por campo en cada fila; devuelve un error general del conjunto o None."""
    for f in [*b.filas, b.defecto]:
        f.errores = {}
        if not f.nombre:
            f.errores["nombre"] = "Elige la franja."
        _validar_esperas(f)
    for f in b.filas:
        if not f.dias:
            f.errores["dias"] = "Elige al menos un día."
        if not f.desde:
            f.errores["desde"] = "HH:MM entre 00:00 y 24:00."
        if not f.hasta:
            f.errores["hasta"] = "HH:MM entre 00:00 y 24:00."
        elif f.desde and f.desde >= f.hasta:
            f.errores["hasta"] = "Tiene que ser posterior a «desde»."
    if b.hay_errores:
        return None
    try:
        parametros.Parametros.desde({**vigentes, **b.valores()})
    except ErrorConfiguracion as exc:
        return f"El conjunto no es válido: {exc}."
    return None


# --- Lo que se enseña --------------------------------------------------------------------

@dataclass(frozen=True)
class _Franjas:
    franjas: tuple[planificador.Franja, ...]
    por_defecto: planificador.Franja


def semana(valores: Mapping[str, Any]) -> tuple[list[lecturas.GrupoVentana], list[tuple[str, str]]] | None:
    """Las barras de la semana con el orden ya resuelto, o None si no se pueden leer."""
    try:
        f = _Franjas(tuple(planificador.franja_desde_json(x) for x in valores[FRANJAS]),
                     planificador.franja_desde_json(valores[DEFECTO], con_horario=False))
    except (ErrorConfiguracion, KeyError, TypeError):
        return None
    return lecturas._grupos_ventana(TODO_EL_DIA, f)  # type: ignore[arg-type]


@dataclass(frozen=True)
class Ritmo:
    franja: str
    espera: str
    por_busqueda: str  # «11–24»
    con_activas: str  # con todas las búsquedas activas a la vez
    tope: bool  # el turno único (suelo o duración) recorta el total


def _por_hora(segundos: float) -> float:
    return 3600 / segundos if segundos > 0 else 0.0


def ritmo(valores: Mapping[str, Any], activas: int, intervalo_minimo_s: float,
          duracion_s: float | None) -> list[Ritmo]:
    """Consultas por hora de cada franja distinta (estimación por arriba).

    La espera de una búsqueda cuenta desde el final de su consulta anterior
    (`busqueda.ultima_consulta = fin`), así que cada ciclo dura consulta + espera. `vigilar`
    hace una consulta cada vez: con varias búsquedas, el total no pasa de una consulta cada
    max(intervalo.minimo_s, duración). Sin duración medida, solo cuenta la espera.
    """
    d = duracion_s or 0.0
    vistos: list[tuple[str, int, int]] = []
    for f in [*valores.get(FRANJAS, []), valores.get(DEFECTO, {})]:
        clave = (f["nombre"], int(f["min_s"]), int(f["max_s"]))
        if clave not in vistos:
            vistos.append(clave)
    techo = _por_hora(max(intervalo_minimo_s, d))
    n = max(activas, 1)
    filas = []
    for nombre, a, b in vistos:
        lo, hi = _por_hora(d + b), _por_hora(d + a)
        filas.append(Ritmo(
            nombre, f"{a}–{b} s" + (f" (≈ {a / 60:.1f}–{b / 60:.1f} min)".replace(".", ",") if b >= 60 else ""),
            f"{lo:.0f}–{hi:.0f}", f"{min(lo * n, techo):.0f}–{min(hi * n, techo):.0f}", hi * n > techo,
        ))
    return filas


@dataclass(frozen=True)
class Duracion:
    mediana_s: float
    muestras: int


DIAS_DURACION = 7


def duracion(conn: psycopg.Connection) -> Duracion | None:
    """Mediana de lo que tarda una consulta (fin − inicio) en los últimos días; sin contar
    las que no llegaron a ICP (PREVIA_FALLIDA). None si no hay ninguna."""
    fila = conn.execute(
        """
        SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY extract(epoch FROM fin - inicio)), count(*)
        FROM consulta
        WHERE fin IS NOT NULL AND fin >= inicio AND estado <> 'PREVIA_FALLIDA'
          AND inicio >= now() - make_interval(days => %s)
        """,
        (DIAS_DURACION,),
    ).fetchone()
    if fila is None or not fila[1]:
        return None
    return Duracion(float(fila[0]), int(fila[1]))


@dataclass(frozen=True)
class FilaSoloLectura:
    nombre: str
    descripcion: str
    valor: str
    desde: datetime | None


@dataclass(frozen=True)
class Pantalla:
    vigentes: dict[str, Any]
    base: dict[str, datetime]  # desde cuándo rige cada parámetro editable
    grupos: list[tuple[str, list[FilaSoloLectura]]]
    franjas_desde: datetime | None
    intervalo_minimo_s: float
    sesiones_hora: float | None  # 3600 ÷ sesion.nueva_min_s
    duracion: Duracion | None  # lo que tarda una consulta (mediana de los últimos días)
    activas: int  # búsquedas activas (con o sin ventana ahora)


def pantalla(conn: psycopg.Connection) -> Pantalla:
    filas = {f.nombre: f for f in parametros.listar(conn)}
    vigentes = {n: f.valor for n, f in filas.items()}
    grupos = [
        (titulo, [FilaSoloLectura(n, d, valor_legible(n, filas[n].valor) if n in filas else "—",
                                  filas[n].desde if n in filas else None) for n, d in lista])
        for titulo, lista in GRUPOS
    ]
    minimo = vigentes.get("intervalo.minimo_s")
    nueva = vigentes.get("sesion.nueva_min_s")
    return Pantalla(
        vigentes, {n: filas[n].desde for n in parametros.EDITABLES_CMS if n in filas}, grupos,
        max((filas[n].desde for n in parametros.EDITABLES_CMS if n in filas), default=None),
        max(float(minimo), parametros.INTERVALO_MINIMO_S) if isinstance(minimo, int | float) else parametros.INTERVALO_MINIMO_S,
        3600 / nueva if isinstance(nueva, int | float) and nueva > 0 else None,
        duracion(conn),
        sum(1 for b in busquedas.listar(conn) if b.activa),
    )


def base_del_post(post: Any) -> dict[str, datetime]:
    base = {}
    for nombre, campo in ((FRANJAS, "base-franjas"), (DEFECTO, "base-defecto")):
        try:
            base[nombre] = datetime.fromisoformat(post.get(campo, ""))
        except ValueError:
            pass
    return base


@dataclass(frozen=True)
class Cambio:
    clase: str  # nueva | igual | quitada
    fila: Fila


def cambios(vigentes: Mapping[str, Any], b: Borrador) -> tuple[list[Cambio], bool, bool]:
    """Filas del borrador marcadas como nuevas o iguales, las quitadas, si cambió solo el
    orden y si cambió el por defecto."""
    antes = [_fila_de_json(f).como_json() for f in vigentes.get(FRANJAS) or []]
    restantes = list(antes)
    lista = []
    for f in b.filas:
        j = f.como_json()
        if j in restantes:
            restantes.remove(j)
            lista.append(Cambio("igual", f))
        else:
            lista.append(Cambio("nueva", f))
    lista += [Cambio("quitada", _fila_de_json(j)) for j in restantes]
    solo_orden = not restantes and all(c.clase == "igual" for c in lista) and antes != [f.como_json() for f in b.filas]
    return lista, solo_orden, vigentes.get(DEFECTO) != b.valores()[DEFECTO]


# --- Historial ---------------------------------------------------------------------------

@dataclass(frozen=True)
class VersionLegible:
    desde: datetime
    hasta: datetime | None
    origen: str
    valor: str
    filas: list[Fila]  # solo las franjas


def historial(conn: psycopg.Connection, nombre: str) -> list[VersionLegible]:
    return [
        VersionLegible(
            v.desde, v.hasta, {"cli": "CLI", "cms": "CMS"}.get(v.origen or "", "—"), valor_legible(nombre, v.valor),
            [_fila_de_json(f) for f in v.valor] if nombre == FRANJAS and isinstance(v.valor, list) else [],
        )
        for v in parametros.historial(conn, nombre)
    ]
