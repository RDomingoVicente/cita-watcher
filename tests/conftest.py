"""Común a todos los tests: nunca se manda un aviso de verdad (el CI no llama a servicios
externos). Sin NTFY_TEMA, avisos.enviar no hace nada; sin CITA_NOVNC_WEB no se escribe
zona.json."""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _sin_ntfy(monkeypatch: pytest.MonkeyPatch) -> None:
    for variable in ("NTFY_URL", "NTFY_TEMA", "NTFY_TOKEN", "NOVNC_URL", "VNC_PASSWORD", "CITA_NOVNC_WEB"):
        monkeypatch.delenv(variable, raising=False)
    monkeypatch.setenv("CITA_MOTOR", "NAS")  # 0032: el motor del NAS, el de la migración
