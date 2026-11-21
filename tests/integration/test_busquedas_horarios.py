from collections.abc import Callable
from datetime import datetime, time, timedelta

import psycopg
import pytest

from cita_watcher.datos import busquedas, horarios
from cita_watcher.errores import ErrorUsuario

from .conftest import alta_titular

H1 = horarios.Horario((1, 2, 3, 4, 5), time(8), time(14, 30), 12, 4)
H2 = horarios.Horario((1, 2, 3, 4, 5, 6, 7), time(7), time(23), 20, 5)


def vigencias(conn: psycopg.Connection, nombre: str = "b1") -> list[tuple[datetime, datetime | None, int]]:
    return conn.execute(
        """
        SELECT lower(h.vigencia), upper(h.vigencia), h.intervalo_min FROM busqueda_horario h
        JOIN busqueda b ON b.id = h.busqueda_id WHERE b.nombre = %s ORDER BY lower(h.vigencia)
        """,
        (nombre,),
    ).fetchall()


def ahora(conn: psycopg.Connection) -> datetime:
    fila = conn.execute("SELECT now()").fetchone()
    assert fila is not None
    return fila[0]


@pytest.fixture
def b1(conn: psycopg.Connection) -> str:
    alta_titular(conn)
    busquedas.alta(conn, "b1", "burgos-huella-tie", "tf")
    return "b1"


# --- búsquedas ---------------------------------------------------------------


def test_alta_nace_inactiva(conn: psycopg.Connection, b1: str) -> None:
    [fila] = busquedas.listar(conn)
    assert (fila.nombre, fila.perfil, fila.titular, fila.activa, fila.vigente) == (
        "b1", "burgos-huella-tie", "tf", False, None
    )
    assert conn.execute("SELECT evento, origen FROM busqueda_evento").fetchall() == [("alta", "cli")]


@pytest.mark.parametrize(
    ("nombre", "perfil", "alias", "error"),
    [
        ("b1", "burgos-huella-tie", "tf", "ya existe"),
        ("b2", "no-existe", "tf", "no existe el perfil"),
        ("b2", "burgos-huella-tie", "nadie", "no existe el titular"),
        ("B 2", "burgos-huella-tie", "tf", "no válido"),
    ],
)
def test_alta_invalida(conn: psycopg.Connection, b1: str, nombre: str, perfil: str, alias: str, error: str) -> None:
    with pytest.raises(ErrorUsuario, match=error):
        busquedas.alta(conn, nombre, perfil, alias)


def test_activar_sin_horario_rechazado(conn: psycopg.Connection, b1: str) -> None:
    with pytest.raises(ErrorUsuario, match="sin horario|ni programado"):
        busquedas.activar(conn, "b1")
    assert conn.execute("SELECT activa FROM busqueda").fetchone() == (False,)


def test_activar_y_desactivar(conn: psycopg.Connection, b1: str) -> None:
    horarios.establecer(conn, "b1", H1)
    assert busquedas.activar(conn, "b1").cambiadas == ["b1"]
    assert busquedas.activar(conn, "b1").sin_cambio == ["b1"]
    assert busquedas.desactivar(conn, "b1").cambiadas == ["b1"]
    assert busquedas.desactivar(conn, "b1").sin_cambio == ["b1"]
    eventos = [f[0] for f in conn.execute("SELECT evento FROM busqueda_evento ORDER BY id")]
    assert eventos == ["alta", "activada", "desactivada"]
    # La pausa conserva titular y horario.
    [fila] = busquedas.listar(conn)
    assert fila.titular == "tf" and fila.vigente == H1


def test_activar_con_solo_horario_programado(conn: psycopg.Connection, b1: str) -> None:
    horarios.establecer(conn, "b1", H1, ahora(conn) + timedelta(days=1))
    assert busquedas.activar(conn, "b1").cambiadas == ["b1"]
    [fila] = busquedas.listar(conn)
    assert fila.vigente is None and fila.programado_desde is not None


