"""Avisos por ntfy (avisos.py) sin red: `urlopen` sustituido."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any

import pytest

from cita_watcher import avisos
from cita_watcher.icp.ofuscar import Ofuscador

from .fixtures_icp import NIE, NOMBRE

CFG = avisos.Config(url="https://ntfy.example.test", tema="cita-0123456789abcdef", novnc_url="http://hp:6080/vnc.html")


class Abridor:
    def __init__(self, estado: int = 200, error: Exception | None = None) -> None:
        self.estado, self.error = estado, error
        self.peticiones: list[urllib.request.Request] = []
        self.tiempos: list[float] = []

    def __call__(self, peticion: urllib.request.Request, timeout: float) -> Any:
        self.peticiones.append(peticion)
        self.tiempos.append(timeout)
        if self.error is not None:
            raise self.error
        abridor = self

        class Respuesta:
            status = abridor.estado

            def __enter__(self) -> Respuesta:
                return self

            def __exit__(self, *_: object) -> None:
                pass

        return Respuesta()

    def json(self, i: int = 0) -> dict[str, Any]:
        datos = self.peticiones[i].data
        assert isinstance(datos, bytes)
        return json.loads(datos)


def test_mensaje_de_cita_con_boton_abrir() -> None:
    a = Abridor()
    assert avisos.enviar("CITA · b1", "08/01/2027 11:45", 5, avisos.CITA, abrir=True, cfg=CFG, urlopen=a)
    [p] = a.peticiones
    assert p.full_url == "https://ntfy.example.test" and p.get_method() == "POST"
    assert p.get_header("Content-type") == "application/json" and p.get_header("Authorization") is None
    m = a.json()
    assert m["topic"] == "cita-0123456789abcdef" and m["priority"] == 5
    assert m["title"] == "CITA · b1" and m["message"] == "08/01/2027 11:45"
    assert m["click"] == CFG.novnc_url
    assert m["actions"] == [{"action": "view", "label": "Abrir", "url": CFG.novnc_url, "clear": True}]
    assert a.tiempos == [avisos.TIEMPO_S]


@pytest.mark.parametrize(("canal", "tema"), [(avisos.ESTADO, "-estado"), (avisos.PRUEBA, "-prueba")])
def test_temas_derivados(canal: str, tema: str) -> None:
    a = Abridor()
    avisos.enviar("t", "c", 3, canal, cfg=CFG, urlopen=a)
    assert a.json()["topic"] == CFG.tema + tema
    assert "actions" not in a.json() and "click" not in a.json()  # sin abrir=True


def test_canal_desconocido() -> None:
    with pytest.raises(ValueError):
        avisos.tema(CFG, "otro")


def test_token_en_cabecera() -> None:
    a = Abridor()
    cfg = avisos.Config(url=CFG.url, tema=CFG.tema, token="tk_secreto")
    avisos.enviar("t", "c", cfg=cfg, urlopen=a)
    assert a.peticiones[0].get_header("Authorization") == "Bearer tk_secreto"
    assert "tk_secreto" not in repr(cfg) and CFG.tema not in repr(cfg)


def test_sin_tema_no_envia(monkeypatch: pytest.MonkeyPatch) -> None:
    a = Abridor()
    assert avisos.config() is None
    assert avisos.enviar("t", "c", urlopen=a) is False
    assert a.peticiones == []


def test_config_del_entorno(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NTFY_TEMA", " cita-abc ")
    monkeypatch.setenv("NOVNC_URL", "http://hp:6080/vnc.html")
    cfg = avisos.config()
    assert cfg is not None and (cfg.url, cfg.tema, cfg.novnc_url, cfg.token) == (
        avisos.URL_POR_DEFECTO, "cita-abc", "http://hp:6080/vnc.html", None
    )


@pytest.mark.parametrize(
    "texto",
    [f"Cita para {NIE}", f"Cita para {NOMBRE}", "Cita para Y-7654321-G", "Cita para Quintanilla"],
)
def test_con_datos_personales_no_envia(texto: str) -> None:
    a = Abridor()
    assert avisos.enviar("CITA", texto, cfg=CFG, ofuscador=Ofuscador(NIE, NOMBRE), urlopen=a) is False
    assert a.peticiones == []


def test_nie_cualquiera_no_sale_aunque_no_haya_titular() -> None:
    a = Abridor()
    assert avisos.enviar("CITA", "Z1234567R", cfg=CFG, urlopen=a) is False
    assert a.peticiones == []


@pytest.mark.parametrize(
    "error",
    [
        urllib.error.URLError("sin red"),
        TimeoutError("lento"),
        urllib.error.HTTPError("https://ntfy.example.test", 429, "Too Many Requests", None, None),  # type: ignore[arg-type]
    ],
)
def test_fallo_no_lanza_ni_reintenta(error: Exception) -> None:
    a = Abridor(error=error)
    assert avisos.enviar("t", "c", cfg=CFG, urlopen=a) is False
    assert len(a.peticiones) == 1


def test_respuesta_no_2xx() -> None:
    a = Abridor(estado=500)
    assert avisos.enviar("t", "c", cfg=CFG, urlopen=a) is False
    assert len(a.peticiones) == 1


def test_prioridad_acotada() -> None:
    a = Abridor()
    avisos.enviar("t", "c", 9, cfg=CFG, urlopen=a)
    assert a.json()["priority"] == 5


# --- Registro de cada intento (tabla aviso, 0021; fase 2d-3) ------------------------------


def _registro() -> tuple[list[avisos.Intento], avisos.Registrar]:
    lista: list[avisos.Intento] = []
    return lista, lista.append


def test_registra_el_aviso_entregado() -> None:
    lista, registrar = _registro()
    assert avisos.enviar("CITA · b1", "cuerpo", 5, avisos.CITA, cfg=CFG, urlopen=Abridor(), registrar=registrar)
    assert lista == [avisos.Intento(avisos.CITA, 5, "CITA · b1", None)]
    assert lista[0].entregado


@pytest.mark.parametrize(
    ("abridor", "error"),
    [
        (Abridor(error=urllib.error.URLError("sin red")), "URLError"),
        (Abridor(error=TimeoutError("lento")), "TimeoutError"),
        (Abridor(estado=500), "HTTP 500"),
    ],
)
def test_registra_el_tipo_de_error(abridor: Abridor, error: str) -> None:
    lista, registrar = _registro()
    assert avisos.enviar("t", "c", 3, avisos.ESTADO, cfg=CFG, urlopen=abridor, registrar=registrar) is False
    assert lista == [avisos.Intento(avisos.ESTADO, 3, "t", error)]


def test_con_datos_personales_registra_el_titulo_retenido() -> None:
    lista, registrar = _registro()
    a = Abridor()
    assert avisos.enviar(f"CITA · {NOMBRE}", "c", cfg=CFG, ofuscador=Ofuscador(NIE, NOMBRE), urlopen=a,
                         registrar=registrar) is False
    assert a.peticiones == []
    assert lista == [avisos.Intento(avisos.CITA, 3, avisos.RETENIDO, "datos personales")]


def test_sin_configuracion_registra_que_no_se_envio(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NTFY_TEMA", raising=False)
    lista, registrar = _registro()
    assert avisos.enviar("t", "c", urlopen=Abridor(), registrar=registrar) is False
    assert lista == [avisos.Intento(avisos.CITA, 3, "t", "sin NTFY_TEMA")]


def test_un_registro_que_falla_no_cambia_el_resultado() -> None:
    def falla(_: avisos.Intento) -> None:
        raise RuntimeError("base caída")

    assert avisos.enviar("t", "c", cfg=CFG, urlopen=Abridor(), registrar=falla) is True
