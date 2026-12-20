"""Logs de los motores para la pestaña Logs de Actividad (fase 2d-3b; desde la 4c de la
etapa 4, de la tabla `log_motor`, migración 0034, docs/cms-maquetas.md §6.10).

Cada motor escribe sus líneas en `log_motor` (src/cita_watcher/logs.py, `BaseDatos`); el
CMS solo las lee (rol `cita_cms`, CMS 0013). Filtros y paginación en SQL. El directo
sigue por `id`, pero solo con las filas recibidas hace más de `MARGEN_DIRECTO`: dos
motores insertan a la vez y sus `id` no se confirman siempre en orden; con el margen, una
fila de `id` menor que llega un poco después no se salta.

Lo anterior al despliegue de la 4c sigue solo en los ficheros de `logs/` de cada motor
(decisión del usuario, 20/12/2026: sin importarlos).

Los logs del motor no llevan datos personales (regla del motor). Aun así, un texto de
búsqueda que parezca uno (NIE, DNI, móvil, correo) no se busca ni vuelve a la página.
"""

from __future__ import annotations

import gzip
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta

import psycopg

from cita_watcher.tiempo import MADRID

MAX_TEXTO = 100
MAX_DESCARGA = 200_000  # líneas de una descarga
MAX_DIRECTO = 500  # líneas por lectura del directo
DIAS_ATRAS = 40  # días que se ofrecen en el selector (la retención es de 30)
MARGEN_DIRECTO = timedelta(seconds=2)
VALORES = {"DEBUG": 10, "INFO": 20, "WARNING": 30, "ERROR": 40, "CRITICAL": 50}
NIVELES = (("todos", "Todos"), ("INFO", "INFO o más"), ("WARNING", "WARNING o más"), ("ERROR", "ERROR o más"))
RANGOS = (("hora", "última hora"), ("dia", "el día elegido"), ("7d", "7 días"))
FORMATOS = ("log", "jsonl.gz")
_NOMBRE = re.compile(r"[\w.:\-]*")  # componente, búsqueda (también reconocer:N) y motor

# NIE, DNI, móvil español o correo. Con límites de palabra: un support ID de F5 (muchas
# cifras seguidas) sí se puede buscar.
_PARECE_PERSONAL = re.compile(r"\b[XYZ]\d{7}[A-Z]\b|\b\d{8}[A-Z]\b|\b(?:\+?34)?[67]\d{8}\b|\S@\S", re.IGNORECASE)


def hoy() -> date:
    return datetime.now(MADRID).date()


def parece_personal(texto: str) -> bool:
    return bool(_PARECE_PERSONAL.search(texto))


def _inicio(d: date) -> datetime:
    return datetime.combine(d, time(0), tzinfo=MADRID)


def _ventana(d: date) -> tuple[datetime, datetime]:
    return _inicio(d), _inicio(d + timedelta(days=1))


@dataclass(frozen=True)
class Linea:
    id: int
    instante: datetime  # hora de Madrid
    motor: str
    nivel: str
    componente: str
    orden: str
    busqueda: str
    mensaje: str
    traza: str

    @property
    def grave(self) -> bool:
        return VALORES.get(self.nivel, 0) >= VALORES["WARNING"]

    def texto(self, con_motor: bool = False) -> str:
        """Formato de la descarga .log."""
        quien = f" [{self.busqueda}]" if self.busqueda else ""
        orden = f" ({self.orden})" if self.orden and self.orden != "vigilar" else ""
        motor = f" {self.motor}" if con_motor else ""
        salida = (f"{self.instante:%Y-%m-%d %H:%M:%S}{motor} {self.nivel:<7} {self.componente}{orden}{quien}: "
                  f"{self.mensaje}")
        if self.traza:
            salida += "\n" + "\n".join("    " + t for t in self.traza.splitlines())
        return salida

    def como_json(self) -> str:
        """Una línea de la descarga .jsonl.gz: las claves del fichero del motor y `motor`."""
        d: dict[str, str] = {
            "t": self.instante.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "motor": self.motor, "nivel": self.nivel, "componente": self.componente,
        }
        if self.orden:
            d["orden"] = self.orden
        if self.busqueda:
            d["busqueda"] = self.busqueda
        d["mensaje"] = self.mensaje
        if self.traza:
            d["traza"] = self.traza
        return json.dumps(d, ensure_ascii=False)

    def para_directo(self) -> dict[str, object]:
        return {"hora": f"{self.instante:%H:%M:%S}", "motor": self.motor, "nivel": self.nivel,
                "componente": self.componente, "busqueda": self.busqueda, "mensaje": self.mensaje,
                "traza": self.traza, "grave": self.grave}