def test_por_titular(conn: psycopg.Connection, b1: str) -> None:
    busquedas.alta(conn, "b2", "burgos-huella-tie", "tf")
    alta_titular(conn, alias="otro", nie="X1234567L", nombre="Otra Persona")
    busquedas.alta(conn, "b3", "burgos-huella-tie", "otro")
    horarios.establecer(conn, "b1", H1)
    horarios.establecer(conn, "b3", H1)

    r = busquedas.activar(conn, alias="tf")
    assert r.cambiadas == ["b1"]
    assert r.saltadas == [("b2", "no tiene horario vigente ni programado")]
    assert [b.nombre for b in busquedas.listar(conn, "tf")] == ["b1", "b2"]
    assert busquedas.desactivar(conn, alias="tf").cambiadas == ["b1"]
    # b3 es de otro titular: no se toca.
    assert conn.execute("SELECT activa FROM busqueda WHERE nombre = 'b3'").fetchone() == (False,)
    with pytest.raises(ErrorUsuario, match="no existe el titular"):
        busquedas.activar(conn, alias="nadie")
    with pytest.raises(ErrorUsuario, match="no ambos"):
        busquedas.activar(conn, "b1", "tf")


def test_check_activa_exige_titular(conn: psycopg.Connection, b1: str) -> None:
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute("UPDATE busqueda SET activa = true, titular_id = NULL")


# --- horarios ----------------------------------------------------------------


def test_primer_horario_abierto_desde_ahora(conn: psycopg.Connection, b1: str) -> None:
    antes = ahora(conn)
    instante = horarios.establecer(conn, "b1", H1)
    assert instante >= antes
    assert vigencias(conn) == [(instante, None, 12)]
    [f] = horarios.historial(conn, "b1")
    assert (f.estado, f.horario) == ("vigente", H1)


def test_cambio_cierra_el_vigente_y_abre_el_nuevo_sin_solape(conn: psycopg.Connection, b1: str) -> None:
    t1 = horarios.establecer(conn, "b1", H1)
    t2 = horarios.establecer(conn, "b1", H2)
    assert t2 > t1
    assert vigencias(conn) == [(t1, t2, 12), (t2, None, 20)]
    assert [f.estado for f in horarios.historial(conn, "b1")] == ["histórico", "vigente"]
    [fila] = busquedas.listar(conn)
    assert fila.vigente == H2


def test_efectivo_futuro(conn: psycopg.Connection, b1: str) -> None:
    t1 = horarios.establecer(conn, "b1", H1)
    futuro = ahora(conn) + timedelta(hours=2)
    t2 = horarios.establecer(conn, "b1", H2, futuro)
    assert t2 == futuro
    assert vigencias(conn) == [(t1, futuro, 12), (futuro, None, 20)]
    assert [f.estado for f in horarios.historial(conn, "b1")] == ["vigente", "programado"]
    # Hasta que llegue el instante, sigue rigiendo el anterior.
    [fila] = busquedas.listar(conn)
    assert fila.vigente == H1 and fila.programado_desde == futuro


def test_segundo_programado_rechazado(conn: psycopg.Connection, b1: str) -> None:
    horarios.establecer(conn, "b1", H1)
    horarios.establecer(conn, "b1", H2, ahora(conn) + timedelta(days=2))
    antes = vigencias(conn)
    with pytest.raises(ErrorUsuario, match="cancelar-programado"):
        horarios.establecer(conn, "b1", H1, ahora(conn) + timedelta(days=1))
    with pytest.raises(ErrorUsuario, match="cancelar-programado"):
        horarios.establecer(conn, "b1", H1)
    assert vigencias(conn) == antes


def test_efectivo_pasado_rechazado(conn: psycopg.Connection, b1: str) -> None:
    with pytest.raises(ErrorUsuario, match="ya ha pasado"):
        horarios.establecer(conn, "b1", H1, ahora(conn) - timedelta(minutes=1))
    assert vigencias(conn) == []


