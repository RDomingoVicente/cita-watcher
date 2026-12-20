"""Logging del motor.

- A stderr, siempre (supervisord lo reenvía a los logs del contenedor).
- Con `CITA_LOGS_DIR` (fase 2d-3b): además en JSON por líneas, un fichero por día de
  Madrid (`AAAA-MM-DD.jsonl`), que el CMS lee en solo lectura (pestaña Logs de Actividad).
  Cada línea: `t` (UTC, ms), `nivel`, `componente` (el logger sin `cita_watcher.`),
  `orden` (vigilar, probar…), `busqueda` (si la hay, por contextvar) y `mensaje`; con una
  excepción, `traza`. `vigilar` borra los ficheros de más de `logs.retencion_dias` días
  (0022) al arrancar, al releer los parámetros y al cambiar de día.

- Con `CITA_LOGS_BASE=1` (fase 4c de la etapa 4, 0034): además en la tabla `log_motor`,
  con el nombre del motor (`CITA_MOTOR`), para que el CMS vea los logs de todos los
  motores. Un hilo propio, con su conexión, inserta por lotes; la cola es acotada y, si la
  base no responde o la cola se llena, las líneas se descartan (contadas, dicho una vez
  por stderr): nunca bloquea al motor. `migrar` no escribe en la base (la tabla puede no
  existir aún). El vigía borra las filas de más de `logs.retencion_dias` días.

Regla: en los logs, una búsqueda se identifica por su nombre o por el alias de su
titular; nunca aparecen el NIE ni el nombre. Un fallo al escribir el fichero o la base no
para nada: se dice una vez por stderr y sigue el log de stderr.
"""

from __future__ import annotations

import json
import logging
import os
import queue
import re
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import psycopg

from cita_watcher import config
from cita_watcher.errores import ErrorConfiguracion
from cita_watcher.tiempo import MADRID

FORMATO = "%(asctime)s %(levelname)s %(name)s: %(message)s"
PATRON_FICHERO = re.compile(r"^(\d{4}-\d{2}-\d{2})\.jsonl$")
MAX_TRAZA = 8000  # caracteres de la traza de una excepción en una línea
MAX_MENSAJE = 4000

_busqueda: ContextVar[str | None] = ContextVar("busqueda", default=None)


@contextmanager
def en_busqueda(nombre: str) -> Iterator[None]:
    """Las líneas escritas dentro llevan `busqueda` = nombre (nunca datos personales)."""
    marca = _busqueda.set(nombre)
    try:
        yield
    finally:
        _busqueda.reset(marca)


def directorio() -> Path | None:
    valor = os.environ.get("CITA_LOGS_DIR", "").strip()
    return Path(valor) if valor else None


def fichero_del_dia(base: Path, dia: date) -> Path:
    return base / f"{dia.isoformat()}.jsonl"


def componente(nombre_logger: str) -> str:
    if nombre_logger == "cita_watcher":
        return "cli"
    return nombre_logger.removeprefix("cita_watcher.")


def purgar(base: Path, hoy: date, dias: int) -> list[str]:
    """Borra los ficheros de días anteriores a hoy − `dias`. Devuelve los borrados."""
    limite = hoy - timedelta(days=dias)
    borrados = []
    for f in sorted(base.iterdir()):
        m = PATRON_FICHERO.match(f.name)
        if not m:
            continue
        try:
            dia = date.fromisoformat(m.group(1))
        except ValueError:
            continue
        if dia < limite:
            f.unlink(missing_ok=True)
            borrados.append(f.name)
    return borrados


