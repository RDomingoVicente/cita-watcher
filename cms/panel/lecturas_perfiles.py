"""Lecturas de los perfiles (fase 2f-2, plan aprobado el 14/12/2026; motor 0025 y 0026, CMS
0008 y 0009). Solo SELECT; donde hay una función de cita_watcher.datos se usa esa.

- Resumen por provincia: perfiles por nivel de verificación y búsquedas que los usan.
- Perfiles de una provincia, con su trámite del catálogo, verificación, búsquedas y
  coherencia con la última captura; y los trámites de esa provincia que aún no tienen perfil.
- Ficha de un perfil: versión vigente, historial y búsquedas.
- Reconocimientos (2f-3, motor 0027, CMS 0010): el último de cada perfil y los de su ficha.

Datos públicos de ICP: sin datos personales.
"""

from __future__ import annotations

from dataclasses import dataclass

import psycopg

from cita_watcher import perfiles
from cita_watcher.datos import catalogo
from cita_watcher.datos import perfiles as datos_perfiles
from cita_watcher.datos import reconocimientos
from cita_watcher.errores import ErrorUsuario
from panel import lecturas_catalogo as lc

# Verificación de un perfil: (texto, clase de la etiqueta).
VERIFICACION = {
    "sin_reconocer": ("sin reconocer", "sin-horario"),
    "acentrada": ("hasta acEntrada", "pausada"),
    "accitar": ("hasta acCitar", "activa"),
}
NOMBRES_CAMPO = {
    "nie": "número de documento",
    "nombre": "nombre y apellidos",
    "nacionalidad": "nacionalidad",
    "anno_nacimiento": "año de nacimiento",
    "caducidad_tarjeta": "caducidad de la tarjeta",
}
NOMBRES_DOCUMENTO = {"nie": "NIE", "pasaporte": "pasaporte"}
# Estado de una petición de reconocimiento: (texto, clase de la etiqueta).
RECONOCIMIENTO = {
    reconocimientos.PENDIENTE: ("en cola", "pausada"),
    reconocimientos.EN_CURSO: ("en curso", "pausada"),
    reconocimientos.COINCIDE: ("coincide", "activa"),
    reconocimientos.NO_COINCIDE: ("no coincide", "waf"),
    reconocimientos.FALLO: ("fallo", "waf"),
    reconocimientos.CANCELADO: ("cancelado", "sin-horario"),
}


def verificacion(nivel: str | None) -> tuple[str, str]:
    return VERIFICACION.get(nivel or "", ("sin versión", "waf"))


@dataclass(frozen=True)
class FilaPerfil:
    perfil: perfiles.Perfil
    alias: tuple[str, ...]  # trámites del catálogo con su código y grupo
    busquedas: int  # sin archivar
    activas: int
    coherencia: lc.Coherencia
    reconocimiento: reconocimientos.Reconocimiento | None = None  # la última petición

    @property
    def verificacion(self) -> tuple[str, str]:
        return verificacion(self.perfil.verificacion)

    @property
    def en_cola(self) -> tuple[str, str] | None:
        """Etiqueta de la petición abierta (en cola o en curso), si la hay."""
        r = self.reconocimiento
        return RECONOCIMIENTO[r.estado] if r is not None and r.abierto else None

    @property
    def puede_reconocer(self) -> bool:
        return self.perfil.verificacion == "sin_reconocer" and self.en_cola is None


@dataclass(frozen=True)
class ResumenProvincia:
    provincia: str
    perfiles: int
    por_nivel: list[tuple[int, str, str]]  # (cuántos, texto, clase), en el orden de VERIFICACION
    busquedas: int
    activas: int


@dataclass(frozen=True)
class SinPerfil:
    """Un trámite que la provincia tiene en su catálogo y que aún no tiene perfil allí."""

    alias: str
    nombre: str
    codigo: str
    texto: str
    estado: str  # datos_perfiles.CREAR o ID_OCUPADO
    id: str


def _busquedas(conn: psycopg.Connection) -> dict[str, tuple[int, int]]:
    return {
        p: (n, a) for p, n, a in conn.execute(
            "SELECT perfil, count(*), count(*) FILTER (WHERE activa) FROM busqueda "
            "WHERE archivada IS NULL GROUP BY perfil"
        )
    }


def filas(conn: psycopg.Connection, provincia: str | None = None) -> list[FilaPerfil]:
    tramites = catalogo.tramites(conn)
    vigentes = datos_perfiles.listar(conn, provincia)
    coherencia = {c.perfil: c for c in lc.coherencia(conn, vigentes, tramites)}
    busquedas = _busquedas(conn)
    ultimos = reconocimientos.ultimos(conn)
    return [
        FilaPerfil(p, coherencia[p.id].alias, *busquedas.get(p.id, (0, 0)), coherencia[p.id], ultimos.get(p.id))
        for p in vigentes
    ]


def provincias_elegibles(conn: psycopg.Connection) -> list[str]:
    """Las del desplegable: con perfiles o vigilables con captura (se les pueden crear)."""
    con_perfiles = {p.provincia for p in datos_perfiles.listar(conn)}
    vigilables = {f.nombre for f in catalogo.provincias(conn) if f.capturada is not None and catalogo.vigilable(f.base_path)}
    return sorted(con_perfiles | vigilables)


def resumen(conn: psycopg.Connection) -> list[ResumenProvincia]:
    por_provincia: dict[str, list[FilaPerfil]] = {}
    for f in filas(conn):
        por_provincia.setdefault(f.perfil.provincia, []).append(f)
    salida = []
    for nombre, fs in sorted(por_provincia.items()):
        niveles = [(sum(1 for f in fs if f.perfil.verificacion == n), texto, clase)
                   for n, (texto, clase) in VERIFICACION.items()]
        salida.append(ResumenProvincia(nombre, len(fs), niveles, sum(f.busquedas for f in fs), sum(f.activas for f in fs)))
    return salida


def sin_perfil(conn: psycopg.Connection, provincia: str) -> list[SinPerfil]:
    """Trámites con alias que la provincia tiene y a los que se puede crear perfil."""
    salida = []
    for t in catalogo.tramites(conn):
        c = datos_perfiles.candidato(conn, t.alias, provincia)
        if c is None or c.resuelto is None or c.estado not in (datos_perfiles.CREAR, datos_perfiles.ID_OCUPADO):
            continue
        salida.append(SinPerfil(t.alias, t.nombre, c.resuelto.codigo, c.resuelto.texto, c.estado, c.id))
    return salida


@dataclass(frozen=True)
class Ficha:
    fila: FilaPerfil
    historial: list[datos_perfiles.Version]
    busquedas: list[tuple[str, bool]]
    reconocimientos: list[reconocimientos.Reconocimiento]  # los últimos, el más reciente primero

    @property
    def activas(self) -> int:
        return sum(1 for _, activa in self.busquedas if activa)


def ficha(conn: psycopg.Connection, perfil_id: str) -> Ficha | None:
    """None si no existe o no tiene versión vigente (no se puede editar desde aquí)."""
    try:
        perfiles.validar_id(perfil_id)
    except ErrorUsuario:
        return None
    fila = next((f for f in filas(conn) if f.perfil.id == perfil_id), None)
    if fila is None:
        return None
    return Ficha(fila, datos_perfiles.historial(conn, perfil_id), datos_perfiles.busquedas_de(conn, perfil_id),
                 reconocimientos.listar(conn, perfil_id, limite=MAX_RECONOCIMIENTOS))


MAX_RECONOCIMIENTOS = 10  # en la ficha


def estado_reconocimiento(r: reconocimientos.Reconocimiento) -> tuple[str, str]:
    return RECONOCIMIENTO.get(r.estado, (r.estado, "sin-horario"))
