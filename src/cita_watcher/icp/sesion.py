"""Sesión de navegador reutilizada para varias consultas a ICP (paso 1c).

La primera consulta abre el navegador honesto (navegador.contexto_recorrido) y hace el
recorrido completo (flujo.recorrer). Mientras la sesión siga abierta, las siguientes se
hacen en la misma pestaña con flujo.repetir: «Aceptar» en acCitar → POST index.html → de
nuevo hasta acCitar, sin challenge de F5 ni descarga de JS/CSS. Verificado a mano contra
ICP real el 24/11/2026 (3 repeticiones seguidas sin sesión caducada).

Quien la usa decide cuándo cerrarla (recorrido.py): ante cualquier error, al llegar a
`sesion.max_consultas` o `sesion.max_s` (tabla `parametro`), o al salir de la ventana de
actividad. Tras HAY_CITA no se vuelve a consultar: se deja a la persona. En la variante
de acCitar sin «Aceptar» (01/12/2026): con `repetir_sin_aceptar` (parámetro
sesion.repetir_sin_aceptar, 0012; v0.3.5, verificado en el NAS el 02/12/2026) la siguiente consulta vuelve a
index.html en la misma pestaña; sin él, la sesión queda agotada (`repetible`) y la
siguiente abre otra. F5 limita los navegadores nuevos por IP, no las consultas de uno ya
abierto (01/12/2026): reutilizar la sesión es lo que lo evita.

Junto con el resto de icp/, es lo único que toca el navegador; vigilar y probar la usan
a través de `Motor` sin importarlo (regla de tests/test_reglas_icp.py).
"""

from __future__ import annotations

import functools
import itertools
import logging
import os
import queue
import threading
import time
from collections.abc import Callable
from contextlib import AbstractContextManager, ExitStack
from pathlib import Path
from typing import Any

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

_NUMERO_HILO = itertools.count(1)


class _HiloNavegador:
    """Ejecuta todas las operaciones de una sesión de Playwright en un único hilo propio.

    Playwright Sync API / InvisiblePlaywright vincula su bucle asyncio al hilo donde se
    instancia. Aislar cada sesión en un hilo limpio evita el error «using Playwright Sync
    API inside the asyncio loop» tanto al abrir varias sesiones en paralelo como al
    reabrir sesiones sucesivas en el mismo proceso.
    """

    def __init__(self, nombre: str) -> None:
        self._cola: queue.Queue[tuple[Callable[[], Any], queue.Queue[tuple[bool, Any]]] | None] = queue.Queue()
        # Nombre único (dos sesiones del mismo perfil pueden convivir).
        self._hilo = threading.Thread(target=self._bucle, name=f"icp-{nombre}-{next(_NUMERO_HILO)}", daemon=True)
        self._hilo.start()

    def _bucle(self) -> None:
        while True:
            tarea = self._cola.get()
            if tarea is None:
                break
            fn, respuesta = tarea
            try:
                respuesta.put((True, fn()))
            except BaseException as exc:  # noqa: BLE001
                respuesta.put((False, exc))

    def ejecutar(self, fn: Callable[[], Any]) -> Any:
        if threading.current_thread() is self._hilo:
            return fn()
        respuesta: queue.Queue[tuple[bool, Any]] = queue.Queue(maxsize=1)
        self._cola.put((fn, respuesta))
        ok, valor = respuesta.get()
        if ok:
            return valor
        raise valor

    def detener(self) -> None:
        self._cola.put(None)
        if threading.current_thread() is not self._hilo:
            self._hilo.join(timeout=10.0)