_COLUMNAS = "id, instante, motor, nivel, componente, orden, busqueda, mensaje, traza"


def _linea(fila: tuple) -> Linea:
    id_, instante, motor, nivel, componente, orden, busqueda, mensaje, traza = fila
    return Linea(id=id_, instante=instante.astimezone(MADRID), motor=motor, nivel=nivel, componente=componente,
                 orden=orden or "", busqueda=busqueda or "", mensaje=mensaje, traza=traza or "")


@dataclass(frozen=True)
class Filtro:
    motor: str = ""
    nivel: str = "todos"
    componente: str = ""
    busqueda: str = ""
    texto: str = ""

    def sql(self) -> tuple[str, dict[str, object]]:
        """Condiciones (con AND delante) y sus parámetros."""
        partes, p = [], {}
        if self.motor:
            partes.append("motor = %(f_motor)s")
            p["f_motor"] = self.motor
        if self.nivel != "todos":
            partes.append("nivel = ANY(%(f_niveles)s)")
            p["f_niveles"] = [n for n, v in VALORES.items() if v >= VALORES[self.nivel]]
        if self.componente:
            partes.append("componente = %(f_componente)s")
            p["f_componente"] = self.componente
        if self.busqueda:
            partes.append("busqueda = %(f_busqueda)s")
            p["f_busqueda"] = self.busqueda
        if self.texto:
            # Sin distinguir mayúsculas, como texto literal (%, _ y \ escapados).
            patron = "%" + re.sub(r"([\\%_])", r"\\\1", self.texto) + "%"
            partes.append("(mensaje ILIKE %(f_texto)s OR traza ILIKE %(f_texto)s)")
            p["f_texto"] = patron
        return "".join(" AND " + x for x in partes), p

    def acepta(self, ln: Linea) -> bool:
        """El mismo filtro en Python (lo usan los tests para comprobar el SQL)."""
        if self.motor and ln.motor != self.motor:
            return False
        if self.nivel != "todos" and VALORES.get(ln.nivel, 0) < VALORES[self.nivel]:
            return False
        if self.componente and ln.componente != self.componente:
            return False
        if self.busqueda and ln.busqueda != self.busqueda:
            return False
        if self.texto:
            t = self.texto.casefold()
            return t in ln.mensaje.casefold() or t in ln.traza.casefold()
        return True


def leer_filtro(g: Mapping[str, str]) -> tuple[Filtro, bool]:
    """Filtro de los parámetros GET. Devuelve también si se ha descartado el texto por
    parecer un dato personal."""
    nivel = g.get("nivel", "")
    nivel = nivel if nivel in {n for n, _ in NIVELES} else "todos"
    motor, componente, busqueda = (g.get(k, "")[:60] for k in ("motor", "componente", "busqueda"))
    texto = " ".join(g.get("q", "").split())[:MAX_TEXTO]
    descartado = bool(texto) and parece_personal(texto)
    if descartado:
        texto = ""
    # Motor, componente y búsqueda: solo letras, cifras, puntos, guiones, : y _ (nombres del motor).
    motor, componente, busqueda = (x if _NOMBRE.fullmatch(x) else "" for x in (motor, componente, busqueda))
    return Filtro(motor, nivel, componente, busqueda, texto), descartado


def dias(conn: psycopg.Connection, hasta: date) -> list[date]:
    """Días con líneas de los últimos `DIAS_ATRAS`, del más reciente al más antiguo (con el
    índice de `instante`: un EXISTS por día, sin recorrer la tabla)."""
    salida = []
    for n in range(DIAS_ATRAS):
        d = hasta - timedelta(days=n)
        desde, fin = _ventana(d)
        fila = conn.execute(
            "SELECT EXISTS (SELECT 1 FROM log_motor WHERE instante >= %s AND instante < %s)", (desde, fin)
        ).fetchone()
        if fila and fila[0]:
            salida.append(d)
    return salida


@dataclass(frozen=True)
class Dia:
    lineas: list[Linea]  # la página pedida, lo más reciente arriba
    total: int  # las que pasan el filtro
    total_dia: int  # todas las del día
    motores: list[str]
    componentes: list[str]
    busquedas: list[str]