class ArchivoJson(logging.Handler):
    """Una línea JSON por registro, con un único write en O_APPEND: `vigilar` y un `probar`
    lanzado a la vez escriben en el mismo fichero sin mezclar líneas."""

    def __init__(self, base: Path, orden: str | None = None) -> None:
        super().__init__()
        self.base = base
        self.orden = orden
        self.retencion_dias: int | None = None
        self._dia: date | None = None
        self._fd: int | None = None
        self._fallo_dicho = False
        base.mkdir(mode=0o750, parents=True, exist_ok=True)

    def linea(self, record: logging.LogRecord) -> dict[str, object]:
        instante = datetime.fromtimestamp(record.created, UTC)
        datos: dict[str, object] = {
            "t": instante.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "nivel": record.levelname,
            "componente": componente(record.name),
        }
        if self.orden:
            datos["orden"] = self.orden
        if (b := _busqueda.get()) is not None:
            datos["busqueda"] = b
        datos["mensaje"] = record.getMessage()[:MAX_MENSAJE]
        if record.exc_info:
            datos["traza"] = logging.Formatter().formatException(record.exc_info)[-MAX_TRAZA:]
        return datos

    def emit(self, record: logging.LogRecord) -> None:
        try:
            dia = datetime.fromtimestamp(record.created, UTC).astimezone(MADRID).date()
            if dia != self._dia or self._fd is None:
                self._abrir(dia)
            texto = json.dumps(self.linea(record), ensure_ascii=False) + "\n"
            os.write(self._fd, texto.encode("utf-8"))  # type: ignore[arg-type]
        except Exception as exc:  # noqa: BLE001 - el log nunca para el motor
            self._fallo(exc)

    def _abrir(self, dia: date) -> None:
        self._cerrar_fd()
        self._fd = os.open(fichero_del_dia(self.base, dia), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o640)
        cambio = self._dia is not None
        self._dia = dia
        if cambio and self.retencion_dias is not None:
            self._purgar()

    def fijar_retencion(self, dias: int) -> None:
        self.retencion_dias = dias
        self._purgar()

    def _purgar(self) -> None:
        if self.retencion_dias is None:
            return
        hoy = self._dia or datetime.now(MADRID).date()
        try:
            purgar(self.base, hoy, self.retencion_dias)
        except OSError as exc:
            self._fallo(exc)

    def _fallo(self, exc: Exception) -> None:
        if not self._fallo_dicho:
            self._fallo_dicho = True
            print(f"logs: no se puede escribir en {self.base} ({type(exc).__name__}); sigo solo por stderr",
                  file=sys.stderr)

    def _cerrar_fd(self) -> None:
        if self._fd is not None:
            try:
                os.close(self._fd)
            except OSError:
                pass
            self._fd = None

    def close(self) -> None:
        self._cerrar_fd()
        super().close()


def _limpio(texto: str | None) -> str | None:
    # PostgreSQL no admite el carácter NUL en text.
    return texto.replace("\x00", "\ufffd") if texto is not None else None


class BaseDatos(logging.Handler):
    """Las líneas a `log_motor` (0034), por lotes desde un hilo propio con su conexión.

    `emit` solo encola (sin esperar nunca): con la cola llena, la línea se descarta. El
    hilo inserta cada `INTERVALO_S` o cada `LOTE` líneas; si la base falla, descarta ese
    lote y no vuelve a intentar conectar hasta `REINTENTO_S`. Los descartes se cuentan y
    se dicen por stderr: el primero enseguida y luego como mucho uno cada `REINTENTO_S`.
    El hilo no usa `logging` y las líneas de su propio hilo se ignoran: no se alimenta a
    sí mismo. `conectar` y `reloj` son para los tests."""

    MAX_COLA = 10_000
    LOTE = 200
    INTERVALO_S = 1.0
    REINTENTO_S = 30.0
    CIERRE_S = 2.0
    COLUMNAS = ("motor", "instante", "nivel", "componente", "orden", "busqueda", "mensaje", "traza")

    def __init__(self, motor: str, orden: str | None = None,
                 conectar: object = None, reloj: object = time.monotonic) -> None:
        super().__init__()
        self.motor = motor
        self.orden = orden
        self._conectar = conectar or _conectar_por_defecto
        self._reloj = reloj
        self._cola: queue.Queue[tuple | None] = queue.Queue(self.MAX_COLA)
        self._conn: psycopg.Connection | None = None
        self._sin_base_hasta = 0.0
        self.descartadas = 0
        self._descartadas_dichas = 0
        self._ultimo_dicho: float | None = None
        self._cerrado = False
        self._hilo = threading.Thread(target=self._bucle, name="logs-base", daemon=True)
        self._hilo.start()

    def fila(self, record: logging.LogRecord) -> tuple:
        traza = None
        if record.exc_info:
            traza = logging.Formatter().formatException(record.exc_info)[-MAX_TRAZA:]
        nivel = record.levelname if record.levelname in ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL") else "INFO"
        return (
            self.motor, datetime.fromtimestamp(record.created, UTC), nivel, componente(record.name)[:100],
            self.orden, _busqueda.get(), _limpio(record.getMessage()[:MAX_MENSAJE]), _limpio(traza),
        )

    def emit(self, record: logging.LogRecord) -> None:
        if self._cerrado or threading.current_thread() is self._hilo:
            return
        try:
            self._cola.put_nowait(self.fila(record))
        except queue.Full:
            self.descartadas += 1
        except Exception:  # noqa: BLE001 - el log nunca para el motor
            self.descartadas += 1

    def _bucle(self) -> None:
        while True:
            lote: list[tuple] = []
            fin = False
            try:
                primero = self._cola.get(timeout=self.INTERVALO_S)
            except queue.Empty:
                primero = ()
            if primero is None:
                fin = True
            elif primero:
                lote.append(primero)
            while not fin and len(lote) < self.LOTE:
                try:
                    siguiente = self._cola.get_nowait()
                except queue.Empty:
                    break
                if siguiente is None:
                    fin = True
                else:
                    lote.append(siguiente)
            if lote:
                self._insertar(lote)
            for _ in range(len(lote) + fin):
                self._cola.task_done()  # para `vaciar`
            self._decir_descartes()
            if fin:
                self._cerrar_conexion()
                return

    def _insertar(self, lote: list[tuple]) -> None:
        if self._reloj() < self._sin_base_hasta:
            self.descartadas += len(lote)
            return
        try:
            if self._conn is None or self._conn.closed:
                self._conn = self._conectar()
            with self._conn.cursor() as cur, cur.copy(
                f"COPY log_motor ({', '.join(self.COLUMNAS)}) FROM STDIN"
            ) as copia:
                for fila in lote:
                    copia.write_row(fila)
        except Exception:  # noqa: BLE001 - base caída, sin tabla, sin permiso: se descarta
            self.descartadas += len(lote)
            self._sin_base_hasta = self._reloj() + self.REINTENTO_S
            self._cerrar_conexion()

    def _decir_descartes(self) -> None:
        nuevas = self.descartadas - self._descartadas_dichas
        if nuevas <= 0:
            return
        ahora = self._reloj()
        if self._ultimo_dicho is not None and ahora - self._ultimo_dicho < self.REINTENTO_S:
            return
        self._ultimo_dicho = ahora
        self._descartadas_dichas = self.descartadas
        print(f"logs: {nuevas} línea(s) sin guardar en la base (log_motor; {self.descartadas} en total); "
              "siguen en stderr y en el fichero", file=sys.stderr)

    def _cerrar_conexion(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            except Exception:  # noqa: BLE001
                pass
            self._conn = None

    def vaciar(self, plazo_s: float) -> bool:
        """Espera (como mucho `plazo_s`) a que el hilo guarde lo encolado. Para los tests y
        para `close`."""
        limite = time.monotonic() + plazo_s
        while time.monotonic() < limite:
            if self._cola.unfinished_tasks == 0 or not self._hilo.is_alive():
                break
            time.sleep(0.02)
        return self._cola.empty()

    def close(self) -> None:
        """Al salir (logging.shutdown, SIGTERM de supervisord): lo que queda, como mucho
        `CIERRE_S`; después se deja (el hilo es daemon)."""
        if not self._cerrado:
            self._cerrado = True
            try:
                self._cola.put(None, timeout=self.CIERRE_S)
            except queue.Full:
                pass
            self._hilo.join(self.CIERRE_S)
        super().close()


def _conectar_por_defecto() -> psycopg.Connection:
    # Su propia conexión (PG* del entorno), en autocommit: cada COPY es su transacción.
    return psycopg.connect(autocommit=True, application_name="cita-watcher-logs", connect_timeout=5)


def base_activada() -> bool:
    return os.environ.get("CITA_LOGS_BASE", "").strip() == "1"


def configurar(nivel: int = logging.INFO, orden: str | None = None) -> None:
    raiz = logging.getLogger()
    for h in list(raiz.handlers):  # una segunda llamada no deja hilos de la anterior
        if isinstance(h, BaseDatos):
            raiz.removeHandler(h)
            h.close()
    logging.basicConfig(level=nivel, format=FORMATO, stream=sys.stderr, force=True)
    base = directorio()
    if base is not None:
        try:
            raiz.addHandler(ArchivoJson(base, orden))
        except OSError as exc:
            print(f"logs: no se puede usar CITA_LOGS_DIR ({type(exc).__name__}); sigo solo por stderr", file=sys.stderr)
    if base_activada() and orden != "migrar":
        try:
            motor = config.motor()
        except ErrorConfiguracion as exc:
            print(f"logs: sin logs en la base ({exc})", file=sys.stderr)
            return
        raiz.addHandler(BaseDatos(motor, orden))


def fijar_retencion(dias: int) -> None:
    """La pone `vigilar` (parámetro `logs.retencion_dias`) y purga ya lo viejo."""
    for h in logging.getLogger().handlers:
        if isinstance(h, ArchivoJson):
            h.fijar_retencion(dias)


PURGA_LOTE = 10_000
PURGA_MAX_LOTES = 100


def purgar_base(conn: psycopg.Connection, dias: int) -> int:
    """Borra de `log_motor` lo de más de `dias` días, por trozos (sin una transacción
    enorme). Lo hace el vigía (vigilar). Devuelve las filas borradas."""
    total = 0
    for _ in range(PURGA_MAX_LOTES):
        cur = conn.execute(
            """
            DELETE FROM log_motor WHERE id IN (
                SELECT id FROM log_motor WHERE instante < clock_timestamp() - make_interval(days => %s)
                ORDER BY instante LIMIT %s)
            """,
            (dias, PURGA_LOTE),
        )
        total += cur.rowcount
        if cur.rowcount < PURGA_LOTE:
            break
    return total
