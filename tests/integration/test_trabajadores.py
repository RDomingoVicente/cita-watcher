"""Coordinador y trabajadores de vigilar (fase 3b), con ejecutores falsos que tardan y corren
en los hilos de los trabajadores (sin red ni ICP): concurrencia 1, fallos aislados, contexto
de log por hilo y parada ordenada."""

from __future__ import annotations

import logging
import os
import signal
import threading
import time
from datetime import UTC, datetime, timedelta
from datetime import time as hora
from typing import Any

import psycopg
import pytest

from cita_watcher import logs, recorrido, vigilar
from cita_watcher.datos import busquedas, consultas, horarios, parametros
from cita_watcher.errores import ErrorUsuario
from cita_watcher.icp import intervalo
from cita_watcher.trabajador import Pantalla

from .conftest import NIE_FICTICIO, NOMBRE_FICTICIO, alta_titular
from .coordinacion import SesionAbierta, coordinador


def varias(conn: psycopg.Connection, n: int) -> list[int]:
    """b1..bn activas todo el día, del mismo titular; devuelve sus ids."""
    alta_titular(conn)
    for i in range(1, n + 1):
        busquedas.alta(conn, f"b{i}", "burgos-huella-tie", "tf")
        horarios.establecer(conn, f"b{i}", horarios.Horario((1, 2, 3, 4, 5, 6, 7), hora(0), hora(23, 59), 5, 0))
        busquedas.activar(conn, f"b{i}")
    return [o.busqueda_id for o in recorrido.objetivos(conn)]


def registrar(c: psycopg.Connection, o: recorrido.Objetivo) -> None:
    """Como una consulta real: su búsqueda no vuelve a tocar hasta su franja."""
    ahora = datetime.now(UTC)
    consultas.registrar(c, busqueda_id=o.busqueda_id, estado="SIN_CITA", inicio=ahora, fin=ahora)


class Lento:
    """Ejecutor que tarda y mide cuántas consultas van a la vez."""

    def __init__(self, tarda_s: float = 0.2) -> None:
        self.tarda_s = tarda_s
        self.llamadas: list[tuple[str, str]] = []
        self.a_la_vez = self.maximo = 0
        self._cerrojo = threading.Lock()

    def __call__(self, c: psycopg.Connection, o: recorrido.Objetivo, e: recorrido.EstadoBusqueda, p: Any) -> None:
        with self._cerrojo:
            self.a_la_vez += 1
            self.maximo = max(self.maximo, self.a_la_vez)
            self.llamadas.append((o.nombre, threading.current_thread().name))
        try:
            if e.sesion is None:
                e.sesion = SesionAbierta()
            time.sleep(self.tarda_s)
            registrar(c, o)
        finally:
            with self._cerrojo:
                self.a_la_vez -= 1


# --- Concurrencia 1 ----------------------------------------------------------------------


def test_nunca_dos_consultas_a_la_vez_y_cada_una_en_su_hilo(conn: psycopg.Connection) -> None:
    varias(conn, 3)
    f = Lento()
    vigilar.ejecutar(conn, ejecutor=f, max_consultas=3, notificar=lambda *a, **k: True)
    assert f.maximo == 1
    assert sorted(f.llamadas) == [("b1", "busqueda-b1"), ("b2", "busqueda-b2"), ("b3", "busqueda-b3")]


def test_una_consulta_en_curso_ocupa_el_turno(conn: psycopg.Connection) -> None:
    """Concurrencia 1: mientras un trabajador consulta (o reserva sin pantalla, con
    reserva.vigilar_durante apagado), no se manda nada más."""
    varias(conn, 2)
    f = Lento(tarda_s=1.0)
    params = parametros.cargar(conn)
    with coordinador(conn, f) as c:
        assert c.ciclo(params, datetime.now(UTC))[1] is True
        assert c.ciclo(params, datetime.now(UTC)) == (vigilar.LATIDO_S, False, None)
        c.asentar()
        assert c.ciclo(params, datetime.now(UTC))[1] is True
        c.asentar()
    assert f.maximo == 1 and [n for n, _ in f.llamadas] == ["b1", "b2"]


def test_el_contexto_de_log_va_en_el_hilo_del_trabajador(conn: psycopg.Connection) -> None:
    """Los ContextVar no pasan a otro hilo: cada trabajador pone el suyo (logs JSON, 2d-3b)."""
    varias(conn, 1)
    vistos: list[tuple[str, str | None]] = []

    def ejecutor(c: psycopg.Connection, o: recorrido.Objetivo, e: recorrido.EstadoBusqueda, p: Any) -> None:
        vistos.append((threading.current_thread().name, logs._busqueda.get()))

    with coordinador(conn, ejecutor) as c:
        c.ciclo(parametros.cargar(conn), datetime.now(UTC))
        c.asentar()
    assert vistos == [("busqueda-b1", "b1")]


# --- Fallos aislados, sin reintentos ------------------------------------------------------


@pytest.mark.parametrize("error", ["no previsto", "configuracion"])
def test_el_fallo_de_un_trabajador_no_afecta_a_los_demas(
    conn: psycopg.Connection, caplog: Any, error: str
) -> None:
    b1, b2 = varias(conn, 2)
    llamadas: list[str] = []

    def ejecutor(c: psycopg.Connection, o: recorrido.Objetivo, e: recorrido.EstadoBusqueda, p: Any) -> None:
        llamadas.append(o.nombre)
        e.sesion = SesionAbierta()
        if o.nombre == "b1":
            if error == "no previsto":
                raise RuntimeError(f"fallo con {NIE_FICTICIO} de {NOMBRE_FICTICIO}")
            raise ErrorUsuario("el perfil está sin reconocer")

    caplog.set_level(logging.INFO)
    params = parametros.cargar(conn)
    with coordinador(conn, ejecutor) as c:
        c.ciclo(params, datetime.now(UTC))
        c.asentar()
        sesion_b1 = c.trabajadores[b1].estado.sesion
        assert c.pausadas == {b1} and c.trabajadores[b1].vivo()
        assert sesion_b1 is None  # se cerró al fallar
        # Sin reintento: b2 sigue; b1, en pausa hasta el próximo aviso.
        assert c.ciclo(params, datetime.now(UTC))[1] is True
        c.asentar()
        assert c.ciclo(params, datetime.now(UTC))[1] is True
        c.asentar()
        assert llamadas == ["b1", "b2", "b2"]
        c.avisado()
        assert c.pausadas == set()
        assert c.ciclo(params, datetime.now(UTC))[1] is True
        c.asentar()
        assert llamadas[-1] == "b1"
    assert b2 not in c.pausadas
    if error == "no previsto":
        assert "fallo no previsto (RuntimeError)" in caplog.text
    assert NIE_FICTICIO not in caplog.text and NOMBRE_FICTICIO not in caplog.text


def test_intervalo_no_cumplido_espera_lo_que_falta(conn: psycopg.Connection) -> None:
    (b1,) = varias(conn, 1)

    def ejecutor(c: psycopg.Connection, o: recorrido.Objetivo, e: recorrido.EstadoBusqueda, p: Any) -> None:
        raise intervalo.IntervaloNoCumplido(timedelta(seconds=7))

    params = parametros.cargar(conn)
    with coordinador(conn, ejecutor) as c:
        c.ciclo(params, datetime.now(UTC))
        c.asentar()
        assert c.pausadas == set()  # no es un fallo
        assert c.ciclo(params, datetime.now(UTC)) == (7.0, False, None)
        assert c.ciclo(params, datetime.now(UTC))[1] is True  # una vez esperado, se intenta


# --- Parada ordenada ------------------------------------------------------------------------


def _vigilar_en_hilo(conn: psycopg.Connection, entorno: str, ejecutor: Any, parar: threading.Event,
                     pantalla: Pantalla | None = None) -> threading.Thread:
    def correr() -> None:
        with psycopg.connect(dbname=entorno, autocommit=True) as cv:
            vigilar.ejecutar(cv, ejecutor=ejecutor, parar=parar, pantalla=pantalla, notificar=lambda *a, **k: True)

    hilo = threading.Thread(target=correr)
    hilo.start()
    return hilo


def test_la_parada_cierra_las_sesiones_y_termina_enseguida(conn: psycopg.Connection, entorno: str) -> None:
    varias(conn, 2)
    sesiones: list[SesionAbierta] = []
    hecha = threading.Event()

    def ejecutor(c: psycopg.Connection, o: recorrido.Objetivo, e: recorrido.EstadoBusqueda, p: Any) -> None:
        if e.sesion is None:
            e.sesion = SesionAbierta()
            sesiones.append(e.sesion)
        registrar(c, o)
        hecha.set()

    parar = threading.Event()
    hilo = _vigilar_en_hilo(conn, entorno, ejecutor, parar)
    assert hecha.wait(10)
    time.sleep(0.5)
    inicio = time.monotonic()
    parar.set()
    hilo.join(timeout=vigilar.PARADA_S)
    assert not hilo.is_alive(), "vigilar no paró"
    assert time.monotonic() - inicio < 5  # trozos de TROZO_S y trabajadores libres
    assert sesiones and all(s.cerrada for s in sesiones)


def test_la_parada_no_corta_la_reserva(conn: psycopg.Connection, entorno: str) -> None:
    varias(conn, 1)
    pantalla = Pantalla(respaldo=lambda *a, **k: True)
    suelta, dentro = threading.Event(), threading.Event()
    sesion = SesionAbierta()

    def ejecutor(c: psycopg.Connection, o: recorrido.Objetivo, e: recorrido.EstadoBusqueda, p: Any) -> None:
        e.sesion = sesion
        e.en_manos_de_persona = True

        def espera(_c: psycopg.Connection, _n: Any) -> None:
            dentro.set()
            suelta.wait(30)

        pantalla.reservar(o, e, espera, c, lambda *a, **k: True)

    parar = threading.Event()
    hilo = _vigilar_en_hilo(conn, entorno, ejecutor, parar, pantalla)
    try:
        assert dentro.wait(10)
        parar.set()
        hilo.join(timeout=vigilar.PARADA_S)
        assert not hilo.is_alive(), "vigilar esperó a la reserva"
        assert pantalla.en_curso() is not None and not sesion.cerrada  # sigue para la persona
    finally:
        suelta.set()
        # El trabajador sigue vivo tras la parada (reserva para la persona): se espera a que
        # termine para que no escriba en el log cuando pytest ya cerró la captura.
        for hilo_b in [h for h in threading.enumerate() if h.name.startswith("busqueda-")]:
            hilo_b.join(timeout=10)


def test_sigterm_pide_la_parada_desde_el_hilo_principal(conn: psycopg.Connection) -> None:
    varias(conn, 1)
    assert threading.current_thread() is threading.main_thread()
    previa = signal.getsignal(signal.SIGTERM)

    def senal() -> None:
        # Solo si vigilar ya puso su manejador: si no, SIGTERM mataría a pytest.
        limite = time.monotonic() + 10
        while signal.getsignal(signal.SIGTERM) is previa and time.monotonic() < limite:
            time.sleep(0.05)
        if signal.getsignal(signal.SIGTERM) is not previa:
            time.sleep(0.5)
            os.kill(os.getpid(), signal.SIGTERM)

    lanzador = threading.Thread(target=senal)
    lanzador.start()
    inicio = time.monotonic()
    vigilar.ejecutar(conn, ejecutor=lambda c, o, e, p: registrar(c, o), notificar=lambda *a, **k: True)
    lanzador.join(10)
    assert time.monotonic() - inicio < 10
    assert signal.getsignal(signal.SIGTERM) is previa  # restaurado al salir
