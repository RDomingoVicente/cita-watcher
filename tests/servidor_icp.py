"""Servidor de fixtures para Playwright (route del contexto, sin red).

Se registra en el contexto antes que el cliente de ICP, así que solo recibe lo que la
lista cerrada deja pasar. Registra todo lo que le llega, con el cuerpo de los POST.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

if TYPE_CHECKING:
    from invisible_playwright._pw.sync_api import Route

from cita_watcher.icp import urls

from .fixtures_icp import FIXTURES, RESERVA_REAL, RESERVA_SINTETICA, con_titular, con_titular_si_hay, leer, leer_reserva

JS = FIXTURES / "js"
RECARGA = "<script>setTimeout(function () { location.reload(); }, 50);</script></head>"


@dataclass
class Vista:
    metodo: str
    ruta: str  # host + ruta, sin query
    tipo: str
    cuerpo: str | None


class Servidor:
    def __init__(self, titular: bool = True, challenge: str | None = None,
                 variantes: tuple[str, ...] = ("challenge_f5",), accitar_real: bool = False,
                 hay_cita: str | None = None, reserva: dict[str, str] | None = None) -> None:
        """challenge: None, "resuelve" (las primeras cargas de index son las páginas de
        challenge de `variantes`, en orden, y cada una se recarga sola) o "persiste"
        (index siempre devuelve la última de `variantes`).

        accitar_real: acCitar devuelve la página real «sin cita» (06b), con el botón
        «Aceptar» que usa flujo.repetir. Su POST index.html lo sirve el mismo mapeo de
        páginas (el método no se distingue)."""
        self.variantes = variantes
        self.vistas: list[Vista] = []
        self.challenge = challenge
        self._index_servidos = 0
        self.paginas: dict[str, Callable[[], str]] = {p: (lambda p=p: leer(p)) for p in urls.PAGINAS}
        if titular:
            for p in ("acValidarEntrada", "acCitar"):
                self.paginas[p] = lambda p=p: con_titular(p)
        if accitar_real:
            self.paginas["acCitar"] = lambda: leer("acCitar_informacion")
        # hay_cita: "burgos" (06c) o "badajoz" (06d), con el titular ficticio.
        if hay_cita:
            clave = "acCitar_hay_cita" if hay_cita == "burgos" else "acCitar_hay_cita_badajoz"
            self.paginas["acCitar"] = lambda: con_titular(clave)
        # reserva: página de la reserva → fichero de reserva-sintetica/. Por defecto, las
        # reales (07 y 08, con el titular ficticio) y las sintéticas (09 y 10). Una cadena
        # que empieza por «<» se sirve tal cual (páginas a medida del test).
        if hay_cita or reserva is not None:
            for p in RESERVA_REAL:
                self.paginas[p] = lambda p=p: con_titular_si_hay(p)
            for pagina, fichero in {**RESERVA_SINTETICA, **(reserva or {})}.items():
                self.paginas[pagina] = (
                    (lambda f=fichero: f) if fichero.lstrip().startswith("<") else (lambda f=fichero: leer_reserva(f))
                )

    def __call__(self, route: Route) -> None:
        peticion = route.request
        partes = urlsplit(peticion.url)
        self.vistas.append(Vista(peticion.method, f"{partes.netloc}{partes.path}", peticion.resource_type,
                                 peticion.post_data))
        ruta = urls.PATRON_JSESSIONID.sub("", partes.path)
        # Cualquier prefijo admitido (Madrid y Barcelona, 2e-2): mismas páginas.
        prefijo = next((p for p in urls.PREFIJOS_ADMITIDOS if ruta.startswith(p)), None)
        nombre = ruta.removeprefix(prefijo) if prefijo else None
        if partes.netloc != urls.HOST:
            route.abort()
        elif nombre in self.paginas:
            route.fulfill(status=200, content_type="text/html; charset=utf-8", body=self._pagina(nombre))
        elif nombre == "muestraMensajesTramite":
            route.fulfill(status=200, content_type="text/html",
                          body='<div id="divMensajesTramite" class="mf-layout--row"></div>')
        elif ruta.startswith("/TSPD/") or "ruxitagentjs" in ruta:
            route.fulfill(status=200, content_type="application/javascript", body="")
        elif prefijo and (JS / "icpplus" / nombre).is_file():
            # Los scripts de ICP son los mismos con cualquier prefijo (Madrid, 10/12/2026:
            # mismas versiones); solo están guardados los de /icpplus/.
            route.fulfill(status=200, content_type="application/javascript", body=(JS / "icpplus" / nombre).read_bytes())
        elif (JS / ruta.lstrip("/")).is_file():
            route.fulfill(status=200, content_type="application/javascript", body=(JS / ruta.lstrip("/")).read_bytes())
        else:
            route.fulfill(status=404, body="")

    def _pagina(self, nombre: str) -> str:
        if nombre == "index.html" and self.challenge:
            self._index_servidos += 1
            if self.challenge == "persiste":
                return leer(self.variantes[-1])
            if self._index_servidos <= len(self.variantes):
                return leer(self.variantes[self._index_servidos - 1]).replace("</head>", RECARGA, 1)
        return self.paginas[nombre]()

    def hosts(self) -> set[str]:
        return {v.ruta.split("/")[0] for v in self.vistas}

    def documentos(self) -> list[tuple[str, str]]:
        return [(v.metodo, v.ruta.removeprefix(urls.HOST)) for v in self.vistas if v.tipo == "document"]