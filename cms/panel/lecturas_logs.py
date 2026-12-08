"""Logs del motor para la pestaña Logs de Actividad (fase 2d-3b, docs/cms-maquetas.md §6.10).

El motor escribe JSON por líneas en `CITA_LOGS_DIR`, un fichero por día de Madrid
(`AAAA-MM-DD.jsonl`, src/cita_watcher/logs.py); el CMS lo monta en solo lectura. Aquí no
hay base de datos: se lee el fichero del día, se filtra y se pagina. Las líneas a medio
escribir (sin salto final) se dejan para la siguiente lectura. Una línea que no es JSON
se ignora.

Los logs del motor no llevan datos personales (regla del motor). Aun así, un texto de
búsqueda que parezca uno (NIE, DNI, móvil, correo) no se busca ni vuelve a la página.
"""

from __future__ import annotations

import gzip
import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from cita_watcher.tiempo import MADRID

PATRON_FICHERO = re.compile(r"^(\d{4}-\d{2}-\d{2})\.jsonl$")
MAX_BYTES = 20 * 1024 * 1024  # de un día se leen como mucho los últimos 20 MB
MAX_TEXTO = 100
VALORES = {"DEBUG": 10, "INFO": 20, "WARNING": 30, "ERROR": 40, "CRITICAL": 50}
NIVELES = (("todos", "Todos"), ("INFO", "INFO o más"), ("WARNING", "WARNING o más"), ("ERROR", "ERROR o más"))
RANGOS = (("hora", "última hora"), ("dia", "el día elegido"), ("7d", "7 días"))
FORMATOS = ("log", "jsonl.gz")

# NIE, DNI, móvil español o correo. Con límites de palabra: un support ID de F5 (muchas
# cifras seguidas) sí se puede buscar.
_PARECE_PERSONAL = re.compile(r"\b[XYZ]\d{7}[A-Z]\b|\b\d{8}[A-Z]\b|\b(?:\+?34)?[67]\d{8}\b|\S@\S", re.IGNORECASE)


def directorio() -> Path:
    return Path(os.environ.get("CITA_LOGS_DIR", "/logs"))


def hoy() -> date:
    return datetime.now(MADRID).date()


def fichero(base: Path, dia: date) -> Path:
    return base / f"{dia.isoformat()}.jsonl"


def dias(base: Path) -> list[date]:
    """Días con fichero, del más reciente al más antiguo."""
    try:
        nombres = [p.name for p in base.iterdir()]
    except OSError:
        return []
    salida = []
    for n in nombres:
        m = PATRON_FICHERO.match(n)
        if m:
            try:
                salida.append(date.fromisoformat(m.group(1)))
            except ValueError:
                continue
    return sorted(salida, reverse=True)


def parece_personal(texto: str) -> bool:
    return bool(_PARECE_PERSONAL.search(texto))


@dataclass(frozen=True)
class Linea:
    fin: int  # posición en bytes justo después de la línea (id del evento SSE)
    instante: datetime  # hora de Madrid
    nivel: str
    componente: str
    orden: str
    busqueda: str
    mensaje: str
    traza: str
    crudo: str = field(repr=False)  # la línea JSON tal cual (descarga .jsonl.gz)

    @property
    def grave(self) -> bool:
        return VALORES.get(self.nivel, 0) >= VALORES["WARNING"]

    def texto(self) -> str:
        """Formato de la descarga .log."""
        quien = f" [{self.busqueda}]" if self.busqueda else ""
        orden = f" ({self.orden})" if self.orden and self.orden != "vigilar" else ""
        salida = f"{self.instante:%Y-%m-%d %H:%M:%S} {self.nivel:<7} {self.componente}{orden}{quien}: {self.mensaje}"
        if self.traza:
            salida += "\n" + "\n".join("    " + t for t in self.traza.splitlines())
        return salida

    def para_directo(self) -> dict[str, object]:
        return {"hora": f"{self.instante:%H:%M:%S}", "nivel": self.nivel, "componente": self.componente,
                "busqueda": self.busqueda, "mensaje": self.mensaje, "traza": self.traza, "grave": self.grave}


