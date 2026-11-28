"""Reserva automática en la base (migración 0005, datos/citas.py y recorrido._reservar)
con una sesión falsa: sin red ni navegador."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import psycopg
import pytest

from cita_watcher import recorrido
from cita_watcher.datos import busquedas, citas, horarios, parametros
from cita_watcher.icp import clasificador as cl
from cita_watcher.icp import reserva
from cita_watcher.icp.flujo import Resultado
from cita_watcher.salida import Salida

from .conftest import EMAIL_FICTICIO, MOVIL_FICTICIO, NIE_FICTICIO, alta_titular

HOY = datetime.now(ZoneInfo("Europe/Madrid")).date()  # como citas.tiene_cita


class SesionConReserva:
    """Sesión falsa: la consulta da HAY_CITA y `reservar` devuelve lo preparado."""

    def __init__(self, resultado_reserva: reserva.ResultadoReserva | Exception) -> None:
        self.resultado_reserva = resultado_reserva
        self.abierta = False
        self.cierres = 0
        self.datos = None
        self.reservas: list[dict[str, Any]] = []

    def consultar(self, permiso: object, hasta: str = "acCitar") -> Resultado:
        self.abierta = True
        ahora = datetime.now(UTC)
        return Resultado(
            estado=cl.HAY_CITA, paso_alcanzado="acCitar", inicio=ahora, fin=ahora,
            ofertas=["CNP Burgos"], detalle={"oficinas": ["5"]}, html={"acCitar": "<html>ofuscado</html>"},
        )

    def reservar(self, contacto: reserva.Contacto, dir_citas: Path, oficina: str | None, **opciones: Any) -> Any:
        self.reservas.append({"contacto": contacto, "dir_citas": dir_citas, "oficina": oficina, **opciones})
        if isinstance(self.resultado_reserva, Exception):
            raise self.resultado_reserva
        return self.resultado_reserva

    def agotada(self) -> bool:
        return False

    def cerrar(self) -> None:
        self.abierta = False
        self.cierres += 1


def resultado_reserva(estado: str, **extra: Any) -> reserva.ResultadoReserva:
    ahora = datetime.now(UTC)
    base: dict[str, Any] = {"paso": "acGrabarCita", "inicio": ahora, "fin": ahora}
    if estado == reserva.RESERVADA:
        base.update(
            fecha=HOY + timedelta(days=7), hora=time(9, 30), localizador="2W7XK9QZ",
            oficina="CNP Burgos", hueco="02/12/2026 09:30", justificante="/citas/x", confirmada=True,
            html={"acVerFormulario": "<html>ofuscado</html>"},
        )
    base.update(extra)
    return reserva.ResultadoReserva(estado=estado, **base)


class Banco:
    def __init__(self, conn: psycopg.Connection, rr: reserva.ResultadoReserva | Exception, *,
                 automatica: bool = True, busquedas_titular: int = 1) -> None:
        alta_titular(conn)
        for i in range(1, busquedas_titular + 1):
            busquedas.alta(conn, f"b{i}", "burgos-huella-tie", "tf")
            horarios.establecer(conn, f"b{i}", horarios.Horario((1, 2, 3, 4, 5, 6, 7), time(0), time(23, 59), 5, 0))
            busquedas.activar(conn, f"b{i}")
        self.conn = conn
        self.objetivo = recorrido.objetivos(conn, nombre="b1")[0]
        self.estado = recorrido.EstadoBusqueda()
        # Solo en memoria: la tabla parametro no se vacía entre tests (fijar() se filtraría).
        self.params = replace(parametros.cargar(conn), reserva_automatica=automatica)
        self.sesion = SesionConReserva(rr)
        self.avisos: list[dict[str, Any]] = []

    def notificar(self, titulo: str, cuerpo: str, prioridad: int, canal: str, **extra: Any) -> bool:
        self.avisos.append({"titulo": titulo, "cuerpo": cuerpo, "prioridad": prioridad, "canal": canal, **extra})
        return True

    def consulta(self) -> recorrido.Consulta:
        self.conn.execute("DELETE FROM icp_recorrido")
        return recorrido.ejecutar(
            self.conn, self.objetivo, self.estado, self.params,
            comprobar=lambda asn: Salida("83.58.51.9", asn), crear_sesion=lambda p, d: self.sesion,
            notificar=self.notificar,
        )

    def activas(self) -> list[str]:
        return [f[0] for f in self.conn.execute("SELECT nombre FROM busqueda WHERE activa ORDER BY nombre")]

    def sesion_reserva(self) -> tuple[Any, ...]:
        fila = self.conn.execute(
            "SELECT modo, resultado, paso, cerrada IS NOT NULL, dir_capturas, detalle FROM sesion_reserva"
        ).fetchone()
        assert fila is not None
        return tuple(fila)


@pytest.fixture(autouse=True)
def capturas(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("CITA_CAPTURAS_DIR", str(tmp_path / "capturas"))
    monkeypatch.setenv("CITA_CITAS_DIR", str(tmp_path / "citas"))
    return tmp_path


# --- migración 0005 ---------------------------------------------------------------


def test_parametros_sembrados(conn: psycopg.Connection) -> None:
    p = parametros.cargar(conn)
    assert p.reserva_automatica is True and p.reserva_max_s == 300
    assert p.reserva_espera_persona_s == 300  # 0007 (900 en 0006)
    assert (p.reserva_captcha_quieto_s, p.reserva_captcha_min_caracteres) == (3, 4)
    historico = conn.execute(
        "SELECT valor FROM parametro WHERE nombre = 'reserva.espera_persona_s' ORDER BY lower(vigencia)"
    ).fetchall()
    assert historico[-1] == (300,)


def test_origen_automatica_y_columnas_nuevas(conn: psycopg.Connection) -> None:
    b = Banco(conn, resultado_reserva(reserva.RESERVADA))
    b.consulta()
    assert conn.execute("SELECT origen FROM cita_reservada").fetchone() == ("automatica",)
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute("UPDATE sesion_reserva SET modo = 'robot'")


# --- reacción de recorrido ------------------------------------------------------------


def test_reservada_registra_la_cita_desactiva_el_titular_y_cierra(conn: psycopg.Connection) -> None:
    b = Banco(conn, resultado_reserva(reserva.RESERVADA), busquedas_titular=2)
    c = b.consulta()
    assert c.estado == cl.HAY_CITA and c.reserva is not None and c.reserva.estado == reserva.RESERVADA
    assert c.aviso and c.aviso.startswith("CITA RESERVADA en b1")
    [llamada] = b.sesion.reservas
    assert llamada["oficina"] == "5" and llamada["nombre"] == "b1" and llamada["max_s"] == 300
    assert llamada["contacto"].movil == MOVIL_FICTICIO and llamada["contacto"].email == EMAIL_FICTICIO
    assert conn.execute(
        "SELECT localizador, fecha_cita, hora_cita, oficina, origen FROM cita_reservada"
    ).fetchone() == ("2W7XK9QZ", HOY + timedelta(days=7), time(9, 30), "CNP Burgos", "automatica")
    modo, res, paso, cerrada, dir_capturas, detalle = b.sesion_reserva()
    assert (modo, res, paso, cerrada, dir_capturas) == ("automatica", "confirmada", "acGrabarCita", True, "/citas/x")
    assert detalle["localizador"] == "2W7XK9QZ"
    assert b.activas() == []  # todas las búsquedas del titular, no solo la que reservó
    assert b.estado.sesion is None and b.sesion.cierres == 1
    # Páginas ofuscadas de la reserva guardadas aparte.
    assert detalle["html"] and Path(detalle["html"], "acVerFormulario.html").is_file()


def test_parada_deja_la_sesion_para_la_persona(conn: psycopg.Connection) -> None:
    rr = resultado_reserva(reserva.PARADA, paso="acOfertarCita", motivo="faltan elementos esperados",
                           detalle={"faltan": ["btnSiguiente"]})
    b = Banco(conn, rr)
    c = b.consulta()
    assert c.aviso and "reserva parada en acOfertarCita" in c.aviso
    modo, res, paso, cerrada, _, detalle = b.sesion_reserva()
    assert (modo, res, paso, cerrada) == ("automatica", None, "acOfertarCita", False)
    assert detalle["faltan"] == ["btnSiguiente"] and detalle["motivo"] == "faltan elementos esperados"
    assert b.activas() == ["b1"]  # nada reservado: la búsqueda sigue
    assert b.estado.sesion is b.sesion and b.sesion.abierta and b.estado.en_manos_de_persona
    assert conn.execute("SELECT count(*) FROM cita_reservada").fetchone() == (0,)


def test_nadie_escribe_el_captcha_cierra_la_sesion_y_sigue_vigilando(conn: psycopg.Connection) -> None:
    """Pasados los 5 min sin CAPTCHA, ICP ya ha soltado el hueco: se cierra la sesión (su
    Firefox no tapa a las demás búsquedas), la reserva queda «cancelada», la búsqueda vuelve
    a vigilarse y el aviso dice que la cita se ha perdido, sin botón."""
    rr = resultado_reserva(
        reserva.PARADA, paso="acOfertarCita", motivo=reserva.MOTIVO_SIN_CAPTCHA, hueco="19/01/2027 11:45",
        relevo=True, espera_persona_s=300.4, detalle={"parada_en": "acOfertarCita (esperando a la persona)"},
    )
    b = Banco(conn, rr)
    c = b.consulta()
    assert c.aviso and c.aviso.startswith("CITA PERDIDA en b1")
    modo, res, paso, cerrada, _, detalle = b.sesion_reserva()
    assert (modo, res, paso, cerrada) == ("automatica", "cancelada", "acOfertarCita", True)
    assert detalle["motivo"] == reserva.MOTIVO_SIN_CAPTCHA
    assert b.estado.sesion is None and b.sesion.cierres == 1 and not b.sesion.abierta
    assert not b.estado.en_manos_de_persona  # vigilar la vuelve a consultar
    assert b.activas() == ["b1"]
    assert conn.execute("SELECT count(*) FROM cita_reservada").fetchone() == (0,)
    [aviso] = b.avisos
    assert (aviso["titulo"], aviso["prioridad"], aviso["canal"], aviso.get("abrir", False)) == (
        "CITA PERDIDA · b1", 4, "cita", False,
    )
    assert "5 min" in aviso["cuerpo"] and "19/01/2027 11:45" in aviso["cuerpo"]
    assert "sigo vigilando" in aviso["cuerpo"]


def test_parada_por_tiempo_tras_confirmar_no_es_cita_perdida(conn: psycopg.Connection) -> None:
    """Por si acaso: si se llegó a pulsar «Confirmar», nunca se da la cita por perdida."""
    rr = resultado_reserva(reserva.SIN_CONFIRMACION, motivo=reserva.MOTIVO_SIN_CAPTCHA, confirmada=True)
    b = Banco(conn, rr)
    b.consulta()
    assert b.sesion.abierta and b.sesion.cierres == 0 and b.estado.en_manos_de_persona
    assert [a["titulo"] for a in b.avisos] == ["REVISAR · b1"]


def test_sin_confirmacion_pausa_el_titular_y_deja_la_sesion(conn: psycopg.Connection) -> None:
    rr = resultado_reserva(reserva.SIN_CONFIRMACION, motivo="página final no reconocida",
                           confirmada=True, justificante="/citas/y")
    b = Banco(conn, rr, busquedas_titular=2)
    c = b.consulta()
    assert c.aviso and c.aviso.startswith("REVISAR b1")
    _, res, _, cerrada, dir_capturas, _ = b.sesion_reserva()
    assert (res, cerrada, dir_capturas) == ("sin_confirmacion", False, "/citas/y")
    assert b.activas() == []  # la cita puede existir: no reservar otra
    assert b.sesion.abierta and b.sesion.cierres == 0


def test_reserva_desactivada_no_reserva(conn: psycopg.Connection) -> None:
    b = Banco(conn, resultado_reserva(reserva.RESERVADA), automatica=False)
    c = b.consulta()
    assert c.estado == cl.HAY_CITA and c.reserva is None and b.sesion.reservas == []
    assert conn.execute("SELECT count(*) FROM sesion_reserva").fetchone() == (0,)
    assert b.sesion.abierta and b.estado.en_manos_de_persona  # como antes: para la persona


def test_titular_con_cita_no_reserva_otra(conn: psycopg.Connection) -> None:
    b = Banco(conn, resultado_reserva(reserva.RESERVADA))
    b.consulta()  # primera: reserva
    busquedas.activar(conn, "b1")
    b.estado = recorrido.EstadoBusqueda()
    b.sesion = SesionConReserva(resultado_reserva(reserva.RESERVADA))
    c = b.consulta()
    assert c.aviso and "ya tiene cita" in c.aviso and b.sesion.reservas == []
    assert conn.execute("SELECT count(*) FROM cita_reservada").fetchone() == (1,)


def test_otra_reserva_del_titular_en_curso(conn: psycopg.Connection, entorno: str) -> None:
    b = Banco(conn, resultado_reserva(reserva.RESERVADA))
    id_titular = citas.titular_id(conn, b.objetivo.busqueda_id)
    assert id_titular is not None
    with psycopg.connect(dbname=entorno, autocommit=True) as otra, citas.bloqueo_titular(otra, id_titular) as ok:
        assert ok
        c = b.consulta()
    assert c.aviso and "otra búsqueda del titular está reservando" in c.aviso and b.sesion.reservas == []


def test_titular_sin_movil_no_reserva(conn: psycopg.Connection) -> None:
    b = Banco(conn, resultado_reserva(reserva.RESERVADA))
    conn.execute("UPDATE titular SET movil_cif = NULL")
    c = b.consulta()
    assert c.aviso and "no tiene móvil o correo" in c.aviso and b.sesion.reservas == []


def test_error_inesperado_en_la_reserva(conn: psycopg.Connection) -> None:
    b = Banco(conn, RuntimeError(f"fallo con {NIE_FICTICIO}"))
    c = b.consulta()
    assert c.aviso and "la reserva falló (RuntimeError)" in c.aviso
    assert NIE_FICTICIO not in c.aviso
    _, res, _, cerrada, _, detalle = b.sesion_reserva()
    assert (res, cerrada) == (None, False) and detalle == {"motivo": "error inesperado", "error": "RuntimeError"}
    assert b.sesion.abierta


def test_fecha_no_reconocida_no_registra_cita(conn: psycopg.Connection) -> None:
    b = Banco(conn, resultado_reserva(reserva.RESERVADA, fecha=None, hora=None))
    c = b.consulta()
    assert c.aviso and "fecha no reconocida" in c.aviso
    assert conn.execute("SELECT count(*) FROM cita_reservada").fetchone() == (0,)
    assert b.sesion_reserva()[1] == "confirmada" and b.activas() == []


# --- datos/citas.py ---------------------------------------------------------------------


def test_bloqueo_por_titular(conn: psycopg.Connection, entorno: str) -> None:
    alta_titular(conn)
    busquedas.alta(conn, "b1", "burgos-huella-tie", "tf")
    tid = citas.titular_id(conn, recorrido.objetivos(conn, solo_activas=False)[0].busqueda_id)
    assert tid is not None
    with psycopg.connect(dbname=entorno, autocommit=True) as otra:
        with citas.bloqueo_titular(conn, tid) as primero:
            assert primero
            with citas.bloqueo_titular(otra, tid) as segundo:
                assert not segundo
        with citas.bloqueo_titular(otra, tid) as tras_liberar:
            assert tras_liberar


def test_tiene_cita_solo_de_hoy_en_adelante(conn: psycopg.Connection) -> None:
    b = Banco(conn, resultado_reserva(reserva.RESERVADA, fecha=HOY - timedelta(days=1)))
    b.consulta()
    tid = citas.titular_id(conn, b.objetivo.busqueda_id)
    assert tid is not None and not citas.tiene_cita(conn, tid)  # cita pasada
    conn.execute("UPDATE cita_reservada SET fecha_cita = %s", (HOY,))
    assert citas.tiene_cita(conn, tid)


# --- avisos (paso 1d, 27/11/2026) -------------------------------------------------------


@pytest.mark.parametrize(
    ("estado", "titulo", "prioridad", "abrir"),
    [
        (reserva.RESERVADA, "CITA RESERVADA · b1", 4, False),
        (reserva.PARADA, "RESERVA PARADA · b1", 5, True),
        (reserva.SIN_CONFIRMACION, "REVISAR · b1", 5, True),
    ],
)
def test_aviso_segun_el_resultado_de_la_reserva(
    conn: psycopg.Connection, estado: str, titulo: str, prioridad: int, abrir: bool
) -> None:
    # Una parada que no es por tiempo: la sesión queda para la persona (la de tiempo, abajo).
    extra: dict[str, Any] = {"motivo": "página inesperada durante la espera", "paso": "acOfertarCita"}
    if estado == reserva.PARADA:
        extra["detalle"] = {"parada_en": "acOfertarCita (esperando a la persona)"}
    b = Banco(conn, resultado_reserva(estado, **(extra if estado != reserva.RESERVADA else {})))
    b.consulta()
    [aviso] = b.avisos
    assert (aviso["titulo"], aviso["prioridad"], aviso["canal"], aviso["abrir"]) == (titulo, prioridad, "cita", abrir)
    assert aviso["ofuscador"] is not None
    if estado == reserva.PARADA:
        assert "acOfertarCita (esperando a la persona)" in aviso["cuerpo"]
    assert NIE_FICTICIO not in aviso["cuerpo"] and MOVIL_FICTICIO not in aviso["cuerpo"]
    assert EMAIL_FICTICIO not in aviso["cuerpo"]


def test_la_reserva_recibe_la_espera_y_el_aviso_a_la_persona(conn: psycopg.Connection) -> None:
    b = Banco(conn, resultado_reserva(reserva.RESERVADA))
    b.consulta()
    [llamada] = b.sesion.reservas
    assert llamada["espera_persona_s"] == b.params.reserva_espera_persona_s
    assert llamada["captcha_quieto_s"] == b.params.reserva_captcha_quieto_s
    assert llamada["captcha_min_caracteres"] == b.params.reserva_captcha_min_caracteres
    b.avisos.clear()
    parcial = resultado_reserva(reserva.PARADA, hueco="08/01/2027 11:45", oficina="CNP Badajoz")
    llamada["avisar"](parcial)  # lo que hace icp/reserva.py al llegar al CAPTCHA
    [aviso] = b.avisos
    assert aviso["titulo"] == "CITA · b1 · escribe el CAPTCHA"
    assert (aviso["prioridad"], aviso["canal"], aviso["abrir"]) == (5, "cita", True)
    assert "08/01/2027 11:45" in aviso["cuerpo"] and "CNP Badajoz" in aviso["cuerpo"] and "5 min" in aviso["cuerpo"]
    assert "solo el CAPTCHA" in aviso["cuerpo"] and "Ampliar" in aviso["cuerpo"]


def test_zona_del_captcha_para_la_pagina_del_movil(
    conn: psycopg.Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Al avisar a la persona se deja zona.json en la carpeta web de noVNC (solo números);
    al acabar la reserva se borra."""
    monkeypatch.setenv("CITA_NOVNC_WEB", str(tmp_path))
    zona_json = tmp_path / "zona.json"
    zona_json.write_text("{}", encoding="utf-8")  # de una reserva anterior
    b = Banco(conn, resultado_reserva(reserva.PARADA, motivo="x"))
    b.consulta()
    assert not zona_json.exists()
    [llamada] = b.sesion.reservas
    parcial = resultado_reserva(reserva.PARADA, zona_captcha={"x": 800, "y": 500, "ancho": 260, "alto": 140})
    llamada["avisar"](parcial)
    assert json.loads(zona_json.read_text(encoding="utf-8")) == {"x": 800, "y": 500, "ancho": 260, "alto": 140}
    llamada["avisar"](resultado_reserva(reserva.PARADA))  # sin zona: no queda la anterior
    assert not zona_json.exists()


def test_captcha_rechazado_avisa_otra_vez_con_la_zona_nueva(
    conn: psycopg.Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ICP rechaza el CAPTCHA y pinta otro: aviso «CAPTCHA INCORRECTO» con botón y
    zona.json con la zona medida de nuevo; sin datos personales."""
    monkeypatch.setenv("CITA_NOVNC_WEB", str(tmp_path))
    b = Banco(conn, resultado_reserva(reserva.PARADA, motivo="x"))
    b.consulta()
    [llamada] = b.sesion.reservas
    b.avisos.clear()
    parcial = resultado_reserva(
        reserva.PARADA, hueco="21/01/2027 09:45", oficina="CNP Badajoz", captchas_rechazados=1,
        zona_captcha={"x": 700, "y": 600, "ancho": 300, "alto": 160},
    )
    llamada["avisar"](parcial)
    zona = json.loads((tmp_path / "zona.json").read_text(encoding="utf-8"))
    assert zona == {"x": 700, "y": 600, "ancho": 300, "alto": 160}
    [aviso] = b.avisos
    assert aviso["titulo"] == "CAPTCHA INCORRECTO · b1 · escribe el nuevo"
    assert (aviso["prioridad"], aviso["canal"], aviso["abrir"]) == (5, "cita", True)
    assert "Ampliar" in aviso["cuerpo"] and "5 min" in aviso["cuerpo"]
    assert aviso["ofuscador"] is not None
    for dato in (NIE_FICTICIO, MOVIL_FICTICIO, EMAIL_FICTICIO):
        assert dato not in aviso["cuerpo"] and dato not in aviso["titulo"]


def test_sin_carpeta_web_no_se_escribe_zona(conn: psycopg.Connection, tmp_path: Path) -> None:
    b = Banco(conn, resultado_reserva(reserva.PARADA, motivo="x"))
    b.consulta()
    [llamada] = b.sesion.reservas
    llamada["avisar"](resultado_reserva(reserva.PARADA, zona_captcha={"x": 1, "y": 1, "ancho": 1, "alto": 1}))
    assert not list(tmp_path.rglob("zona.json"))


def test_sin_reserva_automatica_avisa_hay_cita(conn: psycopg.Connection) -> None:
    b = Banco(conn, resultado_reserva(reserva.RESERVADA), automatica=False)
    b.consulta()
    [aviso] = b.avisos
    assert (aviso["titulo"], aviso["prioridad"], aviso["abrir"]) == ("HAY CITA · b1", 5, True)
    assert b.sesion.reservas == []


def test_un_aviso_que_falla_no_rompe_la_consulta(conn: psycopg.Connection) -> None:
    b = Banco(conn, resultado_reserva(reserva.PARADA, motivo="x"))

    def roto(*_: Any, **__: Any) -> bool:
        raise RuntimeError("ntfy")

    b.notificar = roto  # type: ignore[method-assign]
    c = b.consulta()
    assert c.estado == cl.HAY_CITA and c.reserva is not None
