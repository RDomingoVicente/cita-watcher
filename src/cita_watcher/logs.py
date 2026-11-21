"""Logging a stderr (supervisord lo reenvía a los logs del contenedor).

Regla: en los logs, una búsqueda se identifica por su nombre o por el alias de su
titular; nunca aparecen el NIE ni el nombre.
"""

from __future__ import annotations

import logging
import sys

FORMATO = "%(asctime)s %(levelname)s %(name)s: %(message)s"


def configurar(nivel: int = logging.INFO) -> None:
    logging.basicConfig(level=nivel, format=FORMATO, stream=sys.stderr, force=True)