def test_cancelar_programado_reabre_el_anterior(conn: psycopg.Connection, b1: str) -> None:
    t1 = horarios.establecer(conn, "b1", H1)
    futuro = ahora(conn) + timedelta(hours=2)
    horarios.establecer(conn, "b1", H2, futuro)
    assert horarios.cancelar_programado(conn, "b1") == futuro
    assert vigencias(conn) == [(t1, None, 12)]
    with pytest.raises(ErrorUsuario, match="no tiene ningún horario programado"):
        horarios.cancelar_programado(conn, "b1")
    # Tras cancelar se puede programar otro.
    horarios.establecer(conn, "b1", H2, futuro + timedelta(hours=1))


def test_cancelar_unico_horario(conn: psycopg.Connection, b1: str) -> None:
    horarios.establecer(conn, "b1", H1, ahora(conn) + timedelta(days=1))
    busquedas.activar(conn, "b1")
    with pytest.raises(ErrorUsuario, match="desactívala antes"):
        horarios.cancelar_programado(conn, "b1")
    busquedas.desactivar(conn, "b1")
    horarios.cancelar_programado(conn, "b1")
    assert vigencias(conn) == []
    with pytest.raises(ErrorUsuario):
        busquedas.activar(conn, "b1")


def test_exclude_impide_dos_vigentes(conn: psycopg.Connection, b1: str) -> None:
    horarios.establecer(conn, "b1", H1)
    with pytest.raises(psycopg.errors.ExclusionViolation):
        conn.execute(
            """
            INSERT INTO busqueda_horario (busqueda_id, vigencia, dias, desde, hasta, intervalo_min, jitter_min)
            SELECT id, tstzrange(now() + interval '1 day', NULL), '{1}', '08:00', '09:00', 10, 0 FROM busqueda
            """
        )


@pytest.mark.parametrize(
    ("dias", "intervalo", "jitter", "desde", "hasta"),
    [
        ("{8}", 10, 0, "08:00", "09:00"),
        ("{0,1}", 10, 0, "08:00", "09:00"),
        ("{}", 10, 0, "08:00", "09:00"),
        ("{1}", 4, 0, "08:00", "09:00"),
        ("{1}", 10, 10, "08:00", "09:00"),
        ("{1}", 10, 0, "22:00", "01:00"),
    ],
)
def test_checks_de_horario(
    conn: psycopg.Connection, b1: str, dias: str, intervalo: int, jitter: int, desde: str, hasta: str
) -> None:
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute(
            """
            INSERT INTO busqueda_horario (busqueda_id, vigencia, dias, desde, hasta, intervalo_min, jitter_min)
            SELECT id, tstzrange(now(), NULL), %s::smallint[], %s, %s, %s, %s FROM busqueda
            """,
            (dias, desde, hasta, intervalo, jitter),
        )


# --- NOTIFY ------------------------------------------------------------------


def test_notify_en_cada_cambio_y_no_si_falla(conn: psycopg.Connection, oyente: Callable[[], int]) -> None:
    alta_titular(conn)
    assert oyente() == 1
    busquedas.alta(conn, "b1", "burgos-huella-tie", "tf")
    assert oyente() == 1
    horarios.establecer(conn, "b1", H1)
    assert oyente() == 1
    busquedas.activar(conn, "b1")
    assert oyente() == 1
    busquedas.activar(conn, "b1")  # sin cambios: sin aviso
    assert oyente() == 0
    horarios.establecer(conn, "b1", H2, ahora(conn) + timedelta(days=1))
    assert oyente() == 1
    horarios.cancelar_programado(conn, "b1")
    assert oyente() == 1
    busquedas.desactivar(conn, alias="tf")
    assert oyente() == 1
    with pytest.raises(ErrorUsuario):
        horarios.establecer(conn, "b1", H1, ahora(conn) - timedelta(hours=1))
    assert oyente() == 0
    with pytest.raises(ErrorUsuario):
        busquedas.alta(conn, "b1", "burgos-huella-tie", "tf")
    assert oyente() == 0
