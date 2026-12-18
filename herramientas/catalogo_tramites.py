"""Catálogo provincia ↔ trámites de ICP. Desde la fase 2e-1 (08/12/2026) todo el estado
está en la base (migración 0023, `cita_watcher.datos.catalogo`): provincias y su
`objetivo`, trámites capturados, provincias que fallaron y el último rechazo.

Modos:

- ``--bootstrap-provincias``: OFFLINE. Añade a la base las provincias del fixture del
  index que aún no estén (con su ``p`` y su ``base_path``), con ``objetivo = false`` salvo
  Burgos. No cambia las que ya están. No toca ICP.

- ``--desde-fixtures``: OFFLINE. Registra en la base los trámites de Burgos del fixture
  de ``citar``. Sirve para validar el formato sin tocar ICP.

- (por defecto) CRAWL incremental y pausado. Coge la siguiente provincia con
  ``objetivo`` que aún no esté capturada ni haya fallado (o la de ``--provincia``), carga
  su ``citar`` con el navegador honesto (reutiliza ``flujo.recorrer`` hasta ``citar``),
  extrae los trámites estáticos y los guarda en la base (nunca borra: lo que deja de verse
  queda «ausente»). **Un recorrido por ejecución**, respetando el suelo global entre
  consultas (``intervalo.minimo_s``) y parando ante ``WAF_RECHAZO``. Con ``--todas``,
  además, al menos ``catalogo.espera_s`` entre provincias; tras un ``WAF_RECHAZO``
  (también el «Too Many Requests» del 29/11/2026) no se vuelve a tocar ICP hasta pasado
  ``catalogo.pausa_rechazo_s`` (tabla ``catalogo_rechazo``). Toca ICP real: **lo ejecuta
  el usuario** (CLAUDE.md, «Reglas para ICP»).

- ``--reconocer PROVINCIA --tramite ALIAS`` (fase 2e-2): RECONOCIMIENTO de un trámite.
  Resuelve el alias en esa provincia con el catálogo de la base (código y texto de su
  desplegable; antes hay que capturar su ``citar`` con ``--provincia``) y recorre
  index → citar → acInfo → acEntrada, **y para ahí**: no escribe ni envía el formulario,
  no consulta citas y no lleva datos de ningún titular. Desde la 2f-1 (0025) compara el
  formulario con los perfiles de esa provincia y ese código: si coincide, el perfil pasa
  a «acentrada»; si no, enseña la diferencia y no cambia nada. Abre un navegador nuevo:
  respeta ``sesion.nueva_min_s`` (0015) como ``probar`` (el ``challenge_f5`` del
  14/12/2026 llegó tras lanzar varios seguidos). Guarda el HTML ofuscado de cada
  página en ``capturas-prueba/reconocimiento/<provincia>-<alias>/`` (fuera de git
  hasta revisarlo; ``CITA_RECONOCIMIENTO_DIR`` lo cambia) e imprime los campos de acEntrada. Mismas reglas que el crawl:
  comprobación de salida, suelo global, pausa tras ``WAF_RECHAZO``. Toca ICP real: **lo
  ejecuta el usuario**.

Madrid (/icpplustiem) y Barcelona (/icpplustieb) están en la lista cerrada desde la 2e-2,
pero sin verificar para vigilar (``urls.PREFIJOS_VIGILANCIA``): las tandas no las cogen;
se capturan y se reconocen a mano con ``--provincia`` y ``--reconocer``.

Los trámites son datos públicos (nombres y códigos del desplegable): sin datos personales.
"""

from __future__ import annotations

import argparse
import datetime as dt
import os
import random
import re
import sys
import time
import unicodedata
from pathlib import Path

from cita_watcher import db
from cita_watcher.datos import catalogo, parametros
from cita_watcher.datos import perfiles as datos_perfiles
from cita_watcher.icp import intervalo, navegador, urls
from cita_watcher.icp.clasificador import WAF_RECHAZO
from cita_watcher.icp.cliente import ClienteICP
from cita_watcher.icp.flujo import recorrer
from cita_watcher.icp.pagina import analizar
from cita_watcher.perfiles import OFICINA_PRESELECCIONADA, Opcion, Perfil, diferencias_acentrada

