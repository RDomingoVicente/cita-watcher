"""Catálogo provincia ↔ trámites de ICP (paso previo al diseño de búsquedas por catálogo).

Modos:

- ``--bootstrap-provincias``: OFFLINE. Genera ``herramientas/catalogo/provincias.toml``
  a partir del fixture del index (las 52 provincias, con su ``p`` y su ``base_path``),
  todas con ``objetivo = false`` salvo Burgos. No toca ICP.

- ``--desde-fixtures``: OFFLINE. Extrae los trámites de Burgos del fixture de ``citar``
  y los escribe en el catálogo de salida. Sirve para validar el formato sin tocar ICP.

- (por defecto) CRAWL incremental y pausado. Coge la siguiente provincia con
  ``objetivo = true`` que aún no esté capturada (o la de ``--provincia``), carga su
  ``citar`` con el navegador honesto (reutiliza ``flujo.recorrer`` hasta ``citar``),
  extrae los trámites estáticos y los añade a ``herramientas/catalogo/tramites.json``.
  **Un recorrido por ejecución**, respetando el suelo global entre consultas
  (``intervalo.minimo_s`` de la tabla ``parametro``) y parando ante ``WAF_RECHAZO``.
  Con ``--todas``, además, al menos ``catalogo.espera_s`` entre provincias; tras un
  ``WAF_RECHAZO`` (también el «Too Many Requests» del 29/11/2026) no se vuelve a tocar ICP
  hasta pasado ``catalogo.pausa_rechazo_s`` (``herramientas/catalogo/rechazo.json``).
  Toca ICP real: **lo ejecuta el usuario** (CLAUDE.md, «Reglas para ICP»).

Los trámites son datos públicos (nombres y códigos del desplegable), así que el catálogo
de salida no lleva datos personales y no se ofusca.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import random
import re
import sys
import time
import tomllib
from pathlib import Path

from cita_watcher import db
from cita_watcher.datos import parametros
from cita_watcher.icp import intervalo, navegador, urls
from cita_watcher.icp.clasificador import WAF_RECHAZO
from cita_watcher.icp.cliente import ClienteICP
from cita_watcher.icp.flujo import recorrer
from cita_watcher.icp.pagina import analizar
from cita_watcher.perfiles import OFICINA_PRESELECCIONADA, Opcion, Perfil

RAIZ = Path(__file__).resolve().parents[1]
CATALOGO = RAIZ / "herramientas" / "catalogo"
PROVINCIAS_TOML = CATALOGO / "provincias.toml"
TRAMITES_JSON = CATALOGO / "tramites.json"
# Provincias que dieron un estado inesperado (p. ej. ERROR_ICP en Ceuta, 29/11/2026). Las
# tandas se las saltan; se reintentan solo a mano, de una en una, con --provincia.
FALLIDAS_JSON = CATALOGO / "fallidas.json"
# Último WAF_RECHAZO del crawler (rechazo del F5 o «Too Many Requests»). Mientras no pase
# catalogo.pausa_rechazo_s (tabla parametro, 0008), el crawler no toca ICP.
RECHAZO_JSON = CATALOGO / "rechazo.json"
FIXTURES = RAIZ / "tests" / "fixtures" / "icp"


# --- extracción de datos de las páginas (sirve para fixtures y para ICP real) ---

def _base_path(url: str) -> str | None:
    m = re.match(r"^(/[a-z]+)/citar", url)
    return m.group(1) if m else None


def _p(url: str) -> int | None:
    m = re.search(r"[?&]p=(\d+)", url)
    return int(m.group(1)) if m else None


def extraer_provincias(index_html: str) -> list[dict]:
    """De las opciones de select#form del index: nombre, p y base_path de cada provincia."""
    provincias = []
    for op in analizar(index_html).desplegables.get("form", []):
        nombre = op.texto.strip()
        base, p = _base_path(op.valor), _p(op.valor)
        if nombre and base and p is not None:
            provincias.append({"nombre": nombre, "p": p, "base_path": base})
    provincias.sort(key=lambda d: d["nombre"])
    return provincias


