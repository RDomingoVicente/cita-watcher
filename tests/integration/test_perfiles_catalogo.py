"""Perfiles desde el catálogo (fase 2f-2, plan aprobado el 14/12/2026): plantilla de cada
trámite (migración 0026), candidatos por provincia, alta suelta y en lote (todo o nada) y
edición con versión nueva. Sin ICP."""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Iterator

import psycopg
import pytest

from cita_watcher.datos import catalogo
from cita_watcher.datos import perfiles as datos_perfiles
from cita_watcher.errores import ErrorUsuario

POLICIA = "TRÁMITES POLICÍA NACIONAL"
HUELLAS = "POLICÍA-TOMA DE HUELLAS (EXPEDICIÓN DE TARJETA) INICIAL, RENOVACIÓN, DUPLICADO Y LEY 14/2013"
REGRESO = "POLICIA-AUTORIZACIÓN DE REGRESO"


def _provincia(nombre: str, p: int, tramites: list[tuple[str, str]], base_path: str = "/icpplus") -> dict:
    return {nombre: {"p": p, "base_path": base_path, "capturado": "2026-12-01T10:00:00+00:00", "fuente": "icp",
                     "tramites": [{"codigo": c, "grupo": POLICIA, "texto": t} for c, t in tramites]}}


# «Prueba …»: los ids que salen empiezan por «prueba-» (los borra el fixture).
CATALOGO = (
    _provincia("Prueba Ávila", 91, [("4010", HUELLAS), ("20", REGRESO)])
    | _provincia("Prueba Lugo", 92, [("4010", HUELLAS)])
    | _provincia("Prueba Soria", 93, [("4036", "POLICIA - RECOGIDA DE TARJETA DE IDENTIDAD DE EXTRANJERO (TIE)")])
    | _provincia("Prueba Canarias", 94, [("4010", HUELLAS)], base_path="/icpco")
)


@pytest.fixture
def con_catalogo(conn: psycopg.Connection) -> Iterator[psycopg.Connection]:
    catalogo.importar(conn, catalogo.leer_json(json.dumps(CATALOGO)), aplicar=True)
    yield conn
    conn.execute("DELETE FROM perfil_version WHERE perfil_id LIKE 'prueba-%'")
    conn.execute("DELETE FROM perfil WHERE id LIKE 'prueba-%'")
    conn.execute("UPDATE tramite SET documento = 'nie', campos = ARRAY['nie', 'nombre', 'nacionalidad'] "
                 "WHERE alias = 'huellas'")


def test_plantillas_sembradas(conn: psycopg.Connection) -> None:
    """0026: lo verificado en Burgos, igual que sus perfiles."""
    for alias, perfil in (("huellas", "burgos-huella-tie"), ("recogida-tie", "burgos-recogida-tie"),
                          ("asignacion-nie", "burgos-asignacion-nie"), ("certificado-ue", "burgos-certificado-ue"),
                          ("regreso", "burgos-regreso")):
        p = datos_perfiles.cargar(conn, perfil)
        assert catalogo.plantilla(conn, alias) == catalogo.Plantilla(p.documento, p.campos), alias
    with pytest.raises(ErrorUsuario, match="no existe el trámite"):
        catalogo.plantilla(conn, "no-existe")


def test_plantilla_de_un_tramite_nuevo_y_sus_reglas(con_catalogo: psycopg.Connection) -> None:
    conn = con_catalogo
    catalogo.alta_tramite(conn, "prueba-tramite", "Prueba", "policia", ["4010"])
    try:
        assert catalogo.plantilla(conn, "prueba-tramite") == catalogo.Plantilla("nie", ("nie", "nombre"))
        catalogo.fijar_plantilla(conn, "prueba-tramite", "pasaporte", ["caducidad_tarjeta", "nombre", "nie"])
        assert catalogo.plantilla(conn, "prueba-tramite") == catalogo.Plantilla(
            "pasaporte", ("nie", "nombre", "caducidad_tarjeta"))  # en el orden de siempre
        for documento, campos, mensaje in (
            ("dni", ["nie", "nombre"], "documento no admitido"),
            ("nie", ["nie"], "nie y nombre"),
            ("nie", ["nie", "nombre", "otro"], "campos no válidos"),
            ("nie", ["nie", "nombre", "nombre"], "campos no válidos"),
        ):
            with pytest.raises(ErrorUsuario, match=mensaje):
                catalogo.fijar_plantilla(conn, "prueba-tramite", documento, campos)
        with pytest.raises(ErrorUsuario, match="no existe el trámite"):
            catalogo.fijar_plantilla(conn, "no-existe", "nie", ["nie", "nombre"])
        # El CHECK de la tabla, por si alguien escribe sin pasar por datos.
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute("UPDATE tramite SET campos = ARRAY['nombre'] WHERE alias = 'prueba-tramite'")
    finally:
        conn.execute("DELETE FROM tramite WHERE alias = 'prueba-tramite'")


def test_id_para() -> None:
    assert datos_perfiles.id_para("Ávila", "huellas") == "avila-huellas"
    assert datos_perfiles.id_para("A Coruña", "recogida-tie") == "a-coruna-recogida-tie"
    assert datos_perfiles.id_para("Santa Cruz de Tenerife", "asignacion-nie") == "santa-cruz-de-tenerife-asignacion-nie"
    assert datos_perfiles.id_para("Alacant/Alicante", "regreso") == "alacant-alicante-regreso"
    assert len(datos_perfiles.id_para("x" * 80, "huellas")) == 64


def test_candidatos(con_catalogo: psycopg.Connection) -> None:
    conn = con_catalogo
    por_provincia = {c.provincia: c for c in datos_perfiles.candidatos(conn, "huellas")}
    avila = por_provincia["Prueba Ávila"]
    assert (avila.id, avila.estado, avila.resuelto.codigo, avila.resuelto.texto) == (  # type: ignore[union-attr]
        "prueba-avila-huellas", datos_perfiles.CREAR, "4010", HUELLAS)
    assert por_provincia["Prueba Soria"].estado == datos_perfiles.NO_LO_TIENE
    assert por_provincia["Prueba Canarias"].estado == datos_perfiles.NO_VIGILABLE
    with pytest.raises(ErrorUsuario, match="no existe el trámite"):
        datos_perfiles.candidatos(conn, "no-existe")


def test_alta_desde_el_catalogo(con_catalogo: psycopg.Connection) -> None:
    conn = con_catalogo
    p = datos_perfiles.desde_catalogo(conn, "Prueba Ávila", "regreso")
    assert (p.id, p.provincia, p.grupo_tramite, p.tramite.codigo, p.tramite.texto, p.documento, p.campos) == (
        "prueba-avila-regreso", "Prueba Ávila", "policia", "20", REGRESO, "nie",
        ("nie", "nombre", "anno_nacimiento", "caducidad_tarjeta"))
    assert datos_perfiles.guardar(conn, p, origen="cms", solo_alta=True) == "alta"
    guardado = datos_perfiles.cargar(conn, "prueba-avila-regreso")
    assert guardado.verificacion == "sin_reconocer"
    assert conn.execute("SELECT origen FROM perfil_version WHERE id = %s", (guardado.version_id,)).fetchone() == ("cms",)
    # Ya tiene perfil: no se crea otro, ni con el mismo id.
    c = next(c for c in datos_perfiles.candidatos(conn, "regreso") if c.provincia == "Prueba Ávila")
    assert (c.estado, c.existentes) == (datos_perfiles.YA_TIENE, ("prueba-avila-regreso",))
    with pytest.raises(ErrorUsuario, match="ya tiene perfil"):
        datos_perfiles.desde_catalogo(conn, "Prueba Ávila", "regreso")
    with pytest.raises(ErrorUsuario, match="ya existe el perfil"):
        datos_perfiles.guardar(conn, p, solo_alta=True)
    for provincia, mensaje in (("Prueba Soria", "no tiene el trámite"), ("Prueba Canarias", "no se puede vigilar"),
                               ("Melilla", "no está en el catálogo")):
        with pytest.raises(ErrorUsuario, match=mensaje):
            datos_perfiles.desde_catalogo(conn, provincia, "huellas")


def test_id_ocupado_por_otro_perfil(con_catalogo: psycopg.Connection) -> None:
    """Un perfil con el id que tocaría pero de otro trámite: no se pisa."""
    conn = con_catalogo
    otro = datos_perfiles.desde_catalogo(conn, "Prueba Ávila", "regreso")
    datos_perfiles.guardar(conn, dataclasses.replace(otro, id="prueba-lugo-huellas"))
    c = next(c for c in datos_perfiles.candidatos(conn, "huellas") if c.provincia == "Prueba Lugo")
    assert c.estado == datos_perfiles.ID_OCUPADO


def test_alta_en_lote_todo_o_nada(con_catalogo: psycopg.Connection, oyente) -> None:  # type: ignore[no-untyped-def]
    conn = con_catalogo
    with pytest.raises(ErrorUsuario, match="no se puede vigilar"):
        datos_perfiles.alta_lote(conn, "huellas", ["Prueba Ávila", "Prueba Canarias"], origen="cms")
    assert conn.execute("SELECT count(*) FROM perfil WHERE id LIKE 'prueba-%'").fetchone() == (0,)
    oyente()
    assert datos_perfiles.alta_lote(conn, "huellas", ["Prueba Lugo", "Prueba Ávila"], origen="cms") == [
        "prueba-lugo-huellas", "prueba-avila-huellas"]
    assert oyente() >= 1  # vigilar se entera
    assert {p.id: p.verificacion for p in datos_perfiles.listar(conn) if p.id.startswith("prueba-")} == {
        "prueba-avila-huellas": "sin_reconocer", "prueba-lugo-huellas": "sin_reconocer"}
    # La plantilla cambiada solo vale para los que se creen después.
    catalogo.fijar_plantilla(conn, "huellas", "nie", ["nie", "nombre"])
    assert datos_perfiles.cargar(conn, "prueba-lugo-huellas").campos == ("nie", "nombre", "nacionalidad")
    for provincias, mensaje in (([], "al menos una"), (["Prueba Lugo", "Prueba Lugo"], "repetidas"),
                                (["Prueba Lugo"], "ya tiene perfil")):
        with pytest.raises(ErrorUsuario, match=mensaje):
            datos_perfiles.alta_lote(conn, "huellas", provincias)


def test_editar_abre_version_nueva(con_catalogo: psycopg.Connection) -> None:
    conn = con_catalogo
    datos_perfiles.alta_lote(conn, "regreso", ["Prueba Ávila"])
    v1 = datos_perfiles.cargar(conn, "prueba-avila-regreso")
    datos_perfiles.subir_verificacion(conn, v1.version_id, "acentrada")  # type: ignore[arg-type]
    # Lo mismo: sin cambios y conserva la verificación.
    assert datos_perfiles.editar(conn, "prueba-avila-regreso", "nie", list(v1.campos)) == "sin_cambios"
    assert datos_perfiles.cargar(conn, "prueba-avila-regreso").verificacion == "acentrada"
    # Como el regreso de Barcelona: solo nie y nombre.
    assert datos_perfiles.editar(conn, "prueba-avila-regreso", "nie", ["nombre", "nie"], origen="cms") == "version"
    v2 = datos_perfiles.cargar(conn, "prueba-avila-regreso")
    assert (v2.campos, v2.verificacion) == (("nie", "nombre"), "sin_reconocer")
    assert [v.id for v in datos_perfiles.historial(conn, "prueba-avila-regreso")] == [v2.version_id, v1.version_id]
    with pytest.raises(ErrorUsuario, match="nie y nombre"):
        datos_perfiles.editar(conn, "prueba-avila-regreso", "nie", ["nie"])


def test_editar_con_el_texto_del_catalogo(con_catalogo: psycopg.Connection) -> None:
    conn = con_catalogo
    datos_perfiles.alta_lote(conn, "huellas", ["Prueba Lugo"])
    nuevo_texto = HUELLAS + " (NUEVO)"
    catalogo.importar(conn, catalogo.leer_json(json.dumps(
        {"Prueba Lugo": {**CATALOGO["Prueba Lugo"], "capturado": "2026-12-10T10:00:00+00:00",
                         "tramites": [{"codigo": "4010", "grupo": POLICIA, "texto": nuevo_texto}]}})), aplicar=True)
    assert datos_perfiles.editar(conn, "prueba-lugo-huellas", "nie", ["nie", "nombre", "nacionalidad"]) == "sin_cambios"
    assert datos_perfiles.editar(conn, "prueba-lugo-huellas", "nie", ["nie", "nombre", "nacionalidad"],
                                 texto_del_catalogo=True) == "version"
    assert datos_perfiles.cargar(conn, "prueba-lugo-huellas").tramite.texto == nuevo_texto
    # El código ya no está: no hay texto que tomar.
    catalogo.importar(conn, catalogo.leer_json(json.dumps(
        {"Prueba Lugo": {**CATALOGO["Prueba Lugo"], "capturado": "2026-12-11T10:00:00+00:00",
                         "tramites": [{"codigo": "4036", "grupo": POLICIA, "texto": "OTRO"}]}})), aplicar=True)
    with pytest.raises(ErrorUsuario, match="no está en el catálogo actual"):
        datos_perfiles.editar(conn, "prueba-lugo-huellas", "nie", ["nie", "nombre"], texto_del_catalogo=True)


def test_busquedas_de_un_perfil(conn: psycopg.Connection) -> None:
    assert datos_perfiles.busquedas_de(conn, "burgos-huella-tie") == []