RAIZ = Path(__file__).resolve().parents[1]
FIXTURES = RAIZ / "tests" / "fixtures" / "icp"
# Fuera de git (capturas-prueba/ está en .gitignore): se revisa antes de pasar a fixtures.
# catalogo.sh lo apunta a /out/reconocimiento (capturas-prueba/ del repo).
RECONOCIMIENTO = Path(os.environ.get("CITA_RECONOCIMIENTO_DIR") or RAIZ / "capturas-prueba" / "reconocimiento")
TAGS_FORMULARIO = {"input", "select", "textarea", "button"}
ATRIBUTOS_CAMPO = ("type", "name", "maxlength", "disabled", "readonly")
TIPOS_CON_VALOR = {"radio", "checkbox", "submit", "button"}  # ni texto (puede venir relleno) ni ocultos (tokens)
LITERALES = ("lit_", "alert_")  # ocultos con los textos de la página, no son campos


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


def campos_formulario(html: str) -> list[dict]:
    """Campos del formulario de una página (para acEntrada en el reconocimiento): id,
    etiqueta, etiqueta HTML y atributos; de los desplegables, cuántas opciones y las
    primeras; el value solo de radios, casillas y botones (los de texto pueden venir
    rellenos y los ocultos llevan tokens). Sin los ocultos que son textos (lit_*, alert_*)."""
    p = analizar(html)
    campos = []
    for id_, attrs in p.elementos.items():
        tag = attrs.get("_tag")
        if tag not in TAGS_FORMULARIO or id_.startswith(LITERALES):
            continue
        campo = {"id": id_, "tag": tag, "etiqueta": p.etiquetas.get(id_)}
        campo.update({a: attrs[a] for a in ATRIBUTOS_CAMPO if a in attrs})
        if (tag == "input" and attrs.get("type", "text") in TIPOS_CON_VALOR) or tag == "button":
            if "value" in attrs:
                campo["value"] = attrs["value"]
        if tag == "select":
            opciones = p.desplegables.get(id_, [])
            campo["opciones"] = len(opciones)
            campo["primeras"] = [f"{o.valor}={o.texto}" for o in opciones[:3]]
        campos.append(campo)
    return campos


def _slug(texto: str) -> str:
    plano = unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", plano.lower()).strip("-")


def guardar_reconocimiento(destino: Path, html: dict[str, str]) -> list[Path]:
    """HTML ofuscado de cada paso, numerado en el orden del recorrido."""
    destino.mkdir(parents=True, exist_ok=True)
    escritos = []
    for paso, contenido in html.items():
        n = urls.PAGINAS.index(paso) + 1 if paso in urls.PAGINAS else 0
        fichero = destino / f"{n:02d}-{paso.removesuffix('.html')}.html"
        fichero.write_text(contenido, encoding="utf-8")
        escritos.append(fichero)
    return escritos


# --- estado del catálogo: en la base (migración 0023, fase 2e-1) ---
#
# Provincias, trámites capturados, fallidas y el último rechazo viven en las tablas
# provincia, provincia_tramite y catalogo_rechazo (cita_watcher.datos.catalogo). Los
# ficheros de herramientas/catalogo/ quedan como semilla: `python -m cita_watcher catalogo
# importar herramientas/catalogo/tramites.json --provincias herramientas/catalogo/provincias.toml --aplicar`.


def rechazo_vigente(conn, pausa_s: float) -> str | None:
    """Motivo para no tocar ICP si el último rechazo es de hace menos de `pausa_s`."""
    ultimo = catalogo.ultimo_rechazo(conn)
    if ultimo is None:
        return None
    instante, provincia, tipo = ultimo
    hasta = instante + dt.timedelta(seconds=pausa_s)
    if dt.datetime.now(dt.UTC) >= hasta:
        return None
    return (f"último WAF_RECHAZO del crawler ({tipo or 'rechazo'}) en {provincia} a las "
            f"{instante.astimezone(dt.UTC).isoformat(timespec='minutes')} UTC: sin tocar ICP hasta "
            f"{hasta.astimezone(dt.UTC).isoformat(timespec='minutes')} UTC (catalogo.pausa_rechazo_s)")


def avisar_omitidas(omitidas: list) -> None:
    if omitidas:
        print("sin verificar o fuera de la lista cerrada (las tandas no las tocan; a mano con --provincia): " + ", ".join(f"{p.nombre} ({p.base_path})" for p in omitidas))