def del_dia(conn: psycopg.Connection, d: date, filtro: Filtro, offset: int, limite: int) -> Dia:
    desde, fin = _ventana(d)
    dentro = "instante >= %(desde)s AND instante < %(fin)s"
    base = {"desde": desde, "fin": fin}
    total_dia = conn.execute(f"SELECT count(*) FROM log_motor WHERE {dentro}", base).fetchone()[0]

    def distintos(columna: str) -> list[str]:
        filas = conn.execute(
            f"SELECT DISTINCT {columna} FROM log_motor WHERE {dentro} AND {columna} IS NOT NULL ORDER BY 1", base
        ).fetchall()
        return [f[0] for f in filas]

    condiciones, p = filtro.sql()
    p = {**base, **p}
    total = conn.execute(f"SELECT count(*) FROM log_motor WHERE {dentro}{condiciones}", p).fetchone()[0]
    filas = conn.execute(
        f"SELECT {_COLUMNAS} FROM log_motor WHERE {dentro}{condiciones} "
        "ORDER BY instante DESC, id DESC OFFSET %(offset)s LIMIT %(limite)s",
        {**p, "offset": offset, "limite": limite},
    ).fetchall()
    return Dia([_linea(f) for f in filas], total, total_dia, distintos("motor"), distintos("componente"),
               distintos("busqueda"))


def ultimo_id(conn: psycopg.Connection) -> int:
    """Hasta dónde llega el directo ahora (con el margen de MARGEN_DIRECTO)."""
    fila = conn.execute(
        "SELECT coalesce(max(id), 0) FROM log_motor WHERE recibido < clock_timestamp() - %s", (MARGEN_DIRECTO,)
    ).fetchone()
    return int(fila[0]) if fila else 0


@dataclass(frozen=True)
class Nuevas:
    lineas: list[Linea]  # las que pasan el filtro, en orden de id
    hasta: int  # siguiente `desde` (avanza también con las que no pasan el filtro)


def nuevas(conn: psycopg.Connection, d: date, desde_id: int, filtro: Filtro) -> Nuevas:
    """Líneas del día `d` con id mayor que `desde_id` y recibidas hace más del margen."""
    inicio, fin = _ventana(d)
    tope = conn.execute(
        "SELECT max(id) FROM (SELECT id FROM log_motor WHERE id > %s AND recibido < clock_timestamp() - %s "
        "ORDER BY id LIMIT %s) t",
        (desde_id, MARGEN_DIRECTO, MAX_DIRECTO),
    ).fetchone()[0]
    if tope is None:
        return Nuevas([], desde_id)
    condiciones, p = filtro.sql()
    filas = conn.execute(
        f"SELECT {_COLUMNAS} FROM log_motor WHERE id > %(desde_id)s AND id <= %(tope)s "
        f"AND instante >= %(inicio)s AND instante < %(fin)s{condiciones} ORDER BY id",
        {**p, "desde_id": desde_id, "tope": tope, "inicio": inicio, "fin": fin},
    ).fetchall()
    return Nuevas([_linea(f) for f in filas], int(tope))


def para_descarga(conn: psycopg.Connection, rango: str, d: date, filtro: Filtro, ahora: datetime) -> list[Linea]:
    """Líneas filtradas de la descarga, de la más antigua a la más reciente."""
    if rango == "hora":
        desde, fin = ahora - timedelta(hours=1), ahora + timedelta(minutes=1)
    elif rango == "7d":
        hasta = ahora.astimezone(MADRID).date()
        desde, fin = _inicio(hasta - timedelta(days=6)), _inicio(hasta + timedelta(days=1))
    else:
        desde, fin = _ventana(d)
    condiciones, p = filtro.sql()
    filas = conn.execute(
        f"SELECT {_COLUMNAS} FROM log_motor WHERE instante >= %(desde)s AND instante < %(fin)s{condiciones} "
        "ORDER BY instante, id LIMIT %(max)s",
        {**p, "desde": desde, "fin": fin, "max": MAX_DESCARGA},
    ).fetchall()
    return [_linea(f) for f in filas]


def como_log(lineas: list[Linea], con_motor: bool = False) -> bytes:
    return "".join(ln.texto(con_motor) + "\n" for ln in lineas).encode("utf-8")


def como_jsonl_gz(lineas: list[Linea]) -> bytes:
    return gzip.compress("".join(ln.como_json() + "\n" for ln in lineas).encode("utf-8"), mtime=0)
