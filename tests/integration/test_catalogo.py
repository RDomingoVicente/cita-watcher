"""Catálogo de trámites en la base (migración 0023, fase 2e-1): importación con vista
previa (nunca borra), texto por provincia, trámites por alias y estado del crawler."""

from __future__ import annotations

import json
from pathlib import Path

import psycopg
import pytest

from cita_watcher import cli
from cita_watcher.datos import catalogo
from cita_watcher.errores import ErrorUsuario
from cita_watcher.icp import urls

RAIZ = Path(__file__).resolve().parents[2]
SEMILLA = RAIZ / "herramientas" / "catalogo"
POLICIA = "TRÁMITES POLICÍA NACIONAL"


def semilla() -> dict:
    return json.loads((SEMILLA / "tramites.json").read_text(encoding="utf-8"))


def importar(conn: psycopg.Connection, datos: dict, aplicar: bool = True) -> catalogo.Previa:
    return catalogo.importar(conn, catalogo.leer_json(json.dumps(datos)), aplicar=aplicar)


def provincia(nombre: str, tramites: list[tuple[str, str]], capturado: str = "2026-11-24T10:00:00+00:00",
              p: int = 99, base_path: str = "/icpplus") -> dict:
    return {nombre: {"p": p, "base_path": base_path, "capturado": capturado, "fuente": "icp",
                     "tramites": [{"codigo": c, "grupo": POLICIA, "texto": t} for c, t in tramites]}}


def test_los_cinco_tramites_sembrados(conn: psycopg.Connection) -> None:
    filas = {f.alias: f for f in catalogo.tramites(conn)}
    assert set(filas) == {"huellas", "recogida-tie", "asignacion-nie", "certificado-ue", "regreso"}
    assert filas["huellas"].codigos == ("4010",)
    assert filas["asignacion-nie"].codigos == ("4031", "4096", "4079", "4130")
    assert filas["certificado-ue"].codigos == ("4038", "22", "4096")
    assert {f.grupo for f in filas.values()} == {"policia"}
    assert filas["huellas"].provincias == 0  # sin catálogo importado aún


def test_vista_previa_no_guarda_y_aplicar_si(conn: psycopg.Connection) -> None:
    datos = semilla()
    total = sum(len(v["tramites"]) for v in datos.values())
    previa = importar(conn, datos, aplicar=False)
    assert len(previa.provincias_nuevas) == len(datos)
    assert previa.cuenta(catalogo.NUEVO) == total and previa.hay_cambios
    assert conn.execute("SELECT count(*) FROM provincia").fetchone() == (0,)

    importar(conn, datos)
    assert conn.execute("SELECT count(*) FROM provincia_tramite").fetchone() == (total,)
    # Otra vez lo mismo: todo sin cambios.
    previa = importar(conn, datos, aplicar=False)
    assert previa.cuenta(catalogo.SIN_CAMBIOS) == total and not previa.hay_cambios
    burgos = catalogo.provincia(conn, "Burgos")
    assert burgos is not None and burgos.capturada is not None and burgos.admitida
    assert catalogo.tramites(conn)[0].provincias > 0


def test_el_texto_es_el_de_cada_provincia(conn: psycopg.Connection) -> None:
    importar(conn, provincia("Uno", [("30", "RESIDENCIA LARGA DURACIÓN")], p=1)
             | provincia("Dos", [("30", "ACCESO A 1ª AUT. DE RESIDENCIA")], p=2))
    catalogo.alta_tramite(conn, "larga", "Larga duración", "policia", ["30"])
    assert catalogo.resolver(conn, "larga", "Uno").texto == "RESIDENCIA LARGA DURACIÓN"
    assert catalogo.resolver(conn, "larga", "Dos").texto == "ACCESO A 1ª AUT. DE RESIDENCIA"
    conn.execute("DELETE FROM tramite WHERE alias = 'larga'")


def test_resolver_por_preferencia_y_sin_el_tramite(conn: psycopg.Connection) -> None:
    importar(conn, provincia("Combinada", [("4096", "CERTIFICADOS Y ASIGNACION NIE")], p=1)
             | provincia("Separada", [("4031", "ASIGNACIÓN DE NIE"), ("4096", "COMBINADO")], p=2)
             | provincia("Sin", [("4010", "HUELLAS")], p=3))
    assert catalogo.resolver(conn, "asignacion-nie", "Combinada").codigo == "4096"
    assert catalogo.resolver(conn, "asignacion-nie", "Separada").codigo == "4031"  # el preferido
    assert catalogo.resolver(conn, "certificado-ue", "Combinada").codigo == "4096"  # el mismo, para los dos
    assert catalogo.resolver(conn, "asignacion-nie", "Sin") is None
    cob = dict(catalogo.cobertura(conn, "asignacion-nie"))
    assert cob["Sin"] is None and cob["Separada"].codigo == "4031"
    with pytest.raises(ErrorUsuario, match="no existe el trámite"):
        catalogo.cobertura(conn, "nada")