def avisar_fallidas(conn) -> None:
    fallidas = [f for f in catalogo.provincias(conn) if f.fallo_estado]
    if fallidas:
        print("fallaron antes (las tandas se las saltan; reintento con --provincia): "
              + ", ".join(f"{f.nombre} ({f.fallo_estado}, {f.fallo_instante:%Y-%m-%d})" for f in fallidas))


# --- modos ---

def modo_bootstrap() -> int:
    """Provincias del fixture del index que aún no estén en la base (nunca cambia las que ya
    están ni su `objetivo`); nacen con objetivo = false salvo Burgos."""
    provincias = extraer_provincias((FIXTURES / "01-index.html").read_text(encoding="utf-8"))
    with db.conectar() as conn:
        existentes = {f.nombre for f in catalogo.provincias(conn)}
        nuevas = [dict(p, objetivo=p["nombre"] == "Burgos") for p in provincias if p["nombre"] not in existentes]
        catalogo.guardar_provincias(conn, nuevas)
    print(f"{len(nuevas)} provincias nuevas en la base ({len(provincias)} en el index)")
    return 0


def modo_fixtures() -> int:
    tramites = extraer_tramites((FIXTURES / "02-citar.html").read_text(encoding="utf-8"))
    with db.conectar() as conn:
        previa = catalogo.registrar_captura(conn, "Burgos", tramites, fuente="fixture")
    print(f"  Burgos: {len(tramites)} trámites del fixture ({previa.cuenta(catalogo.NUEVO)} nuevos, "
          f"{previa.cuenta(catalogo.CAMBIADO)} cambiados, {previa.cuenta(catalogo.AUSENTE)} que ya no aparecen)")
    return 0


def _perfil_reconocer(nombre: str, alias: str, resuelto: catalogo.Resuelto) -> Perfil:
    # Perfil de un solo uso con el código y el texto del desplegable de esa provincia.
    return Perfil(
        id=f"reconocer-{alias}",
        provincia=nombre,
        oficina=Opcion(*OFICINA_PRESELECCIONADA),
        grupo_tramite=resuelto.grupo,
        tramite=Opcion(resuelto.codigo, resuelto.texto),
        documento="nie",
        campos=("nie", "nombre", "nacionalidad"),
    )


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

    with db.conectar() as conn:
        db.comprobar_migraciones(conn)  # el catálogo está en la base desde la 0023
        if nombre:
            prov = catalogo.provincia(conn, nombre)
            if prov is None:
                raise SystemExit(f"{nombre} no está en la base (catalogo importar … --provincias)")
            if not prov.admitida:
                raise SystemExit(f"{nombre} usa {prov.base_path}, fuera de la lista cerrada "
                                 f"(urls.PREFIJOS_ADMITIDOS); no se toca ICP")
        else:
            elegidas, omitidas = catalogo.pendientes(conn)
            avisar_omitidas(omitidas)
            avisar_fallidas(conn)
            if not elegidas:
                print("nada pendiente: no hay provincias objetivo admitidas sin capturar")
                return 0
            prov = elegidas[0]
        params = parametros.cargar(conn)  # ErrorConfiguracion si falta migrar (0008)
        motivo = rechazo_vigente(conn, params.catalogo_pausa_rechazo_s)
    if motivo is not None:
        print(motivo)
        return 2
    print(f"provincia objetivo: {prov.nombre} (p={prov.p}, {prov.base_path})")

    try:
        s = comprobar_salida()
    except PreviaFallida as exc:
        raise SystemExit(f"comprobación previa: {exc}; no se toca ICP")
    print(f"salida: AS{s.asn} ({s.ip})")

    with db.conectar() as conn:
        permiso = intervalo.reservar(conn, "probar")  # IntervaloNoCumplido si no se cumple el suelo

    try:
        with navegador.contexto_recorrido(headless=False) as ctx:
            cliente = ClienteICP(ctx, permiso)
            r = recorrer(cliente, _perfil_crawl(prov.nombre), None, hasta="citar", guardar_html=True,
                         prefijos=urls.PREFIJOS_ADMITIDOS)
    finally:
        with db.conectar() as conn:
            intervalo.terminar(conn, permiso)  # su plaza queda libre (0031)

    if r.estado == WAF_RECHAZO:
        tipo = r.detalle.get("tipo")
        print(f"WAF_RECHAZO ({tipo}) en {prov.nombre} (support {r.support_id}): {r.mensaje or ''}")
        with db.conectar() as conn:
            catalogo.apuntar_rechazo(conn, prov.nombre, tipo, r.mensaje)
        horas = params.catalogo_pausa_rechazo_s / 3600
        print(f"  PARA: sin tocar ICP durante {horas:.0f} h (apuntado en catalogo_rechazo); "
              f"la provincia no se apunta como fallida")
        return 2
    if r.estado is not None:
        # Sin datos personales en este tramo (no se envía NIE ni nombre): el mensaje de ICP
        # se puede mostrar y guardar tal cual.
        print(f"estado inesperado {r.estado} en {prov.nombre} (paso {r.paso_alcanzado}); "
              f"mensaje de ICP: {r.mensaje or '(ninguno)'}")
        with db.conectar() as conn:
            catalogo.apuntar_fallo(conn, prov.nombre, r.estado, r.paso_alcanzado, r.mensaje)
        print(f"  apuntada como fallida en la base: las tandas se la saltan; "
              f"reintento a mano con --provincia \"{prov.nombre}\"")
        return 1
    html = r.html.get("citar")
    if not html:
        print("no se guardó el HTML de citar; nada que extraer")
        with db.conectar() as conn:
            catalogo.apuntar_fallo(conn, prov.nombre, "SIN_HTML", r.paso_alcanzado, None)
        return 1
    tramites = extraer_tramites(html)
    with db.conectar() as conn:  # también borra el fallo anterior, si lo había
        previa = catalogo.registrar_captura(conn, prov.nombre, tramites, fuente="icp")
    print(f"  {prov.nombre}: {len(tramites)} trámites guardados en la base ({previa.cuenta(catalogo.NUEVO)} nuevos, "
          f"{previa.cuenta(catalogo.CAMBIADO)} cambiados, {previa.cuenta(catalogo.AUSENTE)} que ya no aparecen)")
    for c in previa.de_tipo(catalogo.CAMBIADO) + previa.de_tipo(catalogo.AUSENTE):
        print(f"    {c.tipo}: {c.codigo} · {c.texto}" + (f" (antes: {c.antes})" if c.antes else ""))
    return 0


