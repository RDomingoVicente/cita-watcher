"""Catálogo de trámites de ICP (migración 0023, fase 2e-1; decisiones del usuario, 08/12/2026).

- Provincias con su aplicación de ICP (`base_path`). Si el cliente puede visitarla lo
  decide la lista cerrada del código (`icp/urls.PREFIJOS_ADMITIDOS`), no la base; si se
  puede vigilar, `urls.PREFIJOS_VIGILANCIA` (fase 2e-2: Madrid y Barcelona, admitidas
  para el crawler y el reconocimiento, aún sin vigilar).
- Lo que hay en el desplegable de cada provincia (`provincia_tramite`): código, grupo y
  el texto exacto en esa provincia. Se importa desde el JSON del crawler
  (`herramientas/catalogo/tramites.json`) con vista previa: nuevo, cambiado, sin cambios
  y ausente. **Nunca se borra**: lo que deja de verse queda `ausente`.
- Los trámites con los que se trabaja (`tramite`), por alias: valen para todas las
  provincias y agrupan uno o varios códigos por orden de preferencia. En cada provincia
  se usa el primero que tenga (`resolver`), con el texto de esa provincia.

Datos públicos de ICP: sin datos personales.
"""

from __future__ import annotations

import json
import re
import tomllib
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import psycopg

from cita_watcher.errores import ErrorUsuario
from cita_watcher.icp import urls
from cita_watcher.perfiles import DOCUMENTOS, ETIQUETAS_GRUPO

GRUPOS = tuple(ETIQUETAS_GRUPO)  # policia, extranjeria
GRUPO_POR_ETIQUETA = {v: k for k, v in ETIQUETAS_GRUPO.items()}
BASE_PATHS = ("/icpplus", "/icpplustie", "/icpplustieb", "/icpplustiem", "/icpco")  # CHECK de la 0023
PATRON_ALIAS = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
PATRON_CODIGO = re.compile(r"^[0-9]{1,6}$")
NUEVO, CAMBIADO, SIN_CAMBIOS, AUSENTE = "nuevo", "cambiado", "sin_cambios", "ausente"
# Orden en que se guardan y se enseñan los campos de acEntrada (el de los TOML).
ORDEN_CAMPOS = ("nie", "nombre", "nacionalidad", "anno_nacimiento", "caducidad_tarjeta")


def admitida(base_path: str) -> bool:
    """La aplicación de la provincia está en la lista cerrada del cliente de ICP."""
    return f"{base_path}/" in urls.PREFIJOS_ADMITIDOS


def vigilable(base_path: str) -> bool:
    """La aplicación está verificada para vigilar (urls.PREFIJOS_VIGILANCIA)."""
    return f"{base_path}/" in urls.PREFIJOS_VIGILANCIA


def acceso(base_path: str) -> str:
    """«vigilancia», «reconocimiento» (solo crawler y --reconocer) o «no»."""
    return "vigilancia" if vigilable(base_path) else "reconocimiento" if admitida(base_path) else "no"


# --- Lectura de los ficheros del crawler -----------------------------------------------

@dataclass(frozen=True)
class TramiteJson:
    codigo: str
    grupo: str  # policia | extranjeria
    texto: str


@dataclass(frozen=True)
class ProvinciaJson:
    nombre: str
    p: int
    base_path: str
    capturado: datetime
    fuente: str  # icp | fixture | importacion
    tramites: tuple[TramiteJson, ...]


def _grupo(valor: Any, donde: str) -> str:
    if valor in GRUPOS:
        return str(valor)
    if valor in GRUPO_POR_ETIQUETA:
        return GRUPO_POR_ETIQUETA[valor]
    raise ErrorUsuario(f"{donde}: grupo desconocido {valor!r} (se esperaba {' o '.join(ETIQUETAS_GRUPO.values())})")


