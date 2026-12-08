"""Titulares: alta (interactiva en la CLI; validar_alta + guardar para el CMS), listado
enmascarado, baja y descifrado.

El documento (NIE o pasaporte, 0024), el nombre, el año de nacimiento y la caducidad de la
tarjeta se cifran con pgp_sym_encrypt dentro de PostgreSQL; la clave y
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
from typing import TYPE_CHECKING

import psycopg

from cita_watcher.datos import notificar_cambio
from cita_watcher.datos.citas import tiene_cita
from cita_watcher.datos.contacto import enmascarar_email, enmascarar_movil, validar_email, validar_movil
from cita_watcher.datos.nie import alias_revela_datos, enmascarar_nie, normalizar_nie, sin_acentos, validar_nie
from cita_watcher.errores import ErrorConfiguracion, ErrorUsuario
from cita_watcher.tiempo import MADRID

if TYPE_CHECKING:
    from cita_watcher.perfiles import Perfil

log = logging.getLogger(__name__)

PATRON_ALIAS = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
LONGITUD_MAXIMA_NOMBRE = 200
INTENTOS = 3
OPCIONES_CIFRADO = "cipher-algo=aes256"
# Campos del alta, en el orden del formulario (CMS) y de las preguntas (CLI).
# «nie» es el número del documento, sea del tipo que sea (0024: NIE o pasaporte).
CAMPOS_ALTA = ("alias", "tipo_documento", "nie", "nombre", "nacionalidad", "anno_nacimiento",
               "caducidad_tarjeta", "movil", "email", "consentimiento")
PRIMER_ANIO_CONSENTIMIENTO = 2000
# Tipo de documento (0024, 08/12/2026): asignación de NIE se pide con pasaporte. El DNI no
# (es de españoles). Pasaporte: letras y cifras, hasta 9 (maxlength de txtIdCitado en ICP).
TIPOS_DOCUMENTO = ("nie", "pasaporte")
NOMBRE_TIPO = {"nie": "NIE", "pasaporte": "pasaporte"}
PATRON_PASAPORTE = re.compile(r"^[A-Z0-9]{5,9}$")
PRIMER_ANIO_NACIMIENTO = 1900  # min de txtAnnoCitado en ICP
# Caducidad de la tarjeta (regreso): fecha válida en un margen amplio.
ANIOS_CADUCIDAD = (1990, 2100)
# Lo que un perfil puede pedir del titular además del documento, el nombre y la
# nacionalidad (que todos tienen): campo del perfil → nombre para los mensajes.
DATOS_OPCIONALES = {"anno_nacimiento": "el año de nacimiento", "caducidad_tarjeta": "la fecha de caducidad de la tarjeta"}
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
    tipo_documento: str = "nie"  # 0024: «nie» o «pasaporte»; el número va en `nie`
    anno_nacimiento: int | None = None  # 0024: solo los trámites que lo piden
    caducidad_tarjeta: date | None = None  # 0024: regreso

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
    tipo_documento: str = "nie"
    con_anno_nacimiento: bool = False  # el valor no se lista: solo si lo tiene
    con_caducidad_tarjeta: bool = False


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


def validar_tipo_documento(texto: str) -> str:
    """«nie» o «pasaporte»; vacío es NIE (lo de siempre)."""
    tipo = texto.strip().lower() or "nie"
    if tipo not in TIPOS_DOCUMENTO:
        raise ErrorUsuario("tipo de documento no válido: NIE o pasaporte")
    return tipo


def validar_pasaporte(texto: str) -> str:
    numero = re.sub(r"[\s-]", "", texto).upper()
    if not numero:
        raise ErrorUsuario("el número de pasaporte no puede estar vacío")
    if not PATRON_PASAPORTE.match(numero):
        raise ErrorUsuario("pasaporte no válido: de 5 a 9 letras o cifras, sin otros signos")
    return numero


def validar_documento(tipo: str, texto: str) -> str:
    """El número según el tipo: el NIE con su letra de control; el pasaporte, su formato."""
    return validar_nie(texto) if tipo == "nie" else validar_pasaporte(texto)


def validar_anno_nacimiento(texto: str, hoy: date) -> int | None:
    """Año de cuatro cifras, de 1900 al actual; vacío es «sin dato» (solo lo piden
    algunos trámites)."""
    texto = texto.strip()
    if not texto:
        return None
    if not re.fullmatch(r"\d{4}", texto):
        raise ErrorUsuario("año de nacimiento no válido: cuatro cifras (aaaa)")
    anno = int(texto)
    if not PRIMER_ANIO_NACIMIENTO <= anno <= hoy.year:
        raise ErrorUsuario(f"año de nacimiento fuera de rango ({PRIMER_ANIO_NACIMIENTO}–{hoy.year})")
    return anno


def validar_caducidad_tarjeta(texto: str) -> date | None:
    """Fecha de caducidad de la tarjeta actual (regreso): dd/mm/aaaa (como la pide ICP) o
    AAAA-MM-DD (la del `<input type=date>`); vacío es «sin dato»."""
    texto = texto.strip()
    if not texto:
        return None
    try:
        if re.fullmatch(r"\d{1,2}/\d{1,2}/\d{4}", texto):
            dia, mes, anno = (int(x) for x in texto.split("/"))
            fecha = date(anno, mes, dia)
        else:
            fecha = date.fromisoformat(texto)
    except ValueError:
        raise ErrorUsuario("fecha de caducidad no válida: dd/mm/aaaa") from None
    if not ANIOS_CADUCIDAD[0] <= fecha.year <= ANIOS_CADUCIDAD[1]:
        raise ErrorUsuario("fecha de caducidad fuera de rango")
    return fecha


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


def _alias_con_nie(conn: psycopg.Connection, clave: str, nie: str, tipo: str = "nie") -> str | None:
    """Alias del titular con ese documento (mismo tipo y número), si lo hay."""
    fila = conn.execute(
        "SELECT alias FROM titular WHERE tipo_documento = %s AND pgp_sym_decrypt(nie_cif, %s) = %s",
        (tipo, clave, nie),
    ).fetchone()
    return fila[0] if fila else None


def _ya_dado_de_alta(tipo: str, otro: str) -> str:
    return f"ese {NOMBRE_TIPO[tipo]} ya está dado de alta con el alias {otro}"


def faltan_para(conn: psycopg.Connection, alias: str, perfil: Perfil) -> list[str]:
    """Lo que el titular no tiene y el trámite del perfil pide: otro tipo de documento o un
    dato opcional sin rellenar (0024). Sin descifrar nada: solo mira qué columnas tienen
    valor. Lista vacía si el titular sirve para ese perfil."""
    fila = conn.execute(
        """
        SELECT tipo_documento, anno_nacimiento_cif IS NOT NULL, caducidad_tarjeta_cif IS NOT NULL
        FROM titular WHERE alias = %s
        """,
        (alias,),
    ).fetchone()
    if not fila:
        raise ErrorUsuario(f"no existe el titular {alias}")
    tipo, con_anno, con_caducidad = fila
    faltan = []
    if perfil.documento != tipo:
        faltan.append(f"el trámite se pide con {NOMBRE_TIPO.get(perfil.documento, perfil.documento)} "
                      f"y el cliente está dado de alta con {NOMBRE_TIPO[tipo]}")
    tiene = {"anno_nacimiento": con_anno, "caducidad_tarjeta": con_caducidad}
    for campo, texto in DATOS_OPCIONALES.items():
        if campo in perfil.campos and not tiene[campo]:
            faltan.append(f"el trámite pide {texto} y el cliente no lo tiene")
    return faltan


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
    try:
        tipo = validar_tipo_documento(campos.get("tipo_documento", ""))
    except ErrorUsuario:
        tipo = "nie"
    validadores: dict[str, Callable[[str], object]] = {
        "alias": validar_alias,
        "tipo_documento": validar_tipo_documento,
        "nie": lambda t: validar_documento(tipo, t),
        "nombre": validar_nombre,
        "nacionalidad": lambda t: validar_nacionalidad(catalogo, t),
        "anno_nacimiento": lambda t: validar_anno_nacimiento(t, hoy),
        "caducidad_tarjeta": validar_caducidad_tarjeta,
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
    if isinstance(nie, str) and "tipo_documento" not in errores:
        otro = _alias_con_nie(conn, clave, nie, tipo)
        if otro:
            errores["nie"] = _ya_dado_de_alta(tipo, otro)
    if "alias" not in errores and isinstance(alias, str) and alias_revela_datos(
        alias, nie if isinstance(nie, str) else None, nombre if isinstance(nombre, str) else None
    ):
        errores["alias"] = "el alias contiene parte del documento o del nombre; elige otro"
    if errores:
        return None, errores
    return DatosTitular(**valores), {}  # type: ignore[arg-type]


def _en_texto(campo: str, valor: object) -> str | None:
    """Valor de un campo cifrado tal como se guarda (pgp_sym_encrypt cifra texto): el año
    «1985», la caducidad «2027-03-31». None sigue siendo None (sin dato)."""
    if valor is None:
        return None
    if isinstance(valor, date):
        return valor.isoformat()
    return str(valor)


def guardar(conn: psycopg.Connection, clave: str, datos: DatosTitular) -> str:
    """Inserta un titular ya validado (validar_alta o la CLI) y avisa a `vigilar`."""
    comprobar_clave(conn, clave)
    try:
        with conn.transaction():
            conn.execute(
                """
                INSERT INTO titular (alias, tipo_documento, nie_cif, nombre_cif, nacionalidad,
                                     anno_nacimiento_cif, caducidad_tarjeta_cif, movil_cif, email_cif,
                                     consentimiento)
                VALUES (%(alias)s,
                        %(tipo_documento)s,
                        pgp_sym_encrypt(%(nie)s, %(clave)s, %(opciones)s),
                        pgp_sym_encrypt(%(nombre)s, %(clave)s, %(opciones)s),
                        %(nacionalidad)s,
                        pgp_sym_encrypt(%(anno_nacimiento)s, %(clave)s, %(opciones)s),
                        pgp_sym_encrypt(%(caducidad_tarjeta)s, %(clave)s, %(opciones)s),
                        pgp_sym_encrypt(%(movil)s, %(clave)s, %(opciones)s),
                        pgp_sym_encrypt(%(email)s, %(clave)s, %(opciones)s),
                        %(consentimiento)s)
                """,
                {
                    "alias": datos.alias,
                    "tipo_documento": datos.tipo_documento,
                    "nie": datos.nie,
                    "nombre": datos.nombre,
                    "nacionalidad": datos.nacionalidad,
                    "anno_nacimiento": _en_texto("anno_nacimiento", datos.anno_nacimiento),
                    "caducidad_tarjeta": _en_texto("caducidad_tarjeta", datos.caducidad_tarjeta),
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
    """Pide alias, documento (tipo y número), nombre, nacionalidad, año de nacimiento y
    caducidad de la tarjeta (opcionales), móvil, correo y fecha del consentimiento por
    consola, confirma y guarda.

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
    tipo = _preguntar_hasta_valido(
        preguntar, escribir, "Documento, nie o pasaporte (vacío = nie): ", validar_tipo_documento
    )
    nie = _preguntar_hasta_valido(
        preguntar, escribir, f"{NOMBRE_TIPO[tipo][:1].upper()}{NOMBRE_TIPO[tipo][1:]}: ",
        lambda t: validar_documento(tipo, t),
    )
    otro = _alias_con_nie(conn, clave, nie, tipo)
    if otro:
        raise ErrorUsuario(_ya_dado_de_alta(tipo, otro))
    nombre = _preguntar_hasta_valido(
        preguntar, escribir, "Nombre y apellidos (como en el documento): ", validar_nombre
    )
    nacionalidad = _preguntar_hasta_valido(
        preguntar, escribir, "Nacionalidad (nombre o código, como en ICP): ",
        lambda t: validar_nacionalidad(catalogo, t),
    )
    anno = _preguntar_hasta_valido(
        preguntar, escribir, "Año de nacimiento (aaaa; vacío = sin dato, solo lo piden algunos trámites): ",
        lambda t: validar_anno_nacimiento(t, hoy),  # type: ignore[arg-type,return-value]
    )
    caducidad = _preguntar_hasta_valido(
        preguntar, escribir, "Caducidad de la tarjeta (dd/mm/aaaa; vacío = sin dato, para regreso): ",
        validar_caducidad_tarjeta,  # type: ignore[arg-type]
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
        escribir("  El alias contiene parte del documento o del nombre; elige otro.")
        alias = _preguntar_hasta_valido(preguntar, escribir, "Alias: ", validar_alias_nuevo)

    escribir("")
    escribir(f"  Alias:          {alias}")
    escribir(f"  Documento:      {NOMBRE_TIPO[tipo]} {enmascarar_nie(nie)}")
    escribir(f"  Nombre:         {nombre}")
    escribir(f"  Nacionalidad:   {nacionalidad}")
    escribir(f"  Año nacimiento: {'sí' if anno else '-'}")
    escribir(f"  Caducidad:      {'sí' if caducidad else '-'}")
    escribir(f"  Móvil:          {movil}")
    escribir(f"  Email:          {email}")
    escribir(f"  Consentimiento: {consentimiento:%d/%m/%Y}")
    respuesta = preguntar("¿Guardar? Escribe «si» para confirmar: ").strip().lower()
    if respuesta not in ("si", "sí"):
        raise ErrorUsuario("cancelado: no se ha guardado nada")
    return guardar(conn, clave, DatosTitular(
        alias, nie, nombre, nacionalidad, movil, email, consentimiento,
        tipo_documento=tipo, anno_nacimiento=anno, caducidad_tarjeta=caducidad,  # type: ignore[arg-type]
    ))


def listar(conn: psycopg.Connection, clave: str) -> list[FilaTitular]:
    try:
        filas = conn.execute(
            f"""
            SELECT t.alias, {SQL_NIE_MASCARA}, {SQL_NOMBRE_MASCARA}, {SQL_MOVIL_MASCARA}, {SQL_EMAIL_MASCARA},
                   t.nacionalidad,
                   (SELECT count(*) FROM busqueda b WHERE b.titular_id = t.id),
                   EXISTS (SELECT 1 FROM pais_icp p WHERE p.nombre = t.nacionalidad),
                   t.consentimiento, {SQL_NOMBRE_PARCIAL},
                   t.tipo_documento, t.anno_nacimiento_cif IS NOT NULL, t.caducidad_tarjeta_cif IS NOT NULL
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
# El año de nacimiento y la caducidad (0024) también siempre: un cliente con búsquedas
# puede necesitarlos para otro trámite (y la caducidad cambia al renovar la tarjeta).
CAMPOS_SIEMPRE = ("anno_nacimiento", "caducidad_tarjeta", "movil", "email", "consentimiento")
CAMPOS_IDENTIDAD = ("tipo_documento", "nie", "nombre", "nacionalidad")
CAMPOS_EDICION = CAMPOS_IDENTIDAD + CAMPOS_SIEMPRE
COLUMNA = {"tipo_documento": "tipo_documento", "nie": "nie_cif", "nombre": "nombre_cif",
           "nacionalidad": "nacionalidad", "anno_nacimiento": "anno_nacimiento_cif",
           "caducidad_tarjeta": "caducidad_tarjeta_cif", "movil": "movil_cif", "email": "email_cif",
           "consentimiento": "consentimiento"}
CIFRADOS = {"nie", "nombre", "anno_nacimiento", "caducidad_tarjeta", "movil", "email"}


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
        return Editables(CAMPOS_SIEMPRE, "tiene búsquedas (activas o en pausa): el documento, el nombre y "
                         "la nacionalidad no se pueden cambiar")
    # Hoy una cita siempre cuelga de una búsqueda del titular (caso anterior); se comprueba
    # igual por si eso cambia (citas manuales, 2d).
    if tiene_cita(conn, id_titular):
        return Editables(CAMPOS_SIEMPRE, "tiene una cita reservada vigente: el documento, el nombre y la "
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
    actual = conn.execute("SELECT tipo_documento FROM titular WHERE alias = %s", (alias,)).fetchone()
    # El número se valida con el tipo nuevo si se cambia, o con el que tiene.
    tipo_escrito = campos.get("tipo_documento", "").strip()
    try:
        tipo = validar_tipo_documento(tipo_escrito) if tipo_escrito else (actual[0] if actual else "nie")
    except ErrorUsuario:
        tipo = actual[0] if actual else "nie"
    validadores: dict[str, Callable[[str], object]] = {
        "tipo_documento": validar_tipo_documento,
        "nie": lambda t: validar_documento(tipo, t),
        "nombre": validar_nombre,
        "nacionalidad": lambda t: validar_nacionalidad(catalogo, t),
        "anno_nacimiento": lambda t: validar_anno_nacimiento(t, hoy),
        "caducidad_tarjeta": validar_caducidad_tarjeta,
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
    if actual and cambios.get("tipo_documento") == actual[0]:
        del cambios["tipo_documento"]  # el mismo tipo: no es un cambio
    if "tipo_documento" in cambios and "nie" not in cambios and "nie" not in errores:
        errores["nie"] = "al cambiar el tipo de documento, escribe también su número"
    if isinstance(nie, str):
        otro = _alias_con_nie(conn, clave, nie, tipo)
        if otro and otro != alias:
            errores["nie"] = _ya_dado_de_alta(tipo, otro)
    if isinstance(nie, str) and alias_revela_datos(alias, nie, None):
        errores["nie"] = "el alias del cliente contiene parte de ese documento: da de baja y de alta con otro alias"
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
            {**{c: _en_texto(c, cambios[c]) if c in CIFRADOS else cambios[c] for c in campos},
             "clave": clave, "opciones": OPCIONES_CIFRADO, "id": fila[0]},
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
                   CASE WHEN email_cif IS NULL THEN NULL ELSE pgp_sym_decrypt(email_cif, %(clave)s) END,
                   consentimiento, tipo_documento,
                   CASE WHEN anno_nacimiento_cif IS NULL THEN NULL
                        ELSE pgp_sym_decrypt(anno_nacimiento_cif, %(clave)s) END,
                   CASE WHEN caducidad_tarjeta_cif IS NULL THEN NULL
                        ELSE pgp_sym_decrypt(caducidad_tarjeta_cif, %(clave)s) END
            FROM titular WHERE alias = %(alias)s
            """,
            {"clave": clave, "alias": alias},
        ).fetchone()
    except psycopg.Error as exc:
        raise ErrorConfiguracion("CITA_CLAVE_DATOS no descifra el titular") from exc
    if not fila:
        raise ErrorUsuario(f"no existe el titular {alias}")
    anno, caducidad = fila[8], fila[9]
    return DatosTitular(
        *fila[:8],
        anno_nacimiento=int(anno) if anno is not None else None,
        caducidad_tarjeta=date.fromisoformat(caducidad) if caducidad is not None else None,
    )
