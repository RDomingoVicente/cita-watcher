"""Reserva automática ante HAY_CITA (decisión del usuario, 25/11/2026).

Sigue en la misma pestaña en la que la consulta encontró hueco (acCitar, «Paso 1 de 5»)
y recorre los pasos de la reserva hasta la página final, cogiendo **el primer hueco**.

Verificación contra ICP real:

- Paso 1 (acCitar con cita → acVerFormulario): **verificado** (fixtures 06c y 06d):
  `select#idSede` con las oficinas y `#btnSiguiente`, cuyo `enviar()` manda el
  formulario a acVerFormulario.
- Pasos 2 a 5: **NO VERIFICADOS**. Los nombres de página y de campo son los que se
  conocen públicamente del flujo de ICP; nadie los ha visto en este proyecto:
    2. acVerFormulario: `#txtTelefonoCitado`, `#emailUNO`, `#emailDOS` → `#btnSiguiente`.
    3. acOfertarCita: radios `#rdbCita1`, `#rdbCita2`… → el primero → `#btnSiguiente`.
    4. acVerificarCita: casillas `#chkTotal` y `#enviarCorreo` → `#btnConfirmar`.
    5. acGrabarCita: justificante con el localizador.

Reglas:

- Antes de actuar en una página se comprueba que es la esperada: «Paso N de 5», la URL
  de la lista cerrada (el cliente está en modo reserva) y **todos** los campos y botones
  que se van a usar. Si algo no cuadra (otra página, CAPTCHA, código por SMS, un campo
  de texto desconocido, un mensaje de error, la lista cerrada, el tiempo máximo) se
  **para** sin hacer clic, sin reintentar y sin buscar otro camino: la sesión se queda
  abierta y la página guardada.
- Se guardan todas las páginas. Las de los pasos 1 a 4 se ofuscan (NIE, nombre, móvil y
  correo). Lo que llega después de «Confirmar» es el justificante: se guarda **sin
  ofuscar** (HTML y PNG) en el directorio de citas, con permisos 0700/0600 (CLAUDE.md,
  «Datos personales»).
- Los `confirm()` de las páginas se aceptan solo durante la reserva (Playwright los
  rechazaría y la página no avanzaría); su texto va al log ofuscado.
"""

from __future__ import annotations

import logging
import os
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from datetime import time as hora_t
from pathlib import Path
from typing import Any

try:
    from invisible_playwright._pw.sync_api import Error as ErrorPlaywright
    from invisible_playwright._pw.sync_api import Page
except ImportError:
    from playwright.sync_api import Error as ErrorPlaywright  # type: ignore[assignment]
    from playwright.sync_api import Page  # type: ignore[assignment]

from cita_watcher.icp import clasificador as cl
from cita_watcher.icp import urls
from cita_watcher.icp.cliente import ClienteICP
from cita_watcher.icp.ofuscar import Ofuscador
from cita_watcher.icp.pagina import Pagina, analizar

log = logging.getLogger(__name__)

TIEMPO_NAVEGACION_MS = 45_000
ESPERA_CARGA_S = 15.0
SONDEO_MS = 250

RESERVADA = "RESERVADA"  # se llegó a la página final y se reconoce el justificante
PARADA = "PARADA"  # se paró antes de confirmar: la sesión queda para la persona
SIN_CONFIRMACION = "SIN_CONFIRMACION"  # se pulsó «Confirmar» y la página final no se reconoce

MOVIL_FICTICIO = "600000000"
EMAIL_FICTICIO = "prueba@example.invalid"

# Campos que el watcher sabe rellenar o que ICP pone en todas las páginas. Cualquier otro
# campo de texto visible (p. ej. un código por SMS) para la reserva.
CAMPOS_CONOCIDOS = {"txtTelefonoCitado", "emailUNO", "emailDOS"}
TIPOS_TEXTO = {"text", "tel", "email", "number", "password", ""}

