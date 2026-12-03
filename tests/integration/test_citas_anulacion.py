"""Fase 2d-1 (migración 0019, datos/citas.py y datos/busquedas.py): anulación registrada a
mano, asistencia, cerrar una reserva parada y la búsqueda ANULADA o archivada
(decisiones del usuario, 03/12/2026)."""

from __future__ import annotations

from datetime import date, time

import psycopg
import pytest

from cita_watcher.datos import busquedas, citas, horarios
from cita_watcher.errores import ErrorUsuario
from cita_watcher.icp import reserva

from .test_reserva import HOY, Banco, resultado_reserva


def _reservada(conn: psycopg.Connection) -> tuple[Banco, int]:
    b = Banco(conn, resultado_reserva(reserva.RESERVADA))
    b.consulta()
    [(cita_id,)] = conn.execute("SELECT id FROM cita_reservada").fetchall()
    return b, cita_id


def _id_titular(conn: psycopg.Connection) -> int:
    return conn.execute("SELECT id FROM titular WHERE alias = 'tf'").fetchone()[0]  # type: ignore[index]


def test_anular_libera_al_titular_y_la_busqueda_queda_anulada(conn: psycopg.Connection) -> None:
    b, cita_id = _reservada(conn)
    assert citas.tiene_cita(conn, _id_titular(conn))
    assert citas.anular(conn, cita_id, "otra_via", origen="cms") == "b1"
    assert conn.execute(
        "SELECT anulada IS NOT NULL, motivo_anulacion, origen_anulacion FROM cita_reservada"
    ).fetchone() == (True, "otra_via", "cms")
    assert not citas.tiene_cita(conn, _id_titular(conn))
    assert conn.execute("SELECT activa, anulada IS NOT NULL FROM busqueda WHERE nombre = 'b1'").fetchone() == (
        False, True,
    )
    assert conn.execute(
        "SELECT evento, origen FROM busqueda_evento e JOIN busqueda b ON b.id = e.busqueda_id "
        "WHERE b.nombre = 'b1' ORDER BY e.id DESC LIMIT 1"
    ).fetchone() == ("cita_anulada", "cms")
    [fila] = busquedas.listar(conn, "tf")
    assert fila.anulada is not None
    # Nunca vuelve sola: activarla es un error hasta pasarla a pausada.
    with pytest.raises(ErrorUsuario, match="se anuló"):
        busquedas.activar(conn, "b1")
    assert busquedas.activar(conn, alias="tf").saltadas == [("b1", "su cita se anuló: pásala antes a pausada")]
    with pytest.raises(psycopg.errors.CheckViolation):  # ni con SQL a mano
        with conn.transaction():
            conn.execute("UPDATE busqueda SET activa = true WHERE nombre = 'b1'")
    with pytest.raises(ErrorUsuario, match="ya está anulada"):
        citas.anular(conn, cita_id, "otro")


def test_tras_pasar_a_pausada_y_activar_vuelve_a_reservar(conn: psycopg.Connection) -> None:
    b, cita_id = _reservada(conn)
    citas.anular(conn, cita_id, "cliente_no_cumplio")
    busquedas.pasar_a_pausada(conn, "b1", origen="cms")
    with pytest.raises(ErrorUsuario, match="no está anulada"):
        busquedas.pasar_a_pausada(conn, "b1")
    assert busquedas.activar(conn, "b1").cambiadas == ["b1"]
    b.sesion = type(b.sesion)(resultado_reserva(reserva.RESERVADA))
    b.estado = type(b.estado)()
    b.consulta()
    assert b.sesion.reservas, "con la cita anulada, el titular vuelve a poder reservar"
    assert conn.execute("SELECT count(*), count(anulada) FROM cita_reservada").fetchone() == (2, 1)


def test_motivo_cerrado_y_cita_inexistente(conn: psycopg.Connection) -> None:
    _, cita_id = _reservada(conn)
    with pytest.raises(ErrorUsuario, match="motivo"):
        citas.anular(conn, cita_id, "lo que sea con un nombre")
    with pytest.raises(ErrorUsuario, match="no existe"):
        citas.anular(conn, cita_id + 1000, "otro")
    with pytest.raises(psycopg.errors.CheckViolation):  # anulación a medias: la base lo impide
        with conn.transaction():
            conn.execute("UPDATE cita_reservada SET anulada = now()")


