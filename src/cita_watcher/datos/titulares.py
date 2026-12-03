"""Titulares: alta (interactiva en la CLI; validar_alta + guardar para el CMS), listado
enmascarado, baja y descifrado.

El NIE y el nombre se cifran con pgp_sym_encrypt dentro de PostgreSQL; la clave y
los datos viajan como parámetros, nunca interpolados en el SQL. El listado descifra
y enmascara dentro de la base: el valor en claro no llega a Python.

El nombre solo se muestra en claro en la confirmación interactiva del alta (lo
comprueba quien acaba de escribirlo); nunca en logs ni listados.

La validación es una sola para la CLI y el CMS (fase 2c): cada campo con su función, y
`validar_alta` las reúne con los mensajes por campo. Ningún mensaje repite el valor.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, datetime

import psycopg

from cita_watcher.datos import notificar_cambio
from cita_watcher.datos.citas import tiene_cita
from cita_watcher.datos.contacto import enmascarar_email, enmascarar_movil, validar_email, validar_movil
from cita_watcher.datos.nie import alias_revela_datos, enmascarar_nie, normalizar_nie, sin_acentos, validar_nie
from cita_watcher.errores import ErrorConfiguracion, ErrorUsuario
from cita_watcher.tiempo import MADRID

log = logging.getLogger(__name__)

PATRON_ALIAS = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
LONGITUD_MAXIMA_NOMBRE = 200
INTENTOS = 3
OPCIONES_CIFRADO = "cipher-algo=aes256"
# Campos del alta, en el orden del formulario (CMS) y de las preguntas (CLI).
CAMPOS_ALTA = ("alias", "nie", "nombre", "nacionalidad", "movil", "email", "consentimiento")
PRIMER_ANIO_CONSENTIMIENTO = 2000
# Alias propuesto (03/12/2026): número de expediente, sin nada del cliente (c-0001, c-0002…).
PATRON_ALIAS_NUMERADO = re.compile(r"^c-(\d+)$")
# Búsqueda por nombre o NIE (CMS): mínimo de caracteres por palabra y de cifras del NIE.
MINIMO_PALABRA = 2
MINIMO_NIE = 3
MAXIMO_RESULTADOS = 200
# Quitar acentos dentro de PostgreSQL sin la extensión unaccent (mayúsculas y minúsculas:
# con collation C, lower() solo pasa a minúsculas las letras ASCII).
ACENTOS_DE = "ÁÀÂÄÃÉÈÊËÍÌÎÏÓÒÔÖÕÚÙÛÜÑÇáàâäãéèêëíìîïóòôöõúùûüñç"
ACENTOS_A = "aaaaaeeeeiiiiooooouuuuncaaaaaeeeeiiiiooooouuuunc"

# Enmascarado dentro de PostgreSQL (mismo formato que nie/contacto.enmascarar_*).
SQL_NIE_MASCARA = "left(d.nie, 3) || repeat('*', greatest(length(d.nie) - 4, 0)) || right(d.nie, 1)"
SQL_NOMBRE_MASCARA = r"regexp_replace(d.nombre, '(\S)\S*', '\1***', 'g')"
# CMS (03/12/2026): nombre de pila entero y apellidos en inicial, para reconocer al cliente.
SQL_NOMBRE_PARCIAL = r"regexp_replace(d.nombre, '(\s)(\S)\S*', '\1\2***', 'g')"
SQL_MOVIL_MASCARA = "repeat('*', greatest(length(d.movil) - 3, 0)) || right(d.movil, 3)"
SQL_EMAIL_MASCARA = "left(d.email, 1) || '***@' || split_part(d.email, '@', 2)"

Preguntar = Callable[[str], str]
Escribir = Callable[[str], None]


@dataclass(frozen=True, repr=False)
class DatosTitular:
    """Datos en claro. El repr no los muestra, por si acaban en un log por error."""

    alias: str
    nie: str
    nombre: str
    nacionalidad: str
    movil: str | None = None
    email: str | None = None
    consentimiento: date | None = None  # 0017; None en altas anteriores

    def __repr__(self) -> str:
        movil = enmascarar_movil(self.movil) if self.movil else "***"
        email = enmascarar_email(self.email) if self.email else "***"
        return (
            f"DatosTitular(alias={self.alias!r}, nie={enmascarar_nie(self.nie)!r}, "
            f"nombre='***', movil={movil!r}, email={email!r})"
        )

    __str__ = __repr__


@dataclass(frozen=True)
class FilaTitular:
    alias: str
    nie_mascara: str
    nombre_mascara: str
    movil_mascara: str | None
    email_mascara: str | None
    nacionalidad: str
    busquedas: int
    nacionalidad_en_catalogo: bool = True
    consentimiento: date | None = None
    nombre_parcial: str = ""  # «Zacarías Q*** É***»: solo para el CMS


def validar_alias(alias: str) -> str:
    alias = alias.strip()
    if not PATRON_ALIAS.match(alias):
        raise ErrorUsuario(
            "alias no válido: minúsculas, cifras y guiones, hasta 40 caracteres, empezando por letra o cifra"
        )
    if alias_revela_datos(alias):
        raise ErrorUsuario("el alias no puede parecer un número de documento")
    return alias


def validar_nombre(texto: str) -> str:
    nombre = texto.strip()  # sin más normalización: ICP exige coincidencia exacta
    if not nombre:
        raise ErrorUsuario("el nombre no puede estar vacío")
    if len(nombre) > LONGITUD_MAXIMA_NOMBRE:
        raise ErrorUsuario(f"el nombre supera {LONGITUD_MAXIMA_NOMBRE} caracteres")
    return nombre


def validar_nacionalidad(catalogo: Mapping[str, str], texto: str) -> str:
    """Nombre o código del desplegable de ICP (`paises`); devuelve el nombre tal cual."""
    nacionalidad = texto.strip()
    if not nacionalidad:
        raise ErrorUsuario("la nacionalidad no puede estar vacía")
    if nacionalidad.casefold() not in catalogo:
        raise ErrorUsuario("esa nacionalidad no figura en el desplegable de ICP (pais_icp)")
    return catalogo[nacionalidad.casefold()]


def hoy_madrid() -> date:
    return datetime.now(MADRID).date()


def validar_consentimiento(texto: str, hoy: date, vacio_es_hoy: bool = False) -> date:
    """Fecha del consentimiento (AAAA-MM-DD, la del `<input type=date>`): obligatoria y no
    futura. En la CLI, vacío es hoy."""
    texto = texto.strip()
    if not texto:
        if vacio_es_hoy:
            return hoy
        raise ErrorUsuario("indica la fecha del consentimiento del cliente")
    try:
        fecha = date.fromisoformat(texto)
    except ValueError:
        raise ErrorUsuario("fecha no válida: el formato es AAAA-MM-DD") from None
    if fecha > hoy:
        raise ErrorUsuario("la fecha del consentimiento no puede ser futura")
    if fecha.year < PRIMER_ANIO_CONSENTIMIENTO:
        raise ErrorUsuario("fecha del consentimiento no válida")
    return fecha


def siguiente_alias(conn: psycopg.Connection) -> str:
    """El siguiente número de expediente libre (c-0001…): el alias que se propone al dar
    de alta, que nunca lleva nada del cliente."""
    numeros = [
        int(m.group(1)) for (a,) in conn.execute("SELECT alias FROM titular WHERE alias LIKE 'c-%'")
        if (m := PATRON_ALIAS_NUMERADO.match(a))
    ]
    return f"c-{max(numeros, default=0) + 1:04d}"


def buscar(conn: psycopg.Connection, clave: str, texto: str) -> list[str]:
    """Alias de los titulares cuyo alias o NIE contiene `texto`, o cuyo nombre contiene todas
    sus palabras (sin acentos ni mayúsculas). Descifra y compara dentro de PostgreSQL: ni el
    nombre ni el NIE en claro llegan a Python, y el texto buscado no va a ningún log."""
    palabras = [p for p in sin_acentos(texto).split() if len(p) >= MINIMO_PALABRA]
    nie = normalizar_nie(texto)
    alias = texto.strip().lower()
    if not palabras and len(nie) < MINIMO_NIE:
        return []
    try:
        filas = conn.execute(
            """
            SELECT t.alias FROM titular t
            CROSS JOIN LATERAL (
                SELECT lower(translate(pgp_sym_decrypt(t.nombre_cif, %(clave)s), %(de)s, %(a)s)) AS nombre,
                       upper(pgp_sym_decrypt(t.nie_cif, %(clave)s)) AS nie
            ) d
            WHERE strpos(t.alias, %(alias)s) > 0
               OR (length(%(nie)s) >= %(minimo_nie)s AND strpos(d.nie, %(nie)s) > 0)
               OR (cardinality(%(palabras)s::text[]) > 0
                   AND NOT EXISTS (SELECT 1 FROM unnest(%(palabras)s::text[]) p WHERE strpos(d.nombre, p) = 0))
            ORDER BY t.alias
            LIMIT %(maximo)s
            """,
            {"clave": clave, "de": ACENTOS_DE, "a": ACENTOS_A, "alias": alias, "nie": nie,
             "minimo_nie": MINIMO_NIE, "palabras": palabras, "maximo": MAXIMO_RESULTADOS},
        ).fetchall()
    except psycopg.Error as exc:
        raise ErrorConfiguracion("CITA_CLAVE_DATOS no descifra los titulares") from exc
    return [a for (a,) in filas]


def comprobar_clave(conn: psycopg.Connection, clave: str) -> None:
    """Falla si ya hay titulares y la clave no los descifra (evita mezclar claves)."""
    try:
        conn.execute("SELECT pgp_sym_decrypt(nie_cif, %s) IS NOT NULL FROM titular LIMIT 1", (clave,))
    except psycopg.Error as exc:
        raise ErrorConfiguracion(
            "CITA_CLAVE_DATOS no descifra los titulares existentes: ¿se ha cambiado la clave?"
        ) from exc


def existe(conn: psycopg.Connection, alias: str) -> bool:
    return conn.execute("SELECT 1 FROM titular WHERE alias = %s", (alias,)).fetchone() is not None


def _alias_con_nie(conn: psycopg.Connection, clave: str, nie: str) -> str | None:
    fila = conn.execute(
        "SELECT alias FROM titular WHERE pgp_sym_decrypt(nie_cif, %s) = %s", (clave, nie)
    ).fetchone()
    return fila[0] if fila else None


def paises(conn: psycopg.Connection) -> dict[str, str]:
    """Catálogo pais_icp: {nombre o código en minúsculas: nombre tal cual}."""
    catalogo: dict[str, str] = {}
    for codigo, nombre in conn.execute("SELECT codigo, nombre FROM pais_icp"):
        catalogo[nombre.casefold()] = nombre
        catalogo[codigo] = nombre
    return catalogo


def codigo_pais(conn: psycopg.Connection, nacionalidad: str) -> str | None:
    """Código del desplegable txtPaisNac de acEntrada para esa nacionalidad."""
    fila = conn.execute("SELECT codigo FROM pais_icp WHERE nombre = %s", (nacionalidad,)).fetchone()
    return fila[0] if fila else None


def _preguntar_hasta_valido(
    preguntar: Preguntar, escribir: Escribir, texto: str, validar: Callable[[str], str]
) -> str:
    for _ in range(INTENTOS):
        try:
            return validar(preguntar(texto))
        except ErrorUsuario as exc:
            escribir(f"  {exc}")
    raise ErrorUsuario("demasiados intentos: no se ha guardado nada")


def validar_alta(
    conn: psycopg.Connection, clave: str, campos: Mapping[str, str], hoy: date | None = None
) -> tuple[DatosTitular | None, dict[str, str]]:
    """Valida un alta completa (CMS). Devuelve los datos, o None y un error por campo.

    Comprueba también lo que depende de la base: alias libre, NIE no dado de alta ya y
    que el alias no revele el NIE ni el nombre. Los mensajes no repiten el valor."""
    comprobar_clave(conn, clave)
    catalogo = paises(conn)
    if not catalogo:
        raise ErrorConfiguracion("catálogo pais_icp vacío: ¿falta migrar?")
    hoy = hoy or hoy_madrid()
    validadores: dict[str, Callable[[str], object]] = {
        "alias": validar_alias,
        "nie": validar_nie,
        "nombre": validar_nombre,
        "nacionalidad": lambda t: validar_nacionalidad(catalogo, t),
        "movil": validar_movil,
        "email": validar_email,
        "consentimiento": lambda t: validar_consentimiento(t, hoy),
    }
    valores: dict[str, object] = {}
    errores: dict[str, str] = {}
    for campo, validar in validadores.items():
        try:
            valores[campo] = validar(campos.get(campo, ""))
        except ErrorUsuario as exc:
            errores[campo] = str(exc)
    alias, nie, nombre = valores.get("alias"), valores.get("nie"), valores.get("nombre")
    if isinstance(alias, str) and existe(conn, alias):
        errores["alias"] = f"ya existe un cliente con el alias {alias}"
    if isinstance(nie, str):
        otro = _alias_con_nie(conn, clave, nie)
        if otro:
            errores["nie"] = f"ese NIE ya está dado de alta con el alias {otro}"
    if "alias" not in errores and isinstance(alias, str) and alias_revela_datos(
        alias, nie if isinstance(nie, str) else None, nombre if isinstance(nombre, str) else None
    ):
        errores["alias"] = "el alias contiene parte del NIE o del nombre; elige otro"
    if errores:
        return None, errores
    return DatosTitular(**valores), {}  # type: ignore[arg-type]


def guardar(conn: psycopg.Connection, clave: str, datos: DatosTitular) -> str:
    """Inserta un titular ya validado (validar_alta o la CLI) y avisa a `vigilar`."""
    comprobar_clave(conn, clave)
    try:
        with conn.transaction():
            conn.execute(
                """
                INSERT INTO titular (alias, nie_cif, nombre_cif, nacionalidad, movil_cif, email_cif,
                                     consentimiento)
                VALUES (%(alias)s,
                        pgp_sym_encrypt(%(nie)s, %(clave)s, %(opciones)s),
                        pgp_sym_encrypt(%(nombre)s, %(clave)s, %(opciones)s),
                        %(nacionalidad)s,
                        pgp_sym_encrypt(%(movil)s, %(clave)s, %(opciones)s),
                        pgp_sym_encrypt(%(email)s, %(clave)s, %(opciones)s),
                        %(consentimiento)s)
                """,
                {
                    "alias": datos.alias,
                    "nie": datos.nie,
                    "nombre": datos.nombre,
                    "nacionalidad": datos.nacionalidad,
                    "movil": datos.movil,
                    "email": datos.email,
                    "consentimiento": datos.consentimiento,
                    "clave": clave,
                    "opciones": OPCIONES_CIFRADO,
                },
            )
            notificar_cambio(conn)
    except psycopg.errors.UniqueViolation:
        raise ErrorUsuario(f"ya existe un cliente con el alias {datos.alias}") from None
    log.info("titular %s dado de alta", datos.alias)
    return datos.alias


def alta_interactiva(
    conn: psycopg.Connection,
    clave: str,
    preguntar: Preguntar | None = None,
    escribir: Escribir | None = None,
    hoy: date | None = None,
) -> str:
    """Pide alias, NIE, nombre, nacionalidad, móvil, correo y fecha del consentimiento
    por consola, confirma y guarda.

    Devuelve el alias. Los datos personales nunca se aceptan como argumentos.
    """
    preguntar = preguntar or input
    escribir = escribir or print
    hoy = hoy or hoy_madrid()
    comprobar_clave(conn, clave)
    catalogo = paises(conn)
    if not catalogo:
        raise ErrorConfiguracion("catálogo pais_icp vacío: ¿falta migrar?")

    sugerido = siguiente_alias(conn)

    def validar_alias_nuevo(texto: str) -> str:
        alias = validar_alias(texto or sugerido)
        if existe(conn, alias):
            raise ErrorUsuario(f"ya existe un titular con el alias {alias}")
        return alias

    escribir("Alta de titular. Escribe los datos tal como figuran en el documento.")
    alias = _preguntar_hasta_valido(preguntar, escribir, f"Alias (vacío = {sugerido}): ", validar_alias_nuevo)
    nie = _preguntar_hasta_valido(preguntar, escribir, "NIE: ", validar_nie)
    otro = _alias_con_nie(conn, clave, nie)
    if otro:
        raise ErrorUsuario(f"ese NIE ya está dado de alta con el alias {otro}")
    nombre = _preguntar_hasta_valido(
        preguntar, escribir, "Nombre y apellidos (como en el documento): ", validar_nombre
    )
    nacionalidad = _preguntar_hasta_valido(
        preguntar, escribir, "Nacionalidad (nombre o código, como en ICP): ",
        lambda t: validar_nacionalidad(catalogo, t),
    )
    movil = _preguntar_hasta_valido(preguntar, escribir, "Móvil (español, 9 cifras): ", validar_movil)
    email = _preguntar_hasta_valido(preguntar, escribir, "Email: ", validar_email)
    consentimiento = _preguntar_hasta_valido(
        preguntar, escribir, "Fecha del consentimiento del titular (AAAA-MM-DD; vacío = hoy): ",
        lambda t: validar_consentimiento(t, hoy, vacio_es_hoy=True),
    )

    intentos = 0
    while alias_revela_datos(alias, nie, nombre):
        intentos += 1
        if intentos > INTENTOS:
            raise ErrorUsuario("demasiados intentos: no se ha guardado nada")
        escribir("  El alias contiene parte del NIE o del nombre; elige otro.")
        alias = _preguntar_hasta_valido(preguntar, escribir, "Alias: ", validar_alias_nuevo)

    escribir("")
    escribir(f"  Alias:          {alias}")
    escribir(f"  NIE:            {enmascarar_nie(nie)}")
    escribir(f"  Nombre:         {nombre}")
    escribir(f"  Nacionalidad:   {nacionalidad}")
    escribir(f"  Móvil:          {movil}")
    escribir(f"  Email:          {email}")
    escribir(f"  Consentimiento: {consentimiento:%d/%m/%Y}")
    respuesta = preguntar("¿Guardar? Escribe «si» para confirmar: ").strip().lower()
    if respuesta not in ("si", "sí"):
        raise ErrorUsuario("cancelado: no se ha guardado nada")
    return guardar(conn, clave, DatosTitular(alias, nie, nombre, nacionalidad, movil, email, consentimiento))


def listar(conn: psycopg.Connection, clave: str) -> list[FilaTitular]:
    try:
        filas = conn.execute(
            f"""
            SELECT t.alias, {SQL_NIE_MASCARA}, {SQL_NOMBRE_MASCARA}, {SQL_MOVIL_MASCARA}, {SQL_EMAIL_MASCARA},
                   t.nacionalidad,
                   (SELECT count(*) FROM busqueda b WHERE b.titular_id = t.id),
                   EXISTS (SELECT 1 FROM pais_icp p WHERE p.nombre = t.nacionalidad),
                   t.consentimiento, {SQL_NOMBRE_PARCIAL}
            FROM titular t
            CROSS JOIN LATERAL (
                SELECT pgp_sym_decrypt(t.nie_cif, %(clave)s)    AS nie,
                       pgp_sym_decrypt(t.nombre_cif, %(clave)s) AS nombre,
                       CASE WHEN t.movil_cif IS NULL THEN NULL
                            ELSE pgp_sym_decrypt(t.movil_cif, %(clave)s) END AS movil,
                       CASE WHEN t.email_cif IS NULL THEN NULL
                            ELSE pgp_sym_decrypt(t.email_cif, %(clave)s) END AS email
            ) d
            ORDER BY t.alias
            """,
            {"clave": clave},
        ).fetchall()
    except psycopg.Error as exc:
        raise ErrorConfiguracion("CITA_CLAVE_DATOS no descifra los titulares") from exc
    return [FilaTitular(*f) for f in filas]


def busquedas_de(conn: psycopg.Connection, alias: str) -> list[str]:
    """Nombres de las búsquedas del titular; ErrorUsuario si no existe."""
    fila = conn.execute("SELECT id FROM titular WHERE alias = %s", (alias,)).fetchone()
    if not fila:
        raise ErrorUsuario(f"no existe el titular {alias}")
    return [
        f[0] for f in conn.execute("SELECT nombre FROM busqueda WHERE titular_id = %s ORDER BY nombre", (fila[0],))
    ]


# --- Edición (03/12/2026) ---------------------------------------------------------------

# Lo que se puede cambiar siempre (no lo usa ICP para identificar al titular) y lo que solo
# sin búsquedas ni cita vigente. El alias, nunca.
CAMPOS_SIEMPRE = ("movil", "email", "consentimiento")
CAMPOS_IDENTIDAD = ("nie", "nombre", "nacionalidad")
CAMPOS_EDICION = CAMPOS_IDENTIDAD + CAMPOS_SIEMPRE
COLUMNA = {"nie": "nie_cif", "nombre": "nombre_cif", "nacionalidad": "nacionalidad", "movil": "movil_cif",
           "email": "email_cif", "consentimiento": "consentimiento"}
CIFRADOS = {"nie", "nombre", "movil", "email"}


@dataclass(frozen=True)
class Editables:
    campos: tuple[str, ...]
    motivo: str = ""  # por qué no se puede cambiar el resto


def editables(conn: psycopg.Connection, alias: str) -> Editables:
    """Qué campos del titular se pueden cambiar ahora mismo y por qué no los demás."""
    fila = conn.execute(
        """
        SELECT t.id,
               EXISTS (SELECT 1 FROM sesion_reserva s JOIN consulta c ON c.id = s.consulta_id
                       JOIN busqueda b ON b.id = c.busqueda_id
                       WHERE b.titular_id = t.id AND s.cerrada IS NULL),
               EXISTS (SELECT 1 FROM busqueda b WHERE b.titular_id = t.id)
        FROM titular t WHERE t.alias = %s
        """,
        (alias,),
    ).fetchone()
    if not fila:
        raise ErrorUsuario(f"no existe el titular {alias}")
    id_titular, reserva_en_marcha, con_busquedas = fila
    if reserva_en_marcha:
        return Editables((), "hay una reserva en marcha: espera a que termine")
    if con_busquedas:
        return Editables(CAMPOS_SIEMPRE, "tiene búsquedas (activas o en pausa): el NIE, el nombre y la "
                         "nacionalidad no se pueden cambiar")
    # Hoy una cita siempre cuelga de una búsqueda del titular (caso anterior); se comprueba
    # igual por si eso cambia (citas manuales, 2d).
    if tiene_cita(conn, id_titular):
        return Editables(CAMPOS_SIEMPRE, "tiene una cita reservada vigente: el NIE, el nombre y la "
                         "nacionalidad no se pueden cambiar")
    return Editables(CAMPOS_EDICION)


def validar_edicion(
    conn: psycopg.Connection, clave: str, alias: str, campos: Mapping[str, str], hoy: date | None = None
) -> tuple[dict[str, object], dict[str, str]]:
    """Valida los campos escritos (vacío = no cambia). Devuelve los cambios, o {} y un
    error por campo. Los mensajes no repiten el valor."""
    comprobar_clave(conn, clave)
    permitidos = editables(conn, alias)
    hoy = hoy or hoy_madrid()
    catalogo = paises(conn)
    validadores: dict[str, Callable[[str], object]] = {
        "nie": validar_nie,
        "nombre": validar_nombre,
        "nacionalidad": lambda t: validar_nacionalidad(catalogo, t),
        "movil": validar_movil,
        "email": validar_email,
        "consentimiento": lambda t: validar_consentimiento(t, hoy),
    }
    cambios: dict[str, object] = {}
    errores: dict[str, str] = {}
    for campo, validar in validadores.items():
        texto = campos.get(campo, "")
        if not texto.strip():
            continue
        if campo not in permitidos.campos:
            errores[campo] = permitidos.motivo
            continue
        try:
            cambios[campo] = validar(texto)
        except ErrorUsuario as exc:
            errores[campo] = str(exc)
    nie, nombre = cambios.get("nie"), cambios.get("nombre")
    if isinstance(nie, str):
        otro = _alias_con_nie(conn, clave, nie)
        if otro and otro != alias:
            errores["nie"] = f"ese NIE ya está dado de alta con el alias {otro}"
    if isinstance(nie, str) and alias_revela_datos(alias, nie, None):
        errores["nie"] = "el alias del cliente contiene parte de ese NIE: da de baja y de alta con otro alias"
    if isinstance(nombre, str) and alias_revela_datos(alias, None, nombre):
        errores["nombre"] = "el alias del cliente contiene parte de ese nombre: da de baja y de alta con otro alias"
    if not cambios and not errores:
        errores["general"] = "no has escrito ningún cambio"
    if errores:
        return {}, errores
    return cambios, {}


def editar(
    conn: psycopg.Connection, clave: str, alias: str, cambios: Mapping[str, object], origen: str = "cms"
) -> list[str]:
    """Guarda cambios ya validados (validar_edicion). Vuelve a comprobar en la misma
    transacción qué se puede cambiar (una reserva puede haber empezado entretanto).
    Registra en titular_evento los campos cambiados, nunca los valores."""
    campos = [c for c in CAMPOS_EDICION if c in cambios]
    if not campos:
        raise ErrorUsuario("no hay ningún cambio que guardar")
    comprobar_clave(conn, clave)
    with conn.transaction():
        fila = conn.execute("SELECT id FROM titular WHERE alias = %s FOR UPDATE", (alias,)).fetchone()
        if not fila:
            raise ErrorUsuario(f"no existe el titular {alias}")
        permitidos = editables(conn, alias)
        if any(c not in permitidos.campos for c in campos):
            raise ErrorUsuario(permitidos.motivo or "ese cambio no está permitido")
        asignaciones = ", ".join(
            f"{COLUMNA[c]} = pgp_sym_encrypt(%({c})s, %(clave)s, %(opciones)s)" if c in CIFRADOS
            else f"{COLUMNA[c]} = %({c})s"
            for c in campos
        )
        conn.execute(
            f"UPDATE titular SET {asignaciones} WHERE id = %(id)s",  # columnas de una lista fija
            {**{c: cambios[c] for c in campos}, "clave": clave, "opciones": OPCIONES_CIFRADO, "id": fila[0]},
        )
        conn.execute(
            "INSERT INTO titular_evento (titular_id, evento, campos, origen) VALUES (%s, 'editado', %s, %s)",
            (fila[0], campos, origen),
        )
        notificar_cambio(conn)
    log.info("titular %s editado: %s", alias, ", ".join(campos))
    return campos


def ultima_edicion(conn: psycopg.Connection, alias: str) -> tuple[datetime, list[str]] | None:
    fila = conn.execute(
        """
        SELECT e.instante, e.campos FROM titular_evento e JOIN titular t ON t.id = e.titular_id
        WHERE t.alias = %s ORDER BY e.instante DESC, e.id DESC LIMIT 1
        """,
        (alias,),
    ).fetchone()
    return (fila[0], list(fila[1])) if fila else None


def borrar(conn: psycopg.Connection, alias: str, origen: str = "cli") -> list[str]:
    """Borra el titular (DELETE real) y desactiva sus búsquedas, sin preguntar: la
    confirmación la pide quien llama (la CLI en `baja`, el CMS con el alias escrito).

    Las búsquedas y sus consultas se conservan con titular_id a NULL. Devuelve los
    nombres de las búsquedas afectadas. Sin `SELECT … FOR UPDATE` (pediría UPDATE sobre
    `titular` al rol del CMS): el DELETE ya bloquea la fila."""
    with conn.transaction():
        fila = conn.execute("SELECT id FROM titular WHERE alias = %s", (alias,)).fetchone()
        if not fila:
            raise ErrorUsuario(f"no existe el titular {alias}")
        titular_id = fila[0]
        busquedas = [
            f[0] for f in conn.execute(
                "UPDATE busqueda SET activa = false WHERE titular_id = %s RETURNING nombre", (titular_id,)
            )
        ]
        conn.execute(
            """
            INSERT INTO busqueda_evento (busqueda_id, evento, origen)
            SELECT id, 'titular_baja', %s FROM busqueda WHERE titular_id = %s
            """,
            (origen, titular_id),
        )
        conn.execute("DELETE FROM titular WHERE id = %s", (titular_id,))
        notificar_cambio(conn)
    busquedas.sort()
    log.info("titular %s dado de baja; búsquedas desactivadas: %d", alias, len(busquedas))

    # Limpieza de las tuplas muertas. No es un borrado seguro (pueden quedar copias en
    # el WAL, en copias de seguridad o en el disco): la protección es el cifrado. Con el
    # rol del CMS (no es dueño de la tabla) PostgreSQL solo avisa y no limpia.
    try:
        conn.execute("VACUUM titular")
    except psycopg.Error as exc:
        log.warning("VACUUM titular falló: %s", type(exc).__name__)
    return busquedas


def baja(
    conn: psycopg.Connection,
    alias: str,
    preguntar: Preguntar | None = None,
    escribir: Escribir | None = None,
    origen: str = "cli",
) -> list[str]:
    """Baja por consola: avisa de lo que se desactiva, pide el alias y llama a `borrar`."""
    preguntar = preguntar or input
    escribir = escribir or print
    busquedas = busquedas_de(conn, alias)
    escribir(f"Se borrarán los datos del titular {alias} (no se puede deshacer).")
    if busquedas:
        escribir("Búsquedas que se desactivan y quedan sin titular: " + ", ".join(busquedas))
    if preguntar("Escribe el alias para confirmar: ").strip() != alias:
        raise ErrorUsuario("confirmación incorrecta: no se ha borrado nada")
    return borrar(conn, alias, origen)


def descifrar(conn: psycopg.Connection, clave: str, alias: str) -> DatosTitular:
    """Datos en claro del titular. Solo para rellenar acEntrada, para ofuscar y para «Ver
    datos completos» del CMS (POST con no-store, 03/12/2026)."""
    try:
        fila = conn.execute(
            """
            SELECT alias, pgp_sym_decrypt(nie_cif, %(clave)s), pgp_sym_decrypt(nombre_cif, %(clave)s),
                   nacionalidad,
                   CASE WHEN movil_cif IS NULL THEN NULL ELSE pgp_sym_decrypt(movil_cif, %(clave)s) END,
                   CASE WHEN email_cif IS NULL THEN NULL ELSE pgp_sym_decrypt(email_cif, %(clave)s) END
            FROM titular WHERE alias = %(alias)s
            """,
            {"clave": clave, "alias": alias},
        ).fetchone()
    except psycopg.Error as exc:
        raise ErrorConfiguracion("CITA_CLAVE_DATOS no descifra el titular") from exc
    if not fila:
        raise ErrorUsuario(f"no existe el titular {alias}")
    return DatosTitular(*fila)