def _provincia_basica(nombre: Any, p: Any, base_path: Any, donde: str) -> tuple[str, int, str]:
    if not isinstance(nombre, str) or not 1 <= len(nombre.strip()) <= 60:
        raise ErrorUsuario(f"{donde}: nombre de provincia no válido")
    if isinstance(p, bool) or not isinstance(p, int) or p <= 0:
        raise ErrorUsuario(f"{donde}: «p» debe ser un entero positivo")
    if base_path not in BASE_PATHS:
        raise ErrorUsuario(f"{donde}: base_path {base_path!r} desconocido ({', '.join(BASE_PATHS)})")
    return nombre.strip(), p, base_path


def leer_json(texto: str) -> list[ProvinciaJson]:
    """El formato de tramites.json: {provincia: {p, base_path, capturado, fuente, tramites}}."""
    try:
        datos = json.loads(texto)
    except json.JSONDecodeError as exc:
        raise ErrorUsuario(f"el fichero no es JSON válido (línea {exc.lineno})") from None
    if not isinstance(datos, dict) or not datos:
        raise ErrorUsuario("se esperaba un objeto {provincia: {...}} con al menos una provincia")
    salida = []
    for nombre, v in sorted(datos.items()):
        donde = f"provincia {nombre!r}"
        if not isinstance(v, dict):
            raise ErrorUsuario(f"{donde}: se esperaba un objeto")
        nombre_, p, base = _provincia_basica(nombre, v.get("p"), v.get("base_path"), donde)
        try:
            capturado = datetime.fromisoformat(v["capturado"]) if v.get("capturado") else datetime.now(UTC)
        except (TypeError, ValueError):
            raise ErrorUsuario(f"{donde}: «capturado» no es una fecha ISO") from None
        if capturado.tzinfo is None:
            capturado = capturado.replace(tzinfo=UTC)
        fuente = v.get("fuente") if v.get("fuente") in ("icp", "fixture") else "importacion"
        tramites = v.get("tramites")
        if not isinstance(tramites, list):
            raise ErrorUsuario(f"{donde}: «tramites» debe ser una lista")
        vistos: dict[str, TramiteJson] = {}
        for i, t in enumerate(tramites):
            dt = f"{donde}, trámite {i + 1}"
            if not isinstance(t, dict):
                raise ErrorUsuario(f"{dt}: se esperaba un objeto")
            codigo, texto_t = str(t.get("codigo", "")), t.get("texto")
            if not PATRON_CODIGO.match(codigo):
                raise ErrorUsuario(f"{dt}: código {codigo!r} no válido")
            if not isinstance(texto_t, str) or not 1 <= len(texto_t.strip()) <= 300:
                raise ErrorUsuario(f"{dt}: texto vacío o de más de 300 caracteres")
            if codigo in vistos:
                raise ErrorUsuario(f"{dt}: código {codigo} repetido en la provincia")
            vistos[codigo] = TramiteJson(codigo, _grupo(t.get("grupo"), dt), texto_t.strip())
        salida.append(ProvinciaJson(nombre_, p, base, capturado, fuente, tuple(vistos.values())))
    return salida


def leer_provincias_toml(texto: str) -> list[dict[str, Any]]:
    """El formato de provincias.toml: [[provincia]] nombre, p, base_path, objetivo."""
    try:
        filas = tomllib.loads(texto).get("provincia", [])
    except tomllib.TOMLDecodeError as exc:
        raise ErrorUsuario(f"provincias: TOML no válido ({exc})") from None
    salida = []
    for i, f in enumerate(filas):
        nombre, p, base = _provincia_basica(f.get("nombre"), f.get("p"), f.get("base_path"), f"provincia {i + 1}")
        salida.append({"nombre": nombre, "p": p, "base_path": base, "objetivo": bool(f.get("objetivo", False))})
    return salida


# --- Provincias -------------------------------------------------------------------------

