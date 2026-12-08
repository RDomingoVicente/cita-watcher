"""Clasificador de páginas de ICP (docs/contexto.md, «Estados del clasificador»).

Señales concretas, nunca palabras sueltas: todas las páginas llevan un campo oculto
`alert_captcha` y acInfo contiene «caducado» en su texto normal.

Verificado con fixtures reales: las seis páginas del recorrido, SIN_CITA (06) y el
challenge de F5 (f5-challenge-tspd.html). HAY_CITA verificado contra ICP real el
24-25/11/2026 (06c Burgos, 06d Badajoz): «Paso 1 de 5» con un `select#idSede` de
oficinas y «Siguiente», cuyo `enviar()` manda el formulario a acVerFormulario. **No
verificado** contra ICP real: el rechazo del WAF («The requested URL was rejected»),
CAPTCHA y SESION_CADUCADA.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from cita_watcher.icp.pagina import Pagina

SIN_CITA = "SIN_CITA"
HAY_CITA = "HAY_CITA"
WAF_RECHAZO = "WAF_RECHAZO"
CAPTCHA = "CAPTCHA"
SESION_CADUCADA = "SESION_CADUCADA"
ERROR_ICP = "ERROR_ICP"
ERROR_RED = "ERROR_RED"
PREVIA_FALLIDA = "PREVIA_FALLIDA"
DESCONOCIDO = "DESCONOCIDO"

TITULO_OPCIONES = "Opciones de la cita"
# acInfo. Dos variantes, verificadas contra ICP real (Burgos, 08/12/2026): con Cl@ve
# (huellas, certificado UE, regreso: div#btnAccesoClave y div#btnEntrar) y sin Cl@ve
# (recogida de TIE, asignación de NIE: solo input#btnEntrar «Entrar»). Las dos envían
# forms[0] a acEntrada.
TITULO_INFO = "Informacion de la provincia y trámite"
PATRON_SIN_CITA = re.compile(r"no hay citas disponibles", re.IGNORECASE)
PATRON_RECHAZO_WAF = re.compile(r"The requested URL was rejected", re.IGNORECASE)
# Límite de peticiones (HTTP 429), visto el 29/11/2026 en el crawler del catálogo: «Too Many
# Requests The user has sent too many requests in a given amount of time.» Texto sacado del
# log; el HTML real no se guardó (fixture sintética en test_clasificador.py).
PATRON_LIMITE_PETICIONES = re.compile(
    r"Too Many Requests|sent too many requests in a given amount of time", re.IGNORECASE
)
PATRON_SUPPORT_ID = re.compile(r"support ID is:?\s*([0-9]{6,})", re.IGNORECASE)
# Avisos explícitos de sesión caducada (no verificados). Nunca «caducad» suelto.
PATRON_CADUCADA = re.compile(
    r"(sesi[oó]n\s+(ha\s+)?(caducado|expirado|finalizado))"
    r"|(sesi[oó]n\s+(caducada|expirada))"
    r"|(tiempo\s+(m[aá]ximo\s+)?de\s+(la\s+)?sesi[oó]n)",
    re.IGNORECASE,
)
# Errores del propio ICP (transitorios, lado servidor): página de error del sistema o 500.
PATRON_ERROR_ICP = re.compile(
    r"Se ha producido un error en el sistema|Internal Server Error", re.IGNORECASE
)
LONGITUD_MENSAJE = 500


@dataclass
class Resultado:
    """estado None: es la página esperada y el recorrido sigue."""

    estado: str | None
    pagina: str | None  # página identificada
    mensaje: str | None = None
    support_id: str | None = None
    ofertas: list[str] = field(default_factory=list)
    detalle: dict[str, Any] = field(default_factory=dict)


def identificar(p: Pagina) -> str | None:
    """Qué página de la lista es, por sus marcas (verificadas con las fixtures)."""
    if "txtIdCitado" in p.elementos:
        return "acEntrada"
    if "btnEntrar" in p.elementos and ("btnAccesoClave" in p.elementos or p.titulo == TITULO_INFO):
        return "acInfo"
    if "prov_selecc" in p.elementos and "sede" in p.desplegables:
        return "citar"
    if "form" in p.desplegables and "prov_selecc" not in p.elementos:
        return "index.html"
    if p.titulo == TITULO_OPCIONES:
        if p.valor("btnEnviar") == "Solicitar Cita":
            return "acValidarEntrada"
        if "Paso 1 de 5" in p.texto or "idSede" in p.desplegables or p.mensajes:
            return "acCitar"
    # Variante «sin cita»: página de título «Información» con el aviso en .mf-msg__info,
    # distinta de «Opciones de la cita». Verificado contra ICP real (23/11/2026).
    if any(PATRON_SIN_CITA.search(m) for m in p.mensajes):
        return "acCitar"
    return None


def oficinas(p: Pagina) -> list[tuple[str, str]]:
    """(valor, texto) de las oficinas de `select#idSede` en acCitar con cita (06c, 06d)."""
    return [(o.valor.strip(), o.texto) for o in p.desplegables.get("idSede", []) if o.valor.strip() and o.texto]


def ofertas(p: Pagina) -> list[str]:
    """Texto de las oficinas ofrecidas en acCitar (verificado, 06c y 06d)."""
    return [texto for _, texto in oficinas(p)]


def _mensaje(p: Pagina) -> str:
    texto = " | ".join(p.mensajes) if p.mensajes else p.texto
    return texto[:LONGITUD_MENSAJE]


def support_id(p: Pagina) -> str | None:
    m = PATRON_SUPPORT_ID.search(p.texto) or PATRON_SUPPORT_ID.search(p.noscript)
    return m.group(1) if m else None


def clasificar(p: Pagina, esperada: str) -> Resultado:
    """Clasifica la página cargada cuando se esperaba `esperada`.

    El challenge de F5 se clasifica como WAF_RECHAZO: el flujo solo llama aquí cuando
    sigue presente tras la espera (un challenge que se resuelve solo no es un estado).
    """
    identificada = identificar(p)
    sid = support_id(p)
    if PATRON_RECHAZO_WAF.search(p.texto) or PATRON_RECHAZO_WAF.search(p.noscript):
        return Resultado(WAF_RECHAZO, identificada, _mensaje(p), sid, detalle={"tipo": "rechazo"})
    if PATRON_LIMITE_PETICIONES.search(p.texto):
        # Igual que un rechazo: el breaker escala la espera y avisa (antes, DESCONOCIDO).
        return Resultado(WAF_RECHAZO, identificada, _mensaje(p), sid, detalle={"tipo": "limite_peticiones"})
    if p.challenge_f5 and identificada is None:
        return Resultado(
            WAF_RECHAZO, None, p.noscript[:LONGITUD_MENSAJE] or None, sid, detalle={"tipo": "challenge_f5"}
        )
    if p.captcha_visible:
        return Resultado(CAPTCHA, identificada, _mensaje(p), sid)
    if PATRON_CADUCADA.search(p.texto):
        return Resultado(SESION_CADUCADA, identificada, _mensaje(p), sid, detalle={"tipo": "aviso"})
    if PATRON_ERROR_ICP.search(p.texto) or any(PATRON_ERROR_ICP.search(m) for m in p.mensajes):
        return Resultado(ERROR_ICP, identificada, _mensaje(p), sid, detalle={"tipo": "error_sistema"})

    if esperada == "acCitar" and identificada == "acCitar":
        mensaje = _mensaje(p)
        if any(PATRON_SIN_CITA.search(m) for m in p.mensajes) or (
            not p.mensajes and PATRON_SIN_CITA.search(p.texto)
        ):
            return Resultado(SIN_CITA, identificada, mensaje, sid)
        vistas = ofertas(p)
        if vistas:
            detalle = {"oficinas": [valor for valor, _ in oficinas(p)]}
            return Resultado(HAY_CITA, identificada, mensaje, sid, ofertas=vistas, detalle=detalle)
        return Resultado(DESCONOCIDO, identificada, mensaje, sid, detalle={"motivo": "acCitar sin señal conocida"})

    if identificada == esperada:
        return Resultado(None, identificada)
    if identificada == "index.html":
        return Resultado(SESION_CADUCADA, identificada, _mensaje(p), sid, detalle={"tipo": "vuelta_a_index"})
    return Resultado(
        DESCONOCIDO,
        identificada,
        _mensaje(p),
        sid,
        detalle={"motivo": "página inesperada", "esperada": esperada, "identificada": identificada},
    )
