"""Migración 0004: tabla `parametro` con vigencia, valores sembrados y `fijar`.

Los cambios se hacen dentro de transacciones con force_rollback: la siembra de la
migración es común a toda la sesión de tests.
"""

from __future__ import annotations

from datetime import datetime, timedelta

import psycopg
import pytest

from cita_watcher import planificador
from cita_watcher.datos import parametros
from cita_watcher.errores import ErrorUsuario
from cita_watcher.icp import intervalo
from cita_watcher.tiempo import MADRID


def test_valores_sembrados(conn: psycopg.Connection) -> None:
    p = parametros.cargar(conn)
    assert p.asn_esperado == 3352
    assert p.intervalo_minimo_s == 20
    assert {f.nombre for f in p.franjas} == {"caliente", "templada", "valle"}
    assert (p.por_defecto.nombre, p.por_defecto.min_s, p.por_defecto.max_s) == ("templada", 120, 300)
    assert (p.sesion_max_consultas, p.sesion_max_s, p.salida_revalidar_s) == (50, 1800, 900)
    assert (p.breaker_espera_s, p.breaker_factor, p.breaker_max_s, p.breaker_desconocido_s) == (900, 2, 7200, 600)
    assert p.error_icp_umbral == 3
    assert p.icp_espera_challenge_s == 30  # 0010
    assert p.breaker_memoria_s == 21600  # 0011
    assert p.sesion_repetir_sin_aceptar is False  # 0012: nace apagado (no verificado)
    assert p.reserva_relevo_max_s == 1800  # 0014: 30 min para la persona tras HAY_CITA
    assert p.sesion_nueva_min_s == 600  # 0015: 10 min entre navegadores nuevos
    assert p.logs_retencion_dias == 30  # 0022
    assert p.reserva_vigilar_durante is True  # 0028: la reserva en su hilo (3a)
    assert (p.motor_navegadores_max, p.motor_consulta_max_s) == (5, 180)  # 0030 (3b-2)
    assert p.motor_concurrencia_max == 1  # 0031 (3c)
    assert p.motor_parado_aviso_s == 600  # 0033 (4b)
    lunes = datetime(2026, 11, 23, 8, 0, tzinfo=MADRID)
    assert planificador.franja_actual(lunes, p.franjas, p.por_defecto).nombre == "caliente"
    assert intervalo.minimo(conn) == timedelta(seconds=20)


def test_listar_todos_los_vigentes(conn: psycopg.Connection) -> None:
    assert [f.nombre for f in parametros.listar(conn)] == sorted(parametros.NOMBRES)


def test_fijar_cierra_el_vigente_y_conserva_el_historico(conn: psycopg.Connection) -> None:
    with conn.transaction(force_rollback=True):
        assert parametros.fijar(conn, "intervalo.minimo_s", "30") == 30
        assert parametros.cargar(conn).intervalo_minimo_s == 30
        assert intervalo.minimo(conn) == timedelta(seconds=30)
        fila = conn.execute(
            """
            SELECT count(*), count(*) FILTER (WHERE upper_inf(vigencia))
            FROM parametro WHERE nombre = 'intervalo.minimo_s'
            """
        ).fetchone()
        assert fila == (2, 1)  # el anterior queda cerrado, no borrado


def test_suelo_de_20_s_aunque_se_baje_a_mano(conn: psycopg.Connection) -> None:
    """Un valor menor metido con SQL (sin `fijar`) no baja el suelo del cliente (01/12/2026)."""
    assert intervalo.INTERVALO_POR_DEFECTO == timedelta(seconds=parametros.INTERVALO_MINIMO_S)
    with conn.transaction(force_rollback=True):
        conn.execute(
            "UPDATE parametro SET valor = '5' WHERE nombre = 'intervalo.minimo_s' AND upper_inf(vigencia)"
        )
        assert intervalo.minimo(conn) == timedelta(seconds=20)


def test_fijar_franjas(conn: psycopg.Connection) -> None:
    nuevas = '[{"nombre": "caliente", "dias": [1,2,3,4,5], "desde": "08:00", "hasta": "09:00", "min_s": 30, "max_s": 60}]'
    with conn.transaction(force_rollback=True):
        parametros.fijar(conn, "frecuencia.franjas", nuevas)
        p = parametros.cargar(conn)
        assert len(p.franjas) == 1 and p.franjas[0].min_s == 30


@pytest.mark.parametrize(
    ("nombre", "valor", "mensaje"),
    [
        ("intervalo.inventado", "5", "desconocido"),
        ("intervalo.minimo_s", "no es json", "JSON"),
        ("intervalo.minimo_s", "0", "no válido"),
        ("intervalo.minimo_s", "19", "no válido"),  # suelo duro de 20 s (01/12/2026)
        ("intervalo.minimo_s", "true", "no válido"),
        ("error_icp.umbral", "2.5", "no válido"),
        ("breaker.max_s", "60", "no válido"),  # menor que breaker.espera_s
        ("breaker.memoria_s", "-1", "no válido"),
        ("sesion.repetir_sin_aceptar", "1", "no válido"),  # booleano, no número
        ("frecuencia.franjas", '[{"nombre": "x"}]', "no válido"),
        ("frecuencia.por_defecto", '{"nombre": "x", "min_s": 10, "max_s": 5}', "no válido"),
    ],
)
def test_fijar_rechaza_y_no_cambia_nada(conn: psycopg.Connection, nombre: str, valor: str, mensaje: str) -> None:
    antes = conn.execute("SELECT count(*) FROM parametro").fetchone()
    with pytest.raises(ErrorUsuario, match=mensaje):
        parametros.fijar(conn, nombre, valor)
    assert conn.execute("SELECT count(*) FROM parametro").fetchone() == antes


def test_asn_del_env_si_no_hay_parametro(conn: psycopg.Connection, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ASN_ESPERADO", "1234")
    assert parametros.asn_esperado(conn) == 3352  # manda la tabla
    with conn.transaction(force_rollback=True):
        conn.execute("DELETE FROM parametro WHERE nombre = 'asn.esperado'")
        assert parametros.asn_esperado(conn) == 1234
        assert parametros.cargar(conn).asn_esperado == 1234
    assert parametros.asn_esperado(None) == 1234


def test_repetir_sin_aceptar_se_enciende(conn: psycopg.Connection) -> None:
    with conn.transaction(force_rollback=True):
        assert parametros.fijar(conn, "sesion.repetir_sin_aceptar", "true") is True
        assert parametros.cargar(conn).sesion_repetir_sin_aceptar is True


# --- fijar_varios e historial (fase 2d-2, migración 0020) --------------------------------

FRANJAS_2D2 = [
    {"nombre": "caliente", "dias": [1, 2, 3, 4, 5], "desde": "08:00", "hasta": "10:00", "min_s": 300, "max_s": 480},
    {"nombre": "valle", "dias": [6, 7], "desde": "00:00", "hasta": "24:00", "min_s": 1200, "max_s": 1800},
]
DEFECTO_2D2 = {"nombre": "templada", "min_s": 600, "max_s": 900}


def _versiones(conn: psycopg.Connection, nombre: str) -> int:
    return conn.execute("SELECT count(*) FROM parametro WHERE nombre = %s", (nombre,)).fetchone()[0]


def test_fijar_varios_en_un_instante_con_origen(conn: psycopg.Connection) -> None:
    with conn.transaction(force_rollback=True):
        instante = parametros.fijar_varios(
            conn, {"frecuencia.franjas": FRANJAS_2D2, "frecuencia.por_defecto": DEFECTO_2D2}, origen="cms"
        )
        filas = conn.execute(
            "SELECT nombre, lower(vigencia), origen FROM parametro WHERE nombre LIKE 'frecuencia.%%' "
            "AND upper_inf(vigencia) ORDER BY nombre"
        ).fetchall()
        assert filas == [("frecuencia.franjas", instante, "cms"), ("frecuencia.por_defecto", instante, "cms")]
        p = parametros.cargar(conn)
        assert (len(p.franjas), p.por_defecto.min_s) == (2, 600)
        h = parametros.historial(conn, "frecuencia.franjas")
        assert (h[0].valor, h[0].origen, h[0].hasta, h[1].hasta) == (FRANJAS_2D2, "cms", None, instante)


def test_fijar_varios_avisa_una_sola_vez(conn: psycopg.Connection, oyente) -> None:  # type: ignore[no-untyped-def]
    """El NOTIFY solo llega al confirmar: aquí se confirma y se deja como estaba."""
    antes = {n: v for n, v in parametros.vigentes(conn).items() if n in parametros.EDITABLES_CMS}
    oyente()
    try:
        parametros.fijar_varios(
            conn, {"frecuencia.franjas": FRANJAS_2D2, "frecuencia.por_defecto": DEFECTO_2D2}, origen="cms"
        )
        assert oyente() == 1
    finally:
        parametros.fijar_varios(conn, antes, origen="cli")


def test_fijar_varios_es_todo_o_nada(conn: psycopg.Connection) -> None:
    antes = conn.execute("SELECT count(*) FROM parametro").fetchone()
    with pytest.raises(ErrorUsuario, match="no válido"):
        parametros.fijar_varios(
            conn, {"frecuencia.franjas": FRANJAS_2D2, "frecuencia.por_defecto": {"nombre": "x", "min_s": 9, "max_s": 1}},
            origen="cms",
        )
    assert conn.execute("SELECT count(*) FROM parametro").fetchone() == antes


def test_fijar_varios_sin_cambios_no_crea_version(conn: psycopg.Connection) -> None:
    with conn.transaction(force_rollback=True):
        actual = parametros.vigentes(conn)["frecuencia.por_defecto"]
        n = _versiones(conn, "frecuencia.por_defecto")
        assert parametros.fijar_varios(conn, {"frecuencia.por_defecto": actual}, origen="cms") is None
        assert _versiones(conn, "frecuencia.por_defecto") == n


def test_fijar_varios_solo_lo_permitido(conn: psycopg.Connection) -> None:
    with pytest.raises(ErrorUsuario, match="no se puede cambiar desde aquí"):
        parametros.fijar_varios(conn, {"intervalo.minimo_s": 60}, origen="cms", solo=parametros.EDITABLES_CMS)
    with pytest.raises(ErrorUsuario, match="desconocido"):
        parametros.fijar_varios(conn, {"intervalo.inventado": 1}, origen="cms")


def test_fijar_varios_rechaza_si_otro_cambio_entre_medias(conn: psycopg.Connection) -> None:
    with conn.transaction(force_rollback=True):
        base = {f.nombre: f.desde for f in parametros.listar(conn) if f.nombre in parametros.EDITABLES_CMS}
        parametros.fijar(conn, "frecuencia.por_defecto", '{"nombre": "templada", "min_s": 100, "max_s": 200}')
        n = _versiones(conn, "frecuencia.franjas")
        with pytest.raises(ErrorUsuario, match="ha cambiado mientras lo editabas"):
            parametros.fijar_varios(conn, {"frecuencia.franjas": FRANJAS_2D2}, origen="cms",
                                    solo=parametros.EDITABLES_CMS, base=base)
        assert _versiones(conn, "frecuencia.franjas") == n


def test_fijar_desde_la_cli_guarda_el_origen(conn: psycopg.Connection) -> None:
    with conn.transaction(force_rollback=True):
        parametros.fijar(conn, "intervalo.minimo_s", "25")
        assert parametros.historial(conn, "intervalo.minimo_s")[0].origen == "cli"