def guardar_provincias(conn: psycopg.Connection, filas: list[dict[str, Any]], con_objetivo: bool = True) -> tuple[int, int]:
    """Alta o actualización por nombre (p, base_path y, si `con_objetivo`, objetivo).
    Devuelve (nuevas, actualizadas)."""
    nuevas = actualizadas = 0
    with conn.transaction():
        for f in filas:
            fila = conn.execute(
                "SELECT p, base_path, objetivo FROM provincia WHERE nombre = %s", (f["nombre"],)
            ).fetchone()
            if fila is None:
                conn.execute(
                    "INSERT INTO provincia (nombre, p, base_path, objetivo) VALUES (%s, %s, %s, %s)",
                    (f["nombre"], f["p"], f["base_path"], f.get("objetivo", False) if con_objetivo else False),
                )
                nuevas += 1
                continue
            objetivo = f.get("objetivo", fila[2]) if con_objetivo else fila[2]
            if (fila[0], fila[1], fila[2]) != (f["p"], f["base_path"], objetivo):
                conn.execute(
                    "UPDATE provincia SET p = %s, base_path = %s, objetivo = %s WHERE nombre = %s",
                    (f["p"], f["base_path"], objetivo, f["nombre"]),
                )
                actualizadas += 1
    return nuevas, actualizadas


def fijar_objetivo(conn: psycopg.Connection, nombre: str, objetivo: bool) -> None:
    if conn.execute("UPDATE provincia SET objetivo = %s WHERE nombre = %s", (objetivo, nombre)).rowcount == 0:
        raise ErrorUsuario(f"no existe la provincia {nombre}")


@dataclass(frozen=True)
class FilaProvincia:
    nombre: str
    p: int
    base_path: str
    objetivo: bool
    capturada: datetime | None
    fuente: str | None
    tramites: int  # vistos en la última captura
    ausentes: int
    fallo_estado: str | None
    fallo_paso: str | None
    fallo_mensaje: str | None
    fallo_instante: datetime | None
    fallo_intentos: int

    @property
    def admitida(self) -> bool:
        return admitida(self.base_path)

    @property
    def vigilable(self) -> bool:
        return vigilable(self.base_path)


def provincias(conn: psycopg.Connection) -> list[FilaProvincia]:
    filas = conn.execute(
        """
        SELECT p.nombre, p.p, p.base_path, p.objetivo, p.capturada, p.fuente,
               count(t.codigo) FILTER (WHERE NOT t.ausente), count(t.codigo) FILTER (WHERE t.ausente),
               p.fallo_estado, p.fallo_paso, p.fallo_mensaje, p.fallo_instante, p.fallo_intentos
        FROM provincia p LEFT JOIN provincia_tramite t ON t.provincia_id = p.id
        GROUP BY p.id ORDER BY p.nombre
        """
    ).fetchall()
    return [FilaProvincia(*f) for f in filas]


def provincia(conn: psycopg.Connection, nombre: str) -> FilaProvincia | None:
    return next((f for f in provincias(conn) if f.nombre == nombre), None)


def pendientes(conn: psycopg.Connection) -> tuple[list[FilaProvincia], list[FilaProvincia]]:
    """(para la tanda, el resto) entre las objetivo aún sin capturar y que no fallaron antes
    (las fallidas se reintentan a mano con --provincia). Las tandas solo recorren
    aplicaciones verificadas (urls.PREFIJOS_VIGILANCIA, con Madrid y Barcelona desde el
    10/12/2026); una admitida sin verificar, a mano con --provincia."""
    sin = [f for f in provincias(conn) if f.objetivo and f.capturada is None and f.fallo_estado is None]
    return [f for f in sin if f.vigilable], [f for f in sin if not f.vigilable]