def extraer_tramites(citar_html: str) -> list[dict]:
    """Trámites estáticos de los desplegables tramiteGrupo[0] y [1] del citar."""
    tramites: list[dict] = []
    for n in (0, 1):
        sel = re.search(rf"<select[^>]*tramiteGrupo\[{n}\][^>]*>(.*?)</select>", citar_html, re.S)
        if not sel:
            continue
        etq = re.search(
            rf"<label[^>]*for=['\"]tramiteGrupo\[{n}\]['\"][^>]*>(.*?)</label>", citar_html, re.S
        )
        grupo = re.sub(r"<[^>]+>", "", etq.group(1)).strip() if etq else f"tramiteGrupo[{n}]"
        for codigo, texto in re.findall(r"<option value=['\"](\d+)['\"][^>]*>([^<]*)", sel.group(1)):
            if codigo == "-1":
                continue
            tramites.append({"grupo": grupo, "codigo": codigo, "texto": texto.strip()})
    return tramites


# --- lectura/escritura del catálogo ---

def cargar_provincias() -> list[dict]:
    if not PROVINCIAS_TOML.exists():
        raise SystemExit(f"no existe {PROVINCIAS_TOML}; ejecuta antes --bootstrap-provincias")
    return tomllib.loads(PROVINCIAS_TOML.read_text(encoding="utf-8"))["provincia"]


def admitida(prov: dict) -> bool:
    """La aplicación de la provincia (``base_path``) está en la lista cerrada del cliente.
    Barcelona (/icpplustieb), S. Cruz de Tenerife (/icpco)… usan otras aplicaciones de ICP
    sin fixtures: el cliente cortaría la navegación en ``citar`` (DESCONOCIDO) y se
    gastaría un turno para nada (29/11/2026)."""
    return f"{prov['base_path']}/" in urls.PREFIJOS_ADMITIDOS


def pendientes(provincias: list[dict], catalogo: dict) -> tuple[list[dict], list[dict]]:
    """(admitidas, fuera de la lista cerrada) entre las objetivo aún sin capturar y que no
    fallaron antes (fallidas.json)."""
    fallidas = cargar_fallidas()
    sin_capturar = [
        p for p in provincias if p["objetivo"] and p["nombre"] not in catalogo and p["nombre"] not in fallidas
    ]
    return [p for p in sin_capturar if admitida(p)], [p for p in sin_capturar if not admitida(p)]


def avisar_omitidas(omitidas: list[dict]) -> None:
    if omitidas:
        print("se omiten (aplicación fuera de la lista cerrada, sin fixtures): "
              + ", ".join(f"{p['nombre']} ({p['base_path']})" for p in omitidas))
    fallidas = cargar_fallidas()
    if fallidas:
        print("se omiten (fallaron antes; reintento a mano con --provincia): "
              + ", ".join(f"{n} ({f['estado']}, {f['fecha'][:10]})" for n, f in sorted(fallidas.items())))


