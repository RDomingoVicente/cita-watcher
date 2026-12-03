"""Reserva automática ante HAY_CITA (decisión del usuario, 25/11/2026).

Sigue en la misma pestaña en la que la consulta encontró hueco (acCitar, «Paso 1 de 5»)
y recorre los pasos de la reserva hasta la página final, cogiendo **el primer hueco**.

Verificación contra ICP real:

- Paso 1 (acCitar con cita → acVerFormulario): **verificado** (fixtures 06c y 06d):
  `select#idSede` con las oficinas y `#btnSiguiente`, cuyo `enviar()` manda el
  formulario a acVerFormulario.
- Paso 2 (acVerFormulario): **verificado** contra ICP real el 25/11/2026 (HAY_CITA en
  Badajoz): `#txtTelefonoCitado`, `#emailUNO` (name txtMailCitado), `#emailDOS` →
  `#btnSiguiente` (`enviar()`) → acOfertarCita.
- Paso 3 (acOfertarCita): **página verificada** el 25/11/2026: radios `#cita1..3`
  (name `rdbCita`), «CITA 1 Día : dd/mm/aaaa Hora : HH:MM», `#fechaSeleccionada`,
  `#txtHora` y un **CAPTCHA de imagen** (`#captcha`, name txtCaptcha). «Siguiente»
  (`envia()`) abre un diálogo jQuery («VAS A RESERVAR LA CITA SELECCIONADA», Sí/No) y
  «Sí» envía el formulario a acVerificarCita.
  **Relevo** (decisión del usuario, 27/11/2026): el watcher marca el primer hueco, pone
  el cursor en el CAPTCHA, avisa (ntfy, botón a noVNC) y espera a que la persona lo
  escriba. Cuando `#captcha` tiene al menos `reserva.captcha_min_caracteres` y no cambia
  durante `reserva.captcha_quieto_s`, pulsa él «Siguiente» y el «Sí» del diálogo jQuery
  (`.jconfirm-buttons button`, visto en la cita real del 27/11/2026, en la que quedó
  fuera de la pantalla de noVNC). La persona también puede pulsarlos. El CAPTCHA nunca lo
  escribe ni lo resuelve el watcher (CLAUDE.md). ICP da 5 minutos («DISPONES DE 5
  MINUTOS…», 27/11/2026): `reserva.espera_persona_s` = 300; no cuenta para
  `reserva.max_s`.
- Pasos 4 y 5: **verificados** en la primera reserva completa (27/11/2026, Badajoz):
    4. acVerificarCita: casillas `#chkTotal` y `#enviarCorreo` → `#btnConfirmar`
       (`envia()` envía a acGrabarCita, sin diálogo). Fixture 09.
    5. acGrabarCita: justificante con el localizador (reconocido).
  Si no cuadran, se para y la persona termina en noVNC.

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
SONDEO_RELEVO_MS = 1000  # lectura de la página (sin red) mientras espera a la persona
ESPERA_PERSONA_S = 300.0  # por defecto; el valor real sale de reserva.espera_persona_s
CAPTCHA_QUIETO_S = 3.0  # por defecto; reserva.captcha_quieto_s
CAPTCHA_MIN_CARACTERES = 4  # por defecto; reserva.captcha_min_caracteres
ESPERA_DIALOGO_MS = 5_000  # aparición del diálogo jQuery tras «Siguiente»
# Botón «Sí» del diálogo de jquery-confirm 3.3.4 (button.btn dentro de .jconfirm-buttons).
SELECTOR_BOTONES_DIALOGO = ".jconfirm-buttons button"
# Barra de cookies de ICP (cookielawinfo.js): fija abajo, puede tapar el hueco o
# «Siguiente». «Acepto» hace preventDefault y guarda una cookie: no navega.
SELECTOR_ACEPTO_COOKIES = "#cookie_action_close_header"
# Parada porque nadie escribió el CAPTCHA en reserva.espera_persona_s: ICP ya ha soltado el
# hueco (sus 5 min). recorrido.py cierra la sesión y sigue vigilando (27/11/2026).
MOTIVO_SIN_CAPTCHA = "nadie pasó el CAPTCHA a tiempo"
# Zona del CAPTCHA (imagen y campo) en la pantalla: centra la imagen en la página y
# devuelve su rectángulo, unido al del campo, en px de pantalla. Solo lee posiciones:
# no toca el campo ni la imagen. El marco de la ventana se reparte como en Firefox
# (bordes iguales a los lados y abajo; el resto, arriba).
JS_ZONA_CAPTCHA = """() => {
  const img = document.querySelector('img[alt="captcha"]');
  if (!img) return null;
  img.scrollIntoView({block: 'center', inline: 'center'});
  const cajas = [img, document.querySelector('#captcha')].filter(Boolean).map(e => e.getBoundingClientRect());
  const izq = Math.min(...cajas.map(c => c.left)), arr = Math.min(...cajas.map(c => c.top));
  const der = Math.max(...cajas.map(c => c.right)), aba = Math.max(...cajas.map(c => c.bottom));
  const margen = 12;
  if (Number.isFinite(window.mozInnerScreenX) && Number.isFinite(window.mozInnerScreenY)) {
    // Firefox: posición del área de la página en la pantalla, en px CSS; × escala = px de
    // Xvfb. La huella sortea la escala (1 o 1,25) y falsea screenX/Y y el marco de la ventana.
    const escala = window.devicePixelRatio || 1;
    return {
      x: Math.max(0, Math.round((window.mozInnerScreenX + izq) * escala - margen)),
      y: Math.max(0, Math.round((window.mozInnerScreenY + arr) * escala - margen)),
      ancho: Math.round((der - izq) * escala + 2 * margen),
      alto: Math.round((aba - arr) * escala + 2 * margen),
    };
  }
  const lado = Math.max(0, (window.outerWidth - window.innerWidth) / 2);
  const techo = Math.max(0, window.outerHeight - window.innerHeight - lado);
  return {
    x: Math.round(window.screenX + lado + izq - margen),
    y: Math.round(window.screenY + techo + arr - margen),
    ancho: Math.round(der - izq + 2 * margen),
    alto: Math.round(aba - arr + 2 * margen),
  };
}"""
JS_DOCUMENTO = "() => performance.timeOrigin"  # cambia con cada página nueva (solo lectura)
JS_ESTADO_CARGA = "() => document.readyState"
PATRON_SI = re.compile(r"^\s*S[ií]\s*$")

RESERVADA = "RESERVADA"  # se llegó a la página final y se reconoce el justificante
PARADA = "PARADA"  # se paró antes de confirmar: la sesión queda para la persona
SIN_CONFIRMACION = "SIN_CONFIRMACION"  # se pulsó «Confirmar» y la página final no se reconoce

MOVIL_FICTICIO = "600000000"
EMAIL_FICTICIO = "prueba@example.invalid"

# Campos que el watcher sabe rellenar o que ICP pone en todas las páginas. Cualquier otro
# campo de texto visible (p. ej. un código por SMS) para la reserva.
# Paso 3: `fechaSeleccionada` (buscar otras horas) y `captcha` se dejan como están: el
# CAPTCHA lo escribe la persona.
CAMPOS_CONOCIDOS = {"txtTelefonoCitado", "emailUNO", "emailDOS", "fechaSeleccionada", "captcha"}
TIPOS_TEXTO = {"text", "tel", "email", "number", "password", ""}

PATRON_RADIO_CITA = re.compile(r"^cita(\d+)$")  # name="rdbCita" (verificado 25/11/2026)
NOMBRE_RADIO_CITA = "rdbCita"
# «CITA 1 Día : 08/01/2027 Hora : 11:45» (verificado 25/11/2026).
PATRON_HUECO = re.compile(
    r"CITA\s*(\d+)\s*D[ií]a\s*:\s*(\d{2})/(\d{2})/(\d{4})\s*Hora\s*:\s*([01]\d|2[0-3]):([0-5]\d)",
    re.IGNORECASE,
)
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
    relevo: bool = False  # se esperó a la persona en el paso 3 (CAPTCHA)
    envios_paso3: int = 0  # veces que el watcher pulsó «Siguiente» + «Sí» tras el CAPTCHA
    captchas_rechazados: int = 0  # veces que ICP volvió a pintar el paso 3 (CAPTCHA erróneo)
    espera_persona_s: float | None = None  # cuánto tardó (o hasta cuándo se esperó)
    # Posición del CAPTCHA en la pantalla de Xvfb (x, y, ancho, alto, en px): para que la
    # página del móvil (herramientas/novnc-captcha.html) amplíe esa zona. Solo números.
    zona_captcha: dict[str, int] | None = None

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
        espera_persona_s: float = ESPERA_PERSONA_S,
        captcha_quieto_s: float = CAPTCHA_QUIETO_S,
        captcha_min_caracteres: int = CAPTCHA_MIN_CARACTERES,
        avisar: Callable[[ResultadoReserva], None] | None = None,
        al_sondear: Callable[[Page], None] | None = None,
        reloj: Callable[[], float] = time.monotonic,
    ) -> None:
        """`avisar`: se llama al empezar a esperar a la persona (paso 3), con el resultado
        parcial (hueco, oficina, zona), y otra vez cada vez que ICP rechaza el CAPTCHA
        (`captchas_rechazados` > 0, zona medida de nuevo). `al_sondear`: solo para tests (simula a la
        persona en cada lectura de la página durante la espera)."""
        self.cliente = cliente
        self.contacto = contacto
        self.movil = movil_icp(contacto.movil)
        self.ofuscador = ofuscador
        self.dir_citas = dir_citas
        self.nombre = nombre  # de la búsqueda (para el directorio del justificante)
        self.max_s = max_s
        self.espera_persona_s = espera_persona_s
        self.captcha_quieto_s = captcha_quieto_s
        self.captcha_min_caracteres = captcha_min_caracteres
        self.avisar = avisar
        self.al_sondear = al_sondear
        self.reloj = reloj
        self.html: dict[str, str] = {}
        self.paso: str | None = None  # última página comprobada y completada
        self.en_pagina: str | None = None  # página que se estaba comprobando o esperando
        self.radio_hueco: str | None = None  # id del radio del primer hueco (paso 3)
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
            log.warning("reserva %s en %s: %s", r.estado, self.en_pagina or self.paso, p.motivo)
        except ErrorPlaywright as exc:
            primera = (exc.message or "").strip().splitlines()[:1]
            r.motivo = "error del navegador"
            r.detalle["mensaje_error"] = self._limpio(primera[0][:300]) if primera else None
            if r.confirmada:
                r.estado = SIN_CONFIRMACION
            log.warning("reserva %s en %s: %s", r.estado, self.en_pagina or self.paso, r.motivo)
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
        if r.estado != RESERVADA and self.en_pagina and self.en_pagina != self.paso:
            r.detalle["parada_en"] = self.en_pagina
        r.html = dict(self.html)
        r.fin = datetime.now(UTC)
        log.info("reserva: %s en %s (%.1f s)", r.estado, r.paso, r.duracion_s)
        return r

    # -- pasos -----------------------------------------------------------------
    def _paso1(self, pagina: Page, oficina: str | None, r: ResultadoReserva) -> None:
        """acCitar con cita → acVerFormulario. VERIFICADO (06c, 06d)."""
        p = self._actual(pagina, "acCitar", 1)
        self._aceptar_cookies(pagina)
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
        self._aceptar_cookies(pagina)
        self._exigir(p, "txtTelefonoCitado", "emailUNO", "emailDOS", "btnSiguiente")
        self._sin_campos_desconocidos(p)
        pagina.fill("#txtTelefonoCitado", self.movil)
        pagina.fill("#emailUNO", self.contacto.email)
        pagina.fill("#emailDOS", self.contacto.email)
        self.cliente.pausa()
        self._navegar(pagina, lambda: pagina.click("#btnSiguiente"), "acOfertarCita")

    def _paso3(self, pagina: Page, r: ResultadoReserva) -> None:
        """acOfertarCita: marca el primer hueco y espera a la persona (CAPTCHA).

        Página verificada el 25/11/2026. El watcher no pulsa «Siguiente» ni el «Sí» del
        diálogo jQuery: lo hace la persona tras escribir el CAPTCHA."""
        p = self._actual(pagina, "acOfertarCita", 3, captcha_permitido=True)
        radios = sorted(
            (int(m.group(1)), id_)
            for id_, a in p.elementos.items()
            if (m := PATRON_RADIO_CITA.match(id_))
            and a.get("type", "").lower() == "radio"
            and a.get("name") == NOMBRE_RADIO_CITA
        )
        if not radios:
            raise _Parada("acOfertarCita sin huecos (radios rdbCita)")
        self._exigir(p, "btnSiguiente")
        self._sin_campos_desconocidos(p)
        primero = radios[0][1]
        self.radio_hueco = primero
        r.hueco, r.fecha, r.hora = self._hueco(p, radios[0][0])
        self._aceptar_cookies(pagina)
        pagina.check(f"#{primero}")
        if "captcha" in p.elementos:
            pagina.focus("#captcha")
        r.zona_captcha = self._zona_captcha(pagina)
        self._relevo(pagina, r)

    def _relevo(self, pagina: Page, r: ResultadoReserva) -> None:
        """Espera a que la persona escriba el CAPTCHA (noVNC). Lee la página cada segundo
        (sin recargas ni red) mientras sea el «Paso 3 de 5»; si el CAPTCHA está escrito y
        quieto, pulsa «Siguiente» y «Sí» (una vez por valor escrito). Si ICP vuelve a
        pintar el paso 3 (CAPTCHA erróneo: documento nuevo, campo vacío), se vuelve a poner
        el foco en el campo, se mide otra vez la zona, se avisa y se espera otra vez, dentro
        del mismo plazo. En cuanto la página deja de ser el paso 3, sigue; el paso 4
        comprueba lo que llegue."""
        r.relevo = True
        self.en_pagina = "acOfertarCita (esperando a la persona)"
        log.warning(
            "reserva: hueco %s marcado; esperando a la persona (CAPTCHA) hasta %.0f s",
            r.hueco or "?", self.espera_persona_s,
        )
        self._avisar_persona(r)
        documento = self._documento(pagina)
        inicio = self.reloj()
        limite = inicio + self.espera_persona_s
        visto: str | None = None  # último valor leído de #captcha
        visto_desde = inicio
        enviado: str | None = None  # valor con el que ya se pulsó «Siguiente»
        try:
            while True:
                if self.al_sondear is not None:
                    self.al_sondear(pagina)
                if self.cliente.detenido:
                    raise _Parada("navegación fuera de la lista cerrada", esperada="acVerificarCita")
                actual = urls.pagina(pagina.url, reserva=True)
                if actual not in ("acOfertarCita", "acVerificarCita"):
                    raise _Parada("página inesperada durante la espera", url=urls.resumen(pagina.url))
                # None mientras navega o mientras el documento nuevo se está cargando: al
                # navegar, Firefox empieza con un documento vacío que se va rellenando, y
                # leerlo entonces daría el paso 3 por pasado sin serlo.
                p = self._contenido_estable(pagina)
                if p is not None and not p.challenge_f5 and "Paso 3 de 5" not in p.texto:
                    break
                if p is not None and "Paso 3 de 5" in p.texto:
                    nuevo = self._documento(pagina)
                    if nuevo is not None and documento is not None and nuevo != documento:
                        documento = nuevo
                        self._captcha_rechazado(pagina, r)
                    elif documento is None:
                        documento = nuevo
                    valor = self._valor_captcha(pagina)
                    if valor == "":
                        enviado = None  # página repintada (CAPTCHA erróneo): el siguiente valor vale
                    if valor != visto:
                        visto, visto_desde = valor, self.reloj()
                    elif (
                        valor
                        and valor != enviado
                        and len(valor.strip()) >= self.captcha_min_caracteres
                        and self.reloj() - visto_desde >= self.captcha_quieto_s
                    ):
                        enviado = valor
                        self._enviar_paso3(pagina, r)
                if self.reloj() >= limite:
                    raise _Parada(MOTIVO_SIN_CAPTCHA, espera_persona_s=self.espera_persona_s)
                pagina.wait_for_timeout(SONDEO_RELEVO_MS)
        finally:
            r.espera_persona_s = round(self.reloj() - inicio, 1)
            self.limite += self.reloj() - inicio  # la espera no cuenta para reserva.max_s
        log.warning("reserva: la persona pasó el paso 3 en %.0f s", r.espera_persona_s)
        self._esperar_carga(pagina)

    def _avisar_persona(self, r: ResultadoReserva) -> None:
        if self.avisar is None:
            return
        try:
            self.avisar(r)
        except Exception as exc:  # noqa: BLE001 (el aviso no puede parar la reserva)
            log.error("reserva: el aviso a la persona falló (%s)", type(exc).__name__)

    def _contenido_estable(self, pagina: Page) -> Pagina | None:
        """El contenido, solo si el mismo documento estaba cargado antes y después de leerlo.

        Carrera vista en el CI (29/11/2026): `_cargada` respondía el documento viejo del paso
        3 (completo), ICP pintaba el paso 4 justo entonces y `_contenido` leía el nuevo a
        medio cargar, sin «Paso 3 de 5» ni «Paso 4 de 5»: la reserva paraba con el CAPTCHA
        ya escrito. Si el documento cambia entre medias, la lectura se descarta y se vuelve
        a mirar en el siguiente sondeo. NO VERIFICADO contra ICP real (sí con fixtures)."""
        antes = self._documento(pagina)
        if antes is None or not self._cargada(pagina):
            return None
        p = self._contenido(pagina)
        if p is None or self._documento(pagina) != antes or not self._cargada(pagina):
            return None
        return p

    def _cargada(self, pagina: Page) -> bool:
        """El documento ya está analizado (readyState distinto de «loading»)."""
        try:
            return pagina.evaluate(JS_ESTADO_CARGA) in ("interactive", "complete")
        except ErrorPlaywright:
            return False

    def _documento(self, pagina: Page) -> float | None:
        """Identidad del documento cargado (performance.timeOrigin); None mientras navega."""
        try:
            valor = pagina.evaluate(JS_DOCUMENTO)
        except ErrorPlaywright:
            return None
        return float(valor) if isinstance(valor, int | float) else None

    def _captcha_rechazado(self, pagina: Page, r: ResultadoReserva) -> None:
        """ICP volvió a pintar el paso 3 (CAPTCHA erróneo): CAPTCHA nuevo. Foco en el campo
        (sin escribir), zona medida de nuevo (la página vuelve arriba) y aviso."""
        r.captchas_rechazados += 1
        log.warning("reserva: CAPTCHA rechazado por ICP (%d); paso 3 con CAPTCHA nuevo", r.captchas_rechazados)
        try:
            pagina.focus("#captcha", timeout=1_000)
        except ErrorPlaywright:
            log.info("reserva: no se pudo poner el foco en el CAPTCHA nuevo")
        r.zona_captcha = self._zona_captcha(pagina)
        self._avisar_persona(r)

    def _aceptar_cookies(self, pagina: Page) -> None:
        """«Acepto» en la barra de cookies si está visible (no navega). Si falla, se sigue:
        la comprobación de cada clic dirá si algo queda tapado."""
        try:
            boton = pagina.locator(SELECTOR_ACEPTO_COOKIES)
            if boton.count() and boton.first.is_visible():
                boton.first.click(timeout=3_000)
                log.info("reserva: barra de cookies aceptada")
        except ErrorPlaywright:
            log.info("reserva: no se pudo cerrar la barra de cookies")

    def _zona_captcha(self, pagina: Page) -> dict[str, int] | None:
        """Dónde queda el CAPTCHA en la pantalla (JS_ZONA_CAPTCHA). Si no se puede medir,
        None y se sigue: la página del móvil ampliará el centro."""
        try:
            zona = pagina.evaluate(JS_ZONA_CAPTCHA)
        except ErrorPlaywright:
            log.info("reserva: no se pudo medir la zona del CAPTCHA")
            return None
        claves = ("x", "y", "ancho", "alto")
        if not isinstance(zona, dict) or not all(isinstance(zona.get(k), int | float) for k in claves):
            log.info("reserva: zona del CAPTCHA no reconocida")
            return None
        zona = {k: int(zona[k]) for k in claves}
        if zona["ancho"] <= 0 or zona["alto"] <= 0:
            return None
        log.info("reserva: zona del CAPTCHA %s", zona)
        return zona

    def _valor_captcha(self, pagina: Page) -> str | None:
        """Lo escrito en #captcha (solo lectura; None si no se puede leer, p. ej. navegando)."""
        try:
            return pagina.input_value("#captcha", timeout=1_000)
        except ErrorPlaywright:
            return None

    def _enviar_paso3(self, pagina: Page, r: ResultadoReserva) -> None:
        """«Siguiente» y el «Sí» del diálogo jQuery, con el CAPTCHA que escribió la persona.
        Si el diálogo ya está abierto (la persona pulsó «Siguiente»), solo el «Sí». Si algo
        falla no se reintenta con el mismo valor: la persona puede pulsarlos."""
        r.envios_paso3 += 1
        log.warning("reserva: CAPTCHA escrito; pulsando «Siguiente» y «Sí» (envío %d)", r.envios_paso3)
        try:
            si = pagina.locator(SELECTOR_BOTONES_DIALOGO).filter(has_text=PATRON_SI)
            if si.first.is_visible():
                # La persona ya pulsó «Siguiente» por noVNC y el diálogo tapa el botón: solo
                # falta el «Sí» (03/12/2026, cita real en el NAS: el watcher se rendía).
                log.warning("reserva: el diálogo ya está abierto (lo abrió la persona); pulsando «Sí»")
            else:
                # Tras un CAPTCHA erróneo ICP repinta el paso 3 sin hueco marcado (envia()
                # pediría elegir una cita en vez de abrir el diálogo): se vuelve a marcar el primero.
                if self.radio_hueco and not pagina.is_checked(f"#{self.radio_hueco}", timeout=1_000):
                    pagina.check(f"#{self.radio_hueco}", timeout=ESPERA_DIALOGO_MS)
                pagina.click("#btnSiguiente", timeout=ESPERA_DIALOGO_MS)
                si.first.wait_for(state="visible", timeout=ESPERA_DIALOGO_MS)
            # Sin esperar a la navegación: la espera la hace el bucle de _relevo, que ve
            # llegar el paso 4 (con ICP lento, esperar aquí daría un error falso).
            si.first.click(timeout=ESPERA_DIALOGO_MS, no_wait_after=True)
        except ErrorPlaywright as exc:
            primera = (exc.message or "").strip().splitlines()[:1]
            log.warning(
                "reserva: no se pudo pulsar «Siguiente»/«Sí» (%s); la persona puede hacerlo",
                self._limpio(primera[0][:200]) if primera else "sin detalle",
            )

    def _paso4(self, pagina: Page, r: ResultadoReserva) -> None:
        """acVerificarCita: conformidad y «Confirmar». NO VERIFICADO.

        Desde el clic en «Confirmar», lo que llega es el justificante: no se ofusca y va a
        citas/. Si no se reconoce, SIN_CONFIRMACION (la cita puede existir)."""
        p = self._actual(pagina, "acVerificarCita", 4)
        self._aceptar_cookies(pagina)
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
    def _actual(self, pagina: Page, esperada: str, numero: int, captcha_permitido: bool = False) -> Pagina:
        """La página en la que estamos, comprobada: URL, estado y «Paso N de 5».

        `captcha_permitido`: solo en el paso 3, donde el CAPTCHA es parte de la página
        (lo escribe la persona)."""
        self.en_pagina = esperada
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
        paradas = {cl.WAF_RECHAZO, cl.SESION_CADUCADA, cl.ERROR_ICP} | (set() if captcha_permitido else {cl.CAPTCHA})
        if c.estado in paradas:
            raise _Parada(f"{c.estado} en la reserva", estado=c.estado, mensaje=self._limpio(c.mensaje or ""))
        if p.captcha_visible and not captcha_permitido:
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

    def _hueco(self, p: Pagina, numero: int | None = None) -> tuple[str | None, date | None, hora_t | None]:
        """Fecha y hora del hueco `numero` («CITA N Día : … Hora : …», verificado el
        25/11/2026); si no aparece, la primera fecha y hora del texto (NO VERIFICADO)."""
        for m in PATRON_HUECO.finditer(p.texto):
            if numero is None or int(m.group(1)) == numero:
                try:
                    fecha = date(int(m.group(4)), int(m.group(3)), int(m.group(2)))
                except ValueError:
                    break
                hora = hora_t(int(m.group(5)), int(m.group(6)))
                return f"{m.group(2)}/{m.group(3)}/{m.group(4)} {m.group(5)}:{m.group(6)}", fecha, hora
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
        """Hasta que el documento esté analizado (no «loading») y no sea el challenge de F5.
        Antes bastaba con cualquier contenido, y una página a medio cargar se daba por
        buena (29/11/2026, ver `_contenido_estable`)."""
        limite = self.reloj() + ESPERA_CARGA_S
        while self.reloj() < limite:
            p = self._contenido_estable(pagina)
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