def apuntar_fallo(conn: psycopg.Connection, nombre: str, estado: str, paso: str | None, mensaje: str | None) -> None:
    conn.execute(
        """
        UPDATE provincia SET fallo_estado = %s, fallo_paso = %s, fallo_mensaje = %s,
               fallo_instante = clock_timestamp(), fallo_intentos = fallo_intentos + 1
        WHERE nombre = %s
        """,
        (estado[:40], (paso or None) and paso[:40], (mensaje or None) and mensaje[:300], nombre),
    )


def apuntar_rechazo(conn: psycopg.Connection, provincia_: str, tipo: str | None, mensaje: str | None) -> None:
    conn.execute(
        "INSERT INTO catalogo_rechazo (provincia, tipo, mensaje) VALUES (%s, %s, %s)",
        (provincia_[:60], (tipo or None) and tipo[:40], (mensaje or None) and mensaje[:300]),
    )


def ultimo_rechazo(conn: psycopg.Connection) -> tuple[datetime, str, str | None] | None:
    fila = conn.execute(
        "SELECT instante, provincia, tipo FROM catalogo_rechazo ORDER BY instante DESC LIMIT 1"
    ).fetchone()
    return (fila[0], fila[1], fila[2]) if fila else None


# --- Importación del catálogo (vista previa y aplicación) --------------------------------

@dataclass(frozen=True)
class Cambio:
    provincia: str
    codigo: str
    tipo: str  # nuevo | cambiado | sin_cambios | ausente
    grupo: str
    texto: str
    antes: str | None = None  # texto (o grupo) anterior si cambia; «ausente» si reaparece


@dataclass
class Previa:
    provincias_nuevas: list[str] = field(default_factory=list)
    provincias_cambiadas: list[tuple[str, str]] = field(default_factory=list)
    saltadas: list[tuple[str, str]] = field(default_factory=list)  # (provincia, motivo)
    cambios: list[Cambio] = field(default_factory=list)

    def cuenta(self, tipo: str) -> int:
        return sum(1 for c in self.cambios if c.tipo == tipo)

    def de_tipo(self, tipo: str) -> list[Cambio]:
        return [c for c in self.cambios if c.tipo == tipo]

    @property
    def hay_cambios(self) -> bool:
        return bool(self.provincias_nuevas or self.provincias_cambiadas
                    or any(c.tipo != SIN_CAMBIOS for c in self.cambios))


def importar(conn: psycopg.Connection, entrada: list[ProvinciaJson], aplicar: bool = False) -> Previa:
    """Compara con la base y, con `aplicar`, guarda (todo en una transacción). Una
    provincia cuya captura es más antigua que la de la base se salta. Nunca borra."""
    previa = Previa()
    with conn.transaction():
        for prov in entrada:
            fila = conn.execute(
                "SELECT id, p, base_path, capturada FROM provincia WHERE nombre = %s FOR UPDATE", (prov.nombre,)
            ).fetchone()
            if fila is None:
                previa.provincias_nuevas.append(prov.nombre)
                pid, actuales = None, {}
            else:
                pid, p, base, capturada = fila
                if capturada is not None and capturada > prov.capturado:
                    previa.saltadas.append((prov.nombre, f"la base tiene una captura más reciente ({capturada:%d/%m/%Y})"))
                    continue
                if (p, base) != (prov.p, prov.base_path):
                    previa.provincias_cambiadas.append(
                        (prov.nombre, f"p {p}→{prov.p}" if p != prov.p else f"{base}→{prov.base_path}"))
                actuales = {
                    c: (g, t, a) for c, g, t, a in conn.execute(
                        "SELECT codigo, grupo, texto, ausente FROM provincia_tramite WHERE provincia_id = %s", (pid,))
                }
            for t in prov.tramites:
                antes = actuales.get(t.codigo)
                if antes is None:
                    previa.cambios.append(Cambio(prov.nombre, t.codigo, NUEVO, t.grupo, t.texto))
                elif antes[2]:
                    previa.cambios.append(Cambio(prov.nombre, t.codigo, CAMBIADO, t.grupo, t.texto, "ausente"))
                elif (antes[0], antes[1]) != (t.grupo, t.texto):
                    previa.cambios.append(Cambio(prov.nombre, t.codigo, CAMBIADO, t.grupo, t.texto,
                                                 antes[1] if antes[1] != t.texto else antes[0]))
                else:
                    previa.cambios.append(Cambio(prov.nombre, t.codigo, SIN_CAMBIOS, t.grupo, t.texto))
            nuevos = {t.codigo for t in prov.tramites}
            for codigo, (g, texto, ausente) in sorted(actuales.items()):
                if codigo not in nuevos and not ausente:
                    previa.cambios.append(Cambio(prov.nombre, codigo, AUSENTE, g, texto))
            if aplicar:
                _guardar(conn, pid, prov)
    return previa