def apuntar_rechazo(prov: dict, tipo: str | None, mensaje: str | None) -> None:
    CATALOGO.mkdir(parents=True, exist_ok=True)
    RECHAZO_JSON.write_text(json.dumps({
        "fecha": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
        "provincia": prov["nombre"],
        "tipo": tipo,
        "mensaje": mensaje,
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def rechazo_vigente(pausa_s: float) -> str | None:
    """Motivo para no tocar ICP si el último rechazo es de hace menos de `pausa_s`."""
    if not RECHAZO_JSON.exists():
        return None
    r = json.loads(RECHAZO_JSON.read_text(encoding="utf-8"))
    hasta = dt.datetime.fromisoformat(r["fecha"]) + dt.timedelta(seconds=pausa_s)
    if dt.datetime.now(dt.UTC) >= hasta:
        return None
    return (f"WAF_RECHAZO ({r.get('tipo')}) en {r.get('provincia')} el {r['fecha']}: sin tocar ICP hasta "
            f"{hasta.isoformat(timespec='minutes')} UTC (catalogo.pausa_rechazo_s)")


def cargar_fallidas() -> dict:
    if FALLIDAS_JSON.exists():
        return json.loads(FALLIDAS_JSON.read_text(encoding="utf-8"))
    return {}


def _guardar_fallidas(fallidas: dict) -> None:
    CATALOGO.mkdir(parents=True, exist_ok=True)
    FALLIDAS_JSON.write_text(
        json.dumps(fallidas, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )


def apuntar_fallida(prov: dict, estado: str, paso: str | None, mensaje: str | None) -> None:
    fallidas = cargar_fallidas()
    fallidas[prov["nombre"]] = {
        "estado": estado,
        "paso": paso,
        "mensaje": mensaje,
        "fecha": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
        "intentos": fallidas.get(prov["nombre"], {}).get("intentos", 0) + 1,
    }
    _guardar_fallidas(fallidas)


def quitar_fallida(nombre: str) -> None:
    fallidas = cargar_fallidas()
    if fallidas.pop(nombre, None) is not None:
        _guardar_fallidas(fallidas)


def cargar_tramites() -> dict:
    if TRAMITES_JSON.exists():
        return json.loads(TRAMITES_JSON.read_text(encoding="utf-8"))
    return {}


def guardar_tramites(catalogo: dict) -> None:
    CATALOGO.mkdir(parents=True, exist_ok=True)
    TRAMITES_JSON.write_text(
        json.dumps(catalogo, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )


def _esc(s: str) -> str:
    return s.replace("\\", "\\\\").replace('"', '\\"')


def escribir_provincias_toml(provincias: list[dict]) -> None:
    CATALOGO.mkdir(parents=True, exist_ok=True)
    lineas = [
        "# Provincias de ICP (de tests/fixtures/icp/01-index.html).",
        "# Fuente de verdad del crawler: pon objetivo = true en la provincia que quieras",
        "# capturar y ejecuta el script (una por ejecución). Empieza por Burgos.",
        "",
    ]
    for prov in provincias:
        objetivo = "true" if prov["nombre"] == "Burgos" else "false"
        lineas += [
            "[[provincia]]",
            f'nombre = "{_esc(prov["nombre"])}"',
            f'p = {prov["p"]}',
            f'base_path = "{prov["base_path"]}"',
            f"objetivo = {objetivo}",
            "",
        ]
    PROVINCIAS_TOML.write_text("\n".join(lineas), encoding="utf-8")


def _registrar(catalogo: dict, prov: dict, tramites: list[dict], fuente: str) -> None:
    catalogo[prov["nombre"]] = {
        "p": prov["p"],
        "base_path": prov["base_path"],
        "capturado": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
        "fuente": fuente,
        "tramites": tramites,
    }
    guardar_tramites(catalogo)
    print(f"  {prov['nombre']}: {len(tramites)} trámites guardados en {TRAMITES_JSON}")


# --- modos ---

def modo_bootstrap() -> int:
    provincias = extraer_provincias((FIXTURES / "01-index.html").read_text(encoding="utf-8"))
    escribir_provincias_toml(provincias)
    print(f"{len(provincias)} provincias escritas en {PROVINCIAS_TOML} (objetivo=true solo Burgos)")
    return 0


def modo_fixtures() -> int:
    prov = next((p for p in cargar_provincias() if p["nombre"] == "Burgos"), None)
    if prov is None:
        raise SystemExit("Burgos no está en provincias.toml")
    tramites = extraer_tramites((FIXTURES / "02-citar.html").read_text(encoding="utf-8"))
    _registrar(cargar_tramites(), prov, tramites, fuente="fixture")
    return 0


def _perfil_crawl(nombre: str) -> Perfil:
    # Solo se usa hasta «citar», que únicamente necesita la provincia; oficina/trámite
    # son marcadores (no se tocan en ese tramo).
    return Perfil(
        id=f"crawl-{nombre}",
        provincia=nombre,
        oficina=Opcion(*OFICINA_PRESELECCIONADA),
        grupo_tramite="policia",
        tramite=Opcion("0", "(crawler)"),
        documento="nie",
        campos=("nie", "nombre", "nacionalidad"),
    )


def modo_crawl(nombre: str | None) -> int:
    from cita_watcher.salida import PreviaFallida, comprobar_salida

    catalogo = cargar_tramites()
    provincias = cargar_provincias()
    if nombre:
        elegidas = [p for p in provincias if p["nombre"] == nombre]
        if not elegidas:
            raise SystemExit(f"{nombre} no está en provincias.toml")
        if not admitida(elegidas[0]):
            raise SystemExit(f"{nombre} usa {elegidas[0]['base_path']}, fuera de la lista cerrada "
                             f"(urls.PREFIJOS_ADMITIDOS); no se toca ICP")
    else:
        elegidas, omitidas = pendientes(provincias, catalogo)
        avisar_omitidas(omitidas)
    if not elegidas:
        print("nada pendiente: no hay provincias objetivo admitidas sin capturar")
        return 0
    prov = elegidas[0]

    with db.conectar() as conn:
        params = parametros.cargar(conn)  # ErrorConfiguracion si falta migrar (0008)
    if (motivo := rechazo_vigente(params.catalogo_pausa_rechazo_s)) is not None:
        print(motivo)
        return 2
    print(f"provincia objetivo: {prov['nombre']} (p={prov['p']}, {prov['base_path']})")

    try:
        s = comprobar_salida()
    except PreviaFallida as exc:
        raise SystemExit(f"comprobación previa: {exc}; no se toca ICP")
    print(f"salida: AS{s.asn} ({s.ip})")

    with db.conectar() as conn:
        permiso = intervalo.reservar(conn, "probar")  # IntervaloNoCumplido si no se cumple el suelo

    with navegador.contexto_recorrido(headless=False) as ctx:
        cliente = ClienteICP(ctx, permiso)
        r = recorrer(cliente, _perfil_crawl(prov["nombre"]), None, hasta="citar", guardar_html=True)

    if r.estado == WAF_RECHAZO:
        tipo = r.detalle.get("tipo")
        print(f"WAF_RECHAZO ({tipo}) en {prov['nombre']} (support {r.support_id}): {r.mensaje or ''}")
        apuntar_rechazo(prov, tipo, r.mensaje)
        horas = params.catalogo_pausa_rechazo_s / 3600
        print(f"  PARA: sin tocar ICP durante {horas:.0f} h (apuntado en {RECHAZO_JSON.name}); "
              f"la provincia no se apunta como fallida")
        return 2
    if r.estado is not None:
        # Sin datos personales en este tramo (no se envía NIE ni nombre): el mensaje de ICP
        # se puede mostrar y guardar tal cual.
        print(f"estado inesperado {r.estado} en {prov['nombre']} (paso {r.paso_alcanzado}); "
              f"mensaje de ICP: {r.mensaje or '(ninguno)'}")
        apuntar_fallida(prov, r.estado, r.paso_alcanzado, r.mensaje)
        print(f"  apuntada en {FALLIDAS_JSON.name}: las tandas se la saltan; "
              f"reintento a mano con --provincia \"{prov['nombre']}\"")
        return 1
    html = r.html.get("citar")
    if not html:
        print("no se guardó el HTML de citar; nada que extraer")
        apuntar_fallida(prov, "SIN_HTML", r.paso_alcanzado, None)
        return 1
    _registrar(catalogo, prov, extraer_tramites(html), fuente="icp")
    quitar_fallida(prov["nombre"])
    return 0


def modo_todas(maximo: int) -> int:
    """Bucle desatendido: una provincia tras otra, esperando el intervalo global entre
    cada una. NO salta el intervalo (sigue siendo `intervalo.reservar` quien manda); solo
    automatiza la espera. Para en seco ante WAF_RECHAZO o un estado inesperado."""
    hechas = 0
    while hechas < maximo:
        elegidas, _ = pendientes(cargar_provincias(), cargar_tramites())
        if not elegidas:
            print("no quedan provincias objetivo admitidas sin capturar")
            return 0
        if hechas > 0:  # antes de la primera no hace falta esperar
            with db.conectar() as conn:  # suelo global y espaciado propio del crawler (tabla parametro)
                falta = intervalo.restante(conn).total_seconds()
                minimo = parametros.cargar(conn).catalogo_espera_s
            espera = max(falta, minimo) + random.uniform(0, 30)
            print(f"esperando {espera:.0f} s (catalogo.espera_s {minimo:.0f} s, suelo global {falta:.0f} s, "
                  f"+ margen)…")
            time.sleep(espera)
        codigo = modo_crawl(None)
        if codigo != 0:
            print("tanda detenida (rechazo o estado inesperado): revisa y reanuda cuando quieras")
            return codigo
        hechas += 1
    print(f"tanda completa: {hechas} provincia(s) capturada(s)")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--bootstrap-provincias", action="store_true", help="offline: genera provincias.toml")
    ap.add_argument("--desde-fixtures", action="store_true", help="offline: trámites de Burgos del fixture")
    ap.add_argument("--provincia", help="fuerza una provincia concreta (por nombre)")
    ap.add_argument("--todas", action="store_true",
                    help="bucle desatendido: una provincia tras otra, esperando el intervalo")
    ap.add_argument("--max", type=int, default=5, dest="maximo",
                    help="provincias por tanda en --todas (por defecto 5)")
    args = ap.parse_args()
    if args.bootstrap_provincias:
        return modo_bootstrap()
    if args.desde_fixtures:
        return modo_fixtures()
    if args.todas:
        return modo_todas(args.maximo)
    return modo_crawl(args.provincia)


if __name__ == "__main__":
    sys.exit(main())