"""vigilar con un ejecutor falso (sin red ni ICP): a quién consulta, breaker, ventana, plazo
de la persona tras HAY_CITA, reserva mientras siguen las demás (fase 3a) y log de espera.
Desde la fase 3b, con el coordinador y sus trabajadores (tests/integration/coordinacion.py);
lo propio de la 3b, en test_trabajadores.py."""

from __future__ import annotations

import logging
import threading
import time
from datetime import UTC, datetime, timedelta
from datetime import time as hora
from typing import Any

import psycopg

from cita_watcher import breaker, recorrido, vigilar
from cita_watcher.datos import busquedas, citas, consultas, horarios, parametros
from cita_watcher.tiempo import MADRID
from cita_watcher.trabajador import Pantalla

from .conftest import alta_titular
from .coordinacion import SesionAbierta, con_sesion_abierta, coordinador


def activa(conn: psycopg.Connection, dias: tuple[int, ...] = (1, 2, 3, 4, 5, 6, 7)) -> None:
    alta_titular(conn)
    busquedas.alta(conn, "b1", "burgos-huella-tie", "tf")
    horarios.establecer(conn, "b1", horarios.Horario(dias, hora(0), hora(23, 59), 5, 0))
    busquedas.activar(conn, "b1")


def test_consulta_la_busqueda_activa_en_su_ventana(conn: psycopg.Connection, entorno: str) -> None:
    activa(conn)
    llamadas: list[str] = []
    with psycopg.connect(dbname=entorno, autocommit=True) as cv:
        vigilar.ejecutar(cv, ejecutor=lambda c, o, e, p: llamadas.append(o.nombre), max_consultas=1)
    assert llamadas == ["b1"]


def _sin_consultas(entorno: str, conn: psycopg.Connection) -> list[str]:
    """Arranca vigilar en un hilo, le da un segundo y lo para con un aviso."""
    llamadas: list[str] = []

    def correr() -> None:
        with psycopg.connect(dbname=entorno, autocommit=True) as cv:
            vigilar.ejecutar(cv, max_avisos=1, ejecutor=lambda c, o, e, p: llamadas.append(o.nombre))

    hilo = threading.Thread(target=correr)
    hilo.start()
    time.sleep(1.5)
    conn.execute("NOTIFY cita_busquedas")
    hilo.join(timeout=10)
    assert not hilo.is_alive(), "vigilar no terminó con el aviso"
    return llamadas


def test_con_el_breaker_abierto_no_consulta(conn: psycopg.Connection, entorno: str) -> None:
    activa(conn)
    breaker.abrir(conn, "WAF_RECHAZO", 900)
    assert _sin_consultas(entorno, conn) == []


def test_fuera_de_la_ventana_no_consulta(conn: psycopg.Connection, entorno: str) -> None:
    otro_dia = datetime.now(MADRID).isoweekday() % 7 + 1  # mañana: hoy queda fuera
    activa(conn, dias=(otro_dia,))
    assert _sin_consultas(entorno, conn) == []


# --- Plazo de la persona tras HAY_CITA (reserva.relevo_max_s, 0014) ----------------------


class SesionFalsa:
    def __init__(self) -> None:
        self.cerrada = False

    def cerrar(self) -> None:
        self.cerrada = True


def _con_hay_cita(con_reserva: bool) -> tuple[Any, Any, list[str], list[tuple[str, str]]]:
    """Ejecutor falso que deja la búsqueda en manos de la persona, como tras un HAY_CITA
    sin reserva automática (o con la reserva parada, si `con_reserva`)."""
    llamadas: list[str] = []
    avisos: list[tuple[str, str]] = []

    def ejecutor(c: psycopg.Connection, o: recorrido.Objetivo, e: recorrido.EstadoBusqueda, p: Any) -> None:
        llamadas.append(o.nombre)
        e.sesion = SesionFalsa()
        e.en_manos_de_persona = True
        if con_reserva:
            ahora = datetime.now(UTC)
            cid = consultas.registrar(c, busqueda_id=o.busqueda_id, estado="HAY_CITA", inicio=ahora, fin=ahora)
            citas.abrir_sesion(c, cid)
            citas.cerrar_sesion(c, cid, resultado=None, paso="paso3", detalle={"motivo": "prueba"},
                                dir_capturas=None, cerrar=False)
            e.consulta_relevo = cid

    def notificar(titulo: str, cuerpo: str, *args: Any, **kwargs: Any) -> bool:
        avisos.append((titulo, cuerpo))
        return True

    return ejecutor, notificar, llamadas, avisos


def test_tras_hay_cita_vuelve_a_vigilar_pasado_el_plazo(conn: psycopg.Connection) -> None:
    activa(conn)
    params = parametros.cargar(conn)
    ejecutor, notificar, llamadas, avisos = _con_hay_cita(con_reserva=False)
    t0 = datetime.now(UTC)
    with coordinador(conn, ejecutor, notificar) as c:
        assert c.ciclo(params, t0)[1] is True
        c.asentar()
        ((bid, t),) = c.trabajadores.items()
        sesion = t.estado.sesion
        assert t.resumen.en_manos_de_persona
        # Dentro del plazo: ni consulta ni aviso; la sesión sigue para la persona.
        assert c.ciclo(params, t0 + timedelta(minutes=29))[1] is False
        assert c.en_manos_desde[bid] == t0  # desde que se mandó la consulta del HAY_CITA
        assert llamadas == ["b1"] and avisos == [] and not sesion.cerrada

        # Agotado (30 min): su trabajador la cierra y avisa; en la vuelta siguiente, se
        # consulta otra vez.
        c.ciclo(params, t0 + timedelta(minutes=30))
        c.asentar()
        assert sesion.cerrada and not t.resumen.en_manos_de_persona and t.estado.sesion is None
        assert len(avisos) == 1 and avisos[0][0] == "PLAZO AGOTADO · b1" and "vuelvo a vigilar b1" in avisos[0][1]
        assert conn.execute("SELECT activa FROM busqueda WHERE nombre = 'b1'").fetchone() == (True,)
        assert c.ciclo(params, t0 + timedelta(minutes=31))[1] is True
        c.asentar()
        assert llamadas == ["b1", "b1"]


def test_con_la_reserva_empezada_pausa_las_busquedas_del_titular(conn: psycopg.Connection) -> None:
    activa(conn)
    params = parametros.cargar(conn)
    ejecutor, notificar, llamadas, avisos = _con_hay_cita(con_reserva=True)
    t0 = datetime.now(UTC)
    with coordinador(conn, ejecutor, notificar) as c:
        c.ciclo(params, t0)
        c.asentar()
        ((_, t),) = c.trabajadores.items()
        cid = t.estado.consulta_relevo
        c.ciclo(params, t0 + timedelta(minutes=29))
        c.ciclo(params, t0 + timedelta(minutes=30))
        c.asentar()

        assert avisos and avisos[0][0] == "PLAZO AGOTADO · b1 · revisa"
        assert conn.execute("SELECT activa FROM busqueda WHERE nombre = 'b1'").fetchone() == (False,)
        fila = conn.execute(
            "SELECT cerrada IS NOT NULL, resultado, paso, detalle FROM sesion_reserva WHERE consulta_id = %s", (cid,)
        ).fetchone()
        assert fila == (True, None, "paso3", {"motivo": "prueba", "cierre": "plazo de la persona agotado"})
        # Pausada: ya no se consulta y su trabajador termina.
        assert c.ciclo(params, t0 + timedelta(minutes=40))[1] is False
        assert c.trabajadores == {} and t.esperar(5)
        assert llamadas == ["b1"]


# --- La reserva mientras siguen las demás (fases 3a y 3b, 0028) ----------------------------


class ConReserva:
    """Ejecutor falso: b1 da HAY_CITA y su reserva toma la pantalla en su trabajador hasta
    `suelta`; las demás consultan sin más."""

    def __init__(self) -> None:
        self.llamadas: list[str] = []
        self.avisos: list[str] = []
        self.suelta = threading.Event()
        self.pantalla = Pantalla(respaldo=self.notificar)

    def notificar(self, titulo: str, *args: Any, **kwargs: Any) -> bool:
        self.avisos.append(titulo)
        return True

    def __call__(self, c: psycopg.Connection, o: recorrido.Objetivo, e: recorrido.EstadoBusqueda, p: Any) -> None:
        self.llamadas.append(o.nombre)
        if e.sesion is None:
            e.sesion = SesionAbierta()
        if o.nombre == "b1":
            e.en_manos_de_persona = True
            assert self.pantalla.reservar(o, e, lambda _c, _n: self.suelta.wait(10), c, self.notificar)

    def terminar(self) -> None:
        self.suelta.set()
        limite = time.monotonic() + 10
        while self.pantalla.en_curso() is not None and time.monotonic() < limite:
            time.sleep(0.01)
        assert self.pantalla.en_curso() is None


def dos_busquedas(conn: psycopg.Connection) -> tuple[int, int]:
    """b1 y b2, del mismo titular; devuelve sus ids."""
    activa(conn)
    busquedas.alta(conn, "b2", "burgos-huella-tie", "tf")
    horarios.establecer(conn, "b2", horarios.Horario((1, 2, 3, 4, 5, 6, 7), hora(0), hora(23, 59), 5, 0))
    busquedas.activar(conn, "b2")
    return recorrido.objetivos(conn, nombre="b1")[0].busqueda_id, recorrido.objetivos(conn, nombre="b2")[0].busqueda_id


def test_con_una_reserva_en_curso_sigue_la_busqueda_con_sesion_abierta(conn: psycopg.Connection) -> None:
    _, b2 = dos_busquedas(conn)
    f = ConReserva()
    params = parametros.cargar(conn)
    with coordinador(conn, f, f.notificar, pantalla=f.pantalla) as c:
        try:
            assert c.ciclo(params, datetime.now(UTC))[1] is True  # b1: HAY_CITA, reserva
            c.asentar()  # termina cuando b1 tiene la pantalla
            assert f.pantalla.en_curso() is not None and f.pantalla.en_curso()[1] == "b1"  # type: ignore[index]
            con_sesion_abierta(c, b2)
            assert c.ciclo(params, datetime.now(UTC))[1] is True
            c.asentar()
            assert c.ciclo(params, datetime.now(UTC))[1] is True
            c.asentar()
            assert f.llamadas == ["b1", "b2", "b2"]
        finally:
            f.terminar()


def test_con_una_reserva_en_curso_no_se_abren_navegadores(conn: psycopg.Connection) -> None:
    dos_busquedas(conn)
    f = ConReserva()
    params = parametros.cargar(conn)
    with coordinador(conn, f, f.notificar, pantalla=f.pantalla) as c:
        try:
            c.ciclo(params, datetime.now(UTC))
            c.asentar()
            espera, hecho, motivo = c.ciclo(params, datetime.now(UTC))  # b2 abriría navegador: espera
            assert (hecho, f.llamadas) == (False, ["b1"])
            assert motivo is not None and "reserva en curso de b1" in motivo.texto
            assert espera == vigilar.LATIDO_S
            assert c.ciclo(params, datetime.now(UTC))[2] == motivo  # mismo motivo: misma clave
        finally:
            f.terminar()
        # Terminada la reserva, b2 abre su navegador (b1 sigue en manos de la persona).
        c.asentar()
        assert c.ciclo(params, datetime.now(UTC))[1] is True
        c.asentar()
        assert f.llamadas == ["b1", "b2"]


def test_no_se_cierra_ni_se_libera_la_sesion_que_reserva(conn: psycopg.Connection) -> None:
    b1, b2 = dos_busquedas(conn)
    f = ConReserva()
    params = parametros.cargar(conn)
    t0 = datetime.now(UTC)
    with coordinador(conn, f, f.notificar, pantalla=f.pantalla) as c:
        try:
            c.ciclo(params, t0)
            c.asentar()
            t1 = c.trabajadores[b1]
            sesion_b1 = t1.estado.sesion
            sesion_b2 = con_sesion_abierta(c, b2)
            # La reserva desactiva las búsquedas del titular; además, breaker y plazo agotado.
            busquedas.desactivar(conn, "b1")
            breaker.abrir(conn, "WAF_RECHAZO", 900)
            espera, hecho, motivo = c.ciclo(params, t0 + timedelta(minutes=31))
            c.asentar()
            assert hecho is False and motivo is not None and motivo.clave == "breaker"
            assert c.trabajadores.get(b1) is t1 and t1.estado.sesion is sesion_b1 and not sesion_b1.cerrada
            assert sesion_b2.cerrada  # las demás sí se cierran con el breaker
            assert f.avisos == []  # ni «PLAZO AGOTADO»
        finally:
            f.terminar()
        breaker.cerrar(conn)
        # Terminada la reserva, la búsqueda desactivada se cierra y su trabajador termina.
        c.asentar()
        c.ciclo(params, t0 + timedelta(minutes=32))
        assert b1 not in c.trabajadores and t1.esperar(5)
        assert sesion_b1.cerrada


def test_log_de_espera_solo_cuando_cambia_el_motivo(
    conn: psycopg.Connection, entorno: str, caplog: Any
) -> None:
    activa(conn)
    breaker.abrir(conn, "WAF_RECHAZO", 900)
    caplog.set_level(logging.INFO, logger="cita_watcher.vigilar")

    def correr() -> None:
        with psycopg.connect(dbname=entorno, autocommit=True) as cv:
            vigilar.ejecutar(cv, max_avisos=3, ejecutor=lambda c, o, e, p: None)

    hilo = threading.Thread(target=correr)
    hilo.start()
    time.sleep(1.5)
    for _ in range(3):  # cada aviso, una vuelta más con el mismo motivo
        conn.execute("NOTIFY cita_busquedas")
        time.sleep(0.3)
    hilo.join(timeout=10)
    assert not hilo.is_alive(), "vigilar no terminó con los avisos"
    lineas = [r.getMessage() for r in caplog.records if r.getMessage().startswith("en espera:")]
    assert len(lineas) == 1 and "breaker abierto hasta las" in lineas[0], lineas