class Motor:
    """Configuración del navegador del proceso (cada sesión abre su propia instancia)."""

    def __init__(self, headless: bool = False) -> None:
        self.headless = headless
        # Fábrica de contextos con marcador para que Sesion sepa que abre una instancia
        # nueva de InvisiblePlaywright y debe aislarla en su propio hilo. Es un partial y
        # no un método: a un método ligado no se le pueden poner atributos.
        self.contexto: AbrirContexto = functools.partial(navegador.contexto_recorrido, headless=headless)
        self.contexto._aislar_hilo = True  # type: ignore[attr-defined]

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
        espera_challenge_s: float = flujo.ESPERA_CHALLENGE_S,
        repetir_sin_aceptar: bool = False,
        pausa_s: tuple[float, float] = PAUSA_S,
        reloj: Callable[[], float] = time.monotonic,
    ) -> None:
        self._abrir_contexto = abrir_contexto
        self.espera_challenge_s = espera_challenge_s  # icp.espera_challenge_s (0010)
        self.repetir_sin_aceptar = repetir_sin_aceptar  # sesion.repetir_sin_aceptar (0012)
        self._aislar_hilo = bool(getattr(abrir_contexto, "_aislar_hilo", False))
        self.perfil = perfil
        self.datos = datos
        self.max_consultas = max_consultas
        self.max_s = max_s
        self.guardar_html = guardar_html
        self.pausa_s = pausa_s
        self.reloj = reloj
        self.consultas = 0
        self.ultimo_estado: str | None = None
        self.repetible = True  # False: la última acCitar no tenía «Aceptar» (flujo.py)
        self._pila: ExitStack | None = None
        self._cliente: ClienteICP | None = None
        self._desde: float | None = None
        self._hilo: _HiloNavegador | None = None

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
        return (
            not self.repetible
            or self.consultas >= self.max_consultas
            or self.reloj() - self._desde >= self.max_s
        )

    def consultar(self, permiso: PermisoRecorrido, hasta: str = "acCitar") -> Resultado:
        """Una consulta: abre la sesión (recorrido completo) o repite dentro de ella."""
        if not self.abierta:
            if self._aislar_hilo:
                self._hilo = _HiloNavegador(self.perfil.id)
                try:
                    r = self._hilo.ejecutar(lambda: self._abrir_y_recorrer(permiso, hasta))
                except BaseException:
                    # Si el navegador llegó a abrirse, se cierra en su propio hilo (no en
                    # este: Playwright no admite usar sus objetos desde otro hilo).
                    self.cerrar()
                    raise
            else:
                r = self._abrir_y_recorrer(permiso, hasta)
        else:
            if self._hilo is not None:
                r = self._hilo.ejecutar(lambda: self._repetir_consulta(permiso, hasta))
            else:
                r = self._repetir_consulta(permiso, hasta)
        self.consultas += 1
        self.ultimo_estado = r.estado
        detalle = getattr(r, "detalle", None)
        sin_aceptar = isinstance(detalle, dict) and detalle.get("repetible") is False
        self.repetible = not sin_aceptar or self.repetir_sin_aceptar
        if not self.repetible:
            log.info("acCitar sin «Aceptar»: la siguiente consulta abre sesión nueva (%s)", self.perfil.id)
        return r

    def _abrir_y_recorrer(self, permiso: PermisoRecorrido, hasta: str) -> Resultado:
        pila = ExitStack()
        t0 = self.reloj()
        try:
            contexto = pila.enter_context(self._abrir_contexto())
            cliente = ClienteICP(contexto, permiso, pausa_s=self.pausa_s)
        except BaseException:
            pila.close()
            raise
        self._pila, self._cliente, self._desde, self.consultas = pila, cliente, self.reloj(), 0
        self.repetible = True
        # Para el challenge de F5 en el NAS (v0.3.2): cuánto tarda en arrancar el navegador
        # y la carga del equipo (media de 1 min de /proc/loadavg, la del host).
        tiempos: dict[str, float] = {"navegador_s": round(self._desde - t0, 1)}
        try:
            tiempos["carga_1m"] = round(os.getloadavg()[0], 2)
        except OSError:
            pass
        log.info(
            "sesión nueva en ICP (%s): navegador en %.1f s, carga %s",
            self.perfil.id, tiempos["navegador_s"], tiempos.get("carga_1m", "?"),
        )
        r = flujo.recorrer(
            cliente, self.perfil, self.datos, hasta,
            guardar_html=self.guardar_html, espera_challenge_s=self.espera_challenge_s,
        )
        if isinstance(getattr(r, "detalle", None), dict):
            r.detalle["tiempos"] = {**tiempos, **r.detalle.get("tiempos", {})}
        return r

    def _repetir_consulta(self, permiso: PermisoRecorrido, hasta: str) -> Resultado:
        assert self._cliente is not None
        self._cliente.renovar(permiso)
        return flujo.repetir(
            self._cliente, self.perfil, self.datos, hasta,
            guardar_html=self.guardar_html, espera_challenge_s=self.espera_challenge_s,
            volver_por_index=self.repetir_sin_aceptar,
        )

    def reservar(
        self,
        contacto: reserva.Contacto,
        dir_citas: Path,
        oficina: str | None,
        *,
        nombre: str,
        max_s: float,
        **opciones: Any,
    ) -> reserva.ResultadoReserva:
        """Reserva en la misma pestaña, justo después de una consulta con HAY_CITA.

        `opciones` (espera_persona_s, avisar…) van tal cual a reserva.reservar. Corre en
        el hilo de la sesión: `avisar` también."""
        if self._cliente is None:
            raise RuntimeError("reservar sin sesión abierta")
        if self.ultimo_estado != cl.HAY_CITA:
            raise RuntimeError("reservar solo tras HAY_CITA")
        ofuscador = Ofuscador(self.datos.nie, self.datos.nombre) if self.datos else Ofuscador()

        def _hacer_reserva() -> reserva.ResultadoReserva:
            assert self._cliente is not None
            return reserva.reservar(
                self._cliente, contacto, ofuscador, dir_citas, oficina, nombre=nombre, max_s=max_s, **opciones
            )

        if self._hilo is not None:
            return self._hilo.ejecutar(_hacer_reserva)
        return _hacer_reserva()

    def cerrar(self) -> None:
        cliente, pila, hilo = self._cliente, self._pila, self._hilo
        self._cliente, self._pila, self._desde, self._hilo = None, None, None, None

        def _limpiar() -> None:
            try:
                if cliente is not None:
                    cliente.cerrar()
            except Exception:  # noqa: BLE001 (la pestaña puede estar ya cerrada)
                pass
            finally:
                if pila is not None:
                    pila.close()
                    log.info("sesión cerrada (%s, %d consultas)", self.perfil.id, self.consultas)

        if hilo is not None:
            try:
                hilo.ejecutar(_limpiar)
            finally:
                hilo.detener()
        else:
            _limpiar()