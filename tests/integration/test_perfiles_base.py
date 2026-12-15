"""Perfiles en la base (migración 0025, fase 2f-1, plan aprobado el 14/12/2026): siembra,
versiones, verificación, búsquedas que los usan, el recorrido y la CLI. Sin ICP: la
sesión es la falsa de test_recorrido."""

from __future__ import annotations

import dataclasses
import importlib.util
from collections.abc import Iterator
from datetime import time
from pathlib import Path

import psycopg
import pytest

from cita_watcher import cli, perfiles, recorrido
from cita_watcher.datos import busquedas, horarios, parametros
from cita_watcher.datos import perfiles as datos_perfiles
from cita_watcher.errores import ErrorUsuario
from cita_watcher.icp import clasificador as cl
from cita_watcher.salida import Salida

from ..fixtures_icp import leer
from .conftest import PERFILES, RAIZ, TABLAS_DATOS, alta_titular
from .test_recorrido import SesionFalsa, resultado

HUELLAS = {"burgos-huella-tie", "badajoz-huella-tie", "madrid-huella-tie", "barcelona-huella-tie"}
TODO_EL_DIA = horarios.Horario((1, 2, 3, 4, 5, 6, 7), time(0), time(23, 59), 5, 0)


@pytest.fixture
def limpio(conn: psycopg.Connection) -> Iterator[psycopg.Connection]:
    """Los perfiles «prueba-*» que crea cada test se borran al terminar (los sembrados no
    se tocan: las búsquedas y consultas que los usan van antes)."""
    yield conn
    conn.execute(f"TRUNCATE {', '.join(TABLAS_DATOS)} RESTART IDENTITY CASCADE")
    conn.execute("DELETE FROM perfil_version WHERE perfil_id LIKE 'prueba-%'")
    conn.execute("DELETE FROM perfil WHERE id LIKE 'prueba-%'")


def _prueba(perfil_id: str, base: str = "burgos-huella-tie", **cambios: object) -> perfiles.Perfil:
    return dataclasses.replace(perfiles.cargar_toml(base, PERFILES), id=perfil_id, **cambios)  # type: ignore[arg-type]


def _sin_version(p: perfiles.Perfil) -> perfiles.Perfil:
    return dataclasses.replace(p, version_id=None, verificacion=None)


def test_la_semilla_es_igual_que_los_toml(conn: psycopg.Connection) -> None:
    ficheros = sorted(PERFILES.glob("*.toml"))
    en_base = {p.id: p for p in datos_perfiles.listar(conn)}
    assert set(en_base) == {f.stem for f in ficheros}
    for f in ficheros:
        p = en_base[f.stem]
        assert _sin_version(p) == perfiles.cargar_toml(f.stem, PERFILES), f.stem
        assert p.verificacion == ("accitar" if p.id in HUELLAS else "acentrada"), p.id
    assert conn.execute(
        "SELECT count(*), bool_and(origen = 'semilla' AND verificado IS NOT NULL) FROM perfil_version"
    ).fetchone() == (16, True)
    assert [p.id for p in datos_perfiles.listar(conn, "Madrid")] == [
        "madrid-asignacion-nie", "madrid-certificado-ue", "madrid-huella-tie", "madrid-recogida-tie", "madrid-regreso",
    ]
    assert datos_perfiles.sin_version(conn) == []


def test_alta_version_nueva_y_sin_cambios(limpio: psycopg.Connection) -> None:
    conn = limpio
    p = _prueba("prueba-uno")
    assert datos_perfiles.guardar(conn, p) == "alta"
    v1 = datos_perfiles.cargar(conn, "prueba-uno")
    assert v1.verificacion == "sin_reconocer" and _sin_version(v1) == p
    assert datos_perfiles.guardar(conn, p) == "sin_cambios"
    datos_perfiles.subir_verificacion(conn, v1.version_id, "acentrada")  # type: ignore[arg-type]
    assert datos_perfiles.guardar(conn, p) == "sin_cambios"  # conserva su verificación
    assert datos_perfiles.cargar(conn, "prueba-uno").verificacion == "acentrada"

    assert datos_perfiles.guardar(conn, dataclasses.replace(p, campos=("nie", "nombre")), origen="cms") == "version"
    v2 = datos_perfiles.cargar(conn, "prueba-uno")
    assert v2.version_id != v1.version_id and v2.campos == ("nie", "nombre") and v2.verificacion == "sin_reconocer"
    nueva, vieja = datos_perfiles.historial(conn, "prueba-uno")
    assert (nueva.id, nueva.hasta, nueva.origen) == (v2.version_id, None, "cms")
    assert (vieja.id, vieja.hasta, vieja.origen, vieja.verificacion) == (v1.version_id, nueva.desde, "cli", "acentrada")
    # Las versiones no se solapan (EXCLUDE) aunque se intente a mano.
    with pytest.raises(psycopg.errors.ExclusionViolation):
        conn.execute(
            "INSERT INTO perfil_version (perfil_id, vigencia, provincia, grupo, tramite_codigo, tramite_texto, "
            "documento, campos, origen) SELECT perfil_id, tstzrange(lower(vigencia), NULL), provincia, grupo, "
            "tramite_codigo, tramite_texto, documento, campos, origen FROM perfil_version WHERE id = %s",
            (v2.version_id,),
        )


def test_reglas_del_contenido_tambien_en_la_base(limpio: psycopg.Connection) -> None:
    datos_perfiles.guardar(limpio, _prueba("prueba-reglas"))
    for cambio in ("oficina_codigo = '4'", "documento = 'dni'", "campos = ARRAY['nie']",
                   "campos = ARRAY['nie', 'nombre', 'telefono']", "tramite_codigo = 'abc'"):
        with pytest.raises(psycopg.errors.CheckViolation):
            limpio.execute(f"UPDATE perfil_version SET {cambio} WHERE perfil_id = 'prueba-reglas'")


def test_la_verificacion_solo_sube(limpio: psycopg.Connection) -> None:
    conn = limpio
    datos_perfiles.guardar(conn, _prueba("prueba-verif"))
    vid = datos_perfiles.cargar(conn, "prueba-verif").version_id
    assert vid is not None
    assert datos_perfiles.subir_verificacion(conn, vid, "acentrada") is True
    assert datos_perfiles.subir_verificacion(conn, vid, "acentrada") is False
    assert datos_perfiles.subir_verificacion(conn, vid, "accitar") is True
    assert datos_perfiles.subir_verificacion(conn, vid, "acentrada") is False  # nunca baja
    assert datos_perfiles.cargar(conn, "prueba-verif").verificacion == "accitar"
    # A mano, sí (para volver a exigir un reconocimiento).
    datos_perfiles.fijar_verificacion(conn, "prueba-verif", "sin_reconocer")
    assert conn.execute("SELECT verificacion, verificado FROM perfil_version WHERE id = %s", (vid,)).fetchone() == (
        "sin_reconocer", None,
    )
    with pytest.raises(ErrorUsuario, match="verificación no válida"):
        datos_perfiles.fijar_verificacion(conn, "prueba-verif", "toda")


def test_perfil_inexistente_o_sin_version(limpio: psycopg.Connection) -> None:
    conn = limpio
    alta_titular(conn)
    with pytest.raises(ErrorUsuario, match="no existe el perfil no-existe"):
        busquedas.alta(conn, "b1", "no-existe", "tf")
    with pytest.raises(psycopg.errors.ForeignKeyViolation):  # ni saltándose datos/
        conn.execute("INSERT INTO busqueda (nombre, perfil) VALUES ('b2', 'no-existe')")
    # Un perfil sin versión (la 0025 los crea para búsquedas con un TOML que ya no estaba).
    conn.execute("INSERT INTO perfil (id) VALUES ('prueba-huerfano')")
    assert datos_perfiles.sin_version(conn) == ["prueba-huerfano"]
    assert "prueba-huerfano" not in {p.id for p in datos_perfiles.listar(conn)}
    with pytest.raises(ErrorUsuario, match="no tiene versión vigente"):
        datos_perfiles.cargar(conn, "prueba-huerfano")
    conn.execute("INSERT INTO busqueda (nombre, perfil, titular_id) SELECT 'b3', 'prueba-huerfano', id FROM titular")
    horarios.establecer(conn, "b3", TODO_EL_DIA)
    with pytest.raises(ErrorUsuario, match="no tiene versión vigente"):
        busquedas.activar(conn, "b3")