def _guardar(conn: psycopg.Connection, pid: int | None, prov: ProvinciaJson) -> None:
    if pid is None:
        pid = conn.execute(
            "INSERT INTO provincia (nombre, p, base_path, capturada, fuente) VALUES (%s, %s, %s, %s, %s) RETURNING id",
            (prov.nombre, prov.p, prov.base_path, prov.capturado, prov.fuente),
        ).fetchone()[0]  # type: ignore[index]
    else:
        conn.execute(
            """
            UPDATE provincia SET p = %s, base_path = %s, capturada = %s, fuente = %s,
                   fallo_estado = NULL, fallo_paso = NULL, fallo_mensaje = NULL, fallo_instante = NULL
            WHERE id = %s
            """,
            (prov.p, prov.base_path, prov.capturado, prov.fuente, pid),
        )
    for t in prov.tramites:
        conn.execute(
            """
            INSERT INTO provincia_tramite (provincia_id, codigo, grupo, texto, visto)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (provincia_id, codigo) DO UPDATE
               SET grupo = EXCLUDED.grupo, texto = EXCLUDED.texto, visto = EXCLUDED.visto, ausente = false
            """,
            (pid, t.codigo, t.grupo, t.texto, prov.capturado),
        )
    conn.execute(
        "UPDATE provincia_tramite SET ausente = true WHERE provincia_id = %s AND NOT (codigo = ANY(%s))",
        (pid, [t.codigo for t in prov.tramites]),
    )


def registrar_captura(conn: psycopg.Connection, nombre: str, tramites: list[dict[str, str]], fuente: str = "icp") -> Previa:
    """El crawler guarda lo que ha leído en el `citar` de una provincia que ya está en la
    base (formato de extraer_tramites: codigo, grupo con la etiqueta visible, texto)."""
    fila = conn.execute("SELECT p, base_path FROM provincia WHERE nombre = %s", (nombre,)).fetchone()
    if fila is None:
        raise ErrorUsuario(f"no existe la provincia {nombre}")
    texto = json.dumps({nombre: {"p": fila[0], "base_path": fila[1], "fuente": fuente,
                                 "capturado": datetime.now(UTC).isoformat(), "tramites": tramites}})
    return importar(conn, leer_json(texto), aplicar=True)


