"""Motores distribuidos, fase 4a (migración 0032, plan aprobado el 19/12/2026): identidad del
motor, límites frente a F5 por motor (suelo, sesión nueva, concurrencia, breaker), problemas
de salida y WAF por motor, IP duplicada, asignación de búsquedas y reconocimientos, y cada
coordinador con lo suyo. Dos motores en la misma base de pruebas: NAS (el de la migración)
y B. Sin red ni ICP."""

from __future__ import annotations

import threading
from datetime import UTC, datetime
from typing import Any

import psycopg
import pytest

from cita_watcher import breaker, config, motores, problemas, recorrido, vigilar
from cita_watcher.datos import busquedas, parametros
from cita_watcher.datos import reconocimientos as rec
from cita_watcher.errores import ErrorConfiguracion, ErrorUsuario
from cita_watcher.icp import clasificador as cl
from cita_watcher.icp import intervalo
from cita_watcher.salida import PreviaFallida, Salida

from .coordinacion import coordinador
from .test_reconocimientos import cola  # noqa: F401 (fixture)
from .test_recorrido import Avisos, Banco, resultado
from .test_trabajadores import varias

B = "B"


def otro(conn: psycopg.Connection) -> str:
    return motores.alta(conn, B, "pruebas")


def _motor_de(conn: psycopg.Connection, tabla: str) -> list[str]:
    return [f[0] for f in conn.execute(f"SELECT motor FROM {tabla} ORDER BY id")]


# --- Migración y alta ----------------------------------------------------------------------


def test_migracion_motor_nas_y_permisos(conn: psycopg.Connection) -> None:
    assert [m.nombre for m in motores.listar(conn)] == ["NAS"]
    varias(conn, 1)
    assert conn.execute("SELECT motor FROM busqueda").fetchone() == ("NAS",)  # por defecto
    conn.execute("INSERT INTO icp_recorrido (origen) VALUES ('probar')")  # filas de antes: NAS
    assert _motor_de(conn, "icp_recorrido") == ["NAS"]
    fila = conn.execute(
        "SELECT has_table_privilege('cita_ro', 'motor', 'SELECT'), has_table_privilege('cita_ro', 'motor', 'INSERT'),"
        " has_table_privilege('cita_cms', 'motor', 'SELECT')"
    ).fetchone()
    assert fila == (True, False, False)  # cita_cms, con la pantalla Motores (4b)
    with pytest.raises(psycopg.errors.CheckViolation):  # salida y waf llevan motor; el resto no
        conn.execute("INSERT INTO aviso_problema (clave) VALUES ('waf')")
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute("INSERT INTO aviso_problema (clave, motor) VALUES ('racha:1', 'NAS')")


def test_alta_normaliza_y_valida(conn: psycopg.Connection) -> None:
    assert motores.alta(conn, "tpv-bar-restaurante", "local") == "TPV-BAR-RESTAURANTE"
    with pytest.raises(ErrorUsuario, match="ya existe"):
        motores.alta(conn, "TPV-BAR-RESTAURANTE")
    for malo in ("1NAS", "CON ESPACIO", "", "A" * 41, "Ñ"):
        with pytest.raises(ErrorUsuario, match="no válido"):
            motores.alta(conn, malo)
    m = motores.ver(conn, "tpv-bar-restaurante")
    assert (m.nombre, m.sitio, m.latido) == ("TPV-BAR-RESTAURANTE", "local", None)