def modo_reconocer(nombre: str, alias: str) -> int:
    from cita_watcher.salida import PreviaFallida, comprobar_salida

    with db.conectar() as conn:
        db.comprobar_migraciones(conn)
        prov = catalogo.provincia(conn, nombre)
        if prov is None:
            raise SystemExit(f"{nombre} no está en la base (catalogo importar … --provincias)")
        if not prov.admitida:
            raise SystemExit(f"{nombre} usa {prov.base_path}, fuera de la lista cerrada "
                             f"(urls.PREFIJOS_ADMITIDOS); no se toca ICP")
        if not any(t.alias == alias for t in catalogo.tramites(conn)):
            raise SystemExit(f"no existe el trámite {alias} (python -m cita_watcher tramite listar)")
        resuelto = catalogo.resolver(conn, alias, nombre)
        if resuelto is None:
            raise SystemExit(f"{nombre} no tiene en su catálogo ningún código de {alias}; si no se ha "
                             f"capturado su citar: --provincia \"{nombre}\"")
        params = parametros.cargar(conn)
        motivo = rechazo_vigente(conn, params.catalogo_pausa_rechazo_s)
    if motivo is not None:
        print(motivo)
        return 2
    print(f"reconocimiento: {alias} en {prov.nombre} (p={prov.p}, {prov.base_path}), código {resuelto.codigo} · "
          f"{resuelto.texto}; hasta acEntrada, sin escribir ni enviar nada")

    try:
        s = comprobar_salida()
    except PreviaFallida as exc:
        raise SystemExit(f"comprobación previa: {exc}; no se toca ICP")
    print(f"salida: AS{s.asn} ({s.ip})")

    with db.conectar() as conn:
        # IntervaloNoCumplido o SesionNuevaNoCumplida si no se cumple el suelo o el mínimo
        # entre navegadores nuevos (sesion.nueva_min_s): no se toca ICP.
        permiso = intervalo.reservar(conn, "probar", sesion_nueva=True)

    try:
        with navegador.contexto_recorrido(headless=False) as ctx:
            cliente = ClienteICP(ctx, permiso)
            r = recorrer(cliente, _perfil_reconocer(prov.nombre, alias, resuelto), None, hasta="acEntrada",
                         guardar_html=True, prefijos=urls.PREFIJOS_ADMITIDOS)
    finally:
        with db.conectar() as conn:
            intervalo.terminar(conn, permiso)  # su plaza queda libre (0031)

    destino = RECONOCIMIENTO / f"{_slug(prov.nombre)}-{alias}"
    for f in guardar_reconocimiento(destino, r.html):
        print(f"  guardado (ofuscado): {f}")
    if r.estado == WAF_RECHAZO:
        tipo = r.detalle.get("tipo")
        print(f"WAF_RECHAZO ({tipo}) en {prov.nombre} (support {r.support_id}): {r.mensaje or ''}")
        with db.conectar() as conn:
            catalogo.apuntar_rechazo(conn, prov.nombre, tipo, r.mensaje)
        print(f"  PARA: sin tocar ICP durante {params.catalogo_pausa_rechazo_s / 3600:.0f} h (catalogo_rechazo)")
        return 2
    if r.estado is not None:
        # Sin datos personales en este tramo: el mensaje de ICP se puede mostrar tal cual.
        print(f"estado {r.estado} en {r.paso_alcanzado}; mensaje de ICP: {r.mensaje or '(ninguno)'}; "
              f"motivo: {r.detalle.get('motivo') or '-'}")
        return 1
    print(f"llegó a {r.paso_alcanzado}. Campos de acEntrada:")
    for c in campos_formulario(r.html.get("acEntrada", "")):
        extra = {k: v for k, v in c.items() if k not in ("id", "tag", "etiqueta")}
        print(f"  {c['tag']:8} {c['id']:24} {c['etiqueta'] or '':40} {extra}")
    with db.conectar() as conn:
        conciliar_perfiles(conn, prov.nombre, resuelto.codigo, r.html.get("acEntrada", ""))
    return 0


