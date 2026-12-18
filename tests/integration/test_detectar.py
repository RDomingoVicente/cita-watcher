"""Modo `detectar` por búsqueda (fase 3d, migración 0029): ante HAY_CITA nunca se reserva ni
se deja la sesión a la persona; se registran los huecos, se avisa (sin noVNC), se cierra el
navegador y la búsqueda sigue vigilándose. También `busquedas.cambiar_accion` y la CLI.
Con la sesión falsa de test_reserva (sin red ni navegador)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import psycopg
import pytest

from cita_watcher import cli, recorrido
from cita_watcher.datos import busquedas, parametros
from cita_watcher.errores import ErrorUsuario
from cita_watcher.icp import clasificador as cl
from cita_watcher.icp import reserva
from cita_watcher.salida import Salida

from .conftest import alta_titular
from .coordinacion import coordinador
from .test_reserva import Banco, SesionConReserva, capturas, resultado_reserva  # noqa: F401 (fixture autouse)


def detectar(b: Banco) -> Banco:
    assert busquedas.cambiar_accion(b.conn, "b1", busquedas.DETECTAR)
    b.objetivo = recorrido.objetivos(b.conn, nombre="b1")[0]
    assert b.objetivo.accion == busquedas.DETECTAR
    return b


def consulta(b: Banco, en_segundo_plano: recorrido.EnSegundoPlano | None = None) -> recorrido.Consulta:
    b.conn.execute("DELETE FROM icp_recorrido")
    return recorrido.ejecutar(
        b.conn, b.objetivo, b.estado, b.params,
        comprobar=lambda asn: Salida("83.58.51.9", asn), crear_sesion=lambda p, d: b.sesion,
        notificar=b.notificar, en_segundo_plano=en_segundo_plano,
    )


def comprobar_detectado(b: Banco, c: recorrido.Consulta) -> None:
    assert c.estado == cl.HAY_CITA and c.reserva is None and not c.reserva_en_curso
    assert c.aviso and "solo aviso" in c.aviso
    # Nada reservado y la sesión cerrada: nunca queda para la persona.
    assert b.sesion.reservas == [] and b.sesion.cierres == 1 and b.estado.sesion is None
    assert not b.estado.en_manos_de_persona and b.estado.consulta_relevo is None
    assert b.activas() == ["b1"]
    assert b.conn.execute("SELECT count(*) FROM sesion_reserva").fetchone() == (0,)
    # Los huecos, registrados como en cualquier HAY_CITA.
    assert b.conn.execute(
        "SELECT texto FROM cita_ofertada WHERE consulta_id = %s", (c.consulta_id,)
    ).fetchall() == [("CNP Burgos",)]
    [aviso] = b.avisos
    assert (aviso["titulo"], aviso["prioridad"], aviso["abrir"]) == ("HAY CITA · b1 (solo aviso)", 5, False)
    assert "CNP Burgos" in aviso["cuerpo"] and "no reservo" in aviso["cuerpo"]


def test_alta_por_defecto_reservar(conn: psycopg.Connection) -> None:
    b = Banco(conn, resultado_reserva(reserva.RESERVADA))
    assert b.objetivo.accion == busquedas.RESERVAR
    [fila] = busquedas.listar(conn)
    assert fila.accion == busquedas.RESERVAR


def test_detectar_avisa_cierra_y_no_reserva(conn: psycopg.Connection) -> None:
    b = detectar(Banco(conn, resultado_reserva(reserva.RESERVADA)))
    comprobar_detectado(b, consulta(b))


def test_detectar_con_la_reserva_automatica_apagada(conn: psycopg.Connection) -> None:
    b = detectar(Banco(conn, resultado_reserva(reserva.RESERVADA), automatica=False))
    comprobar_detectado(b, consulta(b))


@pytest.mark.parametrize("libre", [True, False])
def test_detectar_no_usa_el_hilo_de_la_reserva(conn: psycopg.Connection, libre: bool) -> None:
    # Ni con el gancho libre ni con otra reserva en curso: no necesita la pantalla.
    b = detectar(Banco(conn, resultado_reserva(reserva.RESERVADA)))
    tareas: list[Any] = []
    comprobar_detectado(b, consulta(b, lambda t: tareas.append(t) is None and libre))
    assert tareas == []


def test_reservar_sigue_como_antes(conn: psycopg.Connection) -> None:
    b = Banco(conn, resultado_reserva(reserva.RESERVADA))
    c = consulta(b)
    assert c.reserva is not None and c.reserva.estado == reserva.RESERVADA
    assert len(b.sesion.reservas) == 1
    assert [a["titulo"] for a in b.avisos] == ["CITA RESERVADA · b1"]


def test_tras_detectar_la_busqueda_sigue_vigilandose(conn: psycopg.Connection) -> None:
    b = detectar(Banco(conn, resultado_reserva(reserva.RESERVADA)))
    llamadas: list[str] = []

    def ejecutor(c: psycopg.Connection, o: recorrido.Objetivo, e: recorrido.EstadoBusqueda, p: Any) -> None:
        llamadas.append(o.nombre)
        b.estado = e
        b.sesion = SesionConReserva(resultado_reserva(reserva.RESERVADA))
        c.execute("DELETE FROM icp_recorrido")
        recorrido.ejecutar(
            c, o, e, p,
            comprobar=lambda asn: Salida("83.58.51.9", asn), crear_sesion=lambda pf, d: b.sesion,
            notificar=b.notificar,
        )

    params = parametros.cargar(conn)
    ahora = datetime.now(UTC)
    with coordinador(conn, ejecutor, b.notificar) as c:
        assert c.ciclo(params, ahora)[1] is True
        c.asentar()
        [(bid, t)] = c.trabajadores.items()
        assert not t.resumen.en_manos_de_persona and not t.resumen.sesion_abierta and t.estado.sesion is None
        assert [a["titulo"] for a in b.avisos] == ["HAY CITA · b1 (solo aviso)"]
        # Sigue planificada: espera su próxima consulta, no está «en manos de la persona».
        espera, hecho, motivo = c.ciclo(params, ahora)
        assert hecho is False and llamadas == ["b1"] and bid not in c.en_manos_desde
        assert motivo is not None and motivo.clave.split(":")[1] == str(bid)
        assert motivo.texto.startswith("próxima consulta de b1")


# --- busquedas.cambiar_accion y la CLI ---------------------------------------------------


def eventos(conn: psycopg.Connection) -> list[tuple[str, str]]:
    return conn.execute("SELECT evento, origen FROM busqueda_evento ORDER BY id").fetchall()


def test_alta_con_accion_detectar(conn: psycopg.Connection) -> None:
    alta_titular(conn)
    busquedas.alta(conn, "b1", "burgos-huella-tie", "tf", accion=busquedas.DETECTAR)
    assert conn.execute("SELECT accion FROM busqueda").fetchone() == ("detectar",)
    assert eventos(conn) == [("alta", "cli")]


def test_cambiar_accion_registra_el_evento_y_avisa(conn: psycopg.Connection, oyente: Callable[[], int]) -> None:
    alta_titular(conn)
    busquedas.alta(conn, "b1", "burgos-huella-tie", "tf")
    oyente()
    assert busquedas.cambiar_accion(conn, "b1", "detectar", origen="cms") is True
    assert oyente() == 1
    assert busquedas.cambiar_accion(conn, "b1", "detectar") is False  # ya la tenía: nada
    assert oyente() == 0
    assert busquedas.cambiar_accion(conn, "b1", "reservar") is True
    assert eventos(conn) == [("alta", "cli"), ("modo_detectar", "cms"), ("modo_reservar", "cli")]


@pytest.mark.parametrize(("nombre", "accion", "error"), [("b1", "comprar", "acción no válida"), ("nadie", "detectar", "no existe")])
def test_cambiar_accion_invalida(conn: psycopg.Connection, nombre: str, accion: str, error: str) -> None:
    alta_titular(conn)
    busquedas.alta(conn, "b1", "burgos-huella-tie", "tf")
    with pytest.raises(ErrorUsuario, match=error):
        busquedas.cambiar_accion(conn, nombre, accion)
    with pytest.raises(ErrorUsuario, match="acción no válida"):
        busquedas.alta(conn, "b2", "burgos-huella-tie", "tf", accion="comprar")


def test_check_de_la_columna(conn: psycopg.Connection) -> None:
    alta_titular(conn)
    busquedas.alta(conn, "b1", "burgos-huella-tie", "tf")
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute("UPDATE busqueda SET accion = 'comprar'")


def test_cli(conn: psycopg.Connection, capsys: pytest.CaptureFixture[str]) -> None:
    alta_titular(conn)
    assert cli.main(["busqueda", "alta", "--nombre", "b1", "--perfil", "burgos-huella-tie", "--titular", "tf",
                     "--accion", "detectar"]) == 0
    assert conn.execute("SELECT accion FROM busqueda").fetchone() == ("detectar",)
    assert cli.main(["busqueda", "accion", "b1", "reservar"]) == 0
    assert cli.main(["busqueda", "accion", "b1", "reservar"]) == 0
    salida = capsys.readouterr().out
    assert "b1: ante una cita, reservar\n" in salida and "(sin cambios)" in salida
    assert cli.main(["busqueda", "listar"]) == 0
    assert "acción" in capsys.readouterr().out
