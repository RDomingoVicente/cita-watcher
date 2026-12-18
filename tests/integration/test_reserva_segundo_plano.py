"""La reserva mientras siguen las demás búsquedas (fase 3a, migración 0028): el gancho
`en_segundo_plano` de recorrido.ejecutar y la `Pantalla` (fase 3b: la reserva corre en el
hilo del trabajador de su búsqueda), con la sesión falsa de test_reserva (sin red ni
navegador). Sin gancho, todo como antes: lo cubren los tests de test_reserva.py."""

from __future__ import annotations

import logging
import threading
from dataclasses import replace
from typing import Any

import psycopg
import pytest

from cita_watcher import recorrido, vigilar
from cita_watcher.icp import clasificador as cl
from cita_watcher.icp import reserva
from cita_watcher.salida import Salida
from cita_watcher.trabajador import Pantalla

from .conftest import NIE_FICTICIO, NOMBRE_FICTICIO
from .test_reserva import Banco, SesionConReserva, capturas, resultado_reserva  # noqa: F401 (fixture autouse)


def consulta(b: Banco, en_segundo_plano: recorrido.EnSegundoPlano | None) -> recorrido.Consulta:
    b.conn.execute("DELETE FROM icp_recorrido")
    return recorrido.ejecutar(
        b.conn, b.objetivo, b.estado, b.params,
        comprobar=lambda asn: Salida("83.58.51.9", asn), crear_sesion=lambda p, d: b.sesion,
        notificar=b.notificar, en_segundo_plano=en_segundo_plano,
    )


def gancho(b: Banco, pantalla: Pantalla) -> recorrido.EnSegundoPlano | None:
    return vigilar.gancho_reserva(pantalla, b.objetivo, b.estado, b.params, b.conn, b.notificar)


# --- recorrido.ejecutar con el gancho ---------------------------------------------------


def test_con_gancho_entrega_la_tarea_y_vuelve_sin_reservar(conn: psycopg.Connection) -> None:
    b = Banco(conn, resultado_reserva(reserva.RESERVADA))
    tareas: list[recorrido.TareaReserva] = []
    c = consulta(b, lambda t: tareas.append(t) is None)
    assert c.estado == cl.HAY_CITA and c.reserva_en_curso and c.reserva is None and c.aviso is None
    assert b.sesion.reservas == [] and b.avisos == []
    assert b.estado.en_manos_de_persona and b.estado.consulta_relevo == c.consulta_id
    # La tarea hace lo de siempre: reserva, registra la cita y avisa.
    [tarea] = tareas
    tarea(conn, b.notificar)
    assert len(b.sesion.reservas) == 1 and b.activas() == []
    assert [a["titulo"] for a in b.avisos] == ["CITA RESERVADA · b1"]
    assert conn.execute("SELECT count(*) FROM cita_reservada").fetchone() == (1,)


def test_con_otra_reserva_en_curso_no_reserva_y_avisa(conn: psycopg.Connection) -> None:
    b = Banco(conn, resultado_reserva(reserva.RESERVADA))
    c = consulta(b, lambda t: False)
    assert c.estado == cl.HAY_CITA and not c.reserva_en_curso and c.reserva is None
    assert c.aviso and "otra reserva espera a la persona" in c.aviso
    [aviso] = b.avisos
    assert (aviso["titulo"], aviso["prioridad"], aviso["abrir"]) == ("HAY CITA · b1", 5, True)
    assert "30 min" in aviso["cuerpo"]
    # La sesión queda para la persona, con su plazo de relevo; nada reservado.
    assert b.sesion.reservas == [] and b.estado.sesion is b.sesion and b.estado.en_manos_de_persona
    assert b.activas() == ["b1"]


class SesionSinCita(SesionConReserva):
    def consultar(self, permiso: object, hasta: str = "acCitar") -> Any:
        return replace(super().consultar(permiso, hasta), estado=cl.SIN_CITA, ofertas=[])


def test_sin_cita_no_usa_el_gancho(conn: psycopg.Connection) -> None:
    b = Banco(conn, resultado_reserva(reserva.RESERVADA))
    b.sesion = SesionSinCita(resultado_reserva(reserva.RESERVADA))
    tareas: list[Any] = []
    c = consulta(b, lambda t: tareas.append(t) is None)
    assert c.estado == cl.SIN_CITA and not c.reserva_en_curso and tareas == []


# --- vigilar.gancho_reserva y la Pantalla -----------------------------------------------


def test_sin_vigilar_durante_no_hay_gancho(conn: psycopg.Connection) -> None:
    b = Banco(conn, resultado_reserva(reserva.RESERVADA))
    pantalla = Pantalla(respaldo=b.notificar)
    assert b.params.reserva_vigilar_durante is True  # 0028
    assert gancho(b, pantalla) is not None
    b.params = replace(b.params, reserva_vigilar_durante=False)
    assert gancho(b, pantalla) is None
    # Sin gancho, la reserva va en línea y ocupa el turno, como antes de la 0028.
    c = consulta(b, gancho(b, pantalla))
    assert c.reserva is not None and c.reserva.estado == reserva.RESERVADA and not c.reserva_en_curso


def test_la_reserva_corre_en_el_hilo_que_la_llama_con_la_pantalla(conn: psycopg.Connection) -> None:
    b = Banco(conn, resultado_reserva(reserva.RESERVADA))
    pantalla = Pantalla(respaldo=b.notificar)
    vistas: list[tuple[str, Any]] = []
    original = b.sesion.reservar

    def reservar(*args: Any, **kwargs: Any) -> Any:
        vistas.append((threading.current_thread().name, pantalla.en_curso()))
        return original(*args, **kwargs)

    b.sesion.reservar = reservar  # type: ignore[method-assign]
    c = consulta(b, gancho(b, pantalla))
    assert c.reserva_en_curso  # se la quedó la pantalla, y ya terminó
    assert vistas == [(threading.current_thread().name, (b.objetivo.busqueda_id, "b1"))]
    assert pantalla.en_curso() is None
    assert conn.execute("SELECT count(*) FROM cita_reservada").fetchone() == (1,)
    assert [a["titulo"] for a in b.avisos] == ["CITA RESERVADA · b1"]
    assert b.estado.sesion is None and b.sesion.cierres == 1


def test_como_mucho_una_reserva_a_la_vez(conn: psycopg.Connection) -> None:
    b = Banco(conn, resultado_reserva(reserva.RESERVADA))
    pantalla = Pantalla(respaldo=b.notificar)
    suelta, dentro = threading.Event(), threading.Event()

    def espera(_c: psycopg.Connection, _n: recorrido.Notificar) -> None:
        dentro.set()
        suelta.wait(10)

    hilo = threading.Thread(target=pantalla.reservar, args=(b.objetivo, b.estado, espera, conn, b.notificar))
    hilo.start()
    assert dentro.wait(10)
    assert pantalla.en_curso() == (b.objetivo.busqueda_id, "b1")
    assert pantalla.reservar(b.objetivo, recorrido.EstadoBusqueda(), lambda c, n: None, conn, b.notificar) is False
    suelta.set()
    hilo.join(10)
    assert pantalla.en_curso() is None
    assert pantalla.reservar(b.objetivo, b.estado, lambda c, n: None, conn, b.notificar) is True


def test_un_fallo_de_la_tarea_deja_la_sesion_y_avisa_sin_datos_personales(
    conn: psycopg.Connection, caplog: pytest.LogCaptureFixture
) -> None:
    b = Banco(conn, resultado_reserva(reserva.RESERVADA))
    pantalla = Pantalla(respaldo=b.notificar)
    b.estado.sesion = b.sesion
    b.estado.en_manos_de_persona = True

    def revienta(c: psycopg.Connection, n: recorrido.Notificar) -> None:
        raise RuntimeError(f"fallo con {NIE_FICTICIO} de {NOMBRE_FICTICIO}")

    caplog.set_level(logging.INFO)
    assert pantalla.reservar(b.objetivo, b.estado, revienta, conn, b.notificar) is True
    assert pantalla.en_curso() is None
    [aviso] = b.avisos
    assert (aviso["titulo"], aviso["abrir"]) == ("HAY CITA · b1", True)
    assert "RuntimeError" in aviso["cuerpo"]
    assert b.estado.en_manos_de_persona and b.estado.sesion is b.sesion and b.sesion.cierres == 0
    texto = caplog.text + repr(b.avisos)
    assert NIE_FICTICIO not in texto and NOMBRE_FICTICIO not in texto
    assert "la reserva falló (RuntimeError)" in caplog.text
