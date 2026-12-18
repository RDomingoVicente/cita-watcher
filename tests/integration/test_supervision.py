"""Supervisión de los trabajadores de vigilar (fase 3b-2, migración 0030), con ejecutores
falsos en los hilos de los trabajadores (sin red ni ICP): aviso «Fallo interno»
deduplicado, hilo muerto, consulta colgada (`motor.consulta_max_s`) y
`motor.navegadores_max`."""

from __future__ import annotations

import dataclasses
import threading
import time
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
import pytest

from cita_watcher import recorrido
from cita_watcher.datos import consultas, parametros
from cita_watcher.datos.parametros import Parametros
from cita_watcher.errores import ErrorUsuario
from cita_watcher.trabajador import CONSULTAR

from .conftest import NIE_FICTICIO, NOMBRE_FICTICIO
from .coordinacion import SesionAbierta, coordinador, en_el_trabajador
from .test_trabajadores import registrar, varias


class Avisos:
    """El `notificar` de los tests: guarda (título, cuerpo)."""

    def __init__(self) -> None:
        self.lista: list[tuple[str, str]] = []

    def __call__(self, titulo: str, cuerpo: str, *_a: Any, **_k: Any) -> bool:
        self.lista.append((titulo, cuerpo))
        return True

    @property
    def titulos(self) -> list[str]:
        return [t for t, _ in self.lista]


def con(conn: psycopg.Connection, **cambios: Any) -> Parametros:
    return dataclasses.replace(parametros.cargar(conn), **cambios)


def problema(conn: psycopg.Connection, bid: int) -> tuple[Any, ...] | None:
    return conn.execute(
        "SELECT avisos, resuelto IS NOT NULL FROM aviso_problema WHERE clave = %s ORDER BY id DESC LIMIT 1",
        (f"trabajador:{bid}",),
    ).fetchone()


def test_parametros_sembrados_y_clave_nueva(conn: psycopg.Connection) -> None:
    p = parametros.cargar(conn)
    assert (p.motor_navegadores_max, p.motor_consulta_max_s) == (5, 180)
    with conn.transaction(force_rollback=True):
        conn.execute("INSERT INTO aviso_problema (clave) VALUES ('trabajador:0')")
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute("INSERT INTO aviso_problema (clave) VALUES ('trabajador:x')")


# --- Fallo no previsto ---------------------------------------------------------------------


def test_fallo_no_previsto_avisa_una_vez_y_al_volver_tambien(conn: psycopg.Connection, caplog: Any) -> None:
    (b1,) = varias(conn, 1)
    falla = [True]

    def ejecutor(c: psycopg.Connection, o: recorrido.Objetivo, e: recorrido.EstadoBusqueda, p: Any) -> None:
        if falla[0]:
            raise RuntimeError(f"fallo con {NIE_FICTICIO} de {NOMBRE_FICTICIO}")
        registrar(c, o)

    av = Avisos()
    params = parametros.cargar(conn)
    ahora = datetime.now(UTC)
    with coordinador(conn, ejecutor, av) as c:
        assert c.ciclo(params, ahora)[1] is True
        c.asentar()
        c.ciclo(params, ahora)
        assert av.titulos == ["Fallo interno · b1"]
        assert "RuntimeError" in av.lista[0][1] and "sin reintentos" in av.lista[0][1]
        assert problema(conn, b1) == (1, False)

        # Tras el próximo aviso se reintenta; vuelve a fallar: el problema sigue, sin aviso nuevo.
        c.avisado()
        assert c.ciclo(params, ahora)[1] is True
        c.asentar()
        c.ciclo(params, ahora)
        assert av.titulos == ["Fallo interno · b1"] and c.pausadas == {b1}

        # Corregido: consulta bien y se avisa de que vuelve a estar en marcha.
        falla[0] = False
        c.avisado()
        assert c.ciclo(params, ahora)[1] is True
        c.asentar()
        c.ciclo(params, ahora)
        assert av.titulos == ["Fallo interno · b1", "Búsqueda de nuevo en marcha · b1"]
        assert problema(conn, b1) == (1, True)
    texto = caplog.text + repr(av.lista)
    assert NIE_FICTICIO not in texto and NOMBRE_FICTICIO not in texto


def test_error_de_configuracion_no_es_fallo_interno(conn: psycopg.Connection) -> None:
    (b1,) = varias(conn, 1)

    def ejecutor(c: psycopg.Connection, o: recorrido.Objetivo, e: recorrido.EstadoBusqueda, p: Any) -> None:
        raise ErrorUsuario("el perfil está sin reconocer")

    av = Avisos()
    params = parametros.cargar(conn)
    with coordinador(conn, ejecutor, av) as c:
        c.ciclo(params, datetime.now(UTC))
        c.asentar()
        c.ciclo(params, datetime.now(UTC))
        assert c.pausadas == {b1}
    assert av.lista == [] and problema(conn, b1) is None


# --- Hilo muerto ---------------------------------------------------------------------------


class Muerte(BaseException):
    """Se salta el `except Exception` del trabajador: su hilo termina sin publicar nada."""


@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")
def test_hilo_muerto_se_detecta_y_no_se_relanza_hasta_el_proximo_aviso(conn: psycopg.Connection) -> None:
    (b1,) = varias(conn, 1)
    llamadas: list[str] = []

    def ejecutor(c: psycopg.Connection, o: recorrido.Objetivo, e: recorrido.EstadoBusqueda, p: Any) -> None:
        llamadas.append(o.nombre)
        raise Muerte()

    av = Avisos()
    params = parametros.cargar(conn)
    ahora = datetime.now(UTC)
    with coordinador(conn, ejecutor, av) as c:
        assert c.ciclo(params, ahora)[1] is True
        t = c.trabajadores[b1]
        assert t.esperar(5)
        assert c.ciclo(params, ahora)[1] is False
        assert av.titulos == ["Fallo interno · b1"] and "terminó sin avisar" in av.lista[0][1]
        assert b1 not in c.trabajadores and c.caidas == {b1: "b1"}
        # Sin trabajador nuevo ni consulta hasta el próximo aviso.
        assert c.ciclo(params, ahora)[1] is False and b1 not in c.trabajadores
        assert llamadas == ["b1"]

        c.avisado()
        assert c.ciclo(params, ahora)[1] is True
        assert c.trabajadores[b1] is not t and c.trabajadores[b1].esperar(5)
        c.ciclo(params, ahora)
        assert llamadas == ["b1", "b1"] and av.titulos == ["Fallo interno · b1"]  # deduplicado


# --- Consulta colgada ---------------------------------------------------------------------


def test_consulta_colgada_se_abandona_y_las_demas_siguen(conn: psycopg.Connection) -> None:
    b1, b2 = varias(conn, 2)
    ahora = datetime.now(UTC)
    # b2 acaba de consultar: la primera en tocar es b1.
    consultas.registrar(conn, busqueda_id=b2, estado="SIN_CITA", inicio=ahora, fin=ahora)
    dentro, suelta = threading.Event(), threading.Event()
    llamadas: list[str] = []

    def ejecutor(c: psycopg.Connection, o: recorrido.Objetivo, e: recorrido.EstadoBusqueda, p: Any) -> None:
        llamadas.append(o.nombre)
        if o.nombre == "b1":
            dentro.set()
            suelta.wait(10)
            raise RuntimeError("vuelve tarde")  # se descarta: el trabajador ya está abandonado
        registrar(c, o)

    av = Avisos()
    params = con(conn, motor_consulta_max_s=1.0)
    with coordinador(conn, ejecutor, av) as c:
        try:
            assert c.ciclo(params, ahora)[1] is True
            assert dentro.wait(5)
            colgado = c.trabajadores[b1]
            # Dentro del plazo: ocupa el turno.
            assert c.ciclo(params, ahora + timedelta(hours=1))[1] is False and av.lista == []
            time.sleep(1.2)
            c.ciclo(params, ahora)
            assert av.titulos == ["Fallo interno · b1"] and "más de 1 s sin terminar" in av.lista[0][1]
            assert b1 not in c.trabajadores and c.caidas == {b1: "b1"}
            # Ya no cuenta como consulta en curso: b2 consulta.
            assert c.ciclo(params, ahora + timedelta(hours=1))[1] is True
            c.asentar()
            assert llamadas == ["b1", "b2"]
        finally:
            suelta.set()
        assert colgado.esperar(5)  # se le pidió parar al abandonarlo
        c.ciclo(params, ahora + timedelta(hours=1))
        # Lo que devolvió se descarta: ni pausa ni otro aviso.
        assert av.titulos == ["Fallo interno · b1"] and b1 not in c.pausadas


