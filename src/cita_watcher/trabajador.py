"""Trabajadores de `vigilar` (fase 3b de la etapa 3): un hilo por búsqueda activa y otro
para los reconocimientos. El coordinador (vigilar.py) decide; el trabajador ejecuta.

- Cada trabajador tiene su conexión a la base (la de vigilar está en LISTEN y el bloqueo
  del titular va por conexión), su `EstadoBusqueda` y su navegador.
- Regla de propiedad: el `EstadoBusqueda` y su navegador solo los toca su trabajador. El
  coordinador manda órdenes (`enviar`) y lee el `Resumen` que el trabajador publica al
  terminar cada una; nunca cierra una sesión por su cuenta.
- Una orden a la vez: `ocupado` se marca al enviarla y se quita al publicar el resumen.
  Al terminar, el resultado (`Hecho`) va a la cola común del coordinador.
- `Pantalla`: la reserva del trabajador que la toma (Xvfb y zona.json son de una sola
  sesión). Mientras dura, el trabajador sigue ocupado en su consulta, pero el coordinador
  no la cuenta como consulta en curso: las demás búsquedas siguen (fase 3a).

Sin reintentos: una orden que falla se cierra, se registra (solo el tipo de error: el
mensaje podría llevar datos del titular) y se informa; el coordinador decide.
"""

from __future__ import annotations

import itertools
import logging
import queue
import random
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import psycopg

from cita_watcher import avisos, db, logs, recorrido
from cita_watcher.errores import ErrorConfiguracion, ErrorUsuario
from cita_watcher.icp import intervalo

log = logging.getLogger(__name__)

# Lo que hace una orden, en el hilo del trabajador: su conexión y su estado.
Tarea = Callable[[psycopg.Connection, recorrido.EstadoBusqueda], Any]

CONSULTAR = "consultar"  # toca ICP (también reconocer)
RECONOCER = "reconocer"
CERRAR = "cerrar"
LIBERAR = "liberar"
TOCAN_ICP = (CONSULTAR, RECONOCER)

_series = itertools.count(1)


@dataclass(frozen=True)
class Resumen:
    """Lo que el coordinador sabe de un trabajador (inmutable, publicado tras cada orden)."""

    sesion_abierta: bool = False
    reutilizable: bool = False  # la próxima consulta irá en el navegador ya abierto
    en_manos_de_persona: bool = False
    u: float = 0.5  # fracción de jitter de la próxima consulta (recorrido.ejecutar)
    ultimo_uso: float | None = None  # monotonic de la última orden que usó el navegador


@dataclass(frozen=True)
class Hecho:
    """Resultado de una orden, para la cola común del coordinador."""

    busqueda_id: int  # 0: el trabajador de reconocimientos
    orden: str
    error: BaseException | None = None
    restante_s: float | None = None  # IntervaloNoCumplido: cuánto falta
    serie: int = 0  # qué trabajador lo manda: el de uno abandonado (colgado) se descarta

    @property
    def pausar(self) -> bool:
        """Error de configuración o fallo no previsto: la búsqueda espera al próximo aviso."""
        return self.error is not None and self.restante_s is None

    @property
    def no_previsto(self) -> bool:
        """Fallo interno (no de configuración): se avisa con «Fallo interno» (3b-2)."""
        return self.pausar and not isinstance(self.error, ErrorUsuario | ErrorConfiguracion)


def _resumen(estado: recorrido.EstadoBusqueda, ultimo_uso: float | None) -> Resumen:
    s = estado.sesion
    abierta = s is not None and bool(getattr(s, "abierta", False))
    return Resumen(
        sesion_abierta=abierta,
        reutilizable=abierta and not s.agotada(),  # type: ignore[union-attr]
        en_manos_de_persona=estado.en_manos_de_persona,
        u=estado.u,
        ultimo_uso=ultimo_uso,
    )


