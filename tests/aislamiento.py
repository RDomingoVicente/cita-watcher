"""Un contexto de navegador limpio para cada test.

Con `profile_dir`, InvisiblePlaywright no devuelve un navegador sino un **contexto
persistente** (`launch_persistent_context`): no tiene `new_context` y todos los tests de un
módulo comparten ese contexto. Sin limpiar, las pestañas, los `route()` y las cookies de un
test siguen vivos en el siguiente. Visto en el CI el 29/11/2026: una navegación a
`acOtraPagina` de `test_pagina_inesperada_durante_la_espera_para` la registró como violación
el cliente de `test_la_espera_no_cuenta_para_max_s`.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from cita_watcher.icp import cliente as cliente_mod


@contextmanager
def contexto_aislado(navegador: Any) -> Iterator[Any]:
    """Contexto nuevo si el navegador lo permite; si es el persistente, el mismo, y al
    salir se cierran las pestañas abiertas dentro, se quitan los `route()` y se borran las
    cookies.

    Orden al salir: primero las pestañas y después los `route()`. Al revés, una pestaña
    vieja podría navegar un instante sin filtro (hacia ICP real) antes de cerrarse."""
    if hasattr(navegador, "new_context"):
        contexto = navegador.new_context(**cliente_mod.OPCIONES_CONTEXTO)
        try:
            yield contexto
        finally:
            contexto.close()
        return
    antes = list(navegador.pages)
    try:
        yield navegador
    finally:
        for pagina in list(navegador.pages):
            if pagina not in antes:
                pagina.close()
        navegador.unroute_all(behavior="ignoreErrors")
        navegador.clear_cookies()