def test_cita_motor_obligatorio_y_en_mayusculas(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CITA_MOTOR", " tpv-bar-restaurante ")
    assert config.motor() == "TPV-BAR-RESTAURANTE"
    monkeypatch.delenv("CITA_MOTOR")
    with pytest.raises(ErrorConfiguracion, match="falta CITA_MOTOR"):
        config.motor()
    monkeypatch.setenv("CITA_MOTOR", "mal_nombre")
    with pytest.raises(ErrorConfiguracion, match="no válido"):
        config.motor()


def test_vigilar_no_arranca_sin_alta_y_registra_el_arranque(conn: psycopg.Connection) -> None:
    with pytest.raises(ErrorConfiguracion, match="no está dado de alta"):
        vigilar.ejecutar(conn, ejecutor=lambda *_a: None, max_consultas=0, motor_icp="NOEXISTE")
    vigilar.ejecutar(conn, ejecutor=lambda *_a: None, max_consultas=0)
    m = motores.ver(conn, "NAS")
    assert m.arranque is not None and m.latido is not None and m.version


# --- Límites frente a F5 por motor -----------------------------------------------------------


def test_suelo_sesion_nueva_y_concurrencia_por_motor(conn: psycopg.Connection) -> None:
    otro(conn)
    nas = intervalo.reservar(conn, "probar", sesion_nueva=True)  # NAS (CITA_MOTOR)
    assert nas.motor == "NAS"
    # Sin terminar: en NAS hay una en curso (concurrencia 1), acaba de empezar (suelo) y
    # abrió navegador (sesión nueva). Nada de eso frena a B.
    permiso_b = intervalo.reservar(conn, "vigilar", sesion_nueva=True, motor=B)
    assert permiso_b.motor == B
    with pytest.raises(intervalo.IntervaloNoCumplido):
        intervalo.reservar(conn, "probar")
    with pytest.raises(intervalo.IntervaloNoCumplido):
        intervalo.reservar(conn, "probar", motor=B)
    assert (intervalo.en_curso(conn), intervalo.en_curso(conn, B)) == (1, 1)
    assert _motor_de(conn, "icp_recorrido") == ["NAS", B]
    assert intervalo.ultimo_inicio(conn, B) == permiso_b.inicio


def test_breaker_por_motor(conn: psycopg.Connection) -> None:
    otro(conn)
    breaker.abrir(conn, cl.WAF_RECHAZO, 900)  # NAS
    assert breaker.abierto_hasta(conn, B) is None
    assert breaker.abierto_hasta(conn, "NAS") is not None
    assert breaker.abierto_hasta(conn) is not None  # sin motor, cualquiera (el CMS, hasta la 4b)
    intervalo.reservar(conn, "probar", motor=B)  # B consulta con el de NAS abierto
    with pytest.raises(intervalo.BreakerAbierto):
        intervalo.reservar(conn, "probar")
    assert not breaker.cerrar(conn, motor=B)  # un éxito de B no cierra el de NAS
    assert breaker.abierto_hasta(conn, "NAS") is not None
    assert _motor_de(conn, "breaker_evento") == ["NAS"]


def test_la_escalada_del_breaker_es_de_cada_motor(conn: psycopg.Connection) -> None:
    otro(conn)
    for _ in range(2):
        breaker.abrir(conn, cl.WAF_RECHAZO, 900, factor=2, maximo_s=7200, memoria_s=21600, motor=B)
    breaker.abrir(conn, cl.WAF_RECHAZO, 900, factor=2, maximo_s=7200, memoria_s=21600)  # NAS: primera vez
    esperas = conn.execute("SELECT motor, espera FROM breaker_evento ORDER BY id").fetchall()
    assert [(m, e.total_seconds()) for m, e in esperas] == [(B, 900), (B, 1800), ("NAS", 900)]


def test_abandonar_solo_los_de_su_motor(conn: psycopg.Connection) -> None:
    otro(conn)
    intervalo.reservar(conn, "vigilar")
    intervalo.reservar(conn, "vigilar", motor=B)
    assert intervalo.abandonar(conn, B) == 1
    assert conn.execute("SELECT motor FROM icp_recorrido WHERE fin IS NULL").fetchall() == [("NAS",)]


# --- Problemas de salida y WAF por motor --------------------------------------------------------


def test_problemas_de_ip_por_motor(conn: psycopg.Connection) -> None:
    otro(conn)
    a = problemas.activar(conn, problemas.WAF, 86400)
    b = problemas.activar(conn, problemas.WAF, 86400, motor=B)
    assert a.id != b.id and a.accion == b.accion == problemas.NUEVO
    assert problemas.activar(conn, problemas.WAF, 86400, motor=B).id == b.id  # el mismo, deduplicado
    problemas.activar(conn, problemas.racha(1), 86400)
    resueltos = problemas.resolver(conn, problemas.WAF, problemas.racha(1), motor=B)
    assert [p.clave for p in resueltos] == [problemas.WAF, problemas.racha(1)]
    abiertos = conn.execute("SELECT clave, motor FROM aviso_problema WHERE resuelto IS NULL").fetchall()
    assert abiertos == [(problemas.WAF, "NAS")]


def test_el_waf_de_un_motor_lleva_su_nombre_y_solo_es_suyo(conn: psycopg.Connection) -> None:
    otro(conn)
    b = Banco(conn, [resultado(cl.WAF_RECHAZO)])
    avisos = Avisos()
    b.consulta(notificar=avisos, motor=B)
    assert avisos.titulos() == [("ICP bloqueado · B", 4)]  # dos motores: el aviso dice cuál
    assert _motor_de(conn, "icp_recorrido") == [B]
    assert _motor_de(conn, "breaker_evento") == [B]
    assert conn.execute("SELECT clave, motor FROM aviso_problema").fetchall() == [(problemas.WAF, B)]
    assert breaker.abierto_hasta(conn, "NAS") is None


# --- Salida e IP duplicada ---------------------------------------------------------------------


def _salida(ip: str, vistos: list[int] | None = None) -> Any:
    def comprobar(asn: int) -> Salida:
        if vistos is not None:
            vistos.append(asn)
        return Salida(ip, asn)

    return comprobar


def test_dos_motores_con_la_misma_ip_no_tocan_icp(conn: psycopg.Connection) -> None:
    otro(conn)
    motores.arrancar(conn, "NAS", "x")
    assert motores.comprobar_salida(conn, "NAS", _salida("83.58.51.9"), 3352).ip == "83.58.51.9"
    motores.arrancar(conn, B, "x")
    with pytest.raises(PreviaFallida, match="NAS sale por la misma IP"):
        motores.comprobar_salida(conn, B, _salida("83.58.51.9"), 3352)
    motores.comprobar_salida(conn, B, _salida("83.53.132.13"), 3352)  # otra IP: bien
    m = motores.ver(conn, B)
    assert (m.ip_salida, m.asn) == ("83.53.132.13", 3352)


def test_un_motor_sin_latido_reciente_no_bloquea_la_ip(conn: psycopg.Connection) -> None:
    otro(conn)
    motores.comprobar_salida(conn, "NAS", _salida("83.58.51.9"), 3352)
    conn.execute("UPDATE motor SET latido = clock_timestamp() - interval '4 minutes' WHERE nombre = 'NAS'")
    motores.comprobar_salida(conn, B, _salida("83.58.51.9"), 3352)  # NAS parado hace más de 3 min


def test_asn_esperado_del_motor(conn: psycopg.Connection) -> None:
    motores.alta(conn, B, asn=12479)
    vistos: list[int] = []
    motores.comprobar_salida(conn, B, _salida("1.2.3.4", vistos), 3352)
    motores.comprobar_salida(conn, "NAS", _salida("5.6.7.8", vistos), 3352)
    assert vistos == [12479, 3352]


def test_recorrido_con_ip_duplicada_es_previa_fallida(conn: psycopg.Connection) -> None:
    otro(conn)
    motores.arrancar(conn, B, "x")
    conn.execute("UPDATE motor SET ip_salida = '83.58.51.9' WHERE nombre = %s", (B,))
    b = Banco(conn, [resultado(cl.SIN_CITA)])  # su comprobación de salida da 83.58.51.9
    avisos = Avisos()
    assert b.consulta(notificar=avisos).estado == cl.PREVIA_FALLIDA
    assert b.sesion.consultas == 0  # no se tocó ICP
    assert avisos.titulos() == [("Salida no verificada · NAS", 4)]


# --- Búsquedas y reconocimientos asignados ------------------------------------------------------


def test_cambiar_de_motor(conn: psycopg.Connection, oyente: Any) -> None:
    otro(conn)
    varias(conn, 1)
    oyente()
    assert busquedas.cambiar_motor(conn, "b1", "b")
    assert oyente() == 1  # vigilar se entera
    assert not busquedas.cambiar_motor(conn, "b1", B)
    assert [f.motor for f in busquedas.listar(conn)] == [B]
    assert conn.execute("SELECT evento, motor FROM busqueda_evento WHERE evento = 'motor'").fetchall() == [("motor", B)]
    with pytest.raises(ErrorUsuario, match="no existe el motor"):
        busquedas.cambiar_motor(conn, "b1", "OTRO")
    assert [o.nombre for o in recorrido.objetivos(conn, motor=B)] == ["b1"]
    assert recorrido.objetivos(conn, motor="NAS") == []


def test_reconocimientos_de_cada_motor(cola: psycopg.Connection) -> None:  # noqa: F811
    otro(cola)
    rec.pedir(cola, "prueba-rec", "cli", motor="b")
    assert rec.siguiente(cola, "NAS") is None and rec.en_cola(cola, "NAS") == 0
    pendiente = rec.siguiente(cola, B)
    assert pendiente is not None and pendiente.motor == B
    assert rec.abandonar(cola, "NAS") == 0
    with pytest.raises(ErrorUsuario, match="no existe el motor"):
        rec.pedir_provincia(cola, "Burgos", "cli", motor="OTRO")


# --- Cada coordinador, lo suyo --------------------------------------------------------------------


def test_cada_coordinador_solo_sus_busquedas_y_la_reasignacion(conn: psycopg.Connection) -> None:
    otro(conn)
    varias(conn, 2)
    busquedas.cambiar_motor(conn, "b2", B)
    ids = {o.nombre: o.busqueda_id for o in recorrido.objetivos(conn)}
    params = parametros.cargar(conn)
    with coordinador(conn, lambda *_a: None) as nas, coordinador(conn, lambda *_a: None, motor=B) as b:
        nas.ciclo(params, datetime.now(UTC))
        b.ciclo(params, datetime.now(UTC))
        assert set(nas.trabajadores) == {ids["b1"]} and set(b.trabajadores) == {ids["b2"]}
        busquedas.cambiar_motor(conn, "b1", B)  # la pierde NAS: la cierra como una pausa
        nas.ciclo(params, datetime.now(UTC))
        b.ciclo(params, datetime.now(UTC))
        assert nas.trabajadores == {} and set(b.trabajadores) == {ids["b1"], ids["b2"]}
    assert motores.ver(conn, B).latido is not None  # late en cada vuelta


class Reserva:
    """Ejecutor que pide turno en la base como recorrido.ejecutar, con el motor de su coordinador."""

    def __init__(self, motor: str) -> None:
        self.motor = motor
        self.resultados: list[str] = []
        self._cerrojo = threading.Lock()

    def __call__(self, c: psycopg.Connection, o: recorrido.Objetivo, e: Any, p: Any) -> None:
        try:
            permiso = intervalo.reservar(c, "vigilar", o.busqueda_id, sesion_nueva=True, motor=self.motor)
            intervalo.terminar(c, permiso)
            r = "turno"
        except intervalo.IntervaloNoCumplido as exc:
            r = type(exc).__name__
        with self._cerrojo:
            self.resultados.append(r)


def test_dos_motores_consultan_a_la_vez_y_cada_uno_con_su_suelo(conn: psycopg.Connection) -> None:
    otro(conn)
    varias(conn, 2)
    busquedas.cambiar_motor(conn, "b2", B)
    params = parametros.cargar(conn)
    f_nas, f_b = Reserva("NAS"), Reserva(B)
    with coordinador(conn, f_nas) as nas, coordinador(conn, f_b, motor=B) as b:
        ahora = datetime.now(UTC)
        assert nas.ciclo(params, ahora)[1] is True
        assert b.ciclo(params, ahora)[1] is True  # el turno de NAS no frena a B
        nas.asentar()
        b.asentar()
    assert (f_nas.resultados, f_b.resultados) == (["turno"], ["turno"])
    assert sorted(_motor_de(conn, "icp_recorrido")) == [B, "NAS"]


# --- Motor parado (fase 4b, migración 0033) ------------------------------------------------------


def _sin_latido(conn: psycopg.Connection, nombre: str, hace_s: float) -> None:
    conn.execute(
        "UPDATE motor SET latido = clock_timestamp() - make_interval(secs => %s) WHERE nombre = %s", (hace_s, nombre)
    )


def test_parametro_y_clave_parado(conn: psycopg.Connection) -> None:
    assert parametros.cargar(conn).motor_parado_aviso_s == 600
    with pytest.raises(psycopg.errors.CheckViolation):  # parado lleva el motor
        conn.execute("INSERT INTO aviso_problema (clave) VALUES ('parado')")


def test_aviso_de_motor_parado_y_de_vuelta(conn: psycopg.Connection) -> None:
    otro(conn)
    varias(conn, 1)
    busquedas.cambiar_motor(conn, "b1", B)
    _sin_latido(conn, B, 700)
    params = parametros.cargar(conn)
    avisos = Avisos()
    with coordinador(conn, lambda *_a: None, notificar=avisos) as nas:
        motores.latir(conn, "NAS")
        nas.revisar_motores(params)
        assert avisos.titulos() == [("Motor parado · B", 4)]
        assert "Sus 1 búsqueda(s) activa(s) no se vigilan" in avisos.enviados[0][1]
        nas.revisar_motores(params)  # sigue parado: sin repetir (hasta el recordatorio)
        assert len(avisos.enviados) == 1
        assert conn.execute(
            "SELECT clave, motor FROM aviso_problema WHERE resuelto IS NULL"
        ).fetchall() == [(problemas.PARADO, B)]
        motores.latir(conn, B)  # vuelve: ahora el vigía es B (va antes que NAS) y lo cierra él
        nas.revisar_motores(params)
        assert len(avisos.enviados) == 1
    with coordinador(conn, lambda *_a: None, notificar=avisos, motor=B) as b:
        b.revisar_motores(params)
    assert avisos.titulos()[1:] == [("Motor de vuelta · B", 2)]
    assert conn.execute("SELECT count(*) FROM aviso_problema WHERE resuelto IS NULL").fetchone() == (0,)


def test_sin_busquedas_activas_o_dentro_del_plazo_no_avisa(conn: psycopg.Connection) -> None:
    otro(conn)
    varias(conn, 1)
    busquedas.cambiar_motor(conn, "b1", B)
    busquedas.desactivar(conn, "b1")
    _sin_latido(conn, B, 7200)
    params = parametros.cargar(conn)
    avisos = Avisos()
    with coordinador(conn, lambda *_a: None, notificar=avisos) as nas:
        motores.latir(conn, "NAS")
        nas.revisar_motores(params)  # sin búsquedas activas
        busquedas.activar(conn, "b1")
        _sin_latido(conn, B, 300)  # parado hace 5 min, por debajo de motor.parado_aviso_s
        nas.revisar_motores(params)
    assert avisos.enviados == []


def test_motor_que_nunca_arranco(conn: psycopg.Connection) -> None:
    otro(conn)
    varias(conn, 1)
    busquedas.cambiar_motor(conn, "b1", B)
    conn.execute("UPDATE motor SET alta = clock_timestamp() - interval '1 hour' WHERE nombre = %s", (B,))
    avisos = Avisos()
    with coordinador(conn, lambda *_a: None, notificar=avisos) as nas:
        motores.latir(conn, "NAS")
        nas.revisar_motores(parametros.cargar(conn))
    assert avisos.titulos() == [("Motor parado · B", 4)]
    assert avisos.enviados[0][1].startswith("No ha arrancado nunca.")


def test_avisa_solo_el_vigia(conn: psycopg.Connection) -> None:
    """NAS y B laten; C está parado. Avisa B (el primero por nombre de los que laten)."""
    otro(conn)
    motores.alta(conn, "C")
    varias(conn, 1)
    busquedas.cambiar_motor(conn, "b1", "C")
    _sin_latido(conn, "C", 700)
    params = parametros.cargar(conn)
    en_nas, en_b = Avisos(), Avisos()
    with (coordinador(conn, lambda *_a: None, notificar=en_nas) as nas,
          coordinador(conn, lambda *_a: None, notificar=en_b, motor=B) as b):
        motores.latir(conn, "NAS")
        motores.latir(conn, B)
        assert motores.vigia(conn) == B
        nas.revisar_motores(params)
        b.revisar_motores(params)
    assert en_nas.enviados == []
    assert en_b.titulos() == [("Motor parado · C", 4)]


def test_el_ciclo_revisa_los_motores(conn: psycopg.Connection) -> None:
    otro(conn)
    varias(conn, 1)
    busquedas.cambiar_motor(conn, "b1", B)
    _sin_latido(conn, B, 700)
    avisos = Avisos()
    with coordinador(conn, lambda *_a: None, notificar=avisos) as nas:
        nas.ciclo(parametros.cargar(conn), datetime.now(UTC))
    assert avisos.titulos() == [("Motor parado · B", 4)]


# --- Cualquier ASN, con aviso si cambia (19/12/2026) -----------------------------------------------


def test_aviso_si_cambia_el_asn_y_no_si_solo_cambia_la_ip(conn: psycopg.Connection) -> None:
    cambios: list[tuple[str, str]] = []

    def anotar(t: str, c: str) -> None:
        cambios.append((t, c))

    motores.comprobar_salida(conn, "NAS", lambda _a: Salida("83.58.51.9", 3352), 0, anotar)  # la primera: nada
    motores.comprobar_salida(conn, "NAS", lambda _a: Salida("83.58.51.10", 3352), 0, anotar)  # IP dinámica
    assert cambios == []
    motores.comprobar_salida(conn, "NAS", lambda _a: Salida("90.160.1.2", 12479), 0, anotar)
    assert cambios == [("Salida cambiada · NAS", "Sale por AS12479 (antes AS3352). Sigue consultando: si no es "
                        "el proveedor de ese sitio (VPN, móvil, nodo de salida), páralo.")]
    assert motores.ver(conn, "NAS").asn == 12479


def test_recorrido_con_cualquier_asn_avisa_y_consulta(conn: psycopg.Connection) -> None:
    from cita_watcher.datos import parametros as p

    with conn.transaction(force_rollback=True):
        p.fijar(conn, "asn.esperado", "0")
        conn.execute("UPDATE motor SET asn = 12479 WHERE nombre = 'NAS'")  # la línea anterior
        b = Banco(conn, [resultado(cl.SIN_CITA)])
        assert b.params.asn_esperado == 0
        b.comprobar = lambda _asn: Salida("83.58.51.9", 3352)  # type: ignore[method-assign]  # la línea nueva
        avisos = Avisos()
        assert b.consulta(notificar=avisos).estado == cl.SIN_CITA
        assert avisos.titulos() == [("Salida cambiada · NAS", 4)]
        assert "Sale por AS3352 (antes AS12479)" in avisos.enviados[0][1]
        assert b.sesion.consultas == 1
