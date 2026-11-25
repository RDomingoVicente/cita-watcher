"""Cliente de ICP: el único punto de acceso del navegador a ICP.

- Exige un PermisoRecorrido (suelo global dinámico, icp/intervalo.py) por **consulta**:
  uno al abrir la sesión y otro (`renovar`) por cada consulta que se repite dentro de
  ella. Un permiso no vale dos veces.
- Filtra **todas** las peticiones del contexto con la lista cerrada (icp/urls.py): una
  navegación fuera de la lista se aborta y deja el cliente detenido; los terceros y las
  peticiones en segundo plano desconocidas se abortan sin más. Los WebSocket se cierran.
- Modo reserva (`activar_reserva`, tras HAY_CITA): admite además las páginas de
  urls.PAGINAS_RESERVA. No se desactiva: una sesión que ha reservado no vuelve a consultar.
- Cada sesión empieza en index.html con una pestaña nueva (`abrir`, una vez). No se
  navega nunca hacia atrás (las páginas de ICP hacen history.forward(1)) ni se recarga.
- Sin ocultar la automatización: ni stealth, ni scripts de inicio, ni cambios de
  navigator.webdriver o del user agent.

Los tests sirven las fixtures con un route del contexto registrado **antes** que el del
cliente: el filtro se ejecuta primero y, si permite la petición, la cede con fallback().
En producción no hay otro route y fallback() la deja salir a la red.
"""

from __future__ import annotations

import logging
import random
import time
from collections.abc import Callable
from typing import Any

from playwright.sync_api import BrowserContext, Page, Route, WebSocketRoute

from cita_watcher.icp import urls
from cita_watcher.icp.intervalo import PermisoRecorrido

log = logging.getLogger(__name__)

PAUSA_S = (2.0, 6.0)  # entre pasos (E1.4)
_permisos_usados: set[int] = set()

# Opciones para crear el contexto del navegador (persistente o no). Los service workers
# se bloquean para que ninguna petición escape del route.
OPCIONES_CONTEXTO: dict[str, Any] = {
    "service_workers": "block",
    "locale": "es-ES",
    "timezone_id": "Europe/Madrid",
    "accept_downloads": False,
}


class ErrorListaCerrada(Exception):
    """Se intentó navegar fuera de la lista cerrada. El recorrido se detiene."""


class ClienteICP:
    def __init__(
        self,
        contexto: BrowserContext,
        permiso: PermisoRecorrido,
        *,
        pausa_s: tuple[float, float] = PAUSA_S,
        dormir: Callable[[float], None] = time.sleep,
        azar: random.Random | None = None,
    ) -> None:
        if not isinstance(permiso, PermisoRecorrido):
            raise TypeError("hace falta un PermisoRecorrido de intervalo.reservar")
        if permiso.id in _permisos_usados:
            raise RuntimeError(f"el permiso {permiso.id} ya se usó: un recorrido por permiso")
        _permisos_usados.add(permiso.id)
        self.permiso = permiso
        self.contexto = contexto
        self.violaciones: list[str] = []  # URLs (sin query) de navegaciones abortadas
        self.bloqueadas: list[str] = []  # recursos abortados (terceros y similares)
        self._pausa_s = pausa_s
        self._dormir = dormir
        self._azar = azar or random.Random()
        self._pagina: Page | None = None
        self.modo_reserva = False
        contexto.route("**/*", self._filtrar)
        # contexto.route_web_socket("**/*", self._cerrar_websocket)

    # -- filtro ----------------------------------------------------------------
    def _filtrar(self, route: Route) -> None:
        peticion = route.request
        try:
            marco = peticion.frame
            marco_principal = marco.parent_frame is None
            pagina_actual = urls.pagina(marco.url, self.modo_reserva)
        except Exception:  # peticiones sin marco (p. ej. de un worker): las más restrictivas
            marco_principal, pagina_actual = True, None
        decision = urls.decidir(
            peticion.url, peticion.resource_type, peticion.method, pagina_actual, marco_principal,
            reserva=self.modo_reserva,
        )
        if decision is urls.Decision.PERMITIR and not self.violaciones:
            route.fallback()
            return
        destino = urls.resumen(peticion.url)
        if decision is urls.Decision.VIOLACION:
            self.violaciones.append(destino)
            log.warning("navegación fuera de la lista cerrada abortada: %s", destino)
        elif decision is urls.Decision.BLOQUEAR:
            self.bloqueadas.append(destino)
            log.debug("recurso bloqueado: %s (%s)", destino, peticion.resource_type)
        else:
            # Ya hubo una violación: el recorrido está detenido y no sale nada más.
            self.bloqueadas.append(destino)
        route.abort("connectionrefused" if urls.red_local(peticion.url) else "blockedbyclient")

    @staticmethod
    def _cerrar_websocket(ws: WebSocketRoute) -> None:
        ws.close()

    # -- recorrido -------------------------------------------------------------
    @property
    def detenido(self) -> bool:
        return bool(self.violaciones)

    def comprobar(self) -> None:
        if self.violaciones:
            raise ErrorListaCerrada(f"navegación fuera de la lista cerrada: {self.violaciones[0]}")

    def abrir(self) -> Page:
        """Pestaña nueva en index.html. Una vez por cliente (por sesión); las consultas
        siguientes de la sesión piden turno con `renovar`."""
        if self._pagina is not None:
            raise RuntimeError("la sesión ya está abierta: para otra consulta, renovar(permiso)")
        self._pagina = self.contexto.new_page()
        self._pagina.goto(urls.URL_INDEX, wait_until="load")
        self.comprobar()
        return self._pagina

    def activar_reserva(self) -> None:
        """Tras HAY_CITA: admite las páginas de la reserva (urls.PAGINAS_RESERVA)."""
        self.comprobar()
        self.modo_reserva = True
        log.info("modo reserva activado")

    def renovar(self, permiso: PermisoRecorrido) -> None:
        """Turno para otra consulta dentro de la misma sesión (sesión reutilizada)."""
        if not isinstance(permiso, PermisoRecorrido):
            raise TypeError("hace falta un PermisoRecorrido de intervalo.reservar")
        if permiso.id in _permisos_usados:
            raise RuntimeError(f"el permiso {permiso.id} ya se usó: un permiso por consulta")
        self.comprobar()  # una sesión detenida por la lista cerrada no se reutiliza
        if self.modo_reserva:
            raise RuntimeError("la sesión está en modo reserva: no se vuelve a consultar")
        _permisos_usados.add(permiso.id)
        self.permiso = permiso

    @property
    def pagina(self) -> Page:
        if self._pagina is None:
            raise RuntimeError("recorrido sin abrir")
        return self._pagina

    def pausa(self) -> None:
        minimo, maximo = self._pausa_s
        if maximo > 0:
            self._dormir(self._azar.uniform(minimo, maximo))

    def cerrar(self) -> None:
        if self._pagina is not None and not self._pagina.is_closed():
            self._pagina.close()
