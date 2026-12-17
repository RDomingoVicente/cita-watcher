"""vigilar con un ejecutor falso (sin red ni ICP): a quién consulta, breaker, ventana, plazo
de la persona tras HAY_CITA, reserva en su propio hilo y log de espera (fase 3a)."""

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

from .conftest import alta_titular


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


def _con_hay_cita(conn: psycopg.Connection, con_reserva: bool) -> tuple[Any, list[str], list[tuple[str, str]]]:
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

    return (ejecutor, notificar), llamadas, avisos


def test_tras_hay_cita_vuelve_a_vigilar_pasado_el_plazo(conn: psycopg.Connection) -> None:
    activa(conn)
    params = parametros.cargar(conn)
    (ejecutor, notificar), llamadas, avisos = _con_hay_cita(conn, con_reserva=False)
    estados: dict[int, recorrido.EstadoBusqueda] = {}
    t0 = datetime.now(UTC)

    assert vigilar._ciclo(conn, params, estados, ejecutor, t0, notificar)[1] is True
    (est,) = estados.values()
    sesion = est.sesion
    assert est.en_manos_de_persona and est.en_manos_desde == t0
    # Dentro del plazo: ni consulta ni aviso; la sesión sigue para la persona.
    assert vigilar._ciclo(conn, params, estados, ejecutor, t0 + timedelta(minutes=29), notificar)[1] is False
    assert llamadas == ["b1"] and avisos == [] and not sesion.cerrada

    # Agotado (30 min): se cierra, se avisa y, en la vuelta siguiente, se consulta otra vez.
    vigilar._ciclo(conn, params, estados, ejecutor, t0 + timedelta(minutes=30), notificar)
    assert sesion.cerrada and not est.en_manos_de_persona and est.sesion is None
    assert len(avisos) == 1 and avisos[0][0] == "PLAZO AGOTADO · b1" and "vuelvo a vigilar b1" in avisos[0][1]
    assert conn.execute("SELECT activa FROM busqueda WHERE nombre = 'b1'").fetchone() == (True,)
    assert vigilar._ciclo(conn, params, estados, ejecutor, t0 + timedelta(minutes=31), notificar)[1] is True
    assert llamadas == ["b1", "b1"]


def test_con_la_reserva_empezada_pausa_las_busquedas_del_titular(conn: psycopg.Connection) -> None:
    activa(conn)
    params = parametros.cargar(conn)
    (ejecutor, notificar), llamadas, avisos = _con_hay_cita(conn, con_reserva=True)
    estados: dict[int, recorrido.EstadoBusqueda] = {}
    t0 = datetime.now(UTC)

    vigilar._ciclo(conn, params, estados, ejecutor, t0, notificar)
    (est,) = estados.values()
    cid = est.consulta_relevo
    vigilar._ciclo(conn, params, estados, ejecutor, t0 + timedelta(minutes=30), notificar)

    assert avisos and avisos[0][0] == "PLAZO AGOTADO · b1 · revisa"
    assert conn.execute("SELECT activa FROM busqueda WHERE nombre = 'b1'").fetchone() == (False,)
    fila = conn.execute(
        "SELECT cerrada IS NOT NULL, resultado, paso, detalle FROM sesion_reserva WHERE consulta_id = %s", (cid,)
    ).fetchone()
    assert fila == (True, None, "paso3", {"motivo": "prueba", "cierre": "plazo de la persona agotado"})
    # Pausada: ya no se consulta.
    assert vigilar._ciclo(conn, params, estados, ejecutor, t0 + timedelta(minutes=40), notificar)[1] is False
    assert llamadas == ["b1"]


# --- La reserva en su propio hilo (fase 3a, 0028) ---------------------------------------


class SesionAbierta:
    """Navegador abierto y reutilizable (vigilar no abre otro para la siguiente consulta)."""

    def __init__(self) -> None:
        self.abierta = True
        self.cerrada = False

    def agotada(self) -> bool:
        return False

    def cerrar(self) -> None:
        self.abierta = False
        self.cerrada = True


class ConReserva:
    """Ejecutor falso: b1 da HAY_CITA y su reserva queda en su hilo hasta `suelta`; las
    demás consultan sin más."""

    def __init__(self, entorno: str) -> None:
        self.llamadas: list[str] = []
        self.avisos: list[str] = []
        self.suelta = threading.Event()
        self.reservas = vigilar.Reservas(
            conectar=lambda: psycopg.connect(dbname=entorno, autocommit=True),
            notificar_de=lambda _c: self.notificar, respaldo=self.notificar,
        )

    def notificar(self, titulo: str, *args: Any, **kwargs: Any) -> bool:
        self.avisos.append(titulo)
        return True

    def __call__(self, c: psycopg.Connection, o: recorrido.Objetivo, e: recorrido.EstadoBusqueda, p: Any) -> None:
        self.llamadas.append(o.nombre)
        if e.sesion is None:
            e.sesion = SesionAbierta()
        if o.nombre == "b1":
            e.en_manos_de_persona = True
            assert self.reservas.lanzar(o, e, lambda _c, _n: self.suelta.wait(10))

    def ciclo(self, conn: psycopg.Connection, estados: dict[int, recorrido.EstadoBusqueda],
              ahora: datetime | None = None) -> tuple[float, bool, vigilar.Motivo | None]:
        return vigilar._ciclo(conn, parametros.cargar(conn), estados, self, ahora or datetime.now(UTC),
                              self.notificar, None, self.reservas)

    def terminar(self) -> None:
        self.suelta.set()
        self.reservas.esperar(10)
        assert self.reservas.en_curso() is None


def dos_busquedas(conn: psycopg.Connection) -> int:
    """b1 y b2, del mismo titular; devuelve el id de b2."""
    activa(conn)
    busquedas.alta(conn, "b2", "burgos-huella-tie", "tf")
    horarios.establecer(conn, "b2", horarios.Horario((1, 2, 3, 4, 5, 6, 7), hora(0), hora(23, 59), 5, 0))
    busquedas.activar(conn, "b2")
    return recorrido.objetivos(conn, nombre="b2")[0].busqueda_id


def test_con_una_reserva_en_curso_sigue_la_busqueda_con_sesion_abierta(conn: psycopg.Connection, entorno: str) -> None:
    b2 = dos_busquedas(conn)
    f = ConReserva(entorno)
    estados: dict[int, recorrido.EstadoBusqueda] = {}
    try:
        assert f.ciclo(conn, estados)[1] is True  # b1: HAY_CITA, reserva en su hilo
        assert f.reservas.en_curso() is not None and f.reservas.en_curso()[1] == "b1"  # type: ignore[index]
        estados[b2].sesion = SesionAbierta()
        assert f.ciclo(conn, estados)[1] is True
        assert f.ciclo(conn, estados)[1] is True
        assert f.llamadas == ["b1", "b2", "b2"]
    finally:
        f.terminar()


def test_con_una_reserva_en_curso_no_se_abren_navegadores(conn: psycopg.Connection, entorno: str) -> None:
    dos_busquedas(conn)
    f = ConReserva(entorno)
    estados: dict[int, recorrido.EstadoBusqueda] = {}
    try:
        f.ciclo(conn, estados)
        espera, hecho, motivo = f.ciclo(conn, estados)  # b2 abriría navegador: espera
        assert (hecho, f.llamadas) == (False, ["b1"])
        assert motivo is not None and "reserva en curso de b1" in motivo.texto
        assert espera == vigilar.LATIDO_S
        assert f.ciclo(conn, estados)[2] == motivo  # mismo motivo: misma clave
    finally:
        f.terminar()
    # Terminada la reserva, b2 abre su navegador (b1 sigue en manos de la persona).
    assert f.ciclo(conn, estados)[1] is True
    assert f.llamadas == ["b1", "b2"]


def test_no_se_cierra_ni_se_libera_la_sesion_que_reserva(conn: psycopg.Connection, entorno: str) -> None:
    b2 = dos_busquedas(conn)
    f = ConReserva(entorno)
    estados: dict[int, recorrido.EstadoBusqueda] = {}
    t0 = datetime.now(UTC)
    try:
        f.ciclo(conn, estados, t0)
        b1 = next(bid for bid in estados if bid != b2)
        sesion_b1 = estados[b1].sesion
        estados[b2].sesion = sesion_b2 = SesionAbierta()
        # La reserva desactiva las búsquedas del titular; además, breaker y plazo agotado.
        busquedas.desactivar(conn, "b1")
        breaker.abrir(conn, "WAF_RECHAZO", 900)
        espera, hecho, motivo = f.ciclo(conn, estados, t0 + timedelta(minutes=31))
        assert hecho is False and motivo is not None and motivo.clave == "breaker"
        assert b1 in estados and estados[b1].sesion is sesion_b1 and not sesion_b1.cerrada
        assert sesion_b2.cerrada  # las demás sí se cierran con el breaker
        assert f.avisos == []  # ni «PLAZO AGOTADO»
    finally:
        f.terminar()
    breaker.cerrar(conn)
    # Terminada la reserva, la búsqueda desactivada se cierra y se olvida.
    f.ciclo(conn, estados, t0 + timedelta(minutes=32))
    assert sesion_b1.cerrada and b1 not in estados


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
