"""Consultas solapadas (fase 3c, migración 0031): `icp_recorrido.fin`,
`motor.concurrencia_max` y el breaker como barrera en la base (icp/intervalo.py); el
breaker y los problemas solo los cierra un éxito posterior; el coordinador con plazas."""

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
import pytest

from cita_watcher import breaker, problemas, recorrido
from cita_watcher.datos import parametros
from cita_watcher.icp import clasificador as cl
from cita_watcher.icp import intervalo

from .coordinacion import con_sesion_abierta, coordinador
from .test_recorrido import Banco, SesionFalsa, resultado
from .test_trabajadores import Lento, varias


def en_curso(conn: psycopg.Connection, hace_s: float, origen: str = "vigilar") -> int:
    """Un recorrido en curso (fin NULL, como los de intervalo.reservar) de hace `hace_s`."""
    fila = conn.execute(
        "INSERT INTO icp_recorrido (inicio, origen, fin) VALUES (clock_timestamp() - make_interval(secs => %s), %s, NULL)"
        " RETURNING id",
        (hace_s, origen),
    ).fetchone()
    assert fila is not None
    return int(fila[0])


# --- Migración ------------------------------------------------------------------------------


def test_columna_fin_indice_y_lectura(conn: psycopg.Connection) -> None:
    conn.execute("INSERT INTO icp_recorrido (origen) VALUES ('probar')")
    # Una fila insertada sin fin nace terminada: solo reservar crea recorridos en curso.
    assert conn.execute("SELECT fin IS NOT NULL FROM icp_recorrido").fetchone() == (True,)
    assert conn.execute(
        "SELECT count(*) FROM pg_indexes WHERE tablename = 'icp_recorrido' AND indexdef LIKE '%%fin IS NULL%%'"
    ).fetchone() == (1,)
    for rol in ("cita_ro", "cita_cms"):
        assert conn.execute(
            "SELECT has_column_privilege(%s, 'icp_recorrido', 'fin', 'SELECT')", (rol,)
        ).fetchone() == (True,), rol
    assert parametros.cargar(conn).motor_concurrencia_max == 1


# --- La base como última barrera ---------------------------------------------------------------


def test_reservar_nace_en_curso_y_terminar_libera_la_plaza(conn: psycopg.Connection) -> None:
    permiso = intervalo.reservar(conn, "probar")
    assert intervalo.en_curso(conn) == 1
    conn.execute("UPDATE icp_recorrido SET inicio = inicio - interval '30 seconds'")  # suelo cumplido
    with pytest.raises(intervalo.ConcurrenciaNoCumplida, match="1 consulta"):
        intervalo.reservar(conn, "vigilar")
    assert conn.execute("SELECT count(*) FROM icp_recorrido").fetchone() == (1,)  # no registra nada
    intervalo.terminar(conn, permiso)
    assert intervalo.en_curso(conn) == 0
    intervalo.reservar(conn, "vigilar")


def test_hasta_concurrencia_max(conn: psycopg.Connection) -> None:
    with conn.transaction(force_rollback=True):
        parametros.fijar(conn, "motor.concurrencia_max", "2")
        en_curso(conn, 60)
        en_curso(conn, 30)
        with pytest.raises(intervalo.ConcurrenciaNoCumplida) as exc:
            intervalo.reservar(conn, "vigilar")
        assert exc.value.en_curso == 2
        assert isinstance(exc.value, intervalo.IntervaloNoCumplido)  # vigilar espera, sin fallo
        conn.execute("UPDATE icp_recorrido SET fin = clock_timestamp() WHERE inicio < clock_timestamp() - interval '45 seconds'")
        intervalo.reservar(conn, "probar")  # probar cuenta igual
        assert intervalo.en_curso(conn) == 2


def test_un_recorrido_sin_fin_mas_viejo_que_consulta_max_no_cuenta(conn: psycopg.Connection) -> None:
    en_curso(conn, 181)  # motor caído a mitad (motor.consulta_max_s = 180)
    assert intervalo.en_curso(conn) == 0
    intervalo.reservar(conn, "vigilar")


def test_sin_parametro_la_concurrencia_es_1(conn: psycopg.Connection) -> None:
    with conn.transaction(force_rollback=True):
        conn.execute("DELETE FROM parametro WHERE nombre = 'motor.concurrencia_max'")
        assert intervalo.concurrencia_max(conn) == 1
        en_curso(conn, 30)
        with pytest.raises(intervalo.ConcurrenciaNoCumplida):
            intervalo.reservar(conn, "vigilar")


def test_con_el_breaker_abierto_no_hay_turno(conn: psycopg.Connection) -> None:
    breaker.abrir(conn, cl.WAF_RECHAZO, 900)
    with pytest.raises(intervalo.BreakerAbierto, match="breaker abierto") as exc:
        intervalo.reservar(conn, "probar")
    assert timedelta(seconds=850) < exc.value.restante <= timedelta(seconds=900)
    assert conn.execute("SELECT count(*) FROM icp_recorrido").fetchone() == (0,)
    conn.execute("UPDATE breaker_evento SET abierto = abierto - interval '1 hour'")  # pausa cumplida
    intervalo.reservar(conn, "probar")


