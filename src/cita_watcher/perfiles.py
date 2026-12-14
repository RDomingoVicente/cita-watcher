"""Perfiles de trámite: modelo, reglas y lectura de los TOML de perfiles/ (E1.2).

Desde la 2f-1 (migración 0025, 14/12/2026) los perfiles que usan el motor y el CMS están
en la base (`cita_watcher.datos.perfiles`); los TOML quedan como semilla, para importar
(`perfil importar`) y para los tests. Nunca se vuelve a ellos si falta la base.

Cada desplegable de citar se elige por su código (el `value` de la opción) y se
verifica su texto visible. El grupo del trámite se localiza por la etiqueta visible de
su desplegable, no por su índice (tramiteGrupo[0] o [1] cambia según la provincia).
"""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cita_watcher.errores import ErrorUsuario

PATRON_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
PATRON_CODIGO = re.compile(r"^[0-9]{1,6}$")

# Etiqueta visible (<label for="tramiteGrupo[N]">) de cada grupo, verificada en 02-citar.
ETIQUETAS_GRUPO = {
    "policia": "TRÁMITES POLICÍA NACIONAL",
    "extranjeria": "TRÁMITES OFICINAS DE EXTRANJERÍA",
}
# Documento con el que se pide el trámite (0024, 08/12/2026): pasaporte para la
# asignación de NIE. El número va en el campo «nie» de `campos`, sea del tipo que sea.
DOCUMENTOS = {"nie", "pasaporte"}

# Oficina que citar trae seleccionada (02-citar). Cambiarla dispara cargaTramites(), que
# envía el formulario a un destino no verificado: hasta verlo, solo se admite esta.
OFICINA_PRESELECCIONADA = ("99", "Cualquier oficina")
# Campos de acEntrada: «nie» (número del documento) y «nombre» siempre; nacionalidad,
# año de nacimiento (txtAnnoCitado) y caducidad de la tarjeta (txtFecha) según el trámite.
CAMPOS = {"nie", "nombre", "nacionalidad", "anno_nacimiento", "caducidad_tarjeta"}
# Hasta dónde se ha visto un perfil contra ICP real (0025), de menos a más.
VERIFICACIONES = ("sin_reconocer", "acentrada", "accitar")
# Elemento de acEntrada que corresponde a cada campo (fixtures 04 a 04e) y radio de cada
# documento (los mismos ids que usa icp/flujo.py).
ID_CAMPO = {"txtIdCitado": "nie", "txtDesCitado": "nombre", "txtPaisNac": "nacionalidad",
            "txtAnnoCitado": "anno_nacimiento", "txtFecha": "caducidad_tarjeta"}
RADIO_DOCUMENTO = {"rdbTipoDocNie": "nie", "rdbTipoDocPas": "pasaporte"}


@dataclass(frozen=True)
class Opcion:
    codigo: str
    texto: str


@dataclass(frozen=True)
class Perfil:
    id: str
    provincia: str
    oficina: Opcion
    grupo_tramite: str
    tramite: Opcion
    documento: str
    campos: tuple[str, ...]
    # Solo los leídos de la base (0025): versión vigente y hasta dónde está verificada.
    version_id: int | None = None
    verificacion: str | None = None

    @property
    def etiqueta_grupo(self) -> str:
        return ETIQUETAS_GRUPO[self.grupo_tramite]


def _texto(datos: dict[str, Any], clave: str, origen: str) -> str:
    valor = datos.get(clave)
    if not isinstance(valor, str) or not valor.strip():
        raise ErrorUsuario(f"perfil {origen}: falta «{clave}» o no es un texto")
    return valor.strip()


def _opcion(datos: dict[str, Any], clave: str, origen: str) -> Opcion:
    tabla = datos.get(clave)
    if not isinstance(tabla, dict):
        raise ErrorUsuario(f"perfil {origen}: «{clave}» debe ser una tabla con codigo y texto")
    codigo = _texto(tabla, "codigo", f"{origen} [{clave}]")
    if not PATRON_CODIGO.match(codigo):
        raise ErrorUsuario(f"perfil {origen}: [{clave}] codigo debe ser numérico (value de la opción)")
    return Opcion(codigo, _texto(tabla, "texto", f"{origen} [{clave}]"))