def _linea(crudo: str, fin: int) -> Linea | None:
    try:
        d = json.loads(crudo)
        t = datetime.fromisoformat(str(d["t"]).replace("Z", "+00:00"))
        if t.tzinfo is None:
            t = t.replace(tzinfo=UTC)
    except (ValueError, KeyError, TypeError):
        return None
    if not isinstance(d, dict):
        return None
    return Linea(
        fin=fin, instante=t.astimezone(MADRID), nivel=str(d.get("nivel", "")), componente=str(d.get("componente", "")),
        orden=str(d.get("orden", "")), busqueda=str(d.get("busqueda", "")), mensaje=str(d.get("mensaje", "")),
        traza=str(d.get("traza", "")), crudo=crudo,
    )


@dataclass(frozen=True)
class Lectura:
    lineas: list[Linea]  # en orden del fichero (de la más antigua a la más reciente)
    fin: int  # hasta dónde se ha leído (siguiente `desde`)
    recortado: bool = False  # el fichero pasaba de MAX_BYTES y no se ha leído el principio


def leer(base: Path, dia: date, desde: int = 0) -> Lectura:
    """Líneas completas a partir de la posición `desde`. Sin fichero: vacío."""
    f = fichero(base, dia)
    try:
        with f.open("rb") as fh:
            tam = os.fstat(fh.fileno()).st_size
            if desde > tam:  # el fichero se ha vuelto a crear: desde el principio
                desde = 0
            recortado = tam - desde > MAX_BYTES
            if recortado:
                desde = tam - MAX_BYTES
            fh.seek(desde)
            datos = fh.read(tam - desde)
    except OSError:
        return Lectura([], 0)
    if recortado:  # se empieza en la primera línea completa
        corte = datos.find(b"\n") + 1
        desde += corte
        datos = datos[corte:]
    ultimo = datos.rfind(b"\n")
    if ultimo < 0:
        return Lectura([], desde, recortado)
    lineas = []
    pos = desde
    for trozo in datos[: ultimo + 1].split(b"\n")[:-1]:
        pos += len(trozo) + 1
        linea = _linea(trozo.decode("utf-8", errors="replace"), pos)
        if linea is not None:
            lineas.append(linea)
    return Lectura(lineas, desde + ultimo + 1, recortado)


@dataclass(frozen=True)
class Filtro:
    nivel: str = "todos"
    componente: str = ""
    busqueda: str = ""
    texto: str = ""

    def acepta(self, ln: Linea) -> bool:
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
    componente = g.get("componente", "")[:60]
    busqueda = g.get("busqueda", "")[:60]
    texto = " ".join(g.get("q", "").split())[:MAX_TEXTO]
    descartado = bool(texto) and parece_personal(texto)
    if descartado:
        texto = ""
    # Componente y búsqueda: solo letras, cifras, puntos, guiones y _ (nombres del motor).
    componente = componente if re.fullmatch(r"[\w.\-]*", componente) else ""
    busqueda = busqueda if re.fullmatch(r"[\w.\-]*", busqueda) else ""
    return Filtro(nivel, componente, busqueda, texto), descartado


def opciones(lineas: list[Linea]) -> tuple[list[str], list[str]]:
    """Componentes y búsquedas que aparecen en las líneas (para los desplegables)."""
    return (sorted({ln.componente for ln in lineas if ln.componente}),
            sorted({ln.busqueda for ln in lineas if ln.busqueda}))


def para_descarga(base: Path, rango: str, dia: date, filtro: Filtro, ahora: datetime) -> list[Linea]:
    """Líneas filtradas de la descarga, de la más antigua a la más reciente."""
    if rango == "hora":
        desde = ahora - timedelta(hours=1)
        dias_ = sorted({desde.astimezone(MADRID).date(), ahora.astimezone(MADRID).date()})
    elif rango == "7d":
        fin = ahora.astimezone(MADRID).date()
        dias_ = [fin - timedelta(days=n) for n in range(6, -1, -1)]
        desde = None
    else:
        dias_ = [dia]
        desde = None
    salida = []
    for d in dias_:
        for ln in leer(base, d).lineas:
            if (desde is None or ln.instante >= desde) and filtro.acepta(ln):
                salida.append(ln)
    return salida


def como_log(lineas: list[Linea]) -> bytes:
    return "".join(ln.texto() + "\n" for ln in lineas).encode("utf-8")


def como_jsonl_gz(lineas: list[Linea]) -> bytes:
    return gzip.compress("".join(ln.crudo + "\n" for ln in lineas).encode("utf-8"), mtime=0)
