"""Vistas de las fases 2a a 2c: búsquedas (§6.1), consultas de una búsqueda (móvil), nueva
búsqueda (§6.2), activar y pausar, horario de una búsqueda (§6.3) y clientes (§6.4, §6.5).

Formularios con POST + 303 (PRG); errores de validación con 422 y el formulario relleno.
Toda escritura va por panel.servicios (cita_watcher.datos).
"""

from __future__ import annotations

import logging
import mimetypes
import re
from datetime import datetime, time
from pathlib import Path

import psycopg
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_not_required
from django.http import FileResponse, Http404, HttpRequest, HttpResponse, HttpResponseRedirect, QueryDict
from django.shortcuts import render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from cita_watcher import config, db
from cita_watcher.datos import titulares
from cita_watcher.datos.busquedas import ACCIONES, DETECTAR, RESERVAR
from cita_watcher.datos.contacto import enmascarar_email, enmascarar_movil
from cita_watcher.datos.nie import enmascarar_nie
from cita_watcher.datos.horarios import Horario
from cita_watcher.errores import ErrorMigracion, ErrorUsuario
from cita_watcher.tiempo import MADRID
from panel import formato, lecturas, lecturas_motores, servicios
from panel.bd import conectar
from panel.filtros import (
    PERIODOS,
    Periodo,
    controles_pagina,
    enlace,
    leer_pagina,
    leer_periodo,
    fecha_iso,
    opciones_filtro,
    opciones_periodo,
)

log = logging.getLogger(__name__)

PARAMETROS_PERIODO = ("periodo", "desde", "hasta")
# Mensajes de datos.busquedas.alta que son del campo «nombre».
ERRORES_NOMBRE = ("nombre de búsqueda no válido", "ya existe la búsqueda")


def _ver_otra(url: str) -> HttpResponseRedirect:
    """303 See Other: tras un POST, el navegador pide la siguiente página con GET (PRG)."""
    respuesta = HttpResponseRedirect(url)
    respuesta.status_code = 303
    return respuesta


def _volver(request: HttpRequest, por_defecto: str) -> str:
    """Destino tras un POST: la vista de la que venía (con sus filtros), si es del CMS."""
    destino = request.POST.get("volver", "")
    if destino.startswith("/") and url_has_allowed_host_and_scheme(destino, allowed_hosts={request.get_host()}):
        return destino
    return por_defecto


def _detalle(get: QueryDict, conn: psycopg.Connection, fila: lecturas.FilaBusqueda,
             periodo: Periodo) -> dict[str, object]:
    """Panel de consultas de una búsqueda: filtros con recuento, tabla y paginación. `get`,
    ya con solo parámetros validados."""
    claves = [c for c, _ in lecturas.FILTROS_CONSULTA]
    filtro = get.get("c_estado") if get.get("c_estado") in claves else "todos"
    cuentas = lecturas.cuentas_consultas(conn, fila.nombre, periodo)
    pagina = leer_pagina(get, "c", cuentas[filtro])
    filas = lecturas.consultas(conn, fila.nombre, periodo, filtro, pagina.tam, pagina.offset)
    if fila.ultima_consulta is None:
        vacio = "Esta búsqueda no se ha consultado nunca" + (": no tiene horario." if fila.estado == "sin_horario" else ".")
    elif filtro == "todos":
        vacio = "Ninguna consulta en el periodo."
    else:
        vacio = "Ninguna consulta con este estado en el periodo."
    return {
        "fila": fila,
        "filtros": opciones_filtro(get, "c_estado", lecturas.FILTROS_CONSULTA, cuentas, filtro, quitar=("c_pag",)),
        "consultas": filas,
        "vacio": vacio,
        "paginacion": controles_pagina(get, "c", pagina),
    }


@require_GET
def busquedas(request: HttpRequest) -> HttpResponse:
    request.seccion = "busquedas"  # type: ignore[attr-defined]
    get = request.GET
    ahora = lecturas.ahora_madrid()
    periodo = leer_periodo(get, ahora.date())
    with conectar() as conn:
        filas = lecturas.busquedas_del_periodo(conn, periodo, ahora)
        indicadores = lecturas.indicadores(conn, periodo)
        claves = [c for c, _ in lecturas.FILTROS_BUSQUEDA]
        filtro = get.get("estado") if get.get("estado") in claves else "todas"
        # Enlaces solo con parámetros validados (03/12/2026, como en clientes).
        get = _parametros_validos(
            get, ("b", "c"), **_periodo_valido(get),
            estado=filtro if filtro != "todas" else "",
            busqueda=get.get("busqueda", "") if get.get("busqueda") in {f.nombre for f in filas} else "",
            c_estado=get.get("c_estado", "") if get.get("c_estado") in {c for c, _ in lecturas.FILTROS_CONSULTA} else "",
        )
        cuentas = {c: sum(1 for f in filas if c == "todas" or f.estado == c) for c in claves}
        visibles = [f for f in filas if filtro == "todas" or f.estado == filtro]
        pagina = leer_pagina(get, "b", len(visibles))
        en_pagina = visibles[pagina.offset : pagina.offset + pagina.tam]
        por_nombre = {f.nombre: f for f in filas}
        seleccion = por_nombre.get(get.get("busqueda", "")) or (en_pagina[0] if en_pagina else None)
        detalle = _detalle(get, conn, seleccion, periodo) if seleccion else None
    solo_periodo = {k: v for k, v in get.items() if k in PARAMETROS_PERIODO}
    for f in en_pagina:
        f.url_sel = enlace(get, busqueda=f.nombre, c_estado=None, c_pag=None)  # type: ignore[attr-defined]
        f.url_movil = reverse("panel:consultas", args=[f.nombre]) + enlace(solo_periodo)  # type: ignore[attr-defined]
    contexto = {
        "ruta": "búsquedas",
        "periodo": periodo,
        "periodos": opciones_periodo(get, periodo, quitar=("b_pag", "c_pag")),
        "ocultos_periodo": [(k, v) for k, v in sorted(get.items()) if k not in (*PARAMETROS_PERIODO, "b_pag", "c_pag")],
        "indicadores": indicadores,
        "filtros": opciones_filtro(get, "estado", lecturas.FILTROS_BUSQUEDA, cuentas, filtro, quitar=("b_pag",)),
        "filas": en_pagina,
        "seleccion": seleccion,
        "detalle": detalle,
        "paginacion": controles_pagina(get, "b", pagina),
        "volver": request.path + (enlace(get) if get else ""),
    }
    return render(request, "panel/busquedas.html", contexto)


@require_GET
def consultas(request: HttpRequest, nombre: str) -> HttpResponse:
    """Consultas de una búsqueda en pantalla propia (móvil, §6.1)."""
    request.seccion = "busquedas"  # type: ignore[attr-defined]
    get = request.GET
    ahora = lecturas.ahora_madrid()
    periodo = leer_periodo(get, ahora.date())
    with conectar() as conn:
        fila = next((f for f in lecturas.busquedas_del_periodo(conn, periodo, ahora) if f.nombre == nombre), None)
        if fila is None:
            raise Http404("no existe esa búsqueda")
        get = _parametros_validos(
            get, ("c",), **_periodo_valido(get),
            c_estado=get.get("c_estado", "") if get.get("c_estado") in {c for c, _ in lecturas.FILTROS_CONSULTA} else "",
        )
        detalle = _detalle(get, conn, fila, periodo)
    solo_periodo = {k: v for k, v in get.items() if k in PARAMETROS_PERIODO}
    contexto = {
        "ruta": f"búsquedas / {nombre}",
        "periodo": periodo,
        "periodos": opciones_periodo(get, periodo, quitar=("c_pag",)),
        "ocultos_periodo": [(k, v) for k, v in sorted(get.items()) if k not in (*PARAMETROS_PERIODO, "c_pag")],
        "detalle": detalle,
        "url_volver": reverse("panel:busquedas") + enlace({**solo_periodo, "busqueda": nombre}),
    }
    return render(request, "panel/consultas.html", contexto)


def _opciones_nueva(conn: psycopg.Connection) -> dict[str, object]:
    clientes = lecturas.clientes(conn)
    por_provincia: dict[str, list[lecturas.Tramite]] = {}
    for t in sorted(lecturas.tramites(conn).values(), key=lambda t: (t.provincia, t.perfil)):
        por_provincia.setdefault(t.provincia, []).append(t)
    return {
        "sin_busqueda": [c for c in clientes if c.busquedas == 0],
        "con_busqueda": [c for c in clientes if c.busquedas > 0],
        "por_provincia": por_provincia,
        "motores": lecturas_motores.nombres(conn),  # 4b: con más de uno, se elige
    }


@require_http_methods(["GET", "POST"])
def nueva(request: HttpRequest) -> HttpResponse:
    """Paso 2 por provincia (2f-2, sin JS): el desplegable de provincia y «Ver sus trámites»
    (POST con paso=provincia, que no crea nada) enseñan los perfiles de esa provincia."""
    request.seccion = "busquedas"  # type: ignore[attr-defined]
    valores = {"cliente": "", "provincia": "", "perfil": "", "nombre": "", "accion": RESERVAR, "motor": "NAS"}
    errores: dict[str, str] = {}
    general: str | None = None
    with conectar() as conn:
        opciones = _opciones_nueva(conn)
    por_provincia: dict[str, list[lecturas.Tramite]] = opciones["por_provincia"]  # type: ignore[assignment]
    alias_validos = {c.alias for c in (*opciones["sin_busqueda"], *opciones["con_busqueda"])}  # type: ignore[misc]
    provincia_de = {t.perfil: p for p, ts in por_provincia.items() for t in ts}
    datos = request.POST if request.method == "POST" else request.GET
    # Solo valores de las listas: lo que se escribe en otro campo (un NIE en «cliente»)
    # nunca vuelve a la página, ni dentro del nombre sugerido.
    valores["cliente"] = datos.get("cliente", "").strip() if datos.get("cliente", "").strip() in alias_validos else ""
    valores["provincia"] = datos.get("provincia", "") if datos.get("provincia") in por_provincia else ""
    if datos.get("accion") in ACCIONES:  # fase 3d (motor 0029)
        valores["accion"] = datos["accion"]
    motores: list[str] = opciones["motores"]  # type: ignore[assignment]
    if datos.get("motor") in motores:  # fase 4b (motor 0032); solo valores de la lista
        valores["motor"] = datos["motor"]
    elif motores and "NAS" not in motores:
        valores["motor"] = motores[0]
    perfil = datos.get("perfil", "").strip()
    if perfil in provincia_de and (not valores["provincia"] or provincia_de[perfil] == valores["provincia"]):
        valores["perfil"] = perfil
        valores["provincia"] = provincia_de[perfil]
    paso_provincia = request.method == "POST" and request.POST.get("paso") == "provincia"
    estado = 200
    if request.method == "POST" and not paso_provincia:
        nombre_escrito = request.POST.get("nombre", "").strip()
        valores["nombre"] = nombre_escrito
        if not valores["cliente"]:
            errores["cliente"] = "Elige un cliente de la lista."
        if not valores["perfil"]:
            errores["perfil"] = "Elige un trámite de la lista."
        if not errores:
            nombre = nombre_escrito or servicios.nombre_sugerido(valores["perfil"], valores["cliente"])
            try:
                servicios.alta(nombre, valores["perfil"], valores["cliente"], valores["accion"], valores["motor"])
            except ErrorUsuario as exc:
                texto = str(exc)
                if texto.startswith(ERRORES_NOMBRE):
                    errores["nombre"] = texto[0].upper() + texto[1:] + "."
                else:
                    general = texto[0].upper() + texto[1:] + "."
            else:
                messages.success(request, f"Búsqueda {nombre} creada, inactiva y sin horario: define su ventana.")
                return _ver_otra(reverse("panel:horario", args=[nombre]))
        estado = 422
    elif paso_provincia:
        valores["nombre"] = request.POST.get("nombre", "").strip()[:40]
    sugerido = (
        servicios.nombre_sugerido(valores["perfil"], valores["cliente"])
        if valores["perfil"] and valores["cliente"] else None
    )
    contexto = {
        "ruta": "búsquedas / nueva",
        "sin_busqueda": opciones["sin_busqueda"],
        "con_busqueda": opciones["con_busqueda"],
        "provincias": sorted(por_provincia),
        "tramites_provincia": por_provincia.get(valores["provincia"], []),
        "valores": valores,
        "errores": errores,
        "general": general,
        "sugerido": sugerido,
        "cliente_con_busqueda": valores["cliente"] in {c.alias for c in opciones["con_busqueda"]},  # type: ignore[attr-defined]
        "lista_motores": motores,
    }
    return render(request, "panel/busqueda_nueva.html", contexto, status=estado)


def _cambiar(request: HttpRequest, nombre: str, activar: bool) -> HttpResponse:
    try:
        r = servicios.activar(nombre) if activar else servicios.pausar(nombre)
    except ErrorUsuario as exc:
        messages.error(request, f"{exc}.")
    else:
        if r.cambiadas:
            messages.success(request, f"{nombre}: {'activada' if activar else 'pausada'}.")
        else:
            messages.info(request, f"{nombre}: ya estaba {'activa' if activar else 'pausada'}.")
    return _ver_otra(_volver(request, reverse("panel:busquedas")))


@require_POST
def accion(request: HttpRequest, nombre: str) -> HttpResponse:
    """Qué hace la búsqueda ante una cita (fase 3d, motor 0029). Vigilar lo aplica en la
    consulta siguiente; una reserva ya en curso sigue hasta terminar."""
    nueva = request.POST.get("accion", "")
    try:
        cambiada = servicios.cambiar_accion(nombre, nueva)
    except ErrorUsuario as exc:
        messages.error(request, f"{exc}.")
    else:
        texto = TEXTO_ACCION[nueva]
        if cambiada:
            messages.success(request, f"{nombre}: ante una cita, {texto}.")
        else:
            messages.info(request, f"{nombre}: ya estaba en «{texto}».")
    return _ver_otra(_volver(request, reverse("panel:busquedas")))


TEXTO_ACCION = {RESERVAR: "reservar", DETECTAR: "solo avisar"}


@require_POST
def motor(request: HttpRequest, nombre: str) -> HttpResponse:
    """La pasa a otro motor (fase 4b, motor 0032). Si el destino no late, se hace igual y
    se avisa: no se vigila hasta que vuelva."""
    destino = request.POST.get("motor", "")[:40].strip().upper()
    try:
        cambiada = servicios.cambiar_motor(nombre, destino)
    except ErrorUsuario as exc:
        messages.error(request, f"{exc}.")
    else:
        if not cambiada:
            messages.info(request, f"{nombre}: ya la vigilaba {destino}.")
        else:
            with conectar() as conn:
                vivo = lecturas_motores.late(conn, destino)
            if vivo:
                messages.success(request, f"{nombre}: ahora la vigila {destino}.")
            else:
                messages.warning(request, f"{nombre}: ahora es de {destino}, pero ese motor no late: "
                                          "no se vigilará hasta que vuelva.")
    return _ver_otra(_volver(request, reverse("panel:busquedas")))


@require_POST
def activar(request: HttpRequest, nombre: str) -> HttpResponse:
    return _cambiar(request, nombre, activar=True)


@require_POST
def pausar(request: HttpRequest, nombre: str) -> HttpResponse:
    return _cambiar(request, nombre, activar=False)


PATRON_HORA = re.compile(r"(\d{1,2}):(\d{2})(?::\d{2})?")
DIAS_FORMULARIO = [(d, lecturas.DIAS_LETRA[d], lecturas.DIAS_NOMBRE[d]) for d in range(1, 8)]


def _hora(texto: str) -> time | None:
    m = PATRON_HORA.fullmatch(texto.strip())
    if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
        return None
    return time(int(m.group(1)), int(m.group(2)))


def _instante(texto: str) -> datetime | None:
    """`datetime-local` («2026-12-09T08:00») como hora de Madrid."""
    try:
        local = datetime.fromisoformat(texto.strip())
    except ValueError:
        return None
    return local.replace(tzinfo=MADRID) if local.tzinfo is None else None


def _mayuscula(texto: str) -> str:
    return texto[:1].upper() + texto[1:]


@require_http_methods(["GET", "POST"])
def horario(request: HttpRequest, nombre: str) -> HttpResponse:
    """Ventana de una búsqueda (§6.3): ver, establecer ahora o programar, e historial.

    Solo la ventana (días y horas): intervalo y jitter son legado y no se piden.
    """
    request.seccion = "busquedas"  # type: ignore[attr-defined]
    ahora = lecturas.ahora_madrid()
    with conectar() as conn:
        pantalla = lecturas.horario(conn, nombre)
    if pantalla is None:
        raise Http404("no existe esa búsqueda")
    errores: dict[str, str] = {}
    general: str | None = None
    if request.method == "POST":
        post = request.POST
        valores = {
            "dias": [d for d in post.getlist("dias") if d in {"1", "2", "3", "4", "5", "6", "7"}],
            "desde": post.get("desde", "").strip(),
            "hasta": post.get("hasta", "").strip(),
            "efectiva": "programar" if post.get("efectiva") == "programar" else "ahora",
            "cuando": post.get("cuando", "").strip(),
        }
        dias = tuple(sorted({int(d) for d in valores["dias"]}))
        if not dias:
            errores["dias"] = "Elige al menos un día."
        desde, hasta = _hora(valores["desde"]), _hora(valores["hasta"])
        if desde is None:
            errores["desde"] = "Hora no válida: HH:MM entre 00:00 y 23:59."
        if hasta is None:
            errores["hasta"] = "Hora no válida: HH:MM entre 00:00 y 23:59."
        elif desde is not None and desde >= hasta:
            errores["hasta"] = "Tiene que ser posterior a «desde»: la ventana no cruza la medianoche."
        efectivo = None
        if valores["efectiva"] == "programar":
            efectivo = _instante(valores["cuando"])
            if efectivo is None:
                errores["cuando"] = "Indica la fecha y la hora (de Madrid) en que empieza a regir."
            elif efectivo <= ahora:
                errores["cuando"] = "Tiene que ser una fecha futura; para que rija ya, elige «Ahora»."
        # Solo vuelve a la página lo que es válido: lo escrito en un campo equivocado (un NIE,
        # un nombre) nunca se repite en el formulario de error.
        valores["desde"] = f"{desde:%H:%M}" if desde else ""
        valores["hasta"] = f"{hasta:%H:%M}" if hasta else ""
        cuando = _instante(valores["cuando"])
        valores["cuando"] = f"{cuando:%Y-%m-%dT%H:%M}" if cuando else ""
        if pantalla.programado is not None:
            general = (f"Ya hay un cambio programado para el {formato.fecha_corta(pantalla.programado.desde)}: "
                       "cancélalo antes de guardar otra ventana.")
        if not errores and general is None:
            assert desde is not None and hasta is not None
            nueva = Horario(dias, desde, hasta)
            try:
                instante = servicios.establecer_horario(nombre, nueva, efectivo)
            except ErrorUsuario as exc:
                general = _mayuscula(str(exc)) + "."
            else:
                cuando = "desde ahora" if efectivo is None else f"desde el {formato.fecha_corta(instante)}"
                messages.success(request, f"{nombre}: ventana {lecturas.describir_ventana(nueva)} {cuando}.")
                return _ver_otra(reverse("panel:horario", args=[nombre]))
    else:
        h = pantalla.vigente.horario if pantalla.vigente else None
        valores = {
            "dias": [str(d) for d in (h.dias if h else (1, 2, 3, 4, 5))],
            "desde": f"{h.desde:%H:%M}" if h else "08:00",
            "hasta": f"{h.hasta:%H:%M}" if h else "14:00",
            "efectiva": "ahora",
            "cuando": "",
        }
    contexto = {
        "ruta": f"búsquedas / {nombre} / horario",
        "p": pantalla,
        "valores": valores,
        "errores": errores,
        "general": general,
        "dias_formulario": DIAS_FORMULARIO,
        "minimo_cuando": f"{ahora:%Y-%m-%dT%H:%M}",
        "url_volver": reverse("panel:busquedas") + enlace({"busqueda": nombre}),
    }
    estado = 422 if request.method == "POST" else 200
    return render(request, "panel/horario.html", contexto, status=estado)


@require_POST
def cancelar_programado(request: HttpRequest, nombre: str) -> HttpResponse:
    with conectar() as conn:
        if not lecturas.existe(conn, nombre):
            raise Http404("no existe esa búsqueda")
    try:
        desde = servicios.cancelar_programado(nombre)
    except ErrorUsuario as exc:
        messages.error(request, _mayuscula(str(exc)) + ".")
    else:
        messages.success(request, f"{nombre}: cancelado el cambio programado para el {formato.fecha_corta(desde)}.")
    return _ver_otra(reverse("panel:horario", args=[nombre]))


# --- Clientes (fase 2c, §6.4 y §6.5) --------------------------------------------------------

LONGITUD_BUSQUEDA = 100


@never_cache
@require_http_methods(["GET", "POST"])
def clientes(request: HttpRequest) -> HttpResponse:
    """Listado (§6.4): alias y datos enmascarados; filtros por estado y nacionalidad (GET) y
    búsqueda por alias, NIE o nombre (POST, 03/12/2026).

    Lo buscado puede ser un dato personal: va por POST (ni en la URL ni en el historial ni
    en los logs), se compara dentro de la base (titulares.buscar) y no vuelve a la página."""
    request.seccion = "clientes"  # type: ignore[attr-defined]
    get = request.GET
    clave = config.clave_datos()
    texto = request.POST.get("buscar", "")[:LONGITUD_BUSQUEDA] if request.method == "POST" else ""
    with conectar() as conn:
        filas = lecturas.clientes_listado(conn, clave)
        encontrados = set(titulares.buscar(conn, clave, texto)) if texto.strip() else None
    nacionalidades = sorted({f.nacionalidad for f in filas})
    nac = get.get("nac") if get.get("nac") in nacionalidades else ""
    claves = [c for c, _ in lecturas.FILTROS_CLIENTE]
    filtro = get.get("filtro") if get.get("filtro") in claves else "todos"
    # Enlaces y formularios solo con parámetros válidos: un valor desconocido (un NIE puesto
    # a mano en la URL) no se copia en ellos.
    get = _parametros_validos(get, filtro=filtro if filtro != "todos" else "", nac=nac)
    base = [f for f in filas if (not nac or f.nacionalidad == nac)
            and (encontrados is None or f.alias in encontrados)]
    cuentas = {c: sum(1 for f in base if c in f.filtros) for c in claves}
    visibles = [f for f in base if filtro in f.filtros]
    pagina = leer_pagina(get, "p", len(visibles))
    if encontrados is not None:  # resultados de una búsqueda: todos en una página (sin enlaces que la pierdan)
        en_pagina = visibles
    else:
        en_pagina = visibles[pagina.offset : pagina.offset + pagina.tam]
    por_nac: dict[str, int] = {}
    for f in filas:
        por_nac[f.nacionalidad] = por_nac.get(f.nacionalidad, 0) + 1
    contexto = {
        "ruta": "clientes",
        "filas": en_pagina,
        "total": len(filas),
        "buscando": encontrados is not None,
        "filtro": filtro,
        "nac": nac,
        "nacionalidades": [(n, por_nac[n]) for n in nacionalidades],
        "filtros": opciones_filtro(get, "filtro", lecturas.FILTROS_CLIENTE, cuentas, filtro, quitar=("p_pag",)),
        "paginacion": None if encontrados is not None else controles_pagina(get, "p", pagina),
        "minimo": titulares.MINIMO_NIE,
    }
    return render(request, "panel/clientes.html", contexto)


def _parametros_validos(get: QueryDict, paginas: tuple[str, ...] = ("p",), **validos: str) -> QueryDict:
    """Solo parámetros validados, para enlaces y formularios: los que pasa quien llama (los
    vacíos se quitan) y los de paginación numéricos. Cualquier otro valor de la URL (un NIE
    puesto a mano) no se copia en la página."""
    limpio = QueryDict(mutable=True)
    for clave, valor in validos.items():
        if valor:
            limpio[clave] = valor
    for prefijo in paginas:
        for clave in (f"{prefijo}_tam", f"{prefijo}_pag"):
            if get.get(clave, "").isdigit():
                limpio[clave] = get[clave]
    return limpio


def _periodo_valido(get: QueryDict) -> dict[str, str]:
    """Los parámetros del periodo que leer_periodo entiende, tal como vinieron."""
    validos: dict[str, str] = {}
    if get.get("periodo") in {c for c, _ in PERIODOS}:
        validos["periodo"] = get["periodo"]
    for clave in ("desde", "hasta"):
        if fecha_iso(get.get(clave)):
            validos[clave] = get[clave]
    return validos


def _campos_alta(request: HttpRequest) -> dict[str, str]:
    return {c: request.POST.get(c, "") for c in titulares.CAMPOS_ALTA}


@never_cache
@require_http_methods(["GET", "POST"])
def cliente_nuevo(request: HttpRequest) -> HttpResponse:
    """Alta (§6.5) en dos pasos sin guardar nada en la sesión: «Revisar» valida y enseña el
    resumen enmascarado (los datos viajan en campos ocultos) y «Guardar» valida otra vez y
    guarda. Única excepción al test de datos personales (decisión del 03/12/2026): estas
    respuestas devuelven al navegador lo que la persona acaba de escribir, con no-store."""
    request.seccion = "clientes"  # type: ignore[attr-defined]
    hoy = lecturas.ahora_madrid().date()
    valores = {c: "" for c in titulares.CAMPOS_ALTA}
    valores["consentimiento"] = hoy.isoformat()
    with conectar() as conn:
        valores["alias"] = titulares.siguiente_alias(conn)  # número de expediente (03/12/2026)
    errores: dict[str, str] = {}
    general: str | None = None
    resumen: dict[str, str] | None = None
    if request.method == "POST" and request.POST.get("paso") == "corregir":
        valores = _campos_alta(request)  # vuelve al formulario con lo escrito, sin validar
    elif request.method == "POST":
        valores = _campos_alta(request)
        datos, errores = servicios.validar_cliente(valores)
        errores = {c: _mayuscula(m) + "." for c, m in errores.items()}
        if datos is not None and request.POST.get("paso") == "guardar":
            try:
                alias = servicios.alta_cliente(datos)
            except ErrorUsuario as exc:
                general = _mayuscula(str(exc)) + "."
            else:
                messages.success(request, f"Cliente {alias} dado de alta. Ya puedes crearle una búsqueda.")
                return _ver_otra(reverse("panel:cliente", args=[alias]))
        elif datos is not None:
            resumen = {
                "Alias": datos.alias,
                "Documento": f"{titulares.NOMBRE_TIPO[datos.tipo_documento]} {enmascarar_nie(datos.nie)}",
                "Nombre": " ".join([*datos.nombre.split()[:1], *(p[:1] + "***" for p in datos.nombre.split()[1:])]),
                "Nacionalidad": datos.nacionalidad,
                "Año de nacimiento": _enmascarado("anno_nacimiento", datos.anno_nacimiento),
                "Caducidad de la tarjeta": _enmascarado("caducidad_tarjeta", datos.caducidad_tarjeta),
                "Móvil": enmascarar_movil(datos.movil or ""),
                "Correo": enmascarar_email(datos.email or ""),
                "Consentimiento": f"{datos.consentimiento:%d/%m/%Y}" if datos.consentimiento else "—",
            }
    with conectar() as conn:
        paises = sorted(set(titulares.paises(conn).values()))
    contexto = {
        "ruta": "clientes / nuevo",
        "valores": valores,
        "errores": errores,
        "general": general,
        "resumen": resumen,
        "paises": paises,
        "hoy": hoy.isoformat(),
    }
    estado = 422 if errores or general else 200
    return render(request, "panel/cliente_nuevo.html", contexto, status=estado)


def _ficha(request: HttpRequest, alias: str, filtro: str = "todos", ver_completos: bool = False) -> HttpResponse:
    request.seccion = "clientes"  # type: ignore[attr-defined]
    with conectar() as conn:
        pantalla = lecturas.cliente(conn, config.clave_datos(), alias)
        if pantalla is None:
            raise Http404("no existe ese cliente")
        completos = titulares.descifrar(conn, config.clave_datos(), alias) if ver_completos else None
        edicion = titulares.ultima_edicion(conn, alias)
    claves = [c for c, _ in lecturas.FILTROS_TRAMITE]
    cuentas = {c: sum(1 for t in pantalla.tramites if c in ("todos", t.filtro)) for c in claves}
    contexto = {
        "ruta": f"clientes / {alias}",
        "p": pantalla,
        "c": pantalla.cliente,
        "completos": completos,
        "edicion": edicion and {"cuando": edicion[0], "campos": ", ".join(NOMBRE_CAMPO[c] for c in edicion[1])},
        "tramites": [t for t in pantalla.tramites if filtro in ("todos", t.filtro)],
        "filtro": filtro,
        "filtros": opciones_filtro(QueryDict(), "estado", lecturas.FILTROS_TRAMITE, cuentas, filtro),
    }
    return render(request, "panel/cliente.html", contexto)


NOMBRE_CAMPO = {"tipo_documento": "tipo de documento", "nie": "documento", "nombre": "nombre",
                "nacionalidad": "nacionalidad", "anno_nacimiento": "año de nacimiento",
                "caducidad_tarjeta": "caducidad de la tarjeta", "movil": "móvil", "email": "correo",
                "consentimiento": "consentimiento"}


@require_GET
def cliente(request: HttpRequest, alias: str) -> HttpResponse:
    """Ficha enmascarada y «Trámites solicitados por <alias>» (§6.4), con filtro por estado."""
    claves = [c for c, _ in lecturas.FILTROS_TRAMITE]
    filtro = request.GET.get("estado")
    return _ficha(request, alias, filtro if filtro in claves else "todos")


@never_cache
@require_POST
def cliente_datos(request: HttpRequest, alias: str) -> HttpResponse:
    """«Ver datos completos» (opción 2 del 03/12/2026): la ficha con el NIE, el nombre, el
    móvil y el correo en claro, para contactar con el cliente o comprobarlos. Por POST y con
    no-store: ni en la URL, ni en el historial, ni en la caché, ni en los logs. Excepción al
    test de datos personales, como el alta."""
    return _ficha(request, alias, ver_completos=True)


@never_cache
@require_http_methods(["GET", "POST"])
def cliente_editar(request: HttpRequest, alias: str) -> HttpResponse:
    """Edición (03/12/2026), como el alta en dos pasos. Los campos empiezan vacíos (vacío =
    no cambia) y muestran el valor actual enmascarado: la pantalla nunca lleva datos en
    claro salvo lo que la persona acaba de escribir (con no-store, la excepción del alta).
    Qué se puede cambiar lo decide titulares.editables y se comprueba otra vez al guardar."""
    request.seccion = "clientes"  # type: ignore[attr-defined]
    clave = config.clave_datos()
    hoy = lecturas.ahora_madrid().date()
    with conectar() as conn:
        pantalla = lecturas.cliente(conn, clave, alias)
        if pantalla is None:
            raise Http404("no existe ese cliente")
        permitidos = titulares.editables(conn, alias)
        paises = sorted(set(titulares.paises(conn).values()))
    valores = {c: "" for c in titulares.CAMPOS_EDICION}
    errores: dict[str, str] = {}
    general: str | None = None
    resumen: dict[str, str] | None = None
    if request.method == "POST":
        valores = {c: request.POST.get(c, "") for c in titulares.CAMPOS_EDICION}
        paso = request.POST.get("paso")
        if paso != "corregir":
            cambios, errores = servicios.validar_edicion_cliente(alias, valores)
            general = errores.pop("general", None)
            general = _mayuscula(general) + "." if general else None
            errores = {c: _mayuscula(m) + "." for c, m in errores.items()}
            if cambios and paso == "guardar":
                try:
                    campos = servicios.editar_cliente(alias, cambios)
                except ErrorUsuario as exc:
                    general = _mayuscula(str(exc)) + "."
                else:
                    messages.success(request, f"Cliente {alias}: cambiado {', '.join(NOMBRE_CAMPO[c] for c in campos)}.")
                    return _ver_otra(reverse("panel:cliente", args=[alias]))
            elif cambios:
                resumen = {NOMBRE_CAMPO[c].capitalize(): _enmascarado(c, v) for c, v in cambios.items()}
    contexto = {
        "ruta": f"clientes / {alias} / editar",
        "c": pantalla.cliente,
        "valores": valores,
        "errores": errores,
        "general": general,
        "resumen": resumen,
        "paises": paises,
        "hoy": hoy.isoformat(),
        "editables": permitidos.campos,
        "motivo": permitidos.motivo,
        "actual": {
            "tipo": titulares.NOMBRE_TIPO[pantalla.cliente.tipo_documento],
            "anno": "guardado, oculto" if pantalla.cliente.con_anno_nacimiento else "sin dato",
            "caducidad": "guardada, oculta" if pantalla.cliente.con_caducidad_tarjeta else "sin dato",
        },
    }
    estado = 422 if errores or general else 200
    return render(request, "panel/cliente_editar.html", contexto, status=estado)


def _enmascarado(campo: str, valor: object) -> str:
    if campo == "nie":
        return enmascarar_nie(str(valor))
    if campo == "tipo_documento":
        return titulares.NOMBRE_TIPO.get(str(valor), str(valor))
    # Año y caducidad (0024): en el resumen, solo que se ha escrito; el valor, con «Ver
    # datos completos».
    if campo in ("anno_nacimiento", "caducidad_tarjeta"):
        return "—" if valor is None else "escrito (oculto)"
    if campo == "nombre":
        partes = str(valor).split()
        return " ".join([*partes[:1], *(p[:1] + "***" for p in partes[1:])])
    if campo == "movil":
        return enmascarar_movil(str(valor))
    if campo == "email":
        return enmascarar_email(str(valor))
    if campo == "consentimiento":
        return f"{valor:%d/%m/%Y}"
    return str(valor)


@require_POST
def cliente_baja(request: HttpRequest, alias: str) -> HttpResponse:
    """Baja con confirmación: hay que escribir el alias (como en la CLI)."""
    with conectar() as conn:
        if not titulares.existe(conn, alias):
            raise Http404("no existe ese cliente")
    if request.POST.get("confirmacion", "").strip() != alias:
        messages.error(request, "Para dar de baja, escribe el alias del cliente tal cual: no se ha borrado nada.")
        return _ver_otra(reverse("panel:cliente", args=[alias]))
    try:
        afectadas = servicios.baja_cliente(alias)
    except ErrorUsuario as exc:
        messages.error(request, _mayuscula(str(exc)) + ".")
        return _ver_otra(reverse("panel:clientes"))
    texto = f"Cliente {alias} dado de baja y sus datos borrados."
    if afectadas:
        texto += " Búsquedas desactivadas y sin cliente: " + ", ".join(afectadas) + "."
    messages.success(request, texto)
    return _ver_otra(reverse("panel:clientes"))


@login_not_required
@require_GET
def salud(request: HttpRequest) -> HttpResponse:
    """Base accesible y esquema igual al de la imagen. Sin datos: solo el resultado."""
    try:
        with conectar() as conn:
            db.comprobar_cms(conn)  # las dos listas: motor y CMS
    except ErrorMigracion:
        return HttpResponse("error: el esquema de la base no es el de esta imagen\n", status=503,
                            content_type="text/plain; charset=utf-8")
    except psycopg.Error:
        return HttpResponse("error: base de datos no accesible\n", status=503, content_type="text/plain; charset=utf-8")
    return HttpResponse("ok: base de datos accesible y esquema al día\n", content_type="text/plain; charset=utf-8")


@login_not_required
@require_GET
def estatico(request: HttpRequest, ruta: str) -> FileResponse:
    """CSS, favicon: solo ficheros del directorio de estáticos, sin subdirectorios."""
    base: Path = settings.ESTATICOS
    fichero = (base / ruta).resolve()
    if fichero.parent != base.resolve() or not fichero.is_file():
        raise Http404("no existe")
    tipo = mimetypes.guess_type(fichero.name)[0] or "application/octet-stream"
    respuesta = FileResponse(fichero.open("rb"), content_type=tipo)
    respuesta["Cache-Control"] = "public, max-age=3600"
    return respuesta
