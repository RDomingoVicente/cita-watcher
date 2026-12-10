"""Lecturas del catálogo de trámites (fase 2e-3, motor 0023, CMS 0007). Solo SELECT, con el
rol cita_cms; donde hay una función de cita_watcher.datos.catalogo se usa esa.

- Trámites con alias: códigos, provincias que lo tienen y búsquedas que lo usan.
- Coherencia de los perfiles: el trámite de cada perfil TOML comparado con el desplegable
  capturado de su provincia. El motor elige la opción por el texto visible: un texto que no
  coincide hace parar la búsqueda en `citar`.
- Cobertura de un trámite, provincias y el desplegable de una provincia.
- Vista previa de una importación (catalogo.importar sin aplicar: no escribe nada).

Datos públicos de ICP: sin datos personales.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

import psycopg

from cita_watcher import config, perfiles
from cita_watcher.datos import catalogo
from cita_watcher.perfiles import ETIQUETAS_GRUPO

FILTROS_PROVINCIA = (
    ("todas", "Todas"), ("capturadas", "Capturadas"), ("pendientes", "Pendientes"),
    ("fallo", "Con fallo"), ("no_admitidas", "No admitidas"),
)
FILTROS_GRUPO = (("todos", "Todos"), *ETIQUETAS_GRUPO.items())
ACCESO = {
    "vigilancia": ("vigilancia", "activa"),
    "reconocimiento": ("solo reconocimiento", "sin-horario"),
    "no": ("no admitida", "waf"),
}
# Estado de la coherencia de un perfil: (texto, clase de la etiqueta).
COHERENCIA = {
    "ok": ("coincide", "activa"),
    "texto": ("texto distinto", "waf"),
    "grupo": ("otro grupo", "waf"),
    "ausente": ("ya no aparece", "waf"),
    "falta": ("no está en el desplegable", "waf"),
    "sin_captura": ("provincia sin captura", "sin-horario"),
    "sin_provincia": ("provincia fuera del catálogo", "sin-horario"),
}


def acceso(base_path: str) -> tuple[str, str]:
    """(texto, clase) del acceso a la aplicación de la provincia."""
    return ACCESO[catalogo.acceso(base_path)]


# --- Trámites ---------------------------------------------------------------------------


@dataclass(frozen=True)
class FilaTramite:
    alias: str
    nombre: str
    grupo: str
    codigos: tuple[str, ...]
    provincias: int  # capturadas con alguno de sus códigos
    busquedas: int  # sin archivar, con un perfil de este trámite
    perfiles: tuple[str, ...]

    @property
    def etiqueta_grupo(self) -> str:
        return ETIQUETAS_GRUPO[self.grupo]


@dataclass(frozen=True)
class Coherencia:
    perfil: str
    provincia: str
    codigo: str
    texto: str  # el del perfil
    alias: tuple[str, ...]  # trámites del catálogo con ese código y grupo
    estado: str  # clave de COHERENCIA
    en_catalogo: str | None  # el texto del desplegable, si es otro

    @property
    def etiqueta(self) -> str:
        return COHERENCIA[self.estado][0]

    @property
    def clase(self) -> str:
        return COHERENCIA[self.estado][1]


@dataclass(frozen=True)
class PantallaTramites:
    filas: list[FilaTramite]
    capturadas: int
    coherencia: list[Coherencia]
    perfiles_invalidos: list[str]


def _perfiles() -> tuple[list[perfiles.Perfil], list[str]]:
    """Perfiles válidos y los nombres de los que no se pueden leer (no rompen la página)."""
    validos = perfiles.listar_validos()
    try:
        todos = sorted(p.stem for p in config.directorio_perfiles().glob("*.toml"))
    except OSError:
        todos = [p.id for p in validos]
    ids = {p.id for p in validos}
    return validos, [n for n in todos if n not in ids]


def _alias_de(perfil: perfiles.Perfil, tramites: list[catalogo.FilaTramite]) -> tuple[str, ...]:
    return tuple(t.alias for t in tramites if t.grupo == perfil.grupo_tramite and perfil.tramite.codigo in t.codigos)


def pantalla_tramites(conn: psycopg.Connection) -> PantallaTramites:
    tramites = catalogo.tramites(conn)
    validos, invalidos = _perfiles()
    busquedas_por_perfil = dict(conn.execute(
        "SELECT perfil, count(*) FROM busqueda WHERE archivada IS NULL GROUP BY perfil"
    ).fetchall())
    perfiles_de: dict[str, list[str]] = {t.alias: [] for t in tramites}
    for p in validos:
        for alias in _alias_de(p, tramites):
            perfiles_de[alias].append(p.id)
    filas = [
        FilaTramite(t.alias, t.nombre, t.grupo, t.codigos, t.provincias,
                    sum(busquedas_por_perfil.get(p, 0) for p in perfiles_de[t.alias]), tuple(perfiles_de[t.alias]))
        for t in tramites
    ]
    capturadas = conn.execute("SELECT count(*) FROM provincia WHERE capturada IS NOT NULL").fetchone()[0]  # type: ignore[index]
    return PantallaTramites(filas, capturadas, coherencia(conn, validos, tramites), invalidos)


def coherencia(conn: psycopg.Connection, validos: list[perfiles.Perfil],
               tramites: list[catalogo.FilaTramite]) -> list[Coherencia]:
    salida = []
    for p in sorted(validos, key=lambda p: (p.provincia, p.id)):
        prov = conn.execute("SELECT id, capturada FROM provincia WHERE nombre = %s", (p.provincia,)).fetchone()
        fila = None
        if prov is not None:
            fila = conn.execute(
                "SELECT grupo, texto, ausente FROM provincia_tramite WHERE provincia_id = %s AND codigo = %s",
                (prov[0], p.tramite.codigo),
            ).fetchone()
        en_catalogo = None
        if prov is None:
            estado = "sin_provincia"
        elif prov[1] is None:
            estado = "sin_captura"
        elif fila is None:
            estado = "falta"
        elif fila[2]:
            estado = "ausente"
        elif fila[0] != p.grupo_tramite:
            estado = "grupo"
        elif fila[1] != p.tramite.texto:
            estado, en_catalogo = "texto", fila[1]
        else:
            estado = "ok"
        salida.append(Coherencia(p.id, p.provincia, p.tramite.codigo, p.tramite.texto,
                                 _alias_de(p, tramites), estado, en_catalogo))
    return salida


@dataclass(frozen=True)
class FilaCobertura:
    provincia: str
    acceso: tuple[str, str]
    codigo: str | None
    texto: str | None
    preferido: bool  # el primer código del trámite


@dataclass(frozen=True)
class Cobertura:
    tramite: FilaTramite
    filas: list[FilaCobertura]

    @property
    def con_tramite(self) -> int:
        return sum(1 for f in self.filas if f.codigo)


def cobertura(conn: psycopg.Connection, alias: str) -> Cobertura | None:
    """El trámite y, por provincia capturada, el código que se usaría y su texto allí."""
    fila = next((f for f in pantalla_tramites(conn).filas if f.alias == alias), None)
    if fila is None:
        return None
    base = {f.nombre: f.base_path for f in catalogo.provincias(conn)}
    filas = [
        FilaCobertura(nombre, acceso(base[nombre]), r.codigo if r else None, r.texto if r else None,
                      bool(r and fila.codigos and r.codigo == fila.codigos[0]))
        for nombre, r in catalogo.cobertura(conn, alias)
    ]
    # Primero las que no lo tienen (lo que hay que mirar), después por nombre.
    return Cobertura(fila, sorted(filas, key=lambda f: (f.codigo is not None, f.provincia)))


# --- Provincias -------------------------------------------------------------------------


def filtros_de(f: catalogo.FilaProvincia) -> set[str]:
    claves = {"todas"}
    if f.capturada is not None:
        claves.add("capturadas")
    if f.objetivo and f.capturada is None and f.fallo_estado is None:
        claves.add("pendientes")
    if f.fallo_estado is not None:
        claves.add("fallo")
    if not f.admitida:
        claves.add("no_admitidas")
    return claves


@dataclass(frozen=True)
class Rechazo:
    instante: datetime
    provincia: str
    tipo: str | None


def provincias(conn: psycopg.Connection) -> tuple[list[catalogo.FilaProvincia], Rechazo | None]:
    rechazo = catalogo.ultimo_rechazo(conn)
    return catalogo.provincias(conn), Rechazo(*rechazo) if rechazo else None


@dataclass(frozen=True)
class FilaDesplegable:
    codigo: str
    grupo: str
    texto: str
    visto: datetime
    ausente: bool
    alias: tuple[str, ...]  # trámites que usan este código

    @property
    def etiqueta_grupo(self) -> str:
        return ETIQUETAS_GRUPO[self.grupo]


def desplegable(conn: psycopg.Connection, nombre: str) -> list[FilaDesplegable]:
    """Lo visto en el desplegable de la provincia: primero lo vigente, por grupo y texto."""
    filas = conn.execute(
        """
        SELECT pt.codigo, pt.grupo, pt.texto, pt.visto, pt.ausente,
               array(SELECT c.alias FROM tramite_codigo c JOIN tramite t ON t.alias = c.alias
                     WHERE c.codigo = pt.codigo AND t.grupo = pt.grupo ORDER BY c.alias)
        FROM provincia_tramite pt JOIN provincia p ON p.id = pt.provincia_id
        WHERE p.nombre = %s
        ORDER BY pt.ausente, pt.grupo, pt.texto
        """,
        (nombre,),
    ).fetchall()
    return [FilaDesplegable(c, g, t, v, a, tuple(al)) for c, g, t, v, a, al in filas]


# --- Importación ------------------------------------------------------------------------


def previa(conn: psycopg.Connection, texto: str) -> catalogo.Previa:
    """Lo que haría la importación, sin guardar nada. ErrorUsuario si el fichero no vale."""
    return catalogo.importar(conn, catalogo.leer_json(texto), aplicar=False)