def test_cambiado_ausente_y_nunca_borra(conn: psycopg.Connection) -> None:
    importar(conn, provincia("Burgos", [("4010", "HUELLAS"), ("4031", "NIE")]))
    previa = importar(conn, provincia("Burgos", [("4010", "HUELLAS NUEVO TEXTO")], capturado="2026-12-01T10:00:00+00:00"))
    (cambiado,) = previa.de_tipo(catalogo.CAMBIADO)
    assert (cambiado.codigo, cambiado.antes, cambiado.texto) == ("4010", "HUELLAS", "HUELLAS NUEVO TEXTO")
    (ausente,) = previa.de_tipo(catalogo.AUSENTE)
    assert ausente.codigo == "4031"
    # Sigue en la base, marcado; resolver ya no lo usa y cae al siguiente código si lo hay.
    assert conn.execute("SELECT ausente FROM provincia_tramite WHERE codigo = '4031'").fetchone() == (True,)
    assert catalogo.resolver(conn, "asignacion-nie", "Burgos") is None
    # Reaparece: «cambiado» (antes: ausente).
    previa = importar(conn, provincia("Burgos", [("4010", "HUELLAS NUEVO TEXTO"), ("4031", "NIE")],
                                      capturado="2026-12-02T10:00:00+00:00"))
    assert [(c.codigo, c.antes) for c in previa.de_tipo(catalogo.CAMBIADO)] == [("4031", "ausente")]
    assert catalogo.resolver(conn, "asignacion-nie", "Burgos").codigo == "4031"


def test_una_captura_mas_antigua_se_salta(conn: psycopg.Connection) -> None:
    importar(conn, provincia("Burgos", [("4010", "HUELLAS")], capturado="2026-12-01T10:00:00+00:00"))
    previa = importar(conn, provincia("Burgos", [("4010", "VIEJO")], capturado="2026-11-01T10:00:00+00:00"))
    assert [n for n, _ in previa.saltadas] == ["Burgos"]
    assert conn.execute("SELECT texto FROM provincia_tramite").fetchone() == ("HUELLAS",)


def test_provincias_objetivo_pendientes_y_fallos(conn: psycopg.Connection, monkeypatch: pytest.MonkeyPatch) -> None:
    filas = catalogo.leer_provincias_toml((SEMILLA / "provincias.toml").read_text(encoding="utf-8"))
    nuevas, _ = catalogo.guardar_provincias(conn, filas)
    assert nuevas == len(filas)
    admitidas, fuera = catalogo.pendientes(conn)
    # Las tandas solo cogen aplicaciones verificadas para vigilar. Barcelona (objetivo,
    # /icpplustieb) lo está desde el 10/12/2026: entra en la tanda.
    assert "Barcelona" in {f.nombre for f in admitidas}
    assert all(f.vigilable for f in admitidas) and not any(f.vigilable for f in fuera)
    # Una aplicación admitida pero aún sin verificar (como Barcelona en la 2e-2) va a mano
    # con --provincia.
    monkeypatch.setattr(urls, "PREFIJOS_VIGILANCIA", ("/icpplus/",))
    admitidas, fuera = catalogo.pendientes(conn)
    assert "Barcelona" not in {f.nombre for f in admitidas}
    assert "Barcelona" in {f.nombre for f in fuera} and next(f for f in fuera if f.nombre == "Barcelona").admitida
    assert all(f.vigilable for f in admitidas) and not any(f.vigilable for f in fuera)
    monkeypatch.undo()

    catalogo.fijar_objetivo(conn, "Burgos", True)
    catalogo.apuntar_fallo(conn, "Burgos", "ERROR_ICP", "index.html", "x" * 500)
    catalogo.apuntar_fallo(conn, "Burgos", "ERROR_ICP", "index.html", None)
    burgos = catalogo.provincia(conn, "Burgos")
    assert (burgos.fallo_estado, burgos.fallo_intentos) == ("ERROR_ICP", 2)
    assert "Burgos" not in {f.nombre for f in catalogo.pendientes(conn)[0]}  # las fallidas, a mano
    # Una captura buena borra el fallo.
    catalogo.registrar_captura(conn, "Burgos", [{"codigo": "4010", "grupo": POLICIA, "texto": "HUELLAS"}])
    burgos = catalogo.provincia(conn, "Burgos")
    assert burgos.fallo_estado is None and burgos.capturada is not None and burgos.tramites == 1
    with pytest.raises(ErrorUsuario, match="no existe la provincia"):
        catalogo.fijar_objetivo(conn, "Atlántida", True)
    with pytest.raises(ErrorUsuario, match="no existe la provincia"):
        catalogo.registrar_captura(conn, "Atlántida", [])