def test_abandonar_al_arrancar_solo_los_del_motor(conn: psycopg.Connection) -> None:
    en_curso(conn, 10, "vigilar")
    en_curso(conn, 10, "reconocer")
    en_curso(conn, 10, "probar")
    assert intervalo.abandonar(conn) == 2
    assert conn.execute("SELECT origen FROM icp_recorrido WHERE fin IS NULL").fetchall() == [("probar",)]


# --- Breaker y problemas: solo los cierra un éxito posterior -----------------------------------


def test_breaker_abierto_despues_de_empezar_no_lo_cierra_ese_exito(conn: psycopg.Connection) -> None:
    antes = conn.execute("SELECT clock_timestamp()").fetchone()[0]  # type: ignore[index]
    breaker.abrir(conn, cl.WAF_RECHAZO, 900)
    assert not breaker.cerrar(conn, antes_de=antes)
    assert breaker.abierto_hasta(conn) is not None
    despues = conn.execute("SELECT clock_timestamp()").fetchone()[0]  # type: ignore[index]
    assert breaker.cerrar(conn, antes_de=despues)


def test_problema_abierto_despues_de_empezar_no_lo_resuelve(conn: psycopg.Connection) -> None:
    antes = conn.execute("SELECT clock_timestamp()").fetchone()[0]  # type: ignore[index]
    problemas.activar(conn, problemas.WAF, 86400)
    assert problemas.resolver(conn, problemas.WAF, antes_de=antes) == []
    assert [p.clave for p in problemas.resolver(conn, problemas.WAF)] == [problemas.WAF]


class OtraAbreElBreaker(SesionFalsa):
    """Mientras esta consulta sigue en curso, otra (de otro trabajador) recibe un
    WAF_RECHAZO: abre el breaker y el problema."""

    def __init__(self, conn: psycopg.Connection, resultados: list[Any]) -> None:
        super().__init__(resultados)
        self.conn = conn

    def consultar(self, permiso: object, hasta: str = "acCitar") -> Any:
        breaker.abrir(self.conn, cl.WAF_RECHAZO, 900)
        problemas.activar(self.conn, problemas.WAF, 86400)
        return super().consultar(permiso, hasta)


def test_un_exito_solapado_no_borra_el_breaker_de_otra(conn: psycopg.Connection) -> None:
    b = Banco(conn, [resultado(cl.SIN_CITA)])
    b.sesion = OtraAbreElBreaker(conn, [resultado(cl.SIN_CITA)])
    assert b.consulta().estado == cl.SIN_CITA
    assert breaker.abierto_hasta(conn) is not None
    assert conn.execute("SELECT count(*) FROM aviso_problema WHERE resuelto IS NULL").fetchone() == (1,)


# --- recorrido marca el fin ------------------------------------------------------------------


def _fin(conn: psycopg.Connection) -> list[bool]:
    return [f[0] for f in conn.execute("SELECT fin IS NOT NULL FROM icp_recorrido ORDER BY id")]


def test_recorrido_marca_el_fin_al_terminar(conn: psycopg.Connection) -> None:
    b = Banco(conn, [resultado(cl.SIN_CITA)])
    b.consulta()
    assert _fin(conn) == [True]


class Rompe(SesionFalsa):
    def consultar(self, permiso: object, hasta: str = "acCitar") -> Any:
        raise RuntimeError("el navegador se cerró")


def test_recorrido_marca_el_fin_aunque_falle_el_navegador(conn: psycopg.Connection) -> None:
    b = Banco(conn, [])
    b.sesion = Rompe([])
    assert b.consulta().estado == cl.DESCONOCIDO
    assert _fin(conn) == [True]


def test_la_reserva_no_ocupa_plaza(conn: psycopg.Connection) -> None:
    """El fin se marca antes de la reserva: con concurrencia 1, las demás siguen (3a)."""
    b = Banco(conn, [resultado(cl.HAY_CITA, ofertas=["Oficina 1"])])
    vistos: list[list[bool]] = []

    def en_segundo_plano(tarea: Any) -> bool:
        vistos.append(_fin(conn))
        return True  # la reserva queda «en curso» sin ejecutarse

    assert b.consulta(en_segundo_plano=en_segundo_plano).reserva_en_curso
    assert vistos == [[True]] and intervalo.en_curso(conn) == 0


# --- El coordinador con plazas ---------------------------------------------------------------


def test_coordinador_con_concurrencia_2(conn: psycopg.Connection) -> None:
    ids = varias(conn, 3)
    f = Lento(tarda_s=1.0)
    params = dataclasses.replace(parametros.cargar(conn), motor_concurrencia_max=2)
    with coordinador(conn, f) as c:
        # Con su navegador abierto: sesion.nueva_min_s no separa las consultas.
        for bid in ids:
            con_sesion_abierta(c, bid)
        t0 = datetime.now(UTC)
        espera, consulto, _ = c.ciclo(params, t0)
        assert consulto is True and espera < 2  # queda plaza: vuelve a planificar enseguida
        # El suelo global cuenta desde lo mandado, aunque aún no esté en icp_recorrido.
        assert c.ciclo(params, t0 + timedelta(seconds=1))[1] is False
        espera, consulto, _ = c.ciclo(params, t0 + timedelta(seconds=21))
        assert consulto is True and espera >= 60  # sin plaza: hasta un resultado
        assert c.ciclo(params, t0 + timedelta(seconds=42))[1] is False  # dos en curso
        c.asentar()
    assert f.maximo == 2 and len(f.llamadas) == 2