def conciliar_perfiles(conn, provincia: str, codigo: str, html: str) -> list[tuple[str, list[str]]]:
    """Perfiles vigentes de esa provincia y ese código frente al formulario de acEntrada:
    el que coincide sube a «acentrada» (nunca baja); el que no, se enseña con sus
    diferencias y no se cambia (corregirlo es una versión nueva: `perfil importar`)."""
    resultado = []
    candidatos = [p for p in datos_perfiles.listar(conn, provincia) if p.tramite.codigo == codigo]
    if not candidatos:
        print(f"ningún perfil de {provincia} con el código {codigo}: nada que marcar")
    for p in candidatos:
        diferencias = diferencias_acentrada(p, html)
        resultado.append((p.id, diferencias))
        if diferencias:
            print(f"perfil {p.id}: NO coincide con acEntrada; no se marca. " + "; ".join(diferencias))
        elif p.version_id is not None and datos_perfiles.subir_verificacion(conn, p.version_id, "acentrada"):
            print(f"perfil {p.id}: coincide con acEntrada; verificado hasta acEntrada")
        else:
            print(f"perfil {p.id}: coincide con acEntrada (ya estaba verificado: {p.verificacion})")
    return resultado


def modo_todas(maximo: int) -> int:
    """Bucle desatendido: una provincia tras otra, esperando el intervalo global entre
    cada una. NO salta el intervalo (sigue siendo `intervalo.reservar` quien manda); solo
    automatiza la espera. Para en seco ante WAF_RECHAZO o un estado inesperado."""
    hechas = 0
    while hechas < maximo:
        with db.conectar() as conn:
            elegidas, _ = catalogo.pendientes(conn)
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
    ap.add_argument("--reconocer", metavar="PROVINCIA",
                    help="reconocimiento hasta acEntrada de --tramite en esa provincia (2e-2)")
    ap.add_argument("--tramite", metavar="ALIAS", help="alias del trámite para --reconocer")
    ap.add_argument("--todas", action="store_true",
                    help="bucle desatendido: una provincia tras otra, esperando el intervalo")
    ap.add_argument("--max", type=int, default=5, dest="maximo",
                    help="provincias por tanda en --todas (por defecto 5)")
    args = ap.parse_args()
    if args.bootstrap_provincias:
        return modo_bootstrap()
    if args.desde_fixtures:
        return modo_fixtures()
    if args.reconocer or args.tramite:
        if not (args.reconocer and args.tramite):
            ap.error("--reconocer y --tramite van juntos")
        return modo_reconocer(args.reconocer, args.tramite)
    if args.todas:
        return modo_todas(args.maximo)
    return modo_crawl(args.provincia)


if __name__ == "__main__":
    sys.exit(main())