"""Común a todos los tests: nunca se manda un aviso de verdad (el CI no llama a servicios
externos). Sin NTFY_TEMA, avisos.enviar no hace nada."""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _sin_ntfy(monkeypatch: pytest.MonkeyPatch) -> None:
    for variable in ("NTFY_URL", "NTFY_TEMA", "NTFY_TOKEN", "NOVNC_URL", "VNC_PASSWORD"):
        monkeypatch.delenv(variable, raising=False)
