"""Un recorrido por ICP, de index.html hasta `hasta` (por defecto acCitar).

Reglas (CLAUDE.md y E1.4):

- Una pestaña nueva en index.html por sesión (el cliente la abre). `repetir` hace otra
  consulta en la misma pestaña: desde acCitar (sin cita) pulsa «Aceptar» (POST
  index.html, verificado el 24/11 y el 01/12/2026) y vuelve a recorrer desde index. En la
  variante de acCitar sin «Aceptar», solo con `volver_por_index` (parámetro
  sesion.repetir_sin_aceptar, 0012): carga index.html en la misma pestaña, con las mismas
  cookies de F5 (v0.3.5, NO VERIFICADO contra ICP real). Nunca hacia atrás ni recargar.
- Antes de cada acción se comprueba la página: la identifica el clasificador y se
  verifica lo esperado (provincia, oficina, grupo, trámite, nacionalidad). Si algo no
  cuadra: se clasifica y se para. **Sin reintentos** ni caminos alternativos.
- Desplegables por código y verificando el texto visible. La oficina no se toca (viene
  seleccionada; cambiarla envía el formulario a un destino no verificado).
- Ningún dato personal se envía antes de acEntrada; con hasta="acInfo" o "acEntrada"
  (reconocimiento, fase 2e-2: se carga el formulario y no se escribe ni envía nada) no se
  envía ninguno. El NIE y el nombre se escriben en mayúsculas (fill() no dispara el keyup con
  el que la página los convierte).
- El challenge de F5 (primera carga de index en una sesión nueva) se resuelve solo; si
  sigue presente tras `espera_challenge_s` (parámetro icp.espera_challenge_s, 0010; la
  constante ESPERA_CHALLENGE_S es solo el valor por defecto), WAF_RECHAZO con
  detalle.tipo = 'challenge_f5'. Lo que tarda va en detalle.challenge_f5_s (30/11/2026).
- detalle.tiempos (v0.3.2, para el challenge en el NAS): `index_s` (pestaña nueva y carga
  de index.html), `challenge_s` y `challenge_paginas` (documentos de challenge cargados: el normal
  son 1 o 2, el clásico y el cargador; muchos más, F5 lo repite). La sesión añade `navegador_s` y `carga_1m`.
- Todo lo que devuelve (mensaje, ofertas, HTML) sale ofuscado y comprobado.
- Prefijos (`prefijos`): por defecto, urls.PREFIJOS_VIGILANCIA (solo /icpplus/, el
  verificado). Una provincia de otra aplicación (Madrid, Barcelona) para en index.html sin
  tocar su citar, salvo que quien llama pase otros (el crawler del catálogo, 2e-2).
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import Any

try:
    from invisible_playwright._pw.sync_api import Error as ErrorPlaywright
    from invisible_playwright._pw.sync_api import Page
except ImportError:
    from playwright.sync_api import Error as ErrorPlaywright  # type: ignore[assignment]
    from playwright.sync_api import Page  # type: ignore[assignment]

from cita_watcher.icp import clasificador as cl
from cita_watcher.icp import cookies
from cita_watcher.icp import urls
from cita_watcher.icp.cliente import ClienteICP
from cita_watcher.icp.ofuscar import Ofuscador
from cita_watcher.icp.pagina import Pagina, analizar
from cita_watcher.perfiles import OFICINA_PRESELECCIONADA, Perfil

log = logging.getLogger(__name__)

ESPERA_CHALLENGE_S = 15.0
TIEMPO_NAVEGACION_MS = 45_000
SONDEO_MS = 250
PASOS_SIN_DATOS = ("index.html", "citar", "acInfo")
# acEntrada (reconocimiento en Burgos, 08/12/2026): opción del documento según el perfil
# (en asignación de NIE viene marcado D.N.I.) y campos que solo piden algunos trámites.
OPCION_DOCUMENTO = {"nie": ("rdbTipoDocNie", "N.I.E."), "pasaporte": ("rdbTipoDocPas", "PASAPORTE")}
CAMPOS_OPCIONALES = (("anno_nacimiento", "txtAnnoCitado", "año de nacimiento"),
                     ("caducidad_tarjeta", "txtFecha", "caducidad de la tarjeta"))


@dataclass(frozen=True, repr=False)
class DatosEntrada:
    """Lo que se escribe en acEntrada. El repr no lo muestra."""

    nie: str  # número del documento, sea NIE o pasaporte (perfil.documento)
    nombre: str
    codigo_pais: str
    nombre_pais: str
    anno_nacimiento: int | None = None  # 0024: si el perfil lo pide (txtAnnoCitado)
    caducidad_tarjeta: date | None = None  # 0024: regreso (txtFecha, dd/mm/aaaa)

    def __repr__(self) -> str:
        return f"DatosEntrada(nie='***', nombre='***', pais={self.codigo_pais!r})"

    __str__ = __repr__


@dataclass
class Resultado:
    """estado None: se llegó a `hasta` sin clasificar (p. ej. --hasta acInfo)."""

    estado: str | None
    paso_alcanzado: str | None
    inicio: datetime
    fin: datetime
    mensaje: str | None = None
    support_id: str | None = None
    ofertas: list[str] = field(default_factory=list)
    detalle: dict[str, Any] = field(default_factory=dict)
    html: dict[str, str] = field(default_factory=dict)  # paso → HTML ofuscado

    @property
    def duracion_s(self) -> float:
        return (self.fin - self.inicio).total_seconds()


class _Parada(Exception):
    def __init__(self, estado: str, paso: str | None, r: cl.Resultado | None = None, **detalle: Any) -> None:
        super().__init__(estado)
        self.estado, self.paso, self.r, self.detalle = estado, paso, r, detalle


class Recorrido:
    def __init__(
        self,
        cliente: ClienteICP,
        perfil: Perfil,
        datos: DatosEntrada | None,
        hasta: str = "acCitar",
        *,
        espera_challenge_s: float = ESPERA_CHALLENGE_S,
        guardar_html: bool = False,
        volver_por_index: bool = False,
        prefijos: tuple[str, ...] = urls.PREFIJOS_VIGILANCIA,
        reloj: Callable[[], float] = time.monotonic,
    ) -> None:
        if hasta not in urls.PAGINAS:
            raise ValueError(f"hasta debe ser una de {urls.PAGINAS}")
        if datos is None and urls.PAGINAS.index(hasta) > urls.PAGINAS.index("acEntrada"):
            raise ValueError("sin datos del titular solo se puede llegar hasta acEntrada")
        if not prefijos or not set(prefijos) <= set(urls.PREFIJOS_ADMITIDOS):
            raise ValueError("prefijos fuera de la lista cerrada (urls.PREFIJOS_ADMITIDOS)")
        self.cliente, self.perfil, self.datos, self.hasta = cliente, perfil, datos, hasta
        self.espera_challenge_s = espera_challenge_s
        self.guardar_html = guardar_html
        self.volver_por_index = volver_por_index
        self.prefijos = prefijos
        self.vuelta: str | None = None  # repetir: "aceptar" o "index" (detalle.vuelta)
        self.reloj = reloj
        self.ofuscador = Ofuscador.de(datos)
        self.html: dict[str, str] = {}
        self.paso: str | None = None
        self.challenge_visto = False
        self.challenge_s: float | None = None  # lo que tardó (o se esperó) el challenge
        self.challenge_paginas = 0  # documentos de challenge cargados (ver la cabecera)
        self._en_challenge_antes = False
        self.tiempos: dict[str, float | int] = {}
        # SIN_CITA en acCitar: ¿tiene «Aceptar» para repetir en la misma sesión? ICP sirve
        # dos variantes (01/12/2026): la de «no hay citas disponibles» (06b) trae
        # #btnSubmit; la de «sin cl@ve… SÍ TIENEN… MEDIANTE CL@VE» (06) solo «Salir»
        # (goAc_opc_direct, a una página fuera de la lista cerrada). Sin él, no se repite.
        self.repetible: bool | None = None

    # -- API -------------------------------------------------------------------
    def ejecutar(self, repetir: bool = False) -> Resultado:
        """`repetir=True`: otra consulta en la sesión ya abierta (ver `_repetir`)."""
        inicio = datetime.now(UTC)
        try:
            final = self._repetir() if repetir else self._recorrer()
            estado, r, detalle = final.estado, final, dict(final.detalle)
        except _Parada as p:
            estado, r, detalle = p.estado, p.r, dict(p.detalle)
            if r is not None:
                detalle = {**r.detalle, **detalle}
        if self.challenge_visto:
            resuelto = detalle.setdefault("challenge_f5_resuelto", estado != cl.WAF_RECHAZO)
            if self.challenge_s is not None:
                detalle["challenge_f5_s"] = self.challenge_s
                tipo = detalle.get("tipo")
                if resuelto or tipo == "challenge_f5":
                    log.info(
                        "challenge de F5 %s en %.1f s (máximo %.0f s)",
                        "resuelto" if resuelto else "SIN resolver", self.challenge_s, self.espera_challenge_s,
                    )
                else:
                    # F5 contestó con otra cosa durante el challenge (01/12/2026: «SIN
                    # resolver en 1.4 s» era en realidad la página de rechazo).
                    log.info("challenge de F5 cortado a los %.1f s por WAF_RECHAZO (%s)", self.challenge_s, tipo)
        if estado == cl.WAF_RECHAZO:
            tipo = detalle.get("tipo")
            sid = r.support_id if r else None
            if tipo == "rechazo":
                log.warning("F5 rechazó la petición (support ID %s)", sid or "sin support ID")
            elif tipo == "limite_peticiones":
                log.warning("F5: límite de peticiones (support ID %s)", sid or "sin support ID")
            elif tipo == "challenge_f5":
                log.warning("F5 sirvió un challenge que no se resuelve: IP probablemente marcada")
        if self.challenge_visto:
            self.tiempos["challenge_paginas"] = self.challenge_paginas
            if self.challenge_s is not None:
                self.tiempos["challenge_s"] = self.challenge_s
        if self.tiempos:
            detalle["tiempos"] = dict(self.tiempos)
        if estado == cl.SIN_CITA and self.repetible is not None:
            detalle["repetible"] = self.repetible
        if self.vuelta is not None:
            detalle["vuelta"] = self.vuelta
        if self.cliente.violaciones:
            detalle["violaciones"] = list(self.cliente.violaciones)
        resultado = Resultado(
            estado=estado,
            paso_alcanzado=self.paso,
            inicio=inicio,
            fin=datetime.now(UTC),
            mensaje=self._limpio(r.mensaje) if r and r.mensaje else None,
            support_id=r.support_id if r else None,
            ofertas=[self._limpio(o) for o in r.ofertas] if r else [],
            detalle=detalle,
            html=dict(self.html),
        )
        log.info("recorrido: %s en %s (%.1f s)", estado or "sin clasificar", self.paso, resultado.duracion_s)
        return resultado

    # -- pasos -----------------------------------------------------------------
    def _recorrer(self) -> cl.Resultado:
        t0 = self.reloj()
        try:
            pagina = self.cliente.abrir()
        except ErrorPlaywright as exc:
            self.tiempos["index_s"] = round(self.reloj() - t0, 1)
            raise self._error_navegacion(exc, "index.html") from None
        self.tiempos["index_s"] = round(self.reloj() - t0, 1)
        # Si F5 para aquí (challenge que no se resuelve, rechazo), paso_alcanzado dice dónde
        # y no queda vacío («WAF_RECHAZO en None» en el log, 01/12/2026).
        self.paso = "index.html"
        log.info("index.html cargado en %.1f s", self.tiempos["index_s"])
        p = self._esperar(pagina, "index.html")
        return self._desde_index(pagina, p)

    def _repetir(self) -> cl.Resultado:
        """Otra consulta en la misma sesión: desde acCitar (sin cita), «Aceptar» y de nuevo
        desde index. El turno (cliente.renovar) lo pide quien llama, antes. Nunca tras
        HAY_CITA: esa sesión se deja a la persona."""
        pagina = self.cliente.pagina
        actual = self._contenido(pagina)
        if actual is None or cl.identificar(actual) != "acCitar":
            raise _Parada(cl.DESCONOCIDO, self.paso, motivo="repetir sin estar en acCitar")
        self.paso = "acCitar"
        aceptar = "btnSubmit" in actual.elementos
        if not aceptar and not self.volver_por_index:
            # Sesion no repite sin «Aceptar» (`repetible`); si llega aquí, se para igual.
            raise _Parada(cl.DESCONOCIDO, "acCitar", motivo="acCitar sin botón Aceptar")
        self.cliente.pausa()
        if aceptar:
            # «Aceptar» → POST index.html; si sale otra cosa, se clasifica y se para.
            self.vuelta = "aceptar"
            p = self._navegar(pagina, lambda: pagina.click("#btnSubmit"), "index.html")
        else:
            # Variante «sin cl@ve» (solo «Salir», fuera de la lista cerrada): index.html en
            # la misma pestaña, con las cookies de F5 de esta sesión. NO VERIFICADO contra
            # ICP real (v0.3.5); si sale otra cosa, se clasifica y se para, sin reintentos.
            self.vuelta = "index"
            p = self._navegar(pagina, lambda: pagina.goto(urls.URL_INDEX, wait_until="load"), "index.html")
        return self._desde_index(pagina, p)

    def _desde_index(self, pagina: Page, p: Pagina) -> cl.Resultado:
        """Pasos comunes a abrir y a repetir: de index.html hasta `hasta`."""
        if self.hasta == "index.html":
            return cl.Resultado(None, "index.html")

        # index.html → citar: provincia por su texto; su valor es la URL de citar.
        opciones = [o for o in p.desplegables.get("form", []) if o.texto == self.perfil.provincia]
        if len(opciones) != 1:
            raise _Parada(cl.DESCONOCIDO, "index.html", motivo="provincia no encontrada en index")
        destino = opciones[0].valor
        absoluta = urls.ORIGEN + destino if destino.startswith("/") else destino
        if urls.pagina(absoluta) != "citar":
            raise _Parada(cl.DESCONOCIDO, "index.html", motivo="provincia con prefijo no admitido")
        if urls.prefijo(absoluta) not in self.prefijos:
            raise _Parada(cl.DESCONOCIDO, "index.html", motivo="provincia de una aplicación sin verificar",
                          prefijo=urls.prefijo(absoluta))
        pagina.select_option("#form", value=destino)
        self.cliente.pausa()
        p = self._navegar(pagina, lambda: pagina.click("#btnAceptar"), "citar")
        if self.hasta == "citar":
            return cl.Resultado(None, "citar")

        # citar → acInfo: provincia, oficina (sin tocarla), grupo y trámite.
        if p.valor("prov_selecc") != self.perfil.provincia:
            raise _Parada(cl.DESCONOCIDO, "citar", motivo="provincia seleccionada distinta")
        oficina = pagina.eval_on_selector("#sede", "e => [e.value, e.options[e.selectedIndex]?.text.trim()]")
        if tuple(oficina) != OFICINA_PRESELECCIONADA or (self.perfil.oficina.codigo, self.perfil.oficina.texto) != (
            OFICINA_PRESELECCIONADA
        ):
            raise _Parada(cl.DESCONOCIDO, "citar", motivo="oficina seleccionada distinta de la del perfil")
        grupos = [id_ for id_, texto in p.etiquetas.items() if texto == self.perfil.etiqueta_grupo]
        if len(grupos) != 1 or grupos[0] not in p.desplegables:
            raise _Parada(cl.DESCONOCIDO, "citar", motivo="grupo de trámites no encontrado")
        textos = {o.valor: o.texto for o in p.desplegables[grupos[0]]}
        if textos.get(self.perfil.tramite.codigo) != self.perfil.tramite.texto:
            raise _Parada(cl.DESCONOCIDO, "citar", motivo="trámite no encontrado o con otro texto")
        selector = f'select[id="{grupos[0]}"]'
        pagina.select_option(selector, value=self.perfil.tramite.codigo)
        elegido = pagina.eval_on_selector(selector, "e => [e.value, e.options[e.selectedIndex]?.text.trim()]")
        if tuple(elegido) != (self.perfil.tramite.codigo, self.perfil.tramite.texto):
            raise _Parada(cl.DESCONOCIDO, "citar", motivo="el trámite no quedó seleccionado")
        self.cliente.pausa()
        p = self._navegar(pagina, lambda: pagina.click("#btnAceptar"), "acInfo")
        if self.hasta == "acInfo":
            return cl.Resultado(None, "acInfo")

        # acInfo → acEntrada: «Presentación sin Cl@ve». El botón de Cl@ve, nunca.
        self.cliente.pausa()
        p = self._navegar(pagina, lambda: pagina.click("#btnEntrar"), "acEntrada")
        if self.hasta == "acEntrada":
            return cl.Resultado(None, "acEntrada")  # reconocimiento: no se escribe nada

        # acEntrada → acValidarEntrada: todo verificado antes de escribir nada. La
        # nacionalidad, solo si el perfil la lleva en `campos`; perfil y página tienen que
        # coincidir (recogida de TIE no la pide: reconocimiento en Burgos, 08/12/2026).
        assert self.datos is not None
        con_pais = "nacionalidad" in self.perfil.campos
        if con_pais != ("txtPaisNac" in p.desplegables):
            motivo = ("el perfil pide nacionalidad y la página no la tiene" if con_pais
                      else "la página pide nacionalidad y el perfil no")
            raise _Parada(cl.DESCONOCIDO, "acEntrada", motivo=motivo)
        paises = {o.valor: o.texto for o in p.desplegables.get("txtPaisNac", [])}
        if con_pais and paises.get(self.datos.codigo_pais) != self.datos.nombre_pais:
            raise _Parada(cl.DESCONOCIDO, "acEntrada", motivo="nacionalidad no encontrada en el desplegable")
        id_opcion, valor_opcion = OPCION_DOCUMENTO[self.perfil.documento]
        if p.elementos.get(id_opcion, {}).get("value") != valor_opcion:
            raise _Parada(cl.DESCONOCIDO, "acEntrada", motivo=f"sin opción {valor_opcion}")
        # Año de nacimiento y caducidad (asignación de NIE y regreso; 3b, 08/12/2026): como la
        # nacionalidad, perfil y página tienen que coincidir, y el titular tener el dato.
        rellenar: list[tuple[str, str]] = []
        for campo, id_campo, texto in CAMPOS_OPCIONALES:
            pide = campo in self.perfil.campos
            if pide != (id_campo in p.elementos):
                motivo = (f"el perfil pide {texto} y la página no lo tiene" if pide
                          else f"la página pide {texto} y el perfil no")
                raise _Parada(cl.DESCONOCIDO, "acEntrada", motivo=motivo)
            if pide:
                valor = getattr(self.datos, campo)
                if valor is None:
                    raise _Parada(cl.DESCONOCIDO, "acEntrada", motivo=f"el titular no tiene {texto}")
                rellenar.append((id_campo, f"{valor:%d/%m/%Y}" if isinstance(valor, date) else str(valor)))
        # La barra de cookies (fija abajo) puede tapar el tipo de documento o «Enviar»: según
        # el tamaño de pantalla que sortea el navegador, tapaba «Pasaporte» (CI, 09/12/2026)
        # o, con tres tipos de documento (certificado UE), el botón. Se acepta antes de tocar
        # nada; «Acepto» no navega (icp/cookies.py). NO VERIFICADO en vigilancia.
        cookies.aceptar(pagina, "acEntrada")
        pagina.check(f"#{id_opcion}")
        if not pagina.is_checked(f"#{id_opcion}"):
            raise _Parada(cl.DESCONOCIDO, "acEntrada", motivo=f"la opción {valor_opcion} no quedó marcada")
        pagina.fill("#txtIdCitado", self.datos.nie.upper())
        pagina.fill("#txtDesCitado", self.datos.nombre.upper())
        for id_campo, valor in rellenar:
            pagina.fill(f"#{id_campo}", valor)
            if pagina.input_value(f"#{id_campo}") != valor:
                raise _Parada(cl.DESCONOCIDO, "acEntrada", motivo=f"{id_campo} no quedó con el valor")
        if con_pais:
            pagina.select_option("#txtPaisNac", value=self.datos.codigo_pais)
            pais = pagina.eval_on_selector("#txtPaisNac", "e => [e.value, e.options[e.selectedIndex]?.text.trim()]")
            if tuple(pais) != (self.datos.codigo_pais, self.datos.nombre_pais):
                raise _Parada(cl.DESCONOCIDO, "acEntrada", motivo="la nacionalidad no quedó seleccionada")
        self.cliente.pausa()
        p = self._navegar(pagina, lambda: pagina.click("#btnEnviar"), "acValidarEntrada")
        if self.hasta == "acValidarEntrada":
            return cl.Resultado(None, "acValidarEntrada")

        # acValidarEntrada → acCitar: «Solicitar Cita».
        self.cliente.pausa()
        return self._final(pagina, lambda: pagina.click("#btnEnviar"))

    def _final(self, pagina: Page, accion: Callable[[], None]) -> cl.Resultado:
        p = self._navegar(pagina, accion, "acCitar", clasificar_final=True)
        r = cl.clasificar(p, "acCitar")
        self.paso = r.pagina or self.paso
        if r.estado == cl.SIN_CITA:
            self.repetible = "btnSubmit" in p.elementos
        return r

    # -- auxiliares --------------------------------------------------------------
    def _navegar(
        self, pagina: Page, accion: Callable[[], None], esperada: str, clasificar_final: bool = False
    ) -> Pagina:
        try:
            with pagina.expect_navigation(wait_until="load", timeout=TIEMPO_NAVEGACION_MS):
                accion()
        except ErrorPlaywright as exc:
            raise self._error_navegacion(exc, esperada) from None
        return self._esperar(pagina, esperada, clasificar_final)

    def _error_navegacion(self, exc: ErrorPlaywright, esperada: str) -> _Parada:
        if self.cliente.detenido:
            return _Parada(cl.DESCONOCIDO, self.paso, motivo="navegación fuera de la lista cerrada", esperada=esperada)
        # Primera línea del mensaje (p. ej. «Page.goto: NS_ERROR_NET_RESET»), ofuscada:
        # sin ella, ERROR_RED no distingue DNS, TLS, reset del WAF o tiempo agotado.
        primera = (exc.message or "").strip().splitlines()[:1]
        return _Parada(
            cl.ERROR_RED,
            self.paso,
            error=type(exc).__name__,
            esperada=esperada,
            mensaje_error=self._limpio(primera[0][:300]) if primera else None,
        )

    def _contenido(self, pagina: Page) -> Pagina | None:
        try:
            return analizar(pagina.content())
        except ErrorPlaywright:
            return None  # navegando (p. ej. el challenge recargando la página)

    def _esperar(self, pagina: Page, esperada: str, clasificar_final: bool = False) -> Pagina:
        """Espera a que pase el challenge de F5 y comprueba que es la página esperada."""
        t0 = self.reloj()
        limite = t0 + self.espera_challenge_s
        visto_antes = self.challenge_visto
        while True:
            if self.cliente.detenido:
                raise _Parada(cl.DESCONOCIDO, self.paso, motivo="navegación fuera de la lista cerrada")
            try:
                pagina.wait_for_load_state("domcontentloaded", timeout=SONDEO_MS)
            except ErrorPlaywright:
                pass
            p = self._contenido(pagina)
            en_challenge = p is None or (p.challenge_f5 and cl.identificar(p) is None)
            con_challenge = p is not None and en_challenge
            if con_challenge and not self._en_challenge_antes:
                self.challenge_paginas += 1  # un documento de challenge nuevo
            self._en_challenge_antes = con_challenge
            if con_challenge:
                self.challenge_visto = True
            # Si ya vimos un challenge y estamos en un documento vacío/transitorio de reload(),
            # seguimos esperando dentro del límite a que cargue la página real.
            en_transicion = (
                self.challenge_visto
                and p is not None
                and cl.identificar(p) is None
                and cl.clasificar(p, esperada).estado == cl.DESCONOCIDO
            )
            if (not en_challenge and not en_transicion) or self.reloj() >= limite:
                break
            pagina.wait_for_timeout(SONDEO_MS)
        if self.challenge_visto and not visto_antes:
            self.challenge_s = round(self.reloj() - t0, 1)
        if p is None:
            raise _Parada(cl.ERROR_RED, self.paso, error="sin contenido", esperada=esperada)
        self._guardar(esperada, pagina, p)
        if clasificar_final:
            if cl.identificar(p) == "acCitar":
                self.paso = "acCitar"
            return p
        r = cl.clasificar(p, esperada)
        if r.estado is not None:
            if r.pagina:
                self.paso = r.pagina
            raise _Parada(r.estado, self.paso, r)
        self.paso = esperada
        log.info("paso %s", esperada)
        return p

    def _guardar(self, paso: str, pagina: Page, p: Pagina) -> None:
        """HTML ofuscado de cada paso si se pide; siempre el último (para DESCONOCIDO y similares)."""
        try:
            html = self.ofuscador.html(pagina.content())
        except ErrorPlaywright:
            return
        self.ofuscador.comprobar(html)
        if not self.guardar_html:
            self.html.clear()
        self.html[paso] = html

    def _limpio(self, texto: str) -> str:
        limpio = self.ofuscador.texto(texto)
        self.ofuscador.comprobar(limpio)
        return limpio


def recorrer(
    cliente: ClienteICP,
    perfil: Perfil,
    datos: DatosEntrada | None,
    hasta: str = "acCitar",
    **opciones: Any,
) -> Resultado:
    return Recorrido(cliente, perfil, datos, hasta, **opciones).ejecutar()


def repetir(
    cliente: ClienteICP,
    perfil: Perfil,
    datos: DatosEntrada | None,
    hasta: str = "acCitar",
    **opciones: Any,
) -> Resultado:
    """Otra consulta en la misma sesión: desde acCitar (sin cita), «Aceptar» (o index.html
    con `volver_por_index=True` si no lo hay) y de nuevo hasta `hasta`. El turno
    (cliente.renovar) lo pide quien llama, antes."""
    return Recorrido(cliente, perfil, datos, hasta, **opciones).ejecutar(repetir=True)