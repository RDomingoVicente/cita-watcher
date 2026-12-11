"""Lectura de los ficheros del catálogo (fase 2e-1): validación sin base ni red."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from cita_watcher.datos import catalogo
from cita_watcher.errores import ErrorUsuario
from cita_watcher.icp import urls

RAIZ = Path(__file__).resolve().parents[1]
SEMILLA = RAIZ / "herramientas" / "catalogo"


def json_de(**provincia: object) -> str:
    base = {"p": 5, "base_path": "/icpplus", "capturado": "2026-11-24T10:00:00+00:00", "fuente": "icp",
            "tramites": [{"codigo": "4010", "grupo": "TRÁMITES POLICÍA NACIONAL", "texto": "HUELLAS"}]}
    base.update(provincia)
    return json.dumps({"Burgos": base})


def test_la_semilla_de_git_se_lee() -> None:
    provincias = catalogo.leer_json((SEMILLA / "tramites.json").read_text(encoding="utf-8"))
    assert len(provincias) >= 40
    burgos = next(p for p in provincias if p.nombre == "Burgos")
    huellas = next(t for t in burgos.tramites if t.codigo == "4010")
    assert huellas.grupo == "policia" and huellas.texto.startswith("POLICÍA-TOMA DE HUELLAS")
    filas = catalogo.leer_provincias_toml((SEMILLA / "provincias.toml").read_text(encoding="utf-8"))
    madrid = next(f for f in filas if f["nombre"] == "Madrid")
    assert madrid["base_path"] == "/icpplustiem"


def test_un_json_correcto() -> None:
    (p,) = catalogo.leer_json(json_de())
    assert (p.nombre, p.p, p.base_path, p.fuente) == ("Burgos", 5, "/icpplus", "icp")
    assert p.tramites == (catalogo.TramiteJson("4010", "policia", "HUELLAS"),)
    # Grupo también por su clave y fecha por defecto (ahora) si falta.
    (p,) = catalogo.leer_json(json_de(capturado=None, fuente="otra",
                                      tramites=[{"codigo": "1", "grupo": "extranjeria", "texto": " X "}]))
    assert p.fuente == "importacion" and p.tramites[0] == catalogo.TramiteJson("1", "extranjeria", "X")


@pytest.mark.parametrize(
    ("texto", "mensaje"),
    [
        ("[1, 2]", "objeto"),
        ("{no es json", "JSON válido"),
        (json_de(base_path="/otra"), "base_path"),
        (json_de(p=0), "entero positivo"),
        (json_de(p=True), "entero positivo"),
        (json_de(capturado="ayer"), "fecha ISO"),
        (json_de(tramites=[{"codigo": "4010", "grupo": "OTRO GRUPO", "texto": "X"}]), "grupo desconocido"),
        (json_de(tramites=[{"codigo": "40a", "grupo": "policia", "texto": "X"}]), "código"),
        (json_de(tramites=[{"codigo": "1", "grupo": "policia", "texto": ""}]), "texto vacío"),
        (json_de(tramites=[{"codigo": "1", "grupo": "policia", "texto": "A"},
                           {"codigo": "1", "grupo": "policia", "texto": "B"}]), "repetido"),
    ],
)
def test_json_no_valido(texto: str, mensaje: str) -> None:
    with pytest.raises(ErrorUsuario, match=mensaje):
        catalogo.leer_json(texto)


def test_admitida_y_vigilable_segun_la_lista_cerrada(monkeypatch: pytest.MonkeyPatch) -> None:
    # Madrid y Barcelona, verificadas para vigilar el 10/12/2026.
    for base in ("/icpplus", "/icpplustiem", "/icpplustieb"):
        assert catalogo.admitida(base) and catalogo.vigilable(base) and catalogo.acceso(base) == "vigilancia"
    # Un prefijo admitido pero aún sin verificar (como estaban en la 2e-2): reconocimiento.
    monkeypatch.setattr(urls, "PREFIJOS_VIGILANCIA", ("/icpplus/",))
    assert catalogo.admitida("/icpplustieb") and not catalogo.vigilable("/icpplustieb")
    assert catalogo.acceso("/icpplustieb") == "reconocimiento"
    assert not catalogo.admitida("/icpco") and not catalogo.admitida("/icpplustie")
    assert (catalogo.acceso("/icpplus"), catalogo.acceso("/icpco")) == ("vigilancia", "no")