def test_archivar(conn: psycopg.Connection) -> None:
    b, cita_id = _reservada(conn)
    busquedas.alta(conn, "b2", "burgos-huella-tie", "tf")
    citas.anular(conn, cita_id, "otro")
    busquedas.archivar(conn, "b1", origen="cms")
    assert [f.nombre for f in busquedas.listar(conn)] == ["b2"]
    with pytest.raises(ErrorUsuario, match="archivada"):
        busquedas.activar(conn, "b1")
    with pytest.raises(ErrorUsuario, match="archivada"):
        busquedas.pasar_a_pausada(conn, "b1")
    with pytest.raises(ErrorUsuario, match="ya está archivada"):
        busquedas.archivar(conn, "b1")
    # El historial se conserva y el nombre sigue ocupado.
    assert conn.execute("SELECT count(*) FROM cita_reservada").fetchone() == (1,)
    with pytest.raises(ErrorUsuario, match="ya existe"):
        busquedas.alta(conn, "b1", "burgos-huella-tie", "tf")
    # Una búsqueda activa no se archiva.
    horarios.establecer(conn, "b2", horarios.Horario((1, 2, 3, 4, 5, 6, 7), time(0), time(23, 59), 5, 0))
    busquedas.activar(conn, "b2")
    with pytest.raises(ErrorUsuario, match="páusala"):
        busquedas.archivar(conn, "b2")


def test_asistencia(conn: psycopg.Connection) -> None:
    _, cita_id = _reservada(conn)
    conn.execute("UPDATE cita_reservada SET fecha_cita = %s", (date(HOY.year + 1, 1, 1),))
    with pytest.raises(ErrorUsuario, match="a partir del día"):
        citas.marcar_asistencia(conn, cita_id, "acudio")
    conn.execute("UPDATE cita_reservada SET fecha_cita = %s", (HOY,))
    citas.marcar_asistencia(conn, cita_id, "acudio")
    assert conn.execute("SELECT asistencia FROM cita_reservada").fetchone() == ("acudio",)
    citas.marcar_asistencia(conn, cita_id, None)
    assert conn.execute("SELECT asistencia FROM cita_reservada").fetchone() == (None,)
    with pytest.raises(ErrorUsuario, match="no válida"):
        citas.marcar_asistencia(conn, cita_id, "quizas")
    citas.anular(conn, cita_id, "otro")
    with pytest.raises(ErrorUsuario, match="anulada"):
        citas.marcar_asistencia(conn, cita_id, "no_acudio")


def test_cerrar_a_mano_solo_si_el_motor_ya_no_la_lleva(conn: psycopg.Connection) -> None:
    b = Banco(conn, resultado_reserva(reserva.RESERVADA))
    consulta_id = conn.execute(
        "INSERT INTO consulta (busqueda_id, inicio, fin, estado) SELECT id, now(), now(), 'HAY_CITA' "
        "FROM busqueda WHERE nombre = 'b1' RETURNING id"
    ).fetchone()[0]  # type: ignore[index]
    citas.abrir_sesion(conn, consulta_id)
    with pytest.raises(ErrorUsuario, match="no está parada"):  # en curso: la lleva el motor
        citas.cerrar_a_mano(conn, consulta_id, plazo_s=3600)
    citas.cerrar_a_mano(conn, consulta_id, plazo_s=0)  # pasó el plazo: el motor se cayó
    assert conn.execute("SELECT cerrada IS NOT NULL, resultado, detalle->>'cierre' FROM sesion_reserva").fetchone() == (
        True, None, "cerrada a mano",
    )
    with pytest.raises(ErrorUsuario, match="no está parada"):  # ya cerrada
        citas.cerrar_a_mano(conn, consulta_id, plazo_s=0)
    # Parada (con detalle) y dentro del plazo: también se puede.
    conn.execute("UPDATE sesion_reserva SET cerrada = NULL, detalle = '{\"motivo\": \"x\"}'")
    citas.cerrar_a_mano(conn, consulta_id, plazo_s=3600)
    # Con resultado, nunca.
    conn.execute("UPDATE sesion_reserva SET cerrada = NULL, resultado = 'cancelada'")
    with pytest.raises(ErrorUsuario):
        citas.cerrar_a_mano(conn, consulta_id, plazo_s=0)
    assert b is not None
