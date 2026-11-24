"""Titulares: alta interactiva, listado enmascarado, baja y descifrado.

El NIE y el nombre se cifran con pgp_sym_encrypt dentro de PostgreSQL; la clave y
los datos viajan como parámetros, nunca interpolados en el SQL. El listado descifra
y enmascara dentro de la base: el valor en claro no llega a Python.

El nombre solo se muestra en claro en la confirmación interactiva del alta (lo
comprueba quien acaba de escribirlo); nunca en logs ni listados.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from dataclasses import dataclass

import psycopg

from cita_watcher.datos import notificar_cambio
from cita_watcher.datos.contacto import enmascarar_email, enmascarar_movil, validar_email, validar_movil
from cita_watcher.datos.nie import alias_revela_datos, enmascarar_nie, validar_nie
from cita_watcher.errores import ErrorConfiguracion, ErrorUsuario

log = logging.getLogger(__name__)

PATRON_ALIAS = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
LONGITUD_MAXIMA_NOMBRE = 200
INTENTOS = 3
OPCIONES_CIFRADO = "cipher-algo=aes256"

# Enmascarado dentro de PostgreSQL (mismo formato que nie/contacto.enmascarar_*).
SQL_NIE_MASCARA = "left(d.nie, 3) || repeat('*', greatest(length(d.nie) - 4, 0)) || right(d.nie, 1)"
SQL_NOMBRE_MASCARA = r"regexp_replace(d.nombre, '(\S)\S*', '\1***', 'g')"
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


def validar_alias(alias: str) -> str:
    alias = alias.strip()
    if not PATRON_ALIAS.match(alias):
        raise ErrorUsuario(
            "alias no válido: minúsculas, cifras y guiones, hasta 40 caracteres, empezando por letra o cifra"
        )
    if alias_revela_datos(alias):
        raise ErrorUsuario("el alias no puede parecer un número de documento")
    return alias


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


def alta_interactiva(
    conn: psycopg.Connection,
    clave: str,
    preguntar: Preguntar | None = None,
    escribir: Escribir | None = None,
) -> str:
    """Pide alias, NIE, nombre y nacionalidad por consola, confirma y guarda.

    Devuelve el alias. Los datos personales nunca se aceptan como argumentos.
    """
    preguntar = preguntar or input
    escribir = escribir or print
    comprobar_clave(conn, clave)
    catalogo = paises(conn)
    if not catalogo:
        raise ErrorConfiguracion("catálogo pais_icp vacío: ¿falta migrar?")

    def validar_alias_nuevo(texto: str) -> str:
        alias = validar_alias(texto)
        if existe(conn, alias):
            raise ErrorUsuario(f"ya existe un titular con el alias {alias}")
        return alias

    def validar_nombre(texto: str) -> str:
        nombre = texto.strip()  # sin más normalización: ICP exige coincidencia exacta
        if not nombre:
            raise ErrorUsuario("el nombre no puede estar vacío")
        if len(nombre) > LONGITUD_MAXIMA_NOMBRE:
            raise ErrorUsuario(f"el nombre supera {LONGITUD_MAXIMA_NOMBRE} caracteres")
        return nombre

    def validar_nacionalidad(texto: str) -> str:
        nacionalidad = texto.strip()
        if not nacionalidad:
            raise ErrorUsuario("la nacionalidad no puede estar vacía")
        if nacionalidad.casefold() not in catalogo:
            raise ErrorUsuario("esa nacionalidad no figura en el desplegable de ICP (pais_icp)")
        return catalogo[nacionalidad.casefold()]

    escribir("Alta de titular. Escribe los datos tal como figuran en el documento.")
    alias = _preguntar_hasta_valido(preguntar, escribir, "Alias: ", validar_alias_nuevo)
    nie = _preguntar_hasta_valido(preguntar, escribir, "NIE: ", validar_nie)
    otro = _alias_con_nie(conn, clave, nie)
    if otro:
        raise ErrorUsuario(f"ese NIE ya está dado de alta con el alias {otro}")
    nombre = _preguntar_hasta_valido(
        preguntar, escribir, "Nombre y apellidos (como en el documento): ", validar_nombre
    )
    nacionalidad = _preguntar_hasta_valido(
        preguntar, escribir, "Nacionalidad (nombre o código, como en ICP): ", validar_nacionalidad
    )
    movil = _preguntar_hasta_valido(preguntar, escribir, "Móvil (español, 9 cifras): ", validar_movil)
    email = _preguntar_hasta_valido(preguntar, escribir, "Email: ", validar_email)

    intentos = 0
    while alias_revela_datos(alias, nie, nombre):
        intentos += 1
        if intentos > INTENTOS:
            raise ErrorUsuario("demasiados intentos: no se ha guardado nada")
        escribir("  El alias contiene parte del NIE o del nombre; elige otro.")
        alias = _preguntar_hasta_valido(preguntar, escribir, "Alias: ", validar_alias_nuevo)

    escribir("")
    escribir(f"  Alias:        {alias}")
    escribir(f"  NIE:          {enmascarar_nie(nie)}")
    escribir(f"  Nombre:       {nombre}")
    escribir(f"  Nacionalidad: {nacionalidad}")
    escribir(f"  Móvil:        {movil}")
    escribir(f"  Email:        {email}")
    respuesta = preguntar("¿Guardar? Escribe «si» para confirmar: ").strip().lower()
    if respuesta not in ("si", "sí"):
        raise ErrorUsuario("cancelado: no se ha guardado nada")

    with conn.transaction():
        conn.execute(
            """
            INSERT INTO titular (alias, nie_cif, nombre_cif, nacionalidad, movil_cif, email_cif)
            VALUES (%(alias)s,
                    pgp_sym_encrypt(%(nie)s, %(clave)s, %(opciones)s),
                    pgp_sym_encrypt(%(nombre)s, %(clave)s, %(opciones)s),
                    %(nacionalidad)s,
                    pgp_sym_encrypt(%(movil)s, %(clave)s, %(opciones)s),
                    pgp_sym_encrypt(%(email)s, %(clave)s, %(opciones)s))
            """,
            {
                "alias": alias,
                "nie": nie,
                "nombre": nombre,
                "nacionalidad": nacionalidad,
                "movil": movil,
                "email": email,
                "clave": clave,
                "opciones": OPCIONES_CIFRADO,
            },
        )
        notificar_cambio(conn)
    log.info("titular %s dado de alta", alias)
    return alias


def listar(conn: psycopg.Connection, clave: str) -> list[FilaTitular]:
    try:
        filas = conn.execute(
            f"""
            SELECT t.alias, {SQL_NIE_MASCARA}, {SQL_NOMBRE_MASCARA}, {SQL_MOVIL_MASCARA}, {SQL_EMAIL_MASCARA},
                   t.nacionalidad,
                   (SELECT count(*) FROM busqueda b WHERE b.titular_id = t.id),
                   EXISTS (SELECT 1 FROM pais_icp p WHERE p.nombre = t.nacionalidad)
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