def test_la_reserva_dentro_de_la_consulta_no_es_una_consulta_colgada(conn: psycopg.Connection) -> None:
    """Con `reserva.vigilar_durante` apagado la reserva va dentro de la consulta: tras un
    HAY_CITA registrado mandan sus propios plazos, no `motor.consulta_max_s`."""
    (b1,) = varias(conn, 1)
    dentro, suelta = threading.Event(), threading.Event()

    def ejecutor(c: psycopg.Connection, o: recorrido.Objetivo, e: recorrido.EstadoBusqueda, p: Any) -> None:
        ahora = datetime.now(UTC)
        consultas.registrar(c, busqueda_id=o.busqueda_id, estado="HAY_CITA", inicio=ahora, fin=ahora)
        dentro.set()
        suelta.wait(10)

    av = Avisos()
    params = con(conn, motor_consulta_max_s=0.3, reserva_vigilar_durante=False)
    with coordinador(conn, ejecutor, av) as c:
        try:
            assert c.ciclo(params, datetime.now(UTC))[1] is True
            assert dentro.wait(5)
            time.sleep(0.5)
            c.ciclo(params, datetime.now(UTC))
            assert av.lista == [] and b1 in c.trabajadores and c.caidas == {}
        finally:
            suelta.set()
        c.asentar()


# --- motor.navegadores_max -------------------------------------------------------------------


def _abierta(conn: psycopg.Connection, c: Any, bid: int, *, de_la_persona: bool = False) -> SesionAbierta:
    """Navegador abierto por una consulta de ahora mismo (cuenta como uso)."""
    sesion = SesionAbierta()

    def preparar(e: recorrido.EstadoBusqueda) -> None:
        e.sesion = sesion
        e.en_manos_de_persona = de_la_persona

    en_el_trabajador(c, bid, preparar, orden=CONSULTAR)
    ahora = datetime.now(UTC)
    consultas.registrar(conn, busqueda_id=bid, estado="SIN_CITA", inicio=ahora, fin=ahora)
    return sesion


@pytest.mark.parametrize("caso", ["la_mas_vieja", "nunca_la_de_la_persona", "ninguna_se_puede_cerrar"])
def test_navegadores_max(conn: psycopg.Connection, caso: str) -> None:
    b1, b2, b3 = varias(conn, 3)
    llamadas: list[str] = []

    def ejecutor(c: psycopg.Connection, o: recorrido.Objetivo, e: recorrido.EstadoBusqueda, p: Any) -> None:
        llamadas.append(o.nombre)
        if e.sesion is None:
            e.sesion = SesionAbierta()
        registrar(c, o)

    params = con(conn, motor_navegadores_max=2)
    with coordinador(conn, ejecutor) as c:
        # b1 se usó antes que b2; b3 no tiene navegador y es la que toca.
        s1 = _abierta(conn, c, b1, de_la_persona=caso != "la_mas_vieja")
        time.sleep(0.01)
        s2 = _abierta(conn, c, b2, de_la_persona=caso == "ninguna_se_puede_cerrar")
        ahora = datetime.now(UTC)

        if caso == "ninguna_se_puede_cerrar":
            _, consulto, motivo = c.ciclo(params, ahora)
            assert consulto is False and motivo is not None and motivo.clave == "navegadores"
            assert not s1.cerrada and not s2.cerrada and llamadas == []
            return

        # Antes de abrir el tercero, se cierra el que más lleva sin usarse (no el de la persona).
        assert c.ciclo(params, ahora)[1] is False
        c.asentar()
        cerrada, abierta = (s1, s2) if caso == "la_mas_vieja" else (s2, s1)
        assert cerrada.cerrada and not abierta.cerrada and llamadas == []
        assert c.ciclo(params, ahora)[1] is True
        c.asentar()
        assert llamadas == ["b3"]


def test_navegadores_max_bajado_cierra_los_que_sobran(conn: psycopg.Connection) -> None:
    b1, b2, b3 = varias(conn, 3)
    with coordinador(conn, lambda *a: None) as c:
        sesiones = [_abierta(conn, c, b) for b in (b1, b2, b3)]
        params = con(conn, motor_navegadores_max=1)
        for _ in range(2):
            assert c.ciclo(params, datetime.now(UTC))[1] is False
            c.asentar()
        assert [s.cerrada for s in sesiones] == [True, True, False]  # los dos más viejos
