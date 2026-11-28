"""Mide la ventana de Firefox frente a la pantalla de Xvfb, SIN tocar ICP.

Motivo (27/11/2026): en la primera cita real el popup jQuery «VAS A RESERVAR LA CITA
SELECCIONADA» del paso 3 quedó fuera de la pantalla de Xvfb (1280x1024): la ventana de
Firefox (invisible_playwright) es más ancha y el popup se centra en ella.

Abre el mismo navegador que `vigilar` (icp/navegador.contexto_recorrido, con pantalla)
y sirve TODAS las peticiones desde las fixtures con `route`: la página real del paso 3
(tests/fixtures/icp/08-acOfertarCita.html) y los .js de ICP guardados. Cualquier otra
petición se aborta: nada sale a la red. Después marca el primer hueco, llama a `envia()`
para abrir el popup y mide:

- la pantalla de Xvfb (tamaño de la captura de X) y la que ve la página (`screen.*`);
- la ventana (`outerWidth/Height`, `screenX/Y`, que la huella falsea) y el área de la
  página (`innerWidth/Height`, su escala `devicePixelRatio` y su posición real en la
  pantalla `mozInnerScreenX/Y`, en px CSS: × escala = px de Xvfb);
- la caja del popup y del botón «Sí»;
- la zona del CAPTCHA que el watcher deja en zona.json (icp/reserva.JS_ZONA_CAPTCHA) y su
  recorte de la captura de Xvfb (zona-captcha.png): debe verse la imagen y el campo.

Sin red (`podman run --network none`): la zona horaria se fija (Europe/Madrid) para que
invisible_playwright no consulte su IP de salida. `--pantalla 1920x1080` fija la pantalla
de la huella (como CITA_PANTALLA en vigilar); sin ella, invisible_playwright la sortea.

Uso (dentro del contenedor, con Xvfb ya arrancado en :99):
    DISPLAY=:99 python /w/herramientas/medir_ventana.py --fixtures /w/tests/fixtures/icp \
        --salida /w/capturas-prueba/medir [--pantalla 1920x1080]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from urllib.parse import urlsplit

from cita_watcher.icp import navegador
from cita_watcher.icp.reserva import JS_ZONA_CAPTCHA

URL = "https://icp.administracionelectronica.gob.es/icpplus/acOfertarCita"
HOST = "icp.administracionelectronica.gob.es"

MEDIDAS = """() => {
  const caja = (sel) => {
    const e = document.querySelector(sel);
    if (!e) return null;
    const r = e.getBoundingClientRect();
    return {x: Math.round(r.x), y: Math.round(r.y), ancho: Math.round(r.width), alto: Math.round(r.height)};
  };
  const si = [...document.querySelectorAll('.jconfirm-buttons button')].find(b => b.textContent.trim() === 'Sí');
  let cajaSi = null;
  if (si) { const r = si.getBoundingClientRect();
    cajaSi = {x: Math.round(r.x), y: Math.round(r.y), ancho: Math.round(r.width), alto: Math.round(r.height)}; }
  return {
    pantalla_pagina: {ancho: screen.width, alto: screen.height, disponible: [screen.availWidth, screen.availHeight]},
    ventana: {ancho: window.outerWidth, alto: window.outerHeight, x: window.screenX, y: window.screenY},
    pagina: {ancho: window.innerWidth, alto: window.innerHeight, dpr: window.devicePixelRatio,
             x_real: window.mozInnerScreenX, y_real: window.mozInnerScreenY},
    popup: caja('.jconfirm-box'),
    boton_si: cajaSi,
  };
}"""


def servir(fixtures: Path):
    js = fixtures / "js"
    pagina = (fixtures / "08-acOfertarCita.html").read_text(encoding="utf-8")

    def manejador(route) -> None:  # type: ignore[no-untyped-def]
        partes = urlsplit(route.request.url)
        if partes.netloc != HOST:
            route.abort()
            return
        ruta = partes.path
        if ruta == "/icpplus/acOfertarCita":
            route.fulfill(status=200, content_type="text/html; charset=utf-8", body=pagina)
        elif (js / ruta.lstrip("/")).is_file():
            route.fulfill(status=200, content_type="application/javascript", body=(js / ruta.lstrip("/")).read_bytes())
        elif ruta.startswith("/TSPD/") or "ruxitagentjs" in ruta:
            route.fulfill(status=200, content_type="application/javascript", body="")
        else:
            route.fulfill(status=404, body="")

    return manejador


def captura_x(destino: Path, zona: dict | None = None, destino_zona: Path | None = None) -> tuple[int, int] | None:
    try:
        from PIL import ImageGrab
    except ImportError:
        return None
    imagen = ImageGrab.grab(xdisplay=None)
    imagen.save(destino)
    if zona and destino_zona:
        caja = (zona["x"], zona["y"], zona["x"] + zona["ancho"], zona["y"] + zona["alto"])
        imagen.crop(caja).save(destino_zona)
    return imagen.size


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--fixtures", type=Path, required=True)
    p.add_argument("--salida", type=Path, required=True)
    p.add_argument("--pantalla", default="", help="p. ej. 1920x1080 (sin ella, la sortea invisible_playwright)")
    args = p.parse_args()
    tamano = None
    if args.pantalla:
        ancho, alto = args.pantalla.lower().split("x")
        tamano = (int(ancho), int(alto))
    args.salida.mkdir(parents=True, exist_ok=True)

    with navegador.contexto_recorrido(headless=False, tamano_pantalla=tamano, zona_horaria="Europe/Madrid") as contexto:
        contexto.route("**/*", servir(args.fixtures))
        pagina = contexto.new_page()
        pagina.goto(URL, wait_until="load")
        pagina.wait_for_timeout(1500)
        antes = pagina.evaluate(MEDIDAS)
        boton_cookies = pagina.locator("#cookie_action_close_header")
        if boton_cookies.count() and boton_cookies.first.is_visible():
            boton_cookies.first.click()  # como hace icp/reserva.py
        pagina.check("#cita1")
        pagina.focus("#captcha")
        zona = pagina.evaluate(JS_ZONA_CAPTCHA)  # como icp/reserva.py en el paso 3
        pagina.wait_for_timeout(800)
        captura_x(args.salida / "pantalla-zona.png", zona, args.salida / "zona-captcha.png")
        pagina.evaluate("envia()")  # abre el popup jQuery, como «Siguiente»
        pagina.wait_for_timeout(1500)
        despues = pagina.evaluate(MEDIDAS)
        xvfb = captura_x(args.salida / "pantalla-x.png")
        pagina.screenshot(path=str(args.salida / "pagina.png"))

    resultado = {"zona_captcha": zona, "pin_pantalla": args.pantalla or None, "xvfb": {"ancho": xvfb[0], "alto": xvfb[1]} if xvfb else None, "sin_popup": antes, "con_popup": despues}
    print(json.dumps(resultado, indent=2, ensure_ascii=False))
    if xvfb:
        # Lo que cuenta es el área de la página: el diálogo jQuery se centra en ella. (Las
        # fixtures no traen el CSS de ICP: la posición del diálogo aquí no es la real.)
        # El marco de la ventana (~8 px por lado) puede quedar fuera: Firefox maximizado.
        v, pag = despues["ventana"], despues["pagina"]
        derecha = v["x"] + (v["ancho"] - pag["ancho"]) // 2 + pag["ancho"]
        abajo = v["y"] + v["alto"]
        dentro = derecha <= xvfb[0] and abajo <= xvfb[1] + 8
        print(f"\npágina {pag['ancho']}x{pag['alto']} {'DENTRO' if dentro else 'FUERA'} de la pantalla de Xvfb "
              f"{xvfb[0]}x{xvfb[1]} (borde derecho en x≈{derecha}, inferior en y≈{abajo})")
    print(f"capturas en {args.salida}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
