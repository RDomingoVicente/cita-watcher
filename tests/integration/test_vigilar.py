"""vigilar con un ejecutor falso (sin red ni ICP): a quién consulta, breaker, ventana y plazo
de la persona tras HAY_CITA."""

from __future__ import annotations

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
