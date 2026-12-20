"""Comprobación de salida (salida.py) sin red: las dos consultas (IP y ASN) se sustituyen.
Desde el 19/12/2026, `asn.esperado = 0` admite cualquier ASN (cambio de ISP)."""

from __future__ import annotations

from typing import Any

import pytest

from cita_watcher import salida
from cita_watcher.salida import CUALQUIERA, PreviaFallida


def _red(monkeypatch: pytest.MonkeyPatch, asns: list[int], ip: str = "198.51.100.7") -> None:
    def falsa(url: str) -> dict[str, Any]:
        if "ipify" in url:
            return {"ip": ip}
        return {"data": {"asns": [str(a) for a in asns]}}

    monkeypatch.setattr(salida, "_json", falsa)


def test_asn_exacto(monkeypatch: pytest.MonkeyPatch) -> None:
    _red(monkeypatch, [3352])
    assert salida.comprobar_salida(3352) == salida.Salida("198.51.100.7", 3352)
    with pytest.raises(PreviaFallida, match="no es AS12479"):
        salida.comprobar_salida(12479)


def test_cualquiera_acepta_el_que_tenga(monkeypatch: pytest.MonkeyPatch) -> None:
    _red(monkeypatch, [12479])
    assert salida.comprobar_salida(CUALQUIERA) == salida.Salida("198.51.100.7", 12479)


def test_cualquiera_sin_asn_o_sin_red_no_vale(monkeypatch: pytest.MonkeyPatch) -> None:
    _red(monkeypatch, [])
    with pytest.raises(PreviaFallida, match="sin ASN"):
        salida.comprobar_salida(CUALQUIERA)

    def sin_red(url: str) -> dict[str, Any]:
        raise OSError("sin red")

    monkeypatch.setattr(salida, "_json", sin_red)
    with pytest.raises(PreviaFallida, match="no se pudo verificar"):
        salida.comprobar_salida(CUALQUIERA)