PATRON_RADIO_CITA = re.compile(r"^rdbCita(\d+)$")
PATRON_FECHA = re.compile(r"\b(\d{2})/(\d{2})/(\d{4})\b")
PATRON_HORA = re.compile(r"\b([01]\d|2[0-3]):([0-5]\d)\b")
# NO VERIFICADO: cómo llama ICP al localizador en el justificante.
#   «Número de justificante de cita: 2W7XK9QZ» → 2W7XK9QZ (código con al menos una cifra).
PATRON_LOCALIZADOR = re.compile(
    r"(?:justificante|localizador)[^:]{0,40}:\s*((?=[A-Z0-9]*\d)[A-Z0-9]{6,})", re.IGNORECASE
)
# Mensajes (.mf-msg__*) que paran la reserva: errores de validación o el hueco perdido.
# Las cajas informativas no la paran.
PATRON_MENSAJE_PARADA = re.compile(
    r"incorrect|err[oó]ne|no\s+es\s+v[aá]lid|obligatori|no\s+hay\s+citas|ya\s+no\s+est[aá]|"
    r"no\s+quedan|ha\s+sido\s+ocupad|no\s+disponible|error",
    re.IGNORECASE,
)
PATRON_CONFIRMADA = re.compile(r"cita\s+confirmada|justificante\s+de\s+(la\s+)?cita", re.IGNORECASE)


@dataclass(frozen=True, repr=False)
class Contacto:
    """Móvil y correo del titular para el paso 2. El repr no los muestra."""

    movil: str
    email: str

    def __repr__(self) -> str:
        return "Contacto(movil='***', email='***')"

    __str__ = __repr__


@dataclass
class ResultadoReserva:
    estado: str  # RESERVADA | PARADA | SIN_CONFIRMACION
    paso: str | None  # última página reconocida
    inicio: datetime
    fin: datetime
    motivo: str | None = None
    hueco: str | None = None  # texto (ofuscado) del hueco elegido
    oficina: str | None = None
    fecha: date | None = None
    hora: hora_t | None = None
    localizador: str | None = None
    justificante: str | None = None  # directorio en citas/ (datos personales)
    html: dict[str, str] = field(default_factory=dict)  # paso → HTML ofuscado (pasos 1 a 4)
    detalle: dict[str, Any] = field(default_factory=dict)
    confirmada: bool = False  # se pulsó «Confirmar» (la cita puede existir aunque no se reconozca)

    @property
    def duracion_s(self) -> float:
        return (self.fin - self.inicio).total_seconds()


class _Parada(Exception):
    def __init__(self, motivo: str, **detalle: Any) -> None:
        super().__init__(motivo)
        self.motivo, self.detalle = motivo, detalle


def movil_icp(movil: str) -> str:
    """Móvil como lo pide ICP: 9 cifras, sin prefijo internacional ni separadores."""
    cifras = re.sub(r"\D", "", movil)
    for prefijo in ("0034", "34"):
        if len(cifras) == 9 + len(prefijo) and cifras.startswith(prefijo):
            cifras = cifras[len(prefijo):]
    return cifras


def _permisos_privados(ruta: Path, directorio: bool) -> None:
    os.chmod(ruta, 0o700 if directorio else 0o600)


