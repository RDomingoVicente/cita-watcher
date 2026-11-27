"""Avisos por ntfy (paso 1d; en la PoC, el servicio público ntfy.sh).

Configuración solo por variables de entorno (deploy/.env):

- `NTFY_URL`:   servidor (por defecto https://ntfy.sh).
- `NTFY_TEMA`:  nombre secreto y aleatorio del tema. Sin él no se avisa (y se dice una vez
                en el log). En ntfy.sh cualquiera que conozca el nombre puede leerlo: por
                eso es largo y aleatorio y **los avisos nunca llevan datos personales**.
- `NTFY_TOKEN`: opcional (servidor propio con autenticación).
- `NOVNC_URL`:  enlace a la sesión del navegador (botón «Abrir»).

Temas: `<tema>` (citas y reservas), `<tema>-estado` (breaker, rachas de errores) y
`<tema>-prueba` (orden `aviso-prueba`).

Un aviso que falla se registra en el log y no para nada: sin reintentos.
"""

from __future__ import annotations

import json
import logging
import os
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from cita_watcher.icp.ofuscar import ErrorOfuscacion, Ofuscador

log = logging.getLogger(__name__)

CITA = "cita"
ESTADO = "estado"
PRUEBA = "prueba"
CANALES = (CITA, ESTADO, PRUEBA)

URL_POR_DEFECTO = "https://ntfy.sh"
TIEMPO_S = 10.0

_sin_config_avisado = False


@dataclass(frozen=True, repr=False)
class Config:
    url: str
    tema: str
    token: str | None = None
    novnc_url: str | None = None

    def __repr__(self) -> str:  # el tema y el token no van a los logs
        return f"Config(url={self.url!r}, tema='***', token={'***' if self.token else None})"


def config() -> Config | None:
    """La configuración del entorno, o None si no hay `NTFY_TEMA` (avisos desactivados)."""
    tema = os.environ.get("NTFY_TEMA", "").strip()
    if not tema:
        return None
    return Config(
        url=(os.environ.get("NTFY_URL", "").strip() or URL_POR_DEFECTO).rstrip("/"),
        tema=tema,
        token=os.environ.get("NTFY_TOKEN", "").strip() or None,
        novnc_url=os.environ.get("NOVNC_URL", "").strip() or None,
    )


def tema(cfg: Config, canal: str) -> str:
    if canal not in CANALES:
        raise ValueError(f"canal de aviso desconocido: {canal}")
    return cfg.tema if canal == CITA else f"{cfg.tema}-{canal}"


def mensaje(
    cfg: Config, titulo: str, cuerpo: str, prioridad: int, canal: str, abrir: bool
) -> dict[str, Any]:
    """El JSON que se publica (https://docs.ntfy.sh/publish/#publish-as-json)."""
    m: dict[str, Any] = {
        "topic": tema(cfg, canal),
        "title": titulo,
        "message": cuerpo,
        "priority": max(1, min(5, prioridad)),
    }
    if prioridad >= 5:
        m["tags"] = ["rotating_light"]
    if abrir and cfg.novnc_url:
        m["click"] = cfg.novnc_url
        m["actions"] = [{"action": "view", "label": "Abrir", "url": cfg.novnc_url, "clear": True}]
    return m


Abridor = Callable[..., Any]


def enviar(
    titulo: str,
    cuerpo: str,
    prioridad: int = 3,
    canal: str = CITA,
    *,
    abrir: bool = False,
    ofuscador: Ofuscador | None = None,
    cfg: Config | None = None,
    urlopen: Abridor = urllib.request.urlopen,
) -> bool:
    """Publica un aviso. True si ntfy lo aceptó; False si no hay configuración, si el
    texto lleva datos personales o si ntfy falla (todo queda en el log)."""
    global _sin_config_avisado
    cfg = cfg or config()
    if cfg is None:
        if not _sin_config_avisado:
            log.warning("avisos desactivados: falta NTFY_TEMA")
            _sin_config_avisado = True
        return False
    try:
        (ofuscador or Ofuscador()).comprobar(f"{titulo}\n{cuerpo}")
    except ErrorOfuscacion:
        log.error("aviso NO enviado: el texto lleva datos personales (%s)", titulo[:40])
        return False
    datos = json.dumps(mensaje(cfg, titulo, cuerpo, prioridad, canal, abrir)).encode("utf-8")
    cabeceras = {"Content-Type": "application/json"}
    if cfg.token:
        cabeceras["Authorization"] = f"Bearer {cfg.token}"
    peticion = urllib.request.Request(cfg.url, data=datos, headers=cabeceras, method="POST")
    try:
        with urlopen(peticion, timeout=TIEMPO_S) as respuesta:
            estado = getattr(respuesta, "status", 200)
    except (urllib.error.URLError, OSError, ValueError) as exc:
        log.error("aviso no enviado (%s): %s", canal, type(exc).__name__)
        return False
    if not 200 <= estado < 300:
        log.error("aviso no enviado (%s): HTTP %s", canal, estado)
        return False
    log.info("aviso enviado (%s, prioridad %d): %s", canal, prioridad, titulo)
    return True
