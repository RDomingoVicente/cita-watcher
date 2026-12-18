"""Prueba manual contra ICP real: ¿a qué URL envía «Solicitar Cita» un Firefox de Playwright?

**Solo la lanza el usuario** (CLAUDE.md, «Reglas para ICP»). Es provisional hasta el
paso 1c, cuando `probar` la sustituya.

- Un único recorrido por ejecución, con el intervalo mínimo global de 5 minutos
  (icp_recorrido en PostgreSQL) y la lista cerrada del cliente de ICP.
- Antes de tocar ICP comprueba que la salida es la línea de casa (AS3352, con ipify y
  RIPEstat). Si falla o no se puede verificar, termina sin tocar ICP.
- Firefox de Playwright sin opciones ni disimulo (navigator.webdriver queda tal cual),
  con el perfil de icp/navegador.py: el intermedio de RapidSSL que ICP no envía.
- Si «Solicitar Cita» navega fuera de la lista cerrada (p. ej. acCitarB), el cliente
  aborta la navegación (la petición no sale) y el recorrido para. Se informa de la URL.
- Fase 1, --hasta acInfo: no envía ningún dato personal y no necesita titular.
  Fase 2, --hasta acCitar --titular <alias>: envía NIE y nombre en acEntrada.

Salida: estado, último paso, URLs de navegación bloqueadas y mensaje de ICP, todo
ofuscado. Con --guardar-html DIR, el HTML ofuscado de cada paso.
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import sys
import urllib.request
from collections import Counter
from pathlib import Path

from playwright.sync_api import sync_playwright

from cita_watcher import config, db
from cita_watcher.datos import perfiles
from cita_watcher.datos import titulares
from cita_watcher.icp import intervalo, navegador
from cita_watcher.icp.cliente import ClienteICP
from cita_watcher.icp.flujo import DatosEntrada, recorrer

ASN_ESPERADO = 3352
TIEMPO_S = 10


def _json(url: str) -> dict:
    with urllib.request.urlopen(url, timeout=TIEMPO_S) as r:  # noqa: S310 (URLs fijas)
        return json.load(r)


def comprobar_salida() -> str:
    """IP pública de salida si pertenece a AS3352; si no, SystemExit sin tocar ICP."""
    try:
        ip = _json("https://api.ipify.org?format=json")["ip"]
        ipaddress.ip_address(ip)
        datos = _json(f"https://stat.ripe.net/data/network-info/data.json?resource={ip}")
        asns = [int(a) for a in datos["data"]["asns"]]
    except Exception as exc:  # noqa: BLE001
        raise SystemExit(f"comprobación previa: no se pudo verificar la salida ({type(exc).__name__}); no se toca ICP")
    if ASN_ESPERADO not in asns:
        raise SystemExit(f"comprobación previa: la salida no es AS{ASN_ESPERADO} (ASN {asns}); no se toca ICP")
    return f"AS{ASN_ESPERADO}"


def datos_entrada(conn, alias: str) -> DatosEntrada:
    t = titulares.descifrar(conn, config.clave_datos(), alias)
    fila = conn.execute("SELECT codigo, nombre FROM pais_icp WHERE nombre = %s", (t.nacionalidad,)).fetchone()
    if fila is None:
        raise SystemExit("la nacionalidad del titular no figura en pais_icp; no se toca ICP")
    return DatosEntrada(t.nie, t.nombre, fila[0], fila[1])


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--perfil", required=True)
    ap.add_argument("--hasta", choices=("acInfo", "acCitar"), required=True)
    ap.add_argument("--titular", help="alias del titular (obligatorio con --hasta acCitar)")
    ap.add_argument("--guardar-html", type=Path, help="directorio para el HTML ofuscado de cada paso")
    args = ap.parse_args()
    if args.hasta == "acCitar" and not args.titular:
        ap.error("--hasta acCitar necesita --titular")

    with db.conectar() as conn:
        perfil = perfiles.cargar(conn, args.perfil)  # en la base desde la 0025
    if args.guardar_html:
        # Antes de tocar ICP: un fallo de permisos no debe gastar el recorrido.
        args.guardar_html.mkdir(parents=True, exist_ok=True)
        prueba = args.guardar_html / ".escritura"
        prueba.write_text("")
        prueba.unlink()
    with db.conectar() as conn:
        datos = datos_entrada(conn, args.titular) if args.hasta == "acCitar" else None
        print(f"salida: {comprobar_salida()}")
        permiso = intervalo.reservar(conn, "probar")  # IntervaloNoCumplido si no han pasado 5 min

    try:
        #with sync_playwright() as p, navegador.contexto_recorrido(p) as contexto:
        with navegador.contexto_recorrido() as contexto:
            c = ClienteICP(contexto, permiso)
            r = recorrer(c, perfil, datos, args.hasta, guardar_html=args.guardar_html is not None)

            # --- VOLCADO DE LOGS ---
            # for i, page in enumerate(contexto.pages):
            #     try:
            #        print(f"[PAGE {i}] url={page.url}")
            #        print(f"[PAGE {i}] webdriver={page.evaluate('() => navigator.webdriver')!r}")
            #        print(f"[PAGE {i}] __enviar_wrapped={page.evaluate('() => !!window.__enviar_wrapped')!r}")
            #        logs = page.evaluate("() => window.__icp_logs || []")
            #        for l in logs:
            #            print(f"[PAGE {i} LOG] {l}")
            #    except Exception as e:
            #        print(f"[PAGE {i}] error: {e}")
            # --- FIN VOLCADO ---        
    finally:
        with db.conectar() as conn:
            intervalo.terminar(conn, permiso)  # su plaza queda libre (0031)

    print(f"estado:         {r.estado or 'sin clasificar (se llegó a --hasta)'}")
    print(f"último paso:    {r.paso_alcanzado}")
    print(f"duración:       {r.duracion_s:.1f} s")
    print(f"navegaciones bloqueadas (lista cerrada): {c.violaciones or 'ninguna'}")
    # Recursos abortados (terceros y similares), sin query (urls.resumen) y con su número.
    bloqueadas = Counter(c.bloqueadas)
    print(f"recursos bloqueados: {dict(bloqueadas) if bloqueadas else 'ninguno'}")
    if r.mensaje:
        print(f"mensaje de ICP: {r.mensaje}")
    if r.support_id:
        print(f"support ID:     {r.support_id}")
    if r.ofertas:
        print(f"ofertas:        {r.ofertas}")
    detalle = {k: v for k, v in r.detalle.items() if k != "violaciones"}
    if detalle:
        print(f"detalle:        {detalle}")
    if args.guardar_html:
        for paso, html in r.html.items():
            nombre = paso if paso.endswith(".html") else f"{paso}.html"
            (args.guardar_html / nombre).write_text(html, encoding="utf-8")
        print(f"HTML ofuscado:  {sorted(r.html)} en {args.guardar_html}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