class Reserva:
    def __init__(
        self,
        cliente: ClienteICP,
        contacto: Contacto,
        ofuscador: Ofuscador,
        dir_citas: Path,
        *,
        nombre: str,
        max_s: float,
        reloj: Callable[[], float] = time.monotonic,
    ) -> None:
        self.cliente = cliente
        self.contacto = contacto
        self.movil = movil_icp(contacto.movil)
        self.ofuscador = ofuscador
        self.dir_citas = dir_citas
        self.nombre = nombre  # de la búsqueda (para el directorio del justificante)
        self.max_s = max_s
        self.reloj = reloj
        self.html: dict[str, str] = {}
        self.paso: str | None = None
        self.limite = 0.0
        self.dialogos: list[str] = []

    # -- API -------------------------------------------------------------------
    def ejecutar(self, oficina: str | None) -> ResultadoReserva:
        """`oficina`: valor de `idSede` de la consulta (clasificador, detalle.oficinas)."""
        inicio = datetime.now(UTC)
        self.limite = self.reloj() + self.max_s
        pagina = self.cliente.pagina
        self.cliente.activar_reserva()
        pagina.on("dialog", self._dialogo)
        r = ResultadoReserva(PARADA, None, inicio, inicio)
        try:
            self._paso1(pagina, oficina, r)
            self._paso2(pagina)
            self._paso3(pagina, r)
            self._paso4(pagina, r)
            self._paso5(pagina, r)
        except _Parada as p:
            r.motivo = p.motivo
            r.detalle.update(p.detalle)
            if r.confirmada:
                r.estado = SIN_CONFIRMACION
            log.warning("reserva %s en %s: %s", r.estado, self.paso, p.motivo)
        except ErrorPlaywright as exc:
            primera = (exc.message or "").strip().splitlines()[:1]
            r.motivo = "error del navegador"
            r.detalle["mensaje_error"] = self._limpio(primera[0][:300]) if primera else None
            if r.confirmada:
                r.estado = SIN_CONFIRMACION
            log.warning("reserva %s en %s: %s", r.estado, self.paso, r.motivo)
        finally:
            try:
                pagina.remove_listener("dialog", self._dialogo)
            except Exception:  # noqa: BLE001 (pestaña cerrada)
                pass
        if self.cliente.violaciones:
            r.detalle["violaciones"] = list(self.cliente.violaciones)
        if self.dialogos:
            r.detalle["dialogos"] = list(self.dialogos)
        r.paso = self.paso
        r.html = dict(self.html)
        r.fin = datetime.now(UTC)
        log.info("reserva: %s en %s (%.1f s)", r.estado, r.paso, r.duracion_s)
        return r

    # -- pasos -----------------------------------------------------------------
    def _paso1(self, pagina: Page, oficina: str | None, r: ResultadoReserva) -> None:
        """acCitar con cita → acVerFormulario. VERIFICADO (06c, 06d)."""
        p = self._actual(pagina, "acCitar", 1)
        valores = [v for v, _ in cl.oficinas(p)]
        if not valores:
            raise _Parada("acCitar sin oficinas")
        elegida = oficina if oficina in valores else valores[0]
        r.oficina = self._limpio(dict(cl.oficinas(p))[elegida])
        self._exigir(p, "btnSiguiente")
        pagina.select_option("#idSede", value=elegida)
        self.cliente.pausa()
        self._navegar(pagina, lambda: pagina.click("#btnSiguiente"), "acVerFormulario")

    def _paso2(self, pagina: Page) -> None:
        """acVerFormulario: teléfono y correo (dos veces). NO VERIFICADO."""
        p = self._actual(pagina, "acVerFormulario", 2)
        self._exigir(p, "txtTelefonoCitado", "emailUNO", "emailDOS", "btnSiguiente")
        self._sin_campos_desconocidos(p)
        pagina.fill("#txtTelefonoCitado", self.movil)
        pagina.fill("#emailUNO", self.contacto.email)
        pagina.fill("#emailDOS", self.contacto.email)
        self.cliente.pausa()
        self._navegar(pagina, lambda: pagina.click("#btnSiguiente"), "acOfertarCita")

    def _paso3(self, pagina: Page, r: ResultadoReserva) -> None:
        """acOfertarCita: el primer hueco. NO VERIFICADO."""
        p = self._actual(pagina, "acOfertarCita", 3)
        radios = sorted(
            (int(m.group(1)), id_)
            for id_ in p.elementos
            if (m := PATRON_RADIO_CITA.match(id_)) and p.elementos[id_].get("type", "").lower() == "radio"
        )
        if not radios:
            raise _Parada("acOfertarCita sin huecos rdbCita*")
        self._exigir(p, "btnSiguiente")
        self._sin_campos_desconocidos(p)
        primero = radios[0][1]
        r.hueco, r.fecha, r.hora = self._hueco(p)
        pagina.check(f"#{primero}")
        self.cliente.pausa()
        self._navegar(pagina, lambda: pagina.click("#btnSiguiente"), "acVerificarCita")

    def _paso4(self, pagina: Page, r: ResultadoReserva) -> None:
        """acVerificarCita: conformidad y «Confirmar». NO VERIFICADO.

        Desde el clic en «Confirmar», lo que llega es el justificante: no se ofusca y va a
        citas/. Si no se reconoce, SIN_CONFIRMACION (la cita puede existir)."""
        p = self._actual(pagina, "acVerificarCita", 4)
        self._exigir(p, "chkTotal", "btnConfirmar")
        self._sin_campos_desconocidos(p)
        pagina.check("#chkTotal")
        if "enviarCorreo" in p.elementos:
            pagina.check("#enviarCorreo")
        self.cliente.pausa()
        self._tiempo()
        r.confirmada = True
        log.warning("reserva: confirmando la cita")
        self._navegar(pagina, lambda: pagina.click("#btnConfirmar"), "acGrabarCita", final=True)

    def _paso5(self, pagina: Page, r: ResultadoReserva) -> None:
        """acGrabarCita: justificante. NO VERIFICADO: solo se guarda y se extrae lo que se pueda."""
        html = pagina.content()
        r.justificante = self._guardar_justificante(pagina, html)
        p = analizar(html)
        texto = p.texto
        if urls.pagina(pagina.url, reserva=True) != "acGrabarCita" or not (
            "Paso 5 de 5" in texto or PATRON_CONFIRMADA.search(texto)
        ):
            raise _Parada("página final no reconocida", pagina=urls.resumen(pagina.url))
        self.paso = "acGrabarCita"
        m = PATRON_LOCALIZADOR.search(texto)
        r.localizador = m.group(1) if m else None
        if r.fecha is None:
            _, r.fecha, r.hora = self._hueco(p)
        r.estado = RESERVADA
        log.warning("reserva: cita RESERVADA (localizador %s)", "visto" if r.localizador else "no reconocido")

    # -- auxiliares --------------------------------------------------------------
    def _actual(self, pagina: Page, esperada: str, numero: int) -> Pagina:
        """La página en la que estamos, comprobada: URL, estado y «Paso N de 5»."""
        self._tiempo()
        if self.cliente.detenido:
            raise _Parada("navegación fuera de la lista cerrada", esperada=esperada)
        p = self._contenido(pagina)
        if p is None:
            raise _Parada("sin contenido", esperada=esperada)
        self._guardar(esperada, pagina)
        actual = urls.pagina(pagina.url, reserva=True)
        if actual != esperada:
            raise _Parada("página inesperada", esperada=esperada, url=urls.resumen(pagina.url))
        c = cl.clasificar(p, esperada)
        if c.estado in (cl.WAF_RECHAZO, cl.CAPTCHA, cl.SESION_CADUCADA, cl.ERROR_ICP):
            raise _Parada(f"{c.estado} en la reserva", estado=c.estado, mensaje=self._limpio(c.mensaje or ""))
        if p.captcha_visible:
            raise _Parada("CAPTCHA en la reserva", estado=cl.CAPTCHA)
        if f"Paso {numero} de 5" not in p.texto:
            raise _Parada(f"sin «Paso {numero} de 5»", esperada=esperada)
        errores = [m for m in p.mensajes if PATRON_MENSAJE_PARADA.search(m)]
        if numero > 1 and errores:
            raise _Parada("mensaje en la página", mensajes=[self._limpio(m)[:300] for m in errores])
        self.paso = esperada
        log.info("reserva: paso %d (%s)", numero, esperada)
        return p

    def _exigir(self, p: Pagina, *ids: str) -> None:
        faltan = [i for i in ids if i not in p.elementos]
        if faltan:
            raise _Parada("faltan elementos esperados", faltan=faltan)

    def _sin_campos_desconocidos(self, p: Pagina) -> None:
        """Un campo de texto que no sabemos rellenar (p. ej. código por SMS): parar."""
        desconocidos = [
            id_
            for id_, a in p.elementos.items()
            if a.get("_tag") == "input"
            and a.get("type", "").lower() in TIPOS_TEXTO
            and id_ not in CAMPOS_CONOCIDOS
            and "disabled" not in a
            and "readonly" not in a
        ]
        if desconocidos:
            raise _Parada("campo de texto desconocido (¿código por SMS?)", campos=desconocidos)

    def _hueco(self, p: Pagina) -> tuple[str | None, date | None, hora_t | None]:
        """Primera fecha y hora del texto de la página (NO VERIFICADO)."""
        mf, mh = PATRON_FECHA.search(p.texto), PATRON_HORA.search(p.texto)
        fecha = hora = None
        if mf:
            try:
                fecha = date(int(mf.group(3)), int(mf.group(2)), int(mf.group(1)))
            except ValueError:
                fecha = None
        if mh:
            hora = hora_t(int(mh.group(1)), int(mh.group(2)))
        texto = " ".join(x.group(0) for x in (mf, mh) if x) or None
        return texto, fecha, hora

    def _tiempo(self) -> None:
        if self.reloj() >= self.limite:
            raise _Parada("tiempo máximo de la reserva agotado", max_s=self.max_s)

    def _navegar(self, pagina: Page, accion: Callable[[], None], esperada: str, final: bool = False) -> None:
        try:
            with pagina.expect_navigation(wait_until="load", timeout=TIEMPO_NAVEGACION_MS):
                accion()
        except ErrorPlaywright as exc:
            if self.cliente.detenido:
                raise _Parada("navegación fuera de la lista cerrada", esperada=esperada) from None
            if final:
                # La cita puede haberse grabado: se guarda lo que haya como justificante.
                self._guardar_justificante(pagina, self._html(pagina) or "")
            primera = (exc.message or "").strip().splitlines()[:1]
            raise _Parada(
                "la página no avanzó", esperada=esperada,
                mensaje_error=self._limpio(primera[0][:300]) if primera else None,
            ) from None
        self._esperar_carga(pagina)
        if self.cliente.detenido:
            raise _Parada("navegación fuera de la lista cerrada", esperada=esperada)

    def _esperar_carga(self, pagina: Page) -> None:
        limite = self.reloj() + ESPERA_CARGA_S
        while self.reloj() < limite:
            p = self._contenido(pagina)
            if p is not None and not p.challenge_f5:
                return
            pagina.wait_for_timeout(SONDEO_MS)

    def _html(self, pagina: Page) -> str | None:
        try:
            return pagina.content()
        except ErrorPlaywright:
            return None

    def _contenido(self, pagina: Page) -> Pagina | None:
        html = self._html(pagina)
        return analizar(html) if html is not None else None

    def _sin_contacto(self, texto: str) -> str:
        """Quita el móvil y el correo (el Ofuscador solo conoce NIE y nombre)."""
        texto = re.sub(re.escape(self.contacto.email), EMAIL_FICTICIO, texto, flags=re.IGNORECASE)
        if self.movil:
            texto = re.sub(r"(?<!\d)" + r"[\s.\-]?".join(self.movil) + r"(?!\d)", MOVIL_FICTICIO, texto)
        return texto

    def _comprobar_contacto(self, texto: str) -> None:
        if self.contacto.email.lower() in texto.lower() or (self.movil and self.movil in re.sub(r"\D", "", texto)):
            raise ValueError("queda el móvil o el correo del titular tras ofuscar")

    def _limpio(self, texto: str) -> str:
        limpio = self.ofuscador.texto(self._sin_contacto(texto))
        self.ofuscador.comprobar(limpio)
        self._comprobar_contacto(limpio)
        return limpio

    def _guardar(self, paso: str, pagina: Page) -> None:
        html = self._html(pagina)
        if html is None:
            return
        limpio = self.ofuscador.html(self._sin_contacto(html))
        self.ofuscador.comprobar(limpio)
        self._comprobar_contacto(limpio)
        self.html[paso] = limpio

    def _guardar_justificante(self, pagina: Page, html: str) -> str:
        """HTML y PNG sin ofuscar en citas/<sello>-<búsqueda>/ (0700/0600)."""
        self.dir_citas.mkdir(parents=True, exist_ok=True)
        _permisos_privados(self.dir_citas, directorio=True)
        sello = datetime.now(UTC)
        destino = self.dir_citas / f"{sello:%Y%m%d-%H%M%S}-{self.nombre}"
        destino.mkdir(exist_ok=True)
        _permisos_privados(destino, directorio=True)
        fichero = destino / "justificante.html"
        fichero.write_text(html, encoding="utf-8")
        _permisos_privados(fichero, directorio=False)
        png = destino / "justificante.png"
        try:
            pagina.screenshot(path=str(png), full_page=True)
            _permisos_privados(png, directorio=False)
        except ErrorPlaywright:
            log.warning("reserva: no se pudo capturar el PNG del justificante")
        log.warning("reserva: justificante guardado en %s", destino)
        return str(destino)

    def _dialogo(self, dialogo: Any) -> None:
        """Acepta los confirm()/alert() de la página durante la reserva."""
        try:
            mensaje = self._limpio(dialogo.message or "")[:200]
        except Exception:  # noqa: BLE001
            mensaje = "(no se pudo leer)"
        self.dialogos.append(f"{dialogo.type}: {mensaje}")
        log.info("reserva: diálogo %s aceptado: %s", dialogo.type, mensaje)
        dialogo.accept()


def reservar(
    cliente: ClienteICP,
    contacto: Contacto,
    ofuscador: Ofuscador,
    dir_citas: Path,
    oficina: str | None,
    *,
    nombre: str,
    max_s: float,
    **opciones: Any,
) -> ResultadoReserva:
    return Reserva(cliente, contacto, ofuscador, dir_citas, nombre=nombre, max_s=max_s, **opciones).ejecutar(oficina)
