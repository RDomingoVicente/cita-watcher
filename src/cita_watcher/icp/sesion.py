"""Sesión de navegador reutilizada para varias consultas a ICP (paso 1c).

La primera consulta abre el navegador honesto (navegador.contexto_recorrido) y hace el
recorrido completo (flujo.recorrer). Mientras la sesión siga abierta, las siguientes se
hacen en la misma pestaña con flujo.repetir: «Aceptar» en acCitar → POST index.html → de
nuevo hasta acCitar, sin challenge de F5 ni descarga de JS/CSS. Verificado a mano contra
ICP real el 24/11/2026 (3 repeticiones seguidas sin sesión caducada).

Quien la usa decide cuándo cerrarla (recorrido.py): ante cualquier error, al llegar a
`sesion.max_consultas` o `sesion.max_s` (tabla `parametro`), o al salir de la ventana de
actividad. Tras HAY_CITA no se vuelve a consultar: se deja a la persona.

Junto con el resto de icp/, es lo único que toca el navegador; vigilar y probar la usan
a través de `Motor` sin importarlo (regla de tests/test_reglas_icp.py).
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from contextlib import AbstractContextManager, ExitStack
from pathlib import Path

try:
    from invisible_playwright._pw.sync_api import BrowserContext
except ImportError:
    from playwright.sync_api import BrowserContext  # type: ignore[assignment]

from cita_watcher.icp import clasificador as cl
from cita_watcher.icp import flujo, navegador, reserva
from cita_watcher.icp.cliente import PAUSA_S, ClienteICP
from cita_watcher.icp.flujo import DatosEntrada, Resultado
from cita_watcher.icp.intervalo import PermisoRecorrido
from cita_watcher.icp.ofuscar import Ofuscador
from cita_watcher.perfiles import Perfil

log = logging.getLogger(__name__)

AbrirContexto = Callable[[], AbstractContextManager[BrowserContext]]


class Motor:
    """Configuración del navegador del proceso (cada sesión abre su propia instancia)."""

    def __init__(self, headless: bool = False) -> None:
        self.headless = headless

    def contexto(self) -> AbstractContextManager[BrowserContext]:
        """Contexto nuevo (perfil limpio con el intermedio de RapidSSL) para una sesión."""
        return navegador.contexto_recorrido(headless=self.headless)

    def cerrar(self) -> None:
        pass

    def __enter__(self) -> Motor:
        return self

    def __exit__(self, *_: object) -> None:
        self.cerrar()


class Sesion:
    """Un navegador abierto en ICP para una búsqueda (un perfil y un titular)."""

    def __init__(
        self,
        abrir_contexto: AbrirContexto,
        perfil: Perfil,
        datos: DatosEntrada | None,
        *,
        max_consultas: int,
        max_s: float,
        guardar_html: bool = False,
        pausa_s: tuple[float, float] = PAUSA_S,
        reloj: Callable[[], float] = time.monotonic,
    ) -> None:
        self._abrir_contexto = abrir_contexto
        self.perfil = perfil
        self.datos = datos
        self.max_consultas = max_consultas
        self.max_s = max_s
        self.guardar_html = guardar_html
        self.pausa_s = pausa_s
        self.reloj = reloj
        self.consultas = 0
        self.ultimo_estado: str | None = None
        self._pila: ExitStack | None = None
        self._cliente: ClienteICP | None = None
        self._desde: float | None = None

    @property
    def abierta(self) -> bool:
        return self._cliente is not None

    @property
    def cliente(self) -> ClienteICP | None:
        """El cliente de la sesión abierta (None si está cerrada)."""
        return self._cliente

    def agotada(self) -> bool:
        """Ha llegado a su máximo de consultas o de duración: conviene abrir otra."""
        if not self.abierta or self._desde is None:
            return False
        return self.consultas >= self.max_consultas or self.reloj() - self._desde >= self.max_s

    def consultar(self, permiso: PermisoRecorrido, hasta: str = "acCitar") -> Resultado:
        """Una consulta: abre la sesión (recorrido completo) o repite dentro de ella."""
        if not self.abierta:
            pila = ExitStack()
            try:
                contexto = pila.enter_context(self._abrir_contexto())
                cliente = ClienteICP(contexto, permiso, pausa_s=self.pausa_s)
            except BaseException:
                pila.close()
                raise
            self._pila, self._cliente, self._desde, self.consultas = pila, cliente, self.reloj(), 0
            log.info("sesión nueva en ICP (%s)", self.perfil.id)
            r = flujo.recorrer(cliente, self.perfil, self.datos, hasta, guardar_html=self.guardar_html)
        else:
            assert self._cliente is not None
            self._cliente.renovar(permiso)
            r = flujo.repetir(self._cliente, self.perfil, self.datos, hasta, guardar_html=self.guardar_html)
        self.consultas += 1
        self.ultimo_estado = r.estado
        return r

    def reservar(
        self,
        contacto: reserva.Contacto,
        dir_citas: Path,
        oficina: str | None,
        *,
        nombre: str,
        max_s: float,
    ) -> reserva.ResultadoReserva:
        """Reserva en la misma pestaña, justo después de una consulta con HAY_CITA."""
        if self._cliente is None:
            raise RuntimeError("reservar sin sesión abierta")
        if self.ultimo_estado != cl.HAY_CITA:
            raise RuntimeError("reservar solo tras HAY_CITA")
        ofuscador = Ofuscador(self.datos.nie, self.datos.nombre) if self.datos else Ofuscador()
        return reserva.reservar(
            self._cliente, contacto, ofuscador, dir_citas, oficina, nombre=nombre, max_s=max_s
        )

    def cerrar(self) -> None:
        cliente, pila = self._cliente, self._pila
        self._cliente, self._pila, self._desde = None, None, None
        try:
            if cliente is not None:
                cliente.cerrar()
        except Exception:  # noqa: BLE001 (la pestaña puede estar ya cerrada)
            pass
        finally:
            if pila is not None:
                pila.close()
                log.info("sesión cerrada (%s, %d consultas)", self.perfil.id, self.consultas)