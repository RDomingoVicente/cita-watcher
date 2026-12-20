"""CLI: python -m cita_watcher <orden>  (en el NAS, ./cita <orden>).

Los datos personales nunca se aceptan como argumentos: `titular alta` los pide por
consola. Toda orden que cambia titulares, búsquedas u horarios emite
NOTIFY cita_busquedas dentro de su transacción.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from collections.abc import Sequence
from pathlib import Path

import psycopg

from cita_watcher import avisos, breaker, config, db, logs, motores, perfiles, recorrido, salud, vigilar
from cita_watcher.datos import busquedas, catalogo, horarios, parametros, titulares
from cita_watcher.datos import perfiles as datos_perfiles
from cita_watcher.datos import reconocimientos
from cita_watcher.icp import sesion as sesion_icp
from cita_watcher.errores import ErrorConfiguracion, ErrorMigracion, ErrorUsuario
from cita_watcher.tiempo import instante_local, local

log = logging.getLogger("cita_watcher")


def _tabla(cabecera: Sequence[str], filas: Sequence[Sequence[object]]) -> str:
    texto = [[str(c) for c in cabecera]] + [["—" if c is None else str(c) for c in f] for f in filas]
    anchos = [max(len(f[i]) for f in texto) for i in range(len(cabecera))]
    lineas = ["  ".join(c.ljust(anchos[i]) for i, c in enumerate(f)).rstrip() for f in texto]
    lineas.insert(1, "  ".join("-" * a for a in anchos))
    return "\n".join(lineas)


def _conectar_al_dia() -> psycopg.Connection:
    conn = db.conectar()
    db.comprobar_migraciones(conn)
    return conn


# --- órdenes -----------------------------------------------------------------


def orden_migrar(args: argparse.Namespace) -> int:
    if args.cms:
        # Lista del CMS (db/migrations-cms), con la imagen del CMS y el usuario dueño de la
        # base: solo permisos de cita_cms y el esquema cms. El motor no se toca.
        with db.conectar() as conn:
            aplicadas = db.migrar(conn, pista=db.CMS)
        print("migraciones del CMS aplicadas: " + (", ".join(aplicadas) if aplicadas else "ninguna (al día)"))
        return 0
    with db.conectar() as conn:
        aplicadas = db.migrar(conn)
        print("migraciones aplicadas: " + (", ".join(aplicadas) if aplicadas else "ninguna (al día)"))
        for rol, variable in db.ROLES_LOGIN.items():
            password = os.environ.get(variable, "")
            if password:
                db.configurar_rol(conn, rol, password)
                print(f"rol {rol}: login habilitado con {variable}")
            else:
                print(f"aviso: {variable} vacía; {rol} queda sin login", file=sys.stderr)
    return 0


def orden_titular_alta(_: argparse.Namespace) -> int:
    clave = config.clave_datos()
    with _conectar_al_dia() as conn:
        alias = titulares.alta_interactiva(conn, clave)
    print(f"titular {alias} guardado")
    return 0


def orden_titular_listar(_: argparse.Namespace) -> int:
    clave = config.clave_datos()
    with _conectar_al_dia() as conn:
        filas = titulares.listar(conn, clave)
    if not filas:
        print("no hay titulares")
        return 0
    print(
        _tabla(
            ["alias", "documento", "nombre", "móvil", "email", "nacionalidad", "búsquedas"],
            [
                (
                    f.alias,
                    f.nie_mascara if f.tipo_documento == "nie" else f"pasaporte {f.nie_mascara}",
                    f.nombre_mascara,
                    f.movil_mascara or "-",
                    f.email_mascara or "-",
                    f.nacionalidad if f.nacionalidad_en_catalogo else f"{f.nacionalidad} (!)",
                    f.busquedas,
                )
                for f in filas
            ],
        )
    )
    if not all(f.nacionalidad_en_catalogo for f in filas):
        print("(!) nacionalidad que no figura en pais_icp: ICP no la aceptará; dar de baja y de alta de nuevo")
    return 0


def orden_titular_baja(args: argparse.Namespace) -> int:
    with _conectar_al_dia() as conn:
        afectadas = titulares.baja(conn, args.alias)
    print(f"titular {args.alias} borrado; búsquedas desactivadas y sin titular: {len(afectadas)}")
    return 0


def orden_busqueda_alta(args: argparse.Namespace) -> int:
    with _conectar_al_dia() as conn:
        busquedas.alta(conn, args.nombre, args.perfil, args.titular, accion=args.accion, motor=args.motor)
    print(f"búsqueda {args.nombre} creada (inactiva). Siguiente paso: busqueda horario {args.nombre} ...")
    return 0


def orden_busqueda_motor(args: argparse.Namespace) -> int:
    with _conectar_al_dia() as conn:
        cambiada = busquedas.cambiar_motor(conn, args.nombre, args.motor)
    print(f"{args.nombre}: la vigila el motor {args.motor.upper()}" + ("" if cambiada else " (sin cambios)"))
    return 0


def orden_motor_alta(args: argparse.Namespace) -> int:
    with _conectar_al_dia() as conn:
        nombre = motores.alta(conn, args.nombre, args.sitio, args.asn)
        acceso = motores.dar_acceso(conn, nombre) if args.remoto else None
    print(f"motor {nombre} dado de alta. En su .env: CITA_MOTOR={nombre}")
    if acceso:
        _decir_acceso(*acceso)
    return 0


def _decir_acceso(usuario: str, clave: str) -> None:
    """La contraseña del motor remoto se enseña una sola vez (no se guarda en ninguna parte)."""
    print("En el .env del motor remoto (deploy/podman/.env), y en ningún otro sitio:")
    print(f"  PGUSER={usuario}")
    print(f"  PGPASSWORD={clave}")
    print("No se vuelve a mostrar: si se pierde, `motor clave` pone una nueva.")


def orden_motor_clave(args: argparse.Namespace) -> int:
    """4e: contraseña nueva para el usuario de base del motor remoto (lo crea si no existe)."""
    with _conectar_al_dia() as conn:
        usuario, clave = motores.dar_acceso(conn, args.nombre)
    _decir_acceso(usuario, clave)
    return 0


def orden_motor_baja(args: argparse.Namespace) -> int:
    """4e: el motor remoto deja de poder entrar en la base (el motor y su historial se quedan)."""
    with _conectar_al_dia() as conn:
        motores.ver(conn, args.nombre)  # existe
        quitado = motores.quitar_acceso(conn, args.nombre)
    nombre = motores.normalizar(args.nombre)
    print(f"motor {nombre}: " + ("sin acceso a la base (conexiones cortadas)" if quitado
                                  else "no tenía usuario de motor remoto; nada que quitar"))
    return 0


def orden_motor_listar(_: argparse.Namespace) -> int:
    with _conectar_al_dia() as conn:
        filas = motores.listar(conn)
    print(_tabla(
        ["motor", "sitio", "versión", "latido", "IP de salida", "ASN", "búsquedas activas"],
        [(m.nombre, m.sitio, m.version, local(m.latido) if m.latido else None, m.ip_salida,
          m.asn, m.busquedas) for m in filas],
    ))
    return 0


_ACCESO = {None: "no (entra como dueño de la base: el NAS)", True: "sí, usuario de motor remoto",
           False: "quitado (motor baja)"}


def orden_motor_ver(args: argparse.Namespace) -> int:
    with _conectar_al_dia() as conn:
        m = motores.ver(conn, args.nombre)
        hasta = breaker.abierto_hasta(conn, m.nombre)
        acceso = motores.tiene_acceso(conn, m.nombre)
    print(f"motor:          {m.nombre}")
    print(f"sitio:          {m.sitio or '—'}")
    print(f"ASN esperado:   {m.asn_esperado or 'el de asn.esperado (0: cualquiera)'}")
    print(f"alta:           {local(m.alta)}")
    print(f"arranque:       {local(m.arranque) if m.arranque else '—'} (versión {m.version or '—'})")
    print(f"latido:         {local(m.latido) if m.latido else '—'}")
    print(f"salida:         {m.ip_salida or '—'} AS{m.asn or '—'} ({local(m.salida_vista) if m.salida_vista else 'sin ver'})")
    print(f"búsquedas:      {m.busquedas} activa(s)")
    print(f"acceso remoto:  {_ACCESO[acceso]}")
    print(f"breaker:        {'abierto hasta ' + local(hasta) if hasta else 'cerrado'}")
    return 0


def orden_busqueda_accion(args: argparse.Namespace) -> int:
    with _conectar_al_dia() as conn:
        cambiada = busquedas.cambiar_accion(conn, args.nombre, args.accion)
    print(f"{args.nombre}: ante una cita, {args.accion}" + ("" if cambiada else " (sin cambios)"))
    return 0


def orden_busqueda_listar(args: argparse.Namespace) -> int:
    with _conectar_al_dia() as conn:
        filas = busquedas.listar(conn, args.titular)
    if not filas:
        print("no hay búsquedas")
        return 0
    print(
        _tabla(
            ["nombre", "perfil", "titular", "activa", "acción", "motor", "horario vigente", "programado desde",
             "última consulta"],
            [
                (
                    f.nombre,
                    f.perfil,
                    f.titular or "(baja)",
                    "sí" if f.activa else "no",
                    f.accion,
                    f.motor,
                    f.vigente.describir() if f.vigente else None,
                    local(f.programado_desde) if f.programado_desde else None,
                    local(f.ultima_consulta) if f.ultima_consulta else None,
                )
                for f in filas
            ],
        )
    )
    return 0


def _informe(resultado: busquedas.Resultado, verbo: str) -> None:
    for n in resultado.cambiadas:
        print(f"{verbo}: {n}")
    for n in resultado.sin_cambio:
        print(f"sin cambios (ya estaba {verbo}): {n}")
    for n, motivo in resultado.saltadas:
        print(f"saltada: {n}: {motivo}")
    if not (resultado.cambiadas or resultado.sin_cambio or resultado.saltadas):
        print("ese titular no tiene búsquedas")


def orden_busqueda_activar(args: argparse.Namespace) -> int:
    with _conectar_al_dia() as conn:
        _informe(busquedas.activar(conn, args.nombre, args.titular), "activada")
    return 0


def orden_busqueda_desactivar(args: argparse.Namespace) -> int:
    with _conectar_al_dia() as conn:
        _informe(busquedas.desactivar(conn, args.nombre, args.titular), "desactivada")
    return 0


def orden_busqueda_horario(args: argparse.Namespace) -> int:
    valores = (args.dias, args.desde, args.hasta)
    if args.cancelar_programado:
        if any(v is not None for v in (*valores, args.intervalo, args.jitter)) or args.efectivo:
            raise ErrorUsuario("--cancelar-programado no admite otras opciones")
        with _conectar_al_dia() as conn:
            desde = horarios.cancelar_programado(conn, args.nombre)
        print(f"cancelado el horario programado desde {local(desde)} de {args.nombre}")
        return 0
    if any(v is None for v in valores):
        raise ErrorUsuario("faltan opciones: --dias, --desde y --hasta")
    horario = horarios.Horario(
        dias=horarios.analizar_dias(args.dias),
        desde=horarios.analizar_hora(args.desde, "--desde"),
        hasta=horarios.analizar_hora(args.hasta, "--hasta"),
        intervalo_min=horarios.INTERVALO_LEGADO if args.intervalo is None else args.intervalo,
        jitter_min=horarios.JITTER_LEGADO if args.jitter is None else args.jitter,
    )
    efectivo = instante_local(args.efectivo) if args.efectivo else None
    for aviso in horario.avisos:
        print(f"aviso: {aviso}", file=sys.stderr)
    with _conectar_al_dia() as conn:
        instante = horarios.establecer(conn, args.nombre, horario, efectivo)
    print(f"horario de {args.nombre}: {horario.describir()}, efectivo desde {local(instante)} (hora de Madrid)")
    return 0


def orden_busqueda_horarios(args: argparse.Namespace) -> int:
    with _conectar_al_dia() as conn:
        filas = horarios.historial(conn, args.nombre)
    if not filas:
        print(f"la búsqueda {args.nombre} no tiene horarios")
        return 0
    print(
        _tabla(
            ["desde", "hasta", "estado", "horario"],
            [(local(f.desde), local(f.hasta) if f.hasta else None, f.estado, f.horario.describir()) for f in filas],
        )
    )
    return 0


def orden_vigilar(_: argparse.Namespace) -> int:
    with db.conectar() as conn:
        vigilar.ejecutar(conn)
    return 0


def orden_probar(args: argparse.Namespace) -> int:
    """Una consulta a ICP real con la misma lógica que vigilar (la lanza el usuario)."""
    with _conectar_al_dia() as conn:
        encontrados = recorrido.objetivos(conn, nombre=args.busqueda, solo_activas=False)
        if not encontrados:
            raise ErrorUsuario(f"no existe la búsqueda {args.busqueda}")
        params = parametros.cargar(conn)
        hasta_breaker = breaker.abierto_hasta(conn, config.motor())
        if hasta_breaker is not None:
            raise ErrorUsuario(f"breaker abierto hasta {local(hasta_breaker)}: no se toca ICP")
        estado = recorrido.EstadoBusqueda()
        with sesion_icp.Motor(headless=args.headless) as motor, logs.en_busqueda(encontrados[0].nombre):
            try:
                c = recorrido.ejecutar(
                    conn, encontrados[0], estado, params, abrir_contexto=motor.contexto,
                    origen="probar", hasta=args.hasta, dir_html=args.guardar_html,
                    notificar=avisos.con_registro(conn),
                )
            finally:
                recorrido.cerrar(estado)
    r = c.resultado
    print(f"estado:        {c.estado or 'sin clasificar (se llegó a --hasta)'}")
    if r is not None:
        print(f"último paso:   {r.paso_alcanzado}")
        print(f"duración:      {r.duracion_s:.1f} s")
        if r.mensaje:
            print(f"mensaje:       {r.mensaje}")
        if r.support_id:
            print(f"support ID:    {r.support_id}")
        if r.ofertas:
            print(f"ofertas:       {', '.join(r.ofertas)}")
        if r.detalle:
            print(f"detalle:       {r.detalle}")
    print(f"consulta:      {c.consulta_id or '— (no se registra)'}")
    if c.html_ref:
        print(f"HTML ofuscado: {c.html_ref}")
    if c.aviso:
        print(f"aviso:         {c.aviso}")
    rr = c.reserva
    if rr is not None:
        print(f"reserva:       {rr.estado} en {rr.paso} ({rr.duracion_s:.1f} s)")
        if rr.motivo:
            print(f"  motivo:      {rr.motivo}")
        if rr.oficina:
            print(f"  oficina:     {rr.oficina}")
        if rr.hueco:
            print(f"  hueco:       {rr.hueco}")
        if rr.localizador:
            print(f"  localizador: {rr.localizador}")
        if rr.justificante:
            print(f"  justificante (datos personales): {rr.justificante}")
        if rr.detalle:
            print(f"  detalle:     {rr.detalle}")
    return 0


def orden_salud(_: argparse.Namespace) -> int:
    sano, motivo = salud.comprobar()
    print(("sano: " if sano else "no sano: ") + motivo)
    return 0 if sano else 1


def orden_aviso_prueba(args: argparse.Namespace) -> int:
    """Aviso de prueba al tema <NTFY_TEMA>-prueba (no toca ICP ni la base de datos)."""
    cfg = avisos.config()
    if cfg is None:
        raise ErrorConfiguracion("falta NTFY_TEMA en el entorno (deploy/.env)")
    ok = avisos.enviar(
        "PRUEBA · cita-watcher",
        "Si ves esto, los avisos llegan." + (" El botón abre noVNC." if cfg.novnc_url else " (Sin NOVNC_URL.)"),
        args.prioridad, avisos.PRUEBA, abrir=True, cfg=cfg,
    )
    print("aviso enviado" if ok else "el aviso NO se envió (ver el log)")
    return 0 if ok else 1


def orden_parametro_listar(_: argparse.Namespace) -> int:
    with _conectar_al_dia() as conn:
        filas = parametros.listar(conn)
    if not filas:
        print("no hay parámetros vigentes (¿falta migrar?)")
        return 0
    print(
        _tabla(
            ["parámetro", "valor", "vigente desde"],
            [(f.nombre, json.dumps(f.valor, ensure_ascii=False), local(f.desde)) for f in filas],
        )
    )
    return 0


def orden_parametro_fijar(args: argparse.Namespace) -> int:
    with _conectar_al_dia() as conn:
        valor = parametros.fijar(conn, args.nombre, args.valor)
    print(f"parámetro {args.nombre} = {json.dumps(valor, ensure_ascii=False)} (desde ahora)")
    return 0


# --- catálogo de trámites (fase 2e-1) ------------------------------------------


def _imprimir_previa(previa: catalogo.Previa, aplicada: bool) -> None:
    for nombre in previa.provincias_nuevas:
        print(f"provincia nueva: {nombre}")
    for nombre, detalle in previa.provincias_cambiadas:
        print(f"provincia cambiada: {nombre} ({detalle})")
    for nombre, motivo in previa.saltadas:
        print(f"provincia saltada: {nombre}: {motivo}")
    for tipo, etiqueta in ((catalogo.CAMBIADO, "cambiado"), (catalogo.AUSENTE, "ya no aparece")):
        for c in previa.de_tipo(tipo):
            antes = f" (antes: {c.antes})" if c.antes else ""
            print(f"  {etiqueta}: {c.provincia} · {c.codigo} · {c.texto}{antes}")
    print(f"trámites: {previa.cuenta(catalogo.NUEVO)} nuevos, {previa.cuenta(catalogo.CAMBIADO)} cambiados, "
          f"{previa.cuenta(catalogo.SIN_CAMBIOS)} sin cambios, {previa.cuenta(catalogo.AUSENTE)} que ya no aparecen")
    if not aplicada:
        print("vista previa: no se ha guardado nada (añade --aplicar)" if previa.hay_cambios else "nada que cambiar")


def orden_catalogo_importar(args: argparse.Namespace) -> int:
    entrada = catalogo.leer_json(args.fichero.read_text(encoding="utf-8"))
    with _conectar_al_dia() as conn:
        if args.provincias:
            filas = catalogo.leer_provincias_toml(args.provincias.read_text(encoding="utf-8"))
            if args.aplicar:
                nuevas, cambiadas = catalogo.guardar_provincias(conn, filas)
                print(f"provincias ({args.provincias.name}): {nuevas} nuevas, {cambiadas} actualizadas")
            else:
                print(f"provincias ({args.provincias.name}): {len(filas)} en el fichero (se guardan con --aplicar)")
        previa = catalogo.importar(conn, entrada, aplicar=args.aplicar)
    _imprimir_previa(previa, args.aplicar)
    return 0


def orden_catalogo_exportar(args: argparse.Namespace) -> int:
    with _conectar_al_dia() as conn:
        texto = catalogo.exportar(conn)
    args.fichero.write_text(texto, encoding="utf-8")
    print(f"catálogo exportado a {args.fichero} ({len(json.loads(texto))} provincias)")
    return 0


def orden_catalogo_provincias(_: argparse.Namespace) -> int:
    with _conectar_al_dia() as conn:
        filas = catalogo.provincias(conn)
    if not filas:
        print("catálogo vacío: catalogo importar herramientas/catalogo/tramites.json --provincias "
              "herramientas/catalogo/provincias.toml --aplicar")
        return 0
    print(_tabla(
        ["provincia", "p", "aplicación", "acceso", "objetivo", "capturada", "trámites", "fallo"],
        [(f.nombre, f.p, f.base_path, catalogo.acceso(f.base_path), "sí" if f.objetivo else "no",
          local(f.capturada) if f.capturada else None, f.tramites + f.ausentes or None,
          f"{f.fallo_estado} ({local(f.fallo_instante)}, {f.fallo_intentos} intento(s))" if f.fallo_estado else None)
         for f in filas],
    ))
    return 0


def orden_catalogo_objetivo(args: argparse.Namespace) -> int:
    with _conectar_al_dia() as conn:
        catalogo.fijar_objetivo(conn, args.provincia, args.valor == "si")
    print(f"{args.provincia}: objetivo del crawler = {args.valor}")
    return 0


def orden_tramite_listar(_: argparse.Namespace) -> int:
    with _conectar_al_dia() as conn:
        filas = catalogo.tramites(conn)
        total = sum(1 for f in catalogo.provincias(conn) if f.capturada)
    print(_tabla(["alias", "grupo", "códigos (preferencia)", "provincias", "nombre"],
                 [(f.alias, f.grupo, ", ".join(f.codigos), f"{f.provincias}/{total}", f.nombre) for f in filas]))
    return 0


def orden_tramite_ver(args: argparse.Namespace) -> int:
    with _conectar_al_dia() as conn:
        filas = catalogo.cobertura(conn, args.alias)
    print(_tabla(["provincia", "código", "texto en ICP"],
                 [(n, r.codigo if r else None, r.texto if r else "(no lo tiene)") for n, r in filas]))
    return 0


def _lista_codigos(texto: str) -> list[str]:
    return [c.strip() for c in texto.split(",") if c.strip()]


def orden_tramite_alta(args: argparse.Namespace) -> int:
    with _conectar_al_dia() as conn:
        catalogo.alta_tramite(conn, args.alias, args.nombre, args.grupo, _lista_codigos(args.codigos))
    print(f"trámite {args.alias} dado de alta")
    return 0


def orden_tramite_codigos(args: argparse.Namespace) -> int:
    with _conectar_al_dia() as conn:
        catalogo.fijar_codigos(conn, args.alias, _lista_codigos(args.codigos))
    print(f"trámite {args.alias}: códigos {args.codigos}")
    return 0


def orden_perfil_listar(args: argparse.Namespace) -> int:
    with _conectar_al_dia() as conn:
        filas = datos_perfiles.listar(conn, args.provincia)
        huerfanos = datos_perfiles.sin_version(conn)
    print(_tabla(
        ["perfil", "provincia", "trámite", "documento", "campos", "verificación"],
        [(p.id, p.provincia, f"{p.tramite.codigo} · {p.tramite.texto}", p.documento, ", ".join(p.campos),
          p.verificacion) for p in filas],
    ))
    if huerfanos and args.provincia is None:
        print(f"sin versión vigente (no se pueden usar): {', '.join(huerfanos)}")
    return 0


def orden_perfil_ver(args: argparse.Namespace) -> int:
    with _conectar_al_dia() as conn:
        versiones = datos_perfiles.historial(conn, args.perfil)
    if not versiones:
        print(f"{args.perfil}: sin versiones")
        return 0
    p = versiones[0].perfil
    print(f"{p.id}: {p.provincia} · {p.grupo_tramite} · {p.tramite.codigo} · {p.tramite.texto}")
    print(_tabla(
        ["versión", "desde", "hasta", "documento", "campos", "trámite", "verificación", "origen"],
        [(v.id, local(v.desde), local(v.hasta) if v.hasta else None, v.perfil.documento,
          ", ".join(v.perfil.campos), v.perfil.tramite.codigo,
          v.verificacion + (f" ({local(v.verificado)})" if v.verificado else ""), v.origen)
         for v in versiones],
    ))
    return 0


def orden_perfil_importar(args: argparse.Namespace) -> int:
    perfil = perfiles.leer_toml(args.fichero)
    with _conectar_al_dia() as conn:
        resultado = datos_perfiles.guardar(conn, perfil)
    print({
        "alta": f"perfil {perfil.id} dado de alta, sin reconocer: perfil reconocer {perfil.id} antes de activarlo",
        "version": f"perfil {perfil.id}: versión nueva, sin reconocer (las búsquedas activas la toman en su "
                   "siguiente sesión, pero vigilar no la usa hasta reconocerla)",
        "sin_cambios": f"perfil {perfil.id}: igual que la versión vigente, no se cambia nada",
    }[resultado])
    return 0


def orden_perfil_reconocer(args: argparse.Namespace) -> int:
    if args.perfil and args.provincia:
        raise ErrorUsuario("o un perfil o --provincia, no los dos")
    with _conectar_al_dia() as conn:
        if args.provincia:
            ids = reconocimientos.pedir_provincia(conn, args.provincia, "cli", motor=args.motor)
            print(f"{args.provincia}: {len(ids)} reconocimiento(s) en cola: {', '.join(ids)}")
        elif args.perfil:
            reconocimientos.pedir(conn, args.perfil, "cli", motor=args.motor)
            print(f"perfil {args.perfil}: reconocimiento en cola; lo atiende vigilar (perfil reconocimientos)")
        else:
            raise ErrorUsuario("indica un perfil o --provincia")
    return 0


def orden_perfil_cancelar(args: argparse.Namespace) -> int:
    with _conectar_al_dia() as conn:
        reconocimientos.cancelar(conn, args.perfil, "cli")
    print(f"perfil {args.perfil}: reconocimiento cancelado")
    return 0


def orden_perfil_reconocimientos(args: argparse.Namespace) -> int:
    with _conectar_al_dia() as conn:
        filas = reconocimientos.listar(conn, args.perfil, limite=args.n)
    print(_tabla(
        ["id", "perfil", "motor", "pedido", "origen", "estado", "terminado", "paso", "detalle"],
        [(r.id, r.perfil_id, r.motor, local(r.pedido), r.origen, r.estado, local(r.terminado) if r.terminado else None,
          r.paso, "; ".join(r.diferencias) or r.mensaje) for r in filas],
    ))
    return 0


def orden_perfil_verificacion(args: argparse.Namespace) -> int:
    with _conectar_al_dia() as conn:
        datos_perfiles.fijar_verificacion(conn, args.perfil, args.nivel)
    print(f"perfil {args.perfil}: verificación {args.nivel}")
    return 0


# --- argumentos --------------------------------------------------------------


def construir_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="cita_watcher", description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="orden", required=True, metavar="<orden>")

    mig = sub.add_parser("migrar", help="aplica las migraciones pendientes (tras la copia de seguridad)")
    mig.add_argument("--cms", action="store_true",
                     help="las del CMS (db/migrations-cms), con su imagen; exige el motor al día")
    mig.set_defaults(func=orden_migrar)
    sub.add_parser("vigilar", help="bucle de vigilancia contra ICP (franjas de la tabla parametro)").set_defaults(
        func=orden_vigilar
    )
    pro = sub.add_parser("probar", help="una consulta a ICP real, como vigilar (la lanza el usuario)")
    pro.add_argument("--busqueda", required=True, metavar="NOMBRE")
    pro.add_argument("--hasta", choices=("acInfo", "acCitar"), default="acCitar",
                     help="acInfo: sin enviar datos personales (no se registra)")
    pro.add_argument("--una-vez", action="store_true", help="(probar siempre hace una sola consulta)")
    pro.add_argument("--guardar-html", type=Path, metavar="DIR", help="HTML ofuscado de cada paso")
    pro.add_argument("--headless", action="store_true", help="sin pantalla (por defecto, headful sobre Xvfb)")
    pro.set_defaults(func=orden_probar)
    sub.add_parser("salud", help="healthcheck: base accesible y esquema al día").set_defaults(func=orden_salud)
    av = sub.add_parser("aviso-prueba", help="manda un aviso de prueba por ntfy (tema <NTFY_TEMA>-prueba)")
    av.add_argument("--prioridad", type=int, choices=range(1, 6), default=5, metavar="1-5")
    av.set_defaults(func=orden_aviso_prueba)

    par = sub.add_parser("parametro", help="parámetros de funcionamiento (frecuencias, breaker…)").add_subparsers(
        dest="sub", required=True, metavar="<acción>"
    )
    par.add_parser("listar", help="valores vigentes").set_defaults(func=orden_parametro_listar)
    fij = par.add_parser("fijar", help="nuevo valor desde ahora (conserva el histórico)")
    fij.add_argument("nombre", help="p. ej. intervalo.minimo_s")
    fij.add_argument("valor", help="JSON: 30, o '[{...}]' para frecuencia.franjas")
    fij.set_defaults(func=orden_parametro_fijar)

    tit = sub.add_parser("titular", help="titulares (datos cifrados)").add_subparsers(
        dest="sub", required=True, metavar="<acción>"
    )
    tit.add_parser("alta", help="pide alias, documento (NIE o pasaporte), nombre y demás datos por consola").set_defaults(
        func=orden_titular_alta
    )
    tit.add_parser("listar", help="alias, NIE y nombre enmascarados").set_defaults(func=orden_titular_listar)
    baja = tit.add_parser("baja", help="borra los datos del titular y desactiva sus búsquedas")
    baja.add_argument("alias")
    baja.set_defaults(func=orden_titular_baja)

    bus = sub.add_parser("busqueda", help="búsquedas y horarios").add_subparsers(
        dest="sub", required=True, metavar="<acción>"
    )
    alta = bus.add_parser("alta", help="nace inactiva hasta tener horario")
    alta.add_argument("--nombre", required=True)
    alta.add_argument("--perfil", required=True)
    alta.add_argument("--titular", required=True, metavar="ALIAS")
    alta.add_argument("--accion", choices=busquedas.ACCIONES, default=busquedas.RESERVAR,
                      help="ante una cita: reservar (por defecto) o detectar (solo avisa)")
    alta.add_argument("--motor", help="el motor que la vigila (por defecto NAS)")
    alta.set_defaults(func=orden_busqueda_alta)

    bm = bus.add_parser("motor", help="la asigna a otro motor (solo a mano; nunca cambia sola)")
    bm.add_argument("nombre")
    bm.add_argument("motor")
    bm.set_defaults(func=orden_busqueda_motor)

    acc = bus.add_parser("accion", help="qué hace ante una cita: reservar o detectar (solo avisa)")
    acc.add_argument("nombre")
    acc.add_argument("accion", choices=busquedas.ACCIONES)
    acc.set_defaults(func=orden_busqueda_accion)

    lis = bus.add_parser("listar")
    lis.add_argument("--titular", metavar="ALIAS")
    lis.set_defaults(func=orden_busqueda_listar)

    for nombre, func, ayuda in (
        ("activar", orden_busqueda_activar, "requiere titular y horario vigente o programado"),
        ("desactivar", orden_busqueda_desactivar, "pausa; conserva titular y horario"),
    ):
        a = bus.add_parser(nombre, help=ayuda)
        a.add_argument("nombre", nargs="?")
        a.add_argument("--titular", metavar="ALIAS", help="todas las búsquedas del alias")
        a.set_defaults(func=func)

    hor = bus.add_parser("horario", help="nuevo horario (cierra el vigente) o cancela el programado")
    hor.add_argument("nombre")
    hor.add_argument("--dias", help="ISO 1-7: 1-5, 1,3,5, 6-7")
    hor.add_argument("--desde", help="HH:MM, hora de Madrid")
    hor.add_argument("--hasta", help="HH:MM, hora de Madrid")
    hor.add_argument("--intervalo", type=int, help="legado, opcional: ya no se usa (minutos, mínimo 5)")
    hor.add_argument("--jitter", type=int, help="legado, opcional: ya no se usa (menor que el intervalo)")
    hor.add_argument("--efectivo", metavar='"AAAA-MM-DD HH:MM"', help="programarlo (hora de Madrid); por defecto, ahora")
    hor.add_argument("--cancelar-programado", action="store_true", help="borra el horario futuro que no llegó a regir")
    hor.set_defaults(func=orden_busqueda_horario)

    hs = bus.add_parser("horarios", help="histórico de horarios con su vigencia")
    hs.add_argument("nombre")
    hs.set_defaults(func=orden_busqueda_horarios)

    cat = sub.add_parser("catalogo", help="catálogo de trámites de ICP por provincia").add_subparsers(
        dest="sub", required=True, metavar="<acción>"
    )
    imp = cat.add_parser("importar", help="tramites.json del crawler: vista previa; con --aplicar, guarda (nunca borra)")
    imp.add_argument("fichero", type=Path)
    imp.add_argument("--provincias", type=Path, metavar="TOML", help="provincias.toml (p, aplicación y objetivo)")
    imp.add_argument("--aplicar", action="store_true")
    imp.set_defaults(func=orden_catalogo_importar)
    exp = cat.add_parser("exportar", help="a un JSON como tramites.json (para importarlo en otra base)")
    exp.add_argument("fichero", type=Path)
    exp.set_defaults(func=orden_catalogo_exportar)
    cat.add_parser("provincias", help="provincias, captura y fallos del crawler").set_defaults(
        func=orden_catalogo_provincias)
    obj = cat.add_parser("objetivo", help="si el crawler debe capturar la provincia")
    obj.add_argument("provincia")
    obj.add_argument("valor", choices=("si", "no"))
    obj.set_defaults(func=orden_catalogo_objetivo)

    tra = sub.add_parser("tramite", help="trámites con alias (agrupan códigos de ICP)").add_subparsers(
        dest="sub", required=True, metavar="<acción>"
    )
    tra.add_parser("listar").set_defaults(func=orden_tramite_listar)
    ver = tra.add_parser("ver", help="código y texto del trámite en cada provincia")
    ver.add_argument("alias")
    ver.set_defaults(func=orden_tramite_ver)
    ta = tra.add_parser("alta")
    ta.add_argument("alias")
    ta.add_argument("--nombre", required=True)
    ta.add_argument("--grupo", required=True, choices=catalogo.GRUPOS)
    ta.add_argument("--codigos", required=True, help="por orden de preferencia: 4031,4096")
    ta.set_defaults(func=orden_tramite_alta)
    tc = tra.add_parser("codigos", help="cambia los códigos (por orden de preferencia)")
    tc.add_argument("alias")
    tc.add_argument("codigos", help="4031,4096")
    tc.set_defaults(func=orden_tramite_codigos)

    per = sub.add_parser("perfil", help="perfiles de trámite (en la base, con versiones)").add_subparsers(
        dest="sub", required=True, metavar="<acción>"
    )
    pl = per.add_parser("listar", help="versión vigente de cada perfil")
    pl.add_argument("--provincia", help="solo los de esta provincia (texto de ICP: Madrid, Burgos…)")
    pl.set_defaults(func=orden_perfil_listar)
    pv = per.add_parser("ver", help="versiones del perfil, con su verificación")
    pv.add_argument("perfil")
    pv.set_defaults(func=orden_perfil_ver)
    pi = per.add_parser("importar", help="alta o versión nueva desde un TOML (queda sin reconocer)")
    pi.add_argument("fichero", type=Path)
    pi.set_defaults(func=orden_perfil_importar)
    pf = per.add_parser("verificacion", help="fija a mano la verificación de la versión vigente")
    pf.add_argument("perfil")
    pf.add_argument("nivel", choices=perfiles.VERIFICACIONES)
    pf.set_defaults(func=orden_perfil_verificacion)
    pr = per.add_parser("reconocer", help="pone en cola el reconocimiento (lo atiende vigilar, hasta acEntrada)")
    pr.add_argument("perfil", nargs="?")
    pr.add_argument("--provincia", help="todos los sin reconocer de esta provincia (no van con un perfil)")
    pr.add_argument("--motor", help="el motor que lo atiende (por defecto NAS)")
    pr.set_defaults(func=orden_perfil_reconocer)
    pc = per.add_parser("cancelar", help="cancela el reconocimiento en cola del perfil")
    pc.add_argument("perfil")
    pc.set_defaults(func=orden_perfil_cancelar)
    prs = per.add_parser("reconocimientos", help="peticiones de reconocimiento, las más recientes primero")
    prs.add_argument("perfil", nargs="?")
    prs.add_argument("-n", type=int, default=20, help="cuántas (20)")
    prs.set_defaults(func=orden_perfil_reconocimientos)

    mot = sub.add_parser("motor", help="motores (cada uno, un sitio con su IP de salida)").add_subparsers(
        dest="sub", required=True, metavar="<acción>"
    )
    ma = mot.add_parser("alta", help="da de alta un motor (su nombre va en CITA_MOTOR de su .env)")
    ma.add_argument("nombre", help="mayúsculas, cifras y guiones: TPV-BAR-RESTAURANTE")
    ma.add_argument("--sitio", help="dónde está")
    ma.add_argument("--asn", type=int, help="ASN esperado de su salida (por defecto, el de asn.esperado)")
    ma.add_argument("--remoto", action="store_true",
                    help="crea además su usuario de base (cita_motor_…) y enseña la contraseña una vez")
    ma.set_defaults(func=orden_motor_alta)
    mc = mot.add_parser("clave", help="contraseña nueva para el usuario de base de un motor remoto")
    mc.add_argument("nombre")
    mc.set_defaults(func=orden_motor_clave)
    mb = mot.add_parser("baja", help="quita el acceso a la base a un motor remoto (conserva su historial)")
    mb.add_argument("nombre")
    mb.set_defaults(func=orden_motor_baja)
    mot.add_parser("listar", help="motores, latido, salida y búsquedas activas").set_defaults(func=orden_motor_listar)
    mv = mot.add_parser("ver")
    mv.add_argument("nombre")
    mv.set_defaults(func=orden_motor_ver)
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = construir_parser().parse_args(argv)
    # Las órdenes interactivas no necesitan los INFO en el terminal: su rastro queda
    # en busqueda_evento.
    logs.configurar(logging.INFO if args.orden in ("migrar", "vigilar", "probar") else logging.WARNING, orden=args.orden)
    try:
        return args.func(args)
    except (ErrorUsuario, ErrorConfiguracion, ErrorMigracion) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except (EOFError, KeyboardInterrupt):
        print("\ncancelado: no se ha guardado nada", file=sys.stderr)
        return 1
    except psycopg.OperationalError as exc:
        # Sin el texto completo: puede incluir detalles de conexión.
        print(f"error: PostgreSQL no accesible ({type(exc).__name__})", file=sys.stderr)
        return 1
    except psycopg.Error as exc:
        # Solo el mensaje principal: el DETAIL puede contener valores de la fila.
        primario = exc.diag.message_primary or type(exc).__name__
        print(f"error de base de datos: {primario}", file=sys.stderr)
        return 1