def validar(datos: dict[str, Any], origen: str) -> Perfil:
    grupo = _texto(datos, "grupo_tramite", origen)
    if grupo not in ETIQUETAS_GRUPO:
        raise ErrorUsuario(f"perfil {origen}: grupo_tramite debe ser {' o '.join(ETIQUETAS_GRUPO)}")
    documento = _texto(datos, "documento", origen)
    if documento not in DOCUMENTOS:
        raise ErrorUsuario(f"perfil {origen}: documento no admitido (nie o pasaporte)")
    campos = datos.get("campos")
    if (
        not isinstance(campos, list)
        or not all(isinstance(c, str) for c in campos)
        or not set(campos) <= CAMPOS
        or not {"nie", "nombre"} <= set(campos)
        or len(set(campos)) != len(campos)
    ):
        raise ErrorUsuario(f"perfil {origen}: campos debe incluir nie y nombre, de entre {sorted(CAMPOS)}")
    oficina = _opcion(datos, "oficina", origen)
    if (oficina.codigo, oficina.texto) != OFICINA_PRESELECCIONADA:
        raise ErrorUsuario(
            f"perfil {origen} no soportado: oficina distinta de «{OFICINA_PRESELECCIONADA[1]}» "
            f"(código {OFICINA_PRESELECCIONADA[0]}). Cambiar de oficina en citar envía el "
            "formulario a un destino no verificado"
        )
    return Perfil(
        id=_texto(datos, "id", origen),
        provincia=_texto(datos, "provincia", origen),
        oficina=oficina,
        grupo_tramite=grupo,
        tramite=_opcion(datos, "tramite", origen),
        documento=documento,
        campos=tuple(campos),
    )


def validar_id(perfil_id: str) -> None:
    if not PATRON_ID.match(perfil_id):
        raise ErrorUsuario("id de perfil no válido: minúsculas, cifras y guiones")


def cargar_toml(perfil_id: str, directorio: Path) -> Perfil:
    """Un perfil de un TOML de `directorio` (semilla, `perfil importar` y tests)."""
    validar_id(perfil_id)
    fichero = directorio / f"{perfil_id}.toml"
    if not fichero.is_file():
        disponibles = ", ".join(sorted(p.stem for p in directorio.glob("*.toml"))) or "ninguno"
        raise ErrorUsuario(f"no existe el perfil {perfil_id} (disponibles: {disponibles})")
    try:
        datos = tomllib.loads(fichero.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise ErrorUsuario(f"perfil {perfil_id} con TOML inválido: {exc}") from None
    if datos.get("id") != perfil_id:
        raise ErrorUsuario(f"el perfil {fichero.name} declara id = {datos.get('id')!r}")
    return validar(datos, fichero.name)


def leer_toml(fichero: Path) -> Perfil:
    """Un fichero TOML cualquiera (`perfil importar`): el id lo declara el propio fichero."""
    try:
        datos = tomllib.loads(fichero.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise ErrorUsuario(f"{fichero.name}: TOML inválido: {exc}") from None
    except (OSError, UnicodeDecodeError) as exc:
        raise ErrorUsuario(f"no se puede leer {fichero}: {exc}") from None
    perfil = validar(datos, fichero.name)
    validar_id(perfil.id)
    return perfil


def diferencias_acentrada(perfil: Perfil, html: str) -> list[str]:
    """Lo que no cuadra entre el perfil y el formulario de acEntrada (vacío si coincide).

    Los campos tienen que ser exactamente los del perfil (el flujo para si la página pide
    uno que el perfil no lleva o al revés) y la página tiene que ofrecer su documento. Sin
    radios de documento (no se ha visto en ICP), solo se admite el NIE."""
    # Aquí y no arriba: el CMS importa este módulo y no carga nada del paquete icp.
    from cita_watcher.icp.pagina import analizar

    p = analizar(html)
    en_pagina = {campo for id_, campo in ID_CAMPO.items() if id_ in p.elementos}
    documentos = {doc for id_, doc in RADIO_DOCUMENTO.items() if id_ in p.elementos}
    if not any(id_.startswith("rdbTipoDoc") for id_ in p.elementos):
        documentos = {"nie"}
    diferencias = []
    if "nie" not in en_pagina or "nombre" not in en_pagina:
        diferencias.append("la página no tiene los campos de documento y nombre (¿es acEntrada?)")
    sobran = sorted(en_pagina - set(perfil.campos))
    faltan = sorted(set(perfil.campos) - en_pagina)
    if sobran:
        diferencias.append("la página pide " + ", ".join(sobran) + " y el perfil no")
    if faltan:
        diferencias.append("el perfil lleva " + ", ".join(faltan) + " y la página no lo pide")
    if perfil.documento not in documentos:
        diferencias.append(f"la página no ofrece {perfil.documento} (ofrece: {', '.join(sorted(documentos)) or 'nada'})")
    return diferencias