def test_rechazo_del_crawler(conn: psycopg.Connection) -> None:
    assert catalogo.ultimo_rechazo(conn) is None
    catalogo.apuntar_rechazo(conn, "Valladolid", "challenge_f5", None)
    catalogo.apuntar_rechazo(conn, "Burgos", "limite_peticiones", "Too Many Requests")
    _, prov, tipo = catalogo.ultimo_rechazo(conn)
    assert (prov, tipo) == ("Burgos", "limite_peticiones")


def test_alta_y_codigos_validados_contra_el_catalogo(conn: psycopg.Connection) -> None:
    importar(conn, provincia("Burgos", [("4010", "HUELLAS"), ("20", "REGRESO")])
             | {"Otra": {"p": 2, "base_path": "/icpplus", "capturado": "2026-11-24T10:00:00+00:00",
                         "tramites": [{"codigo": "4058", "grupo": "TRÁMITES OFICINAS DE EXTRANJERÍA", "texto": "REG"}]}})
    with pytest.raises(ErrorUsuario, match="no está en el catálogo"):
        catalogo.alta_tramite(conn, "nuevo", "Nuevo", "policia", ["9999"])
    with pytest.raises(ErrorUsuario, match="no es del grupo"):
        catalogo.fijar_codigos(conn, "regreso", ["20", "4058"])
    with pytest.raises(ErrorUsuario, match="ya existe"):
        catalogo.alta_tramite(conn, "huellas", "Otra vez", "policia", ["4010"])
    with pytest.raises(ErrorUsuario, match="alias no válido"):
        catalogo.alta_tramite(conn, "Con Espacios", "X", "policia", ["4010"])
    with pytest.raises(ErrorUsuario, match="repetidos"):
        catalogo.fijar_codigos(conn, "huellas", ["4010", "4010"])
    catalogo.fijar_codigos(conn, "regreso", ["4010", "20"])
    assert next(f for f in catalogo.tramites(conn) if f.alias == "regreso").codigos == ("4010", "20")
    catalogo.fijar_codigos(conn, "regreso", ["20"])  # como lo deja la 0023


def test_exportar_e_importar_en_otra_base_sin_cambios(conn: psycopg.Connection) -> None:
    importar(conn, semilla())
    texto = catalogo.exportar(conn)
    previa = catalogo.importar(conn, catalogo.leer_json(texto))
    assert not previa.hay_cambios and previa.cuenta(catalogo.SIN_CAMBIOS) > 0


def test_cli(conn: psycopg.Connection, capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    fichero = str(SEMILLA / "tramites.json")
    assert cli.main(["catalogo", "importar", fichero, "--provincias", str(SEMILLA / "provincias.toml")]) == 0
    assert "vista previa: no se ha guardado nada" in capsys.readouterr().out
    assert conn.execute("SELECT count(*) FROM provincia").fetchone() == (0,)
    assert cli.main(["catalogo", "importar", fichero, "--provincias", str(SEMILLA / "provincias.toml"), "--aplicar"]) == 0
    assert cli.main(["catalogo", "provincias"]) == 0
    salida = capsys.readouterr().out
    assert "Madrid" in salida and "/icpplustiem" in salida
    assert cli.main(["tramite", "listar"]) == 0
    assert "asignacion-nie" in capsys.readouterr().out
    assert cli.main(["tramite", "ver", "huellas"]) == 0
    assert "POLICÍA-TOMA DE HUELLAS" in capsys.readouterr().out
    assert cli.main(["catalogo", "objetivo", "Burgos", "no"]) == 0
    assert cli.main(["catalogo", "exportar", str(tmp_path / "t.json")]) == 0
    assert set(json.loads((tmp_path / "t.json").read_text(encoding="utf-8"))) == set(semilla())
    assert cli.main(["tramite", "codigos", "huellas", "9999"]) == 1  # ErrorUsuario: no está en el catálogo