def baja(
    conn: psycopg.Connection,
    alias: str,
    preguntar: Preguntar | None = None,
    escribir: Escribir | None = None,
    origen: str = "cli",
) -> list[str]:
    """Borra el titular (DELETE real) y desactiva sus búsquedas.

    Las búsquedas y sus consultas se conservan con titular_id a NULL. Devuelve los
    nombres de las búsquedas afectadas.
    """
    preguntar = preguntar or input
    escribir = escribir or print
    fila = conn.execute("SELECT id FROM titular WHERE alias = %s", (alias,)).fetchone()
    if not fila:
        raise ErrorUsuario(f"no existe el titular {alias}")
    titular_id = fila[0]
    busquedas = [
        f[0]
        for f in conn.execute(
            "SELECT nombre FROM busqueda WHERE titular_id = %s ORDER BY nombre", (titular_id,)
        )
    ]
    escribir(f"Se borrarán los datos del titular {alias} (no se puede deshacer).")
    if busquedas:
        escribir("Búsquedas que se desactivan y quedan sin titular: " + ", ".join(busquedas))
    if preguntar("Escribe el alias para confirmar: ").strip() != alias:
        raise ErrorUsuario("confirmación incorrecta: no se ha borrado nada")

    with conn.transaction():
        conn.execute("SELECT 1 FROM titular WHERE id = %s FOR UPDATE", (titular_id,))
        conn.execute(
            """
            INSERT INTO busqueda_evento (busqueda_id, evento, origen)
            SELECT id, 'titular_baja', %s FROM busqueda WHERE titular_id = %s
            """,
            (origen, titular_id),
        )
        conn.execute("UPDATE busqueda SET activa = false WHERE titular_id = %s", (titular_id,))
        conn.execute("DELETE FROM titular WHERE id = %s", (titular_id,))
        notificar_cambio(conn)
    log.info("titular %s dado de baja; búsquedas desactivadas: %d", alias, len(busquedas))

    # Limpieza de las tuplas muertas. No es un borrado seguro (pueden quedar copias en
    # el WAL, en copias de seguridad o en el disco): la protección es el cifrado.
    try:
        conn.execute("VACUUM titular")
    except psycopg.Error as exc:
        log.warning("VACUUM titular falló: %s", type(exc).__name__)
    return busquedas


def descifrar(conn: psycopg.Connection, clave: str, alias: str) -> DatosTitular:
    """Datos en claro del titular. Solo para rellenar acEntrada y para ofuscar."""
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
