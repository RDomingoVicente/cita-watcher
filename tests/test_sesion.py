"""Sesion aislada en su propio hilo (icp/sesion.py), sin navegador ni ICP.

Reproduce el fallo de la prueba nocturna del 25/11/2026: con una sesión abierta para la
persona tras HAY_CITA, abrir otra para otra búsqueda daba «using Playwright Sync API
inside the asyncio loop». Aquí se sustituyen flujo y cliente para comprobar que cada
sesión vive en su hilo y que todo lo que toca el navegador ocurre en ese hilo.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any

import pytest

pytest.importorskip("playwright")

from cita_watcher.icp import clasificador as cl  # noqa: E402
from cita_watcher.icp import sesion as sesion_mod  # noqa: E402
from cita_watcher.icp.sesion import Motor, Sesion  # noqa: E402

PERFIL = SimpleNamespace(id="perfil-prueba")


class Registro:
    def __init__(self) -> None:
        self.hilos: dict[str, list[str]] = {}

    def anotar(self, que: str) -> None:
        self.hilos.setdefault(que, []).append(threading.current_thread().name)


@pytest.fixture
def reg(monkeypatch: pytest.MonkeyPatch) -> Registro:
    reg = Registro()

    class ClienteFalso:
        def __init__(self, contexto: Any, permiso: Any, pausa_s: Any = None) -> None:
            reg.anotar("cliente")

        def renovar(self, permiso: Any) -> None:
            reg.anotar("renovar")

        def cerrar(self) -> None:
            reg.anotar("cerrar")

    def recorrer(*_: Any, **__: Any) -> Any:
        reg.anotar("recorrer")
        return SimpleNamespace(estado=cl.SIN_CITA)

    def repetir(*_: Any, **__: Any) -> Any:
        reg.anotar("repetir")
        return SimpleNamespace(estado=cl.SIN_CITA)

    monkeypatch.setattr(sesion_mod, "ClienteICP", ClienteFalso)
    monkeypatch.setattr(sesion_mod.flujo, "recorrer", recorrer)
    monkeypatch.setattr(sesion_mod.flujo, "repetir", repetir)
    return reg


def fabrica(reg: Registro, aislar: bool = True) -> Any:
    @contextmanager
    def abrir() -> Iterator[object]:
        reg.anotar("abrir")
        try:
            yield object()
        finally:
            reg.anotar("salir")

    if aislar:
        abrir._aislar_hilo = True  # type: ignore[attr-defined]
    return abrir


def nueva(abrir: Any) -> Sesion:
    return Sesion(abrir, PERFIL, None, max_consultas=10, max_s=3600, pausa_s=(0, 0))  # type: ignore[arg-type]


def test_motor_se_construye_y_marca_su_fabrica() -> None:
    motor = Motor(headless=True)  # antes: AttributeError al marcar un método ligado
    assert getattr(motor.contexto, "_aislar_hilo", False) is True
    assert nueva(motor.contexto)._aislar_hilo


def test_todo_ocurre_en_el_hilo_de_la_sesion(reg: Registro) -> None:
    s = nueva(fabrica(reg))
    s.consultar(permiso=None)  # type: ignore[arg-type]
    s.consultar(permiso=None)  # type: ignore[arg-type]
    hilo = s._hilo._hilo.name  # type: ignore[union-attr]
    assert hilo != threading.current_thread().name
    s.cerrar()
    for que in ("abrir", "cliente", "recorrer", "renovar", "repetir", "cerrar", "salir"):
        assert reg.hilos[que] == [hilo], que
    assert not s.abierta and s._hilo is None


def test_dos_sesiones_abiertas_a_la_vez_en_hilos_distintos(reg: Registro) -> None:
    """El caso de la noche del 25/11: una sesión queda para la persona y otra consulta."""
    para_la_persona = nueva(fabrica(reg))
    para_la_persona.consultar(permiso=None)  # type: ignore[arg-type]
    otra = nueva(fabrica(reg))
    assert otra.consultar(permiso=None).estado == cl.SIN_CITA  # type: ignore[arg-type]
    assert para_la_persona.abierta and otra.abierta
    assert reg.hilos["recorrer"][0] != reg.hilos["recorrer"][1]
    otra.cerrar()
    assert para_la_persona.abierta  # cerrar una no toca la otra
    para_la_persona.cerrar()


def test_error_al_recorrer_cierra_en_su_hilo_y_deja_la_sesion_limpia(
    reg: Registro, monkeypatch: pytest.MonkeyPatch
) -> None:
    def recorrer_roto(*_: Any, **__: Any) -> Any:
        reg.anotar("recorrer")
        raise RuntimeError("navegador caído")

    monkeypatch.setattr(sesion_mod.flujo, "recorrer", recorrer_roto)
    s = nueva(fabrica(reg))
    with pytest.raises(RuntimeError, match="navegador caído"):
        s.consultar(permiso=None)  # type: ignore[arg-type]
    assert not s.abierta and s._hilo is None
    assert reg.hilos["salir"] == reg.hilos["recorrer"]  # cerrado en el hilo de la sesión
    s.cerrar()  # idempotente


def test_sin_marcador_no_se_crea_hilo(reg: Registro) -> None:
    s = nueva(fabrica(reg, aislar=False))
    s.consultar(permiso=None)  # type: ignore[arg-type]
    assert s._hilo is None
    assert reg.hilos["recorrer"] == [threading.current_thread().name]
    s.cerrar()


def test_la_espera_del_challenge_llega_al_flujo(monkeypatch: pytest.MonkeyPatch) -> None:
    """icp.espera_challenge_s (0010) pasa de la sesión a flujo.recorrer y flujo.repetir."""
    vistas: list[tuple[str, Any]] = []

    class ClienteFalso:
        def __init__(self, *_: Any, **__: Any) -> None: ...
        def renovar(self, _: Any) -> None: ...
        def cerrar(self) -> None: ...

    def recorrer(*_: Any, **opciones: Any) -> Any:
        vistas.append(("recorrer", opciones.get("espera_challenge_s")))
        return SimpleNamespace(estado=cl.SIN_CITA)

    def repetir(*_: Any, **opciones: Any) -> Any:
        vistas.append(("repetir", opciones.get("espera_challenge_s")))
        return SimpleNamespace(estado=cl.SIN_CITA)

    monkeypatch.setattr(sesion_mod, "ClienteICP", ClienteFalso)
    monkeypatch.setattr(sesion_mod.flujo, "recorrer", recorrer)
    monkeypatch.setattr(sesion_mod.flujo, "repetir", repetir)

    @contextmanager
    def abrir() -> Iterator[object]:
        yield object()

    s = Sesion(abrir, PERFIL, None, max_consultas=10, max_s=3600, pausa_s=(0, 0), espera_challenge_s=42.0)  # type: ignore[arg-type]
    s.consultar(permiso=None)  # type: ignore[arg-type]
    s.consultar(permiso=None)  # type: ignore[arg-type]
    s.cerrar()
    assert vistas == [("recorrer", 42.0), ("repetir", 42.0)]
    assert nueva(abrir).espera_challenge_s == sesion_mod.flujo.ESPERA_CHALLENGE_S  # por defecto, 15 s


def test_la_sesion_anade_navegador_y_carga_a_los_tiempos(monkeypatch: pytest.MonkeyPatch) -> None:
    """v0.3.2: lo que tarda en arrancar el navegador y la carga del equipo, junto a los
    tiempos del flujo (detalle.tiempos)."""

    class ClienteFalso:
        def __init__(self, *_: Any, **__: Any) -> None: ...
        def cerrar(self) -> None: ...

    def recorrer(*_: Any, **__: Any) -> Any:
        return SimpleNamespace(estado=cl.SIN_CITA, detalle={"tiempos": {"index_s": 3.2}})

    monkeypatch.setattr(sesion_mod, "ClienteICP", ClienteFalso)
    monkeypatch.setattr(sesion_mod.flujo, "recorrer", recorrer)

    @contextmanager
    def abrir() -> Iterator[object]:
        yield object()

    s = nueva(abrir)
    r = s.consultar(permiso=None)  # type: ignore[arg-type]
    s.cerrar()
    t = r.detalle["tiempos"]
    assert t["index_s"] == 3.2 and t["navegador_s"] >= 0
    assert isinstance(t["carga_1m"], float)


@pytest.mark.parametrize("encendido", [False, True])
def test_repetir_sin_aceptar_decide_si_la_variante_06_agota_la_sesion(
    monkeypatch: pytest.MonkeyPatch, encendido: bool
) -> None:
    """sesion.repetir_sin_aceptar (0012, v0.3.5): apagado, la variante sin «Aceptar» agota
    la sesión (v0.3.4); encendido, sigue abierta y flujo.repetir recibe volver_por_index."""
    vistas: list[tuple[str, Any]] = []

    class ClienteFalso:
        def __init__(self, *_: Any, **__: Any) -> None: ...
        def renovar(self, _: Any) -> None: ...
        def cerrar(self) -> None: ...

    def recorrer(*_: Any, **__: Any) -> Any:
        return SimpleNamespace(estado=cl.SIN_CITA, detalle={"repetible": False})

    def repetir(*_: Any, **opciones: Any) -> Any:
        vistas.append(("repetir", opciones.get("volver_por_index")))
        return SimpleNamespace(estado=cl.SIN_CITA, detalle={"repetible": False, "vuelta": "index"})

    monkeypatch.setattr(sesion_mod, "ClienteICP", ClienteFalso)
    monkeypatch.setattr(sesion_mod.flujo, "recorrer", recorrer)
    monkeypatch.setattr(sesion_mod.flujo, "repetir", repetir)

    @contextmanager
    def abrir() -> Iterator[object]:
        yield object()

    s = Sesion(abrir, PERFIL, None, max_consultas=10, max_s=3600, pausa_s=(0, 0),  # type: ignore[arg-type]
               repetir_sin_aceptar=encendido)
    s.consultar(permiso=None)  # type: ignore[arg-type]
    assert s.repetible is encendido and s.agotada() is not encendido
    if encendido:
        s.consultar(permiso=None)  # type: ignore[arg-type]
        assert vistas == [("repetir", True)] and not s.agotada()
    s.cerrar()
    assert nueva(abrir).repetir_sin_aceptar is False  # por defecto, apagado