def exportar(conn: psycopg.Connection) -> str:
    """El catálogo en el formato de tramites.json (las provincias con captura y sus trámites
    no ausentes), para llevarlo a otra base (del HP al NAS) o refrescar la semilla en git."""
    salida: dict[str, Any] = {}
    for pid, nombre, p, base, capturada, fuente in conn.execute(
        "SELECT id, nombre, p, base_path, capturada, fuente FROM provincia WHERE capturada IS NOT NULL ORDER BY nombre"
    ).fetchall():
        filas = conn.execute(
            "SELECT codigo, grupo, texto FROM provincia_tramite WHERE provincia_id = %s AND NOT ausente "
            "ORDER BY grupo DESC, texto", (pid,)).fetchall()
        salida[nombre] = {
            "p": p, "base_path": base, "capturado": capturada.astimezone(UTC).isoformat(timespec="seconds"),
            "fuente": fuente if fuente in ("icp", "fixture") else "icp",
            "tramites": [{"codigo": c, "grupo": ETIQUETAS_GRUPO[g], "texto": t} for c, g, t in filas],
        }
    return json.dumps(salida, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


# --- Trámites con alias ------------------------------------------------------------------

@dataclass(frozen=True)
class FilaTramite:
    alias: str
    nombre: str
    grupo: str
    codigos: tuple[str, ...]  # por orden de preferencia
    provincias: int  # provincias con alguno de sus códigos (no ausente)


def tramites(conn: psycopg.Connection) -> list[FilaTramite]:
    filas = conn.execute(
        """
        SELECT t.alias, t.nombre, t.grupo,
               array(SELECT c.codigo FROM tramite_codigo c WHERE c.alias = t.alias ORDER BY c.prioridad),
               (SELECT count(DISTINCT pt.provincia_id) FROM provincia_tramite pt
                JOIN tramite_codigo c ON c.codigo = pt.codigo AND c.alias = t.alias
                WHERE NOT pt.ausente AND pt.grupo = t.grupo)
        FROM tramite t ORDER BY t.alias
        """
    ).fetchall()
    return [FilaTramite(a, n, g, tuple(cs), np) for a, n, g, cs, np in filas]


@dataclass(frozen=True)
class Resuelto:
    codigo: str
    grupo: str
    texto: str  # el de esa provincia, carácter a carácter


def resolver(conn: psycopg.Connection, alias: str, provincia_: str) -> Resuelto | None:
    """El código del trámite en esa provincia: el primero (por preferencia) que tenga en su
    desplegable, sin estar ausente y del mismo grupo. None si no tiene ninguno."""
    fila = conn.execute(
        """
        SELECT pt.codigo, pt.grupo, pt.texto
        FROM tramite t
        JOIN tramite_codigo c ON c.alias = t.alias
        JOIN provincia_tramite pt ON pt.codigo = c.codigo AND pt.grupo = t.grupo AND NOT pt.ausente
        JOIN provincia p ON p.id = pt.provincia_id
        WHERE t.alias = %s AND p.nombre = %s
        ORDER BY c.prioridad LIMIT 1
        """,
        (alias, provincia_),
    ).fetchone()
    return Resuelto(*fila) if fila else None


def cobertura(conn: psycopg.Connection, alias: str) -> list[tuple[str, Resuelto | None]]:
    """Cada provincia con captura y lo que daría `resolver` en ella."""
    if conn.execute("SELECT 1 FROM tramite WHERE alias = %s", (alias,)).fetchone() is None:
        raise ErrorUsuario(f"no existe el trámite {alias}")
    nombres = [n for (n,) in conn.execute("SELECT nombre FROM provincia WHERE capturada IS NOT NULL ORDER BY nombre")]
    return [(n, resolver(conn, alias, n)) for n in nombres]


def _validar_codigos(conn: psycopg.Connection, grupo: str, codigos: list[str]) -> None:
    if not codigos:
        raise ErrorUsuario("hace falta al menos un código")
    if len(set(codigos)) != len(codigos):
        raise ErrorUsuario("códigos repetidos")
    for c in codigos:
        if not PATRON_CODIGO.match(c):
            raise ErrorUsuario(f"código {c!r} no válido")
        grupos = {g for (g,) in conn.execute("SELECT DISTINCT grupo FROM provincia_tramite WHERE codigo = %s", (c,))}
        if not grupos:
            raise ErrorUsuario(f"el código {c} no está en el catálogo de ninguna provincia")
        if grupo not in grupos:
            raise ErrorUsuario(f"el código {c} no es del grupo {grupo} ({ETIQUETAS_GRUPO[grupo]})")


def alta_tramite(conn: psycopg.Connection, alias: str, nombre: str, grupo: str, codigos: list[str]) -> None:
    if not PATRON_ALIAS.match(alias):
        raise ErrorUsuario("alias no válido: minúsculas, cifras y guiones (máx. 40)")
    if not 1 <= len(nombre.strip()) <= 100:
        raise ErrorUsuario("nombre vacío o de más de 100 caracteres")
    if grupo not in GRUPOS:
        raise ErrorUsuario(f"grupo debe ser {' o '.join(GRUPOS)}")
    _validar_codigos(conn, grupo, codigos)
    with conn.transaction():
        try:
            conn.execute("INSERT INTO tramite (alias, nombre, grupo) VALUES (%s, %s, %s)", (alias, nombre.strip(), grupo))
        except psycopg.errors.UniqueViolation:
            raise ErrorUsuario(f"ya existe el trámite {alias}") from None
        _insertar_codigos(conn, alias, codigos)


def fijar_codigos(conn: psycopg.Connection, alias: str, codigos: list[str]) -> None:
    fila = conn.execute("SELECT grupo FROM tramite WHERE alias = %s", (alias,)).fetchone()
    if fila is None:
        raise ErrorUsuario(f"no existe el trámite {alias}")
    _validar_codigos(conn, fila[0], codigos)
    with conn.transaction():
        conn.execute("DELETE FROM tramite_codigo WHERE alias = %s", (alias,))
        _insertar_codigos(conn, alias, codigos)


def _insertar_codigos(conn: psycopg.Connection, alias: str, codigos: list[str]) -> None:
    for prioridad, c in enumerate(codigos, start=1):
        conn.execute("INSERT INTO tramite_codigo (alias, codigo, prioridad) VALUES (%s, %s, %s)", (alias, c, prioridad))


# --- Plantilla de cada trámite (0026, fase 2f-2) ----------------------------------------
# Lo que el catálogo no sabe: con qué documento se pide y qué campos tiene acEntrada. Un
# perfil creado desde el catálogo (`datos.perfiles.desde_catalogo`) la toma de aquí.

@dataclass(frozen=True)
class Plantilla:
    documento: str
    campos: tuple[str, ...]


def plantilla(conn: psycopg.Connection, alias: str) -> Plantilla:
    fila = conn.execute("SELECT documento, campos FROM tramite WHERE alias = %s", (alias,)).fetchone()
    if fila is None:
        raise ErrorUsuario(f"no existe el trámite {alias}")
    return Plantilla(fila[0], tuple(fila[1]))


def validar_documento_campos(documento: str, campos: list[str] | tuple[str, ...]) -> tuple[str, ...]:
    """Las reglas de `perfiles.validar` para el documento y los campos (también en los CHECK
    de `tramite` y `perfil_version`). Devuelve los campos en el orden canónico."""
    if documento not in DOCUMENTOS:
        raise ErrorUsuario("documento no admitido (nie o pasaporte)")
    if not set(campos) <= set(ORDEN_CAMPOS) or len(set(campos)) != len(campos):
        raise ErrorUsuario(f"campos no válidos (de entre {', '.join(ORDEN_CAMPOS)}, sin repetir)")
    if not {"nie", "nombre"} <= set(campos):
        raise ErrorUsuario("los campos tienen que incluir nie y nombre")
    return tuple(c for c in ORDEN_CAMPOS if c in campos)


def fijar_plantilla(conn: psycopg.Connection, alias: str, documento: str, campos: list[str]) -> None:
    """Cambia la plantilla del trámite. Solo vale para los perfiles que se creen después: los
    que ya existen no cambian (cada uno se edita en su ficha)."""
    ordenados = validar_documento_campos(documento, campos)
    cambiada = conn.execute(
        "UPDATE tramite SET documento = %s, campos = %s WHERE alias = %s RETURNING alias",
        (documento, list(ordenados), alias),
    ).fetchone()
    if cambiada is None:
        raise ErrorUsuario(f"no existe el trámite {alias}")