class Trabajador:
    """Un hilo con su cola de órdenes. `parar` cierra la sesión (si no está reservando:
    eso lo decide el coordinador, que entonces no se lo pide) y termina el hilo."""

    def __init__(
        self,
        busqueda_id: int,
        nombre: str,
        resultados: queue.Queue[Hecho],
        conectar: Callable[[], psycopg.Connection] = db.conectar,
        contexto_log: str | None = None,
    ) -> None:
        self.busqueda_id = busqueda_id
        self.nombre = nombre
        self.serie = next(_series)
        self._resultados = resultados
        self._conectar = conectar
        self._contexto_log = contexto_log or nombre
        self._ordenes: queue.Queue[tuple[str, Tarea] | None] = queue.Queue()
        self._cerrojo = threading.Lock()
        self._ocupado: str | None = None
        self._desde: float | None = None
        self._estado = recorrido.EstadoBusqueda(u=random.random())
        self._resumen = _resumen(self._estado, None)
        self._hilo = threading.Thread(target=self._bucle, name=f"busqueda-{nombre}", daemon=True)
        self._hilo.start()

    # --- lo que usa el coordinador ---------------------------------------------------

    @property
    def resumen(self) -> Resumen:
        with self._cerrojo:
            return self._resumen

    @property
    def ocupado(self) -> str | None:
        """La orden en curso (o pendiente), o None si está libre."""
        with self._cerrojo:
            return self._ocupado

    @property
    def ocupado_desde(self) -> float | None:
        with self._cerrojo:
            return self._desde

    def vivo(self) -> bool:
        return self._hilo.is_alive()

    def enviar(self, orden: str, tarea: Tarea) -> bool:
        """Una orden a la vez: False (y no se envía) si ya tiene una."""
        with self._cerrojo:
            if self._ocupado is not None:
                return False
            self._ocupado, self._desde = orden, time.monotonic()
        self._ordenes.put((orden, tarea))
        return True

    def parar(self) -> None:
        """Tras la orden en curso, cierra la sesión y termina."""
        self._ordenes.put(None)

    def esperar(self, timeout: float | None = None) -> bool:
        """Espera a que termine el hilo. True si terminó."""
        self._hilo.join(timeout)
        return not self._hilo.is_alive()

    @property
    def estado(self) -> recorrido.EstadoBusqueda:
        """Solo para los tests, con el trabajador libre: el estado es del hilo."""
        return self._estado

    # --- el hilo ---------------------------------------------------------------------

    def _bucle(self) -> None:
        # Los ContextVar no pasan a otro hilo: el contexto de log se pone aquí.
        with logs.en_busqueda(self._contexto_log):
            conn: psycopg.Connection | None = None
            try:
                while True:
                    orden = self._ordenes.get()
                    if orden is None:
                        break
                    if conn is None or conn.closed:
                        try:
                            conn = self._conectar()
                        except Exception as exc:  # noqa: BLE001 (la base caída: se informa)
                            log.error("%s: sin conexión a la base (%s)", self.nombre, type(exc).__name__)
                            conn = None
                            self._terminar(orden[0], exc)
                            continue
                    self._ejecutar(conn, *orden)
            finally:
                try:
                    recorrido.cerrar(self._estado)
                except Exception as exc:  # noqa: BLE001
                    log.error("%s: no se pudo cerrar la sesión (%s)", self.nombre, type(exc).__name__)
                if conn is not None:
                    conn.close()

    def _ejecutar(self, conn: psycopg.Connection, orden: str, tarea: Tarea) -> None:
        try:
            tarea(conn, self._estado)
        except intervalo.IntervaloNoCumplido as exc:
            self._terminar(orden, exc, restante_s=exc.restante.total_seconds())
        except (ErrorUsuario, ErrorConfiguracion) as exc:
            # Perfil, titular o nacionalidad mal configurados: no se toca ICP y la búsqueda
            # queda en pausa hasta el próximo aviso (que suele ser la corrección).
            recorrido.cerrar(self._estado)
            log.error("%s en pausa hasta el próximo cambio: %s", self.nombre, exc)
            self._terminar(orden, exc)
        except Exception as exc:  # noqa: BLE001 (sin reintentos: pausa hasta el próximo aviso)
            try:
                recorrido.cerrar(self._estado)
            except Exception:  # noqa: BLE001
                pass
            # Solo el tipo: el mensaje podría llevar datos del titular.
            log.error("%s: fallo no previsto (%s); en pausa hasta el próximo cambio", self.nombre, type(exc).__name__)
            self._terminar(orden, exc)
        else:
            self._terminar(orden, None)

    def _terminar(self, orden: str, error: BaseException | None, restante_s: float | None = None) -> None:
        ultimo = time.monotonic() if orden in TOCAN_ICP else self._resumen.ultimo_uso
        with self._cerrojo:
            self._resumen = _resumen(self._estado, ultimo)
            self._ocupado = self._desde = None
        self._resultados.put(Hecho(self.busqueda_id, orden, error, restante_s, self.serie))


class Pantalla:
    """Una sola reserva a la vez (fase 3a): Xvfb, noVNC y zona.json son de una sesión.

    `reservar` corre la tarea en el hilo que la llama (el del trabajador), con su conexión
    y su `notificar`. Si falla sin controlar, la sesión queda para la persona y se avisa con
    `respaldo` (sin pasar por la base, que puede ser la que falla)."""

    def __init__(self, respaldo: recorrido.Notificar = avisos.enviar) -> None:
        self._respaldo = respaldo
        self._actual: tuple[int, str] | None = None
        self._cerrojo = threading.Lock()

    def en_curso(self) -> tuple[int, str] | None:
        """(búsqueda, nombre) de la reserva en marcha, o None."""
        with self._cerrojo:
            return self._actual

    def reservar(
        self,
        objetivo: recorrido.Objetivo,
        estado: recorrido.EstadoBusqueda,
        tarea: recorrido.TareaReserva,
        conn: psycopg.Connection,
        notificar: recorrido.Notificar,
    ) -> bool:
        """False si otra reserva tiene la pantalla; si no, la reserva y True al terminar."""
        with self._cerrojo:
            if self._actual is not None:
                return False
            self._actual = (objetivo.busqueda_id, objetivo.nombre)
        log.info("%s: reserva en curso; sigo vigilando las demás", objetivo.nombre)
        try:
            tarea(conn, notificar)
        except Exception as exc:  # noqa: BLE001 (sin reintentos: la sesión queda para la persona)
            # Solo el tipo: el mensaje podría llevar datos del titular.
            log.error("%s: la reserva falló (%s); la sesión queda para la persona", objetivo.nombre, type(exc).__name__)
            recorrido._notificar(
                self._respaldo, estado, f"HAY CITA · {objetivo.nombre}",
                f"La reserva falló ({type(exc).__name__}). Sesión abierta: termina tú.", 5, avisos.CITA, abrir=True,
            )
        else:
            log.info("%s: reserva terminada", objetivo.nombre)
        finally:
            with self._cerrojo:
                self._actual = None
        return True
