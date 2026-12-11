"""Lista cerrada de URLs de ICP (CLAUDE.md, «Reglas para ICP»).

Toda petición del navegador pasa por `decidir`, que la clasifica en:

- PERMITIR: navegación a una página de la lista o recurso del mismo origen.
- BLOQUEAR: se aborta sin más (terceros, peticiones en segundo plano desconocidas).
- VIOLACION: navegación de documento fuera de la lista. Se aborta y el recorrido se
  detiene (clasificar, registrar y parar).

Prefijos (aplicación de cada provincia; fase 2e-2, decisión del usuario del 08/12/2026):

- PREFIJOS_ADMITIDOS, lo que el cliente deja visitar: /icpplus/ (44 provincias, entre
  ellas Burgos y Badajoz), /icpplustiem/ (Madrid) y /icpplustieb/ (Barcelona). Las
  páginas de ICP son las mismas; cambia el sufijo de la ruta. /icpco/ y /icpplustie/
  siguen fuera.
- PREFIJOS_VIGILANCIA, los que el flujo usa por defecto (vigilar, probar): /icpplus/ y,
  desde el 10/12/2026 (decisión del usuario), /icpplustiem/ (Madrid) y /icpplustieb/
  (Barcelona). Las dos, verificadas contra ICP real hasta acEntrada (reconocimiento de
  huellas: mismas páginas, formularios, campos y scripts que en Burgos; fixtures
  02b-citar-madrid.html y 02c-citar-barcelona.html) y, con el `probar` del usuario del
  11/12/2026, hasta acCitar (SIN_CITA; acValidarEntrada como la 05 y acCitar como la
  06b de Burgos). NO VERIFICADAS: HAY_CITA y las páginas de la reserva. Un prefijo nuevo se añade aquí, en el
  código, tras su reconocimiento: la base nunca decide qué se visita.

Verificado con el HAR del recorrido manual (docs/icp-peticiones.md, 21/11/2026):

- Todas las navegaciones son de la lista; «Solicitar Cita» va directamente a acCitar.
- La única petición en segundo plano de ICP fuera de /TSPD/ es POST muestraMensajesTramite
  desde citar (al elegir trámite). Se admite solo así: POST, en segundo plano y con la
  pestaña en citar. Como navegación se rechaza.
- El challenge de F5 carga /TSPD/ como documento en un iframe de index.html: se admite
  solo en un marco secundario, nunca como navegación principal.
- cargaTramites() (cambio de oficina en citar) no hace AJAX: envía el formulario a un
  destino no visto en el HAR. El flujo no cambia la oficina si ya está seleccionada.

Reserva automática (decisión del 25/11/2026, icp/reserva.py): las páginas de
PAGINAS_RESERVA solo se admiten con `reserva=True`, que el cliente activa tras HAY_CITA.
Las cuatro están verificadas contra ICP real (25 y 27/11/2026: primera reserva completa).
Si ICP cambia alguna, la navegación es una violación: la reserva para y la página anterior
queda guardada con su script, que dice el nombre real.
"""

from __future__ import annotations

import enum
import ipaddress
import re
from urllib.parse import unquote, urlsplit

HOST = "icp.administracionelectronica.gob.es"
ORIGEN = f"https://{HOST}"
PREFIJOS_ADMITIDOS = ("/icpplus/", "/icpplustiem/", "/icpplustieb/")
# /icpplustiem/ y /icpplustieb/: verificadas hasta acCitar con SIN_CITA (11/12/2026);
# HAY_CITA y la reserva, sin verificar.
PREFIJOS_VIGILANCIA = PREFIJOS_ADMITIDOS
PREFIJO = PREFIJOS_ADMITIDOS[0]
URL_INDEX = f"{ORIGEN}{PREFIJO}index.html"

# Páginas del recorrido de vigilancia, en orden.
PAGINAS = ("index.html", "citar", "acInfo", "acEntrada", "acValidarEntrada", "acCitar")

# Páginas de la reserva (pasos 2 a 5), en orden. Solo en modo reserva (ver arriba).
PAGINAS_RESERVA = ("acVerFormulario", "acOfertarCita", "acVerificarCita", "acGrabarCita")

# Rutas del mismo origen fuera del prefijo que el WAF necesita (challenge de F5).
RUTAS_WAF = ("/TSPD/",)

# Peticiones en segundo plano admitidas: (página, método, página desde la que se lanza).
SEGUNDO_PLANO = {("muestraMensajesTramite", "POST", "citar")}

# Parámetro de ruta de sesión de Java (p. ej. «resources/js/a.js;jsessionid=…»).
PATRON_JSESSIONID = re.compile(r";jsessionid=[^/?#]*", re.IGNORECASE)

