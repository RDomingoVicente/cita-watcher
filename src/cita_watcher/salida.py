"""Comprobación previa de la salida a internet.

Verifica que la IP pública de salida pertenece al AS esperado (la línea de casa,
AS3352). No toca ICP. Si no se puede verificar o el ASN no coincide, lanza
`PreviaFallida` y quien llama decide (registrar PREVIA_FALLIDA y no tocar ICP).

El ASN esperado lo decide quien llama: el de la tabla `parametro`
(`datos.parametros.asn_esperado`) y, si no se puede leer, ASN_ESPERADO del `.env`
(por defecto 3352). Con cadencias de segundos no se llama en cada consulta: se
comprueba al abrir la sesión y cada `salida.revalidar_s`.
"""

from __future__ import annotations

import ipaddress
import json
import os
import urllib.request
from dataclasses import dataclass

ASN_ESPERADO = int(os.environ.get("ASN_ESPERADO", "3352"))
TIEMPO_S = 10


@dataclass(frozen=True)
class Salida:
    ip: str
    asn: int


class PreviaFallida(Exception):
    """La salida no se pudo verificar o no es el AS esperado. No se debe tocar ICP."""


def _json(url: str) -> dict:
    with urllib.request.urlopen(url, timeout=TIEMPO_S) as r:  # noqa: S310 (URLs fijas)
        return json.load(r)


def comprobar_salida(asn_esperado: int = ASN_ESPERADO) -> Salida:
    """IP pública y ASN de salida si pertenece a `asn_esperado`; si no, PreviaFallida."""
    try:
        ip = _json("https://api.ipify.org?format=json")["ip"]
        ipaddress.ip_address(ip)
        datos = _json(f"https://stat.ripe.net/data/network-info/data.json?resource={ip}")
        asns = [int(a) for a in datos["data"]["asns"]]
    except Exception as exc:  # noqa: BLE001
        raise PreviaFallida(f"no se pudo verificar la salida ({type(exc).__name__})") from exc
    if asn_esperado not in asns:
        raise PreviaFallida(f"la salida no es AS{asn_esperado} (ASN {asns})")
    return Salida(ip=ip, asn=asn_esperado)