def test_no_se_activa_con_un_perfil_sin_reconocer(limpio: psycopg.Connection) -> None:
    conn = limpio
    alta_titular(conn)
    datos_perfiles.guardar(conn, _prueba("prueba-activar"))
    busquedas.alta(conn, "b1", "prueba-activar", "tf")  # se puede crear, pausada
    horarios.establecer(conn, "b1", TODO_EL_DIA)
    with pytest.raises(ErrorUsuario, match="sin reconocer"):
        busquedas.activar(conn, "b1")
    r = busquedas.activar(conn, alias="tf")  # con --titular se salta con su motivo
    assert r.saltadas == [("b1", "su perfil prueba-activar está sin reconocer (pide su reconocimiento en el CMS o con perfil reconocer)")]
    datos_perfiles.subir_verificacion(conn, datos_perfiles.cargar(conn, "prueba-activar").version_id, "acentrada")  # type: ignore[arg-type]
    assert busquedas.activar(conn, "b1").cambiadas == ["b1"]


class Banco:
    """Una búsqueda activa con un perfil «prueba-*» verificado hasta acEntrada."""

    def __init__(self, conn: psycopg.Connection, resultados: list) -> None:
        alta_titular(conn)
        datos_perfiles.guardar(conn, _prueba("prueba-recorrido"))
        self.version(conn)
        busquedas.alta(conn, "b1", "prueba-recorrido", "tf")
        horarios.establecer(conn, "b1", TODO_EL_DIA)
        busquedas.activar(conn, "b1")
        self.conn = conn
        [self.objetivo] = recorrido.objetivos(conn)
        self.estado = recorrido.EstadoBusqueda()
        self.params = parametros.cargar(conn)
        self.sesion = SesionFalsa(resultados)
        self.perfiles: list[perfiles.Perfil] = []

    @staticmethod
    def version(conn: psycopg.Connection, nivel: str = "acentrada") -> int:
        vid = datos_perfiles.cargar(conn, "prueba-recorrido").version_id
        assert vid is not None
        datos_perfiles.subir_verificacion(conn, vid, nivel)
        return vid

    def crear(self, perfil: perfiles.Perfil, datos: object) -> SesionFalsa:
        self.perfiles.append(perfil)
        self.sesion.datos = datos  # type: ignore[assignment]
        return self.sesion

    def consulta(self, origen: str = "vigilar") -> recorrido.Consulta:
        self.conn.execute("DELETE FROM icp_recorrido")  # el suelo global no es lo que se prueba
        return recorrido.ejecutar(
            self.conn, self.objetivo, self.estado, self.params, origen=origen,
            comprobar=lambda asn: Salida("83.58.51.9", asn), crear_sesion=self.crear,
        )

    def versiones(self) -> list[int | None]:
        return [v for (v,) in self.conn.execute("SELECT perfil_version_id FROM consulta ORDER BY id")]


def test_la_version_nueva_llega_en_la_siguiente_sesion(limpio: psycopg.Connection) -> None:
    b = Banco(limpio, [resultado(cl.SIN_CITA), resultado(cl.SIN_CITA, detalle={"repetible": False}),
                       resultado(cl.SIN_CITA)])
    v1 = b.version(limpio)
    b.consulta()
    # Cambio de perfil con la sesión abierta: la consulta siguiente sigue con la versión 1.
    datos_perfiles.guardar(limpio, _prueba("prueba-recorrido", tramite=perfiles.Opcion("4010", "OTRO TEXTO")))
    v2 = b.version(limpio)
    b.consulta()  # misma sesión; se cierra (sin «Aceptar»)
    b.consulta()  # sesión nueva: versión 2
    assert b.versiones() == [v1, v1, v2]
    assert [p.version_id for p in b.perfiles] == [v1, v2]
    assert b.perfiles[1].tramite.texto == "OTRO TEXTO"


def test_llegar_a_accitar_verifica_el_perfil(limpio: psycopg.Connection) -> None:
    b = Banco(limpio, [resultado(cl.SIN_CITA)])
    assert datos_perfiles.cargar(limpio, "prueba-recorrido").verificacion == "acentrada"
    assert b.consulta().estado == cl.SIN_CITA
    p = datos_perfiles.cargar(limpio, "prueba-recorrido")
    assert p.verificacion == "accitar"
    assert b.versiones() == [p.version_id]


def test_vigilar_no_usa_un_perfil_sin_reconocer_y_probar_si(limpio: psycopg.Connection) -> None:
    b = Banco(limpio, [resultado(cl.SIN_CITA)])
    datos_perfiles.fijar_verificacion(limpio, "prueba-recorrido", "sin_reconocer")
    with pytest.raises(ErrorUsuario, match="sin reconocer"):
        b.consulta()
    assert b.perfiles == [] and b.versiones() == []  # no se abre sesión ni se gasta turno
    assert limpio.execute("SELECT count(*) FROM icp_recorrido").fetchone() == (0,)
    assert b.consulta(origen="probar").estado == cl.SIN_CITA
    assert datos_perfiles.cargar(limpio, "prueba-recorrido").verificacion == "accitar"


def test_cli_de_perfiles(limpio: psycopg.Connection, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    fichero = tmp_path / "prueba-cli.toml"
    fichero.write_text(
        (PERFILES / "madrid-regreso.toml").read_text(encoding="utf-8").replace(
            'id = "madrid-regreso"', 'id = "prueba-cli"'),
        encoding="utf-8",
    )
    assert cli.main(["perfil", "importar", str(fichero)]) == 0
    assert "dado de alta, sin reconocer" in capsys.readouterr().out
    assert cli.main(["perfil", "importar", str(fichero)]) == 0
    assert "igual que la versión vigente" in capsys.readouterr().out
    assert cli.main(["perfil", "listar", "--provincia", "Madrid"]) == 0
    salida = capsys.readouterr().out
    assert "prueba-cli" in salida and "sin_reconocer" in salida and "burgos" not in salida
    assert cli.main(["perfil", "verificacion", "prueba-cli", "acentrada"]) == 0
    capsys.readouterr()
    assert cli.main(["perfil", "ver", "prueba-cli"]) == 0
    salida = capsys.readouterr().out
    assert "20 · AUTORIZACIÓN DE REGRESO" in salida and "acentrada" in salida
    assert cli.main(["perfil", "ver", "no-existe"]) == 1
    assert "no existe el perfil" in capsys.readouterr().err


def _crawler():
    spec = importlib.util.spec_from_file_location("catalogo_tramites", RAIZ / "herramientas" / "catalogo_tramites.py")
    assert spec and spec.loader
    modulo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modulo)
    return modulo


def test_reconocer_marca_los_perfiles_que_coinciden(limpio: psycopg.Connection) -> None:
    """catalogo.sh reconocer (sin ICP): el formulario de acEntrada frente a los perfiles de
    esa provincia y ese código. El que coincide sube a acentrada; el que no, no cambia."""
    conn = limpio
    crawler = _crawler()
    datos_perfiles.guardar(conn, _prueba("prueba-recogida", base="burgos-recogida-tie"))
    datos_perfiles.guardar(conn, _prueba("prueba-recogida-mal", base="burgos-recogida-tie",
                                         campos=("nie", "nombre", "nacionalidad")))
    resultado_ = dict(crawler.conciliar_perfiles(conn, "Burgos", "4036", leer("acEntrada_sin_nacionalidad")))
    assert resultado_ == {
        "burgos-recogida-tie": [],
        "prueba-recogida": [],
        "prueba-recogida-mal": ["el perfil lleva nacionalidad y la página no lo pide"],
    }
    assert datos_perfiles.cargar(conn, "prueba-recogida").verificacion == "acentrada"
    assert datos_perfiles.cargar(conn, "prueba-recogida-mal").verificacion == "sin_reconocer"
    assert datos_perfiles.cargar(conn, "burgos-recogida-tie").verificacion == "acentrada"
    assert crawler.conciliar_perfiles(conn, "Burgos", "9999", leer("acEntrada")) == []