# Nunca, en ningún modo: Cl@ve y certificado digital.
PATRON_PROHIBIDO = re.compile(r"cl@ve|clave|certificado|pasarela", re.IGNORECASE)

# Tipos de recurso de Playwright (request.resource_type).
TIPOS_DOCUMENTO = {"document"}
TIPOS_SEGUNDO_PLANO = {"xhr", "fetch", "eventsource", "websocket", "beacon", "ping"}


class Decision(enum.Enum):
    PERMITIR = "permitir"
    BLOQUEAR = "bloquear"
    VIOLACION = "violacion"


def prefijo(url: str) -> str | None:
    """Prefijo admitido de la URL (p. ej. «/icpplustiem/»), o None."""
    partes = urlsplit(url)
    if partes.scheme != "https" or partes.netloc != HOST:
        return None
    ruta = PATRON_JSESSIONID.sub("", partes.path)
    return next((p for p in PREFIJOS_ADMITIDOS if ruta.startswith(p)), None)


def _ruta_icp(url: str) -> str | None:
    """Ruta dentro del prefijo admitido (sin ;jsessionid ni query), o None."""
    p = prefijo(url)
    if p is None:
        return None
    return PATRON_JSESSIONID.sub("", urlsplit(url).path)[len(p):]


def pagina(url: str, reserva: bool = False) -> str | None:
    """Nombre de la página de la lista a la que apunta `url` (sin query), o None.
    Con `reserva`, también las de PAGINAS_RESERVA."""
    resto = _ruta_icp(url)
    if resto in PAGINAS or (reserva and resto in PAGINAS_RESERVA):
        return resto
    return None


def prohibida(url: str) -> bool:
    """Cl@ve o certificado, en la ruta o en la query (también codificados)."""
    partes = urlsplit(url)
    return bool(PATRON_PROHIBIDO.search(unquote(partes.netloc + partes.path + "?" + partes.query)))


def red_local(url: str) -> bool:
    """localhost, loopback, red privada o enlace local (p. ej. el sondeo 127.0.0.1:8888 de F5).

    El cliente las aborta con «connectionrefused», lo que vería un navegador normal sin
    nada escuchando. Ningún código depende de ese comportamiento: es solo el código de
    error con el que se bloquean.
    """
    host = (urlsplit(url).hostname or "").rstrip(".").lower()
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip.is_loopback or ip.is_private or ip.is_link_local or ip.is_unspecified


def mismo_origen(url: str) -> bool:
    partes = urlsplit(url)
    return partes.scheme == "https" and partes.netloc == HOST


def decidir(
    url: str,
    tipo_recurso: str,
    metodo: str = "GET",
    pagina_actual: str | None = None,
    marco_principal: bool = True,
    reserva: bool = False,
) -> Decision:
    """Qué hacer con una petición del navegador durante un recorrido de vigilancia.

    `pagina_actual` es la página de la lista en la que está el marco que lanza la
    petición; `marco_principal`, si la petición es del marco principal de la pestaña;
    `reserva`, si la sesión está en modo reserva (admite PAGINAS_RESERVA).
    """
    es_documento = tipo_recurso in TIPOS_DOCUMENTO
    if prohibida(url):
        return Decision.VIOLACION if es_documento else Decision.BLOQUEAR
    ruta = urlsplit(url).path
    if es_documento:
        if pagina(url, reserva):
            return Decision.PERMITIR
        if not marco_principal and mismo_origen(url) and ruta.startswith(RUTAS_WAF):
            return Decision.PERMITIR  # iframe del challenge de F5
        return Decision.VIOLACION
    if not mismo_origen(url):
        return Decision.BLOQUEAR  # terceros: jsdelivr, google-analytics, 127.0.0.1 y cualquier otro
    if ruta.startswith(RUTAS_WAF):
        return Decision.PERMITIR
    if tipo_recurso in TIPOS_SEGUNDO_PLANO:
        destino = _ruta_icp(url)
        if (destino, metodo.upper(), pagina_actual) in SEGUNDO_PLANO:
            return Decision.PERMITIR
        return Decision.BLOQUEAR
    if ruta.startswith(PREFIJOS_ADMITIDOS):
        return Decision.PERMITIR  # scripts, estilos, imágenes y fuentes de ICP
    return Decision.BLOQUEAR


def resumen(url: str) -> str:
    """URL sin query, fragmento ni ;jsessionid, para logs (pueden llevar tokens)."""
    partes = urlsplit(url)
    return f"{partes.scheme}://{partes.netloc}{PATRON_JSESSIONID.sub('', partes.path)}"
