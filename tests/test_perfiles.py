import dataclasses
from pathlib import Path
from typing import Any

import pytest

from cita_watcher import perfiles
from cita_watcher.errores import ErrorUsuario
from cita_watcher.icp import urls
from cita_watcher.icp.pagina import analizar

from .fixtures_icp import leer

RAIZ = Path(__file__).resolve().parents[1]
PERFILES = RAIZ / "perfiles"


def base() -> dict[str, Any]:
    return {
        "id": "p",
        "provincia": "Burgos",
        "grupo_tramite": "policia",
        "documento": "nie",
        "campos": ["nie", "nombre", "nacionalidad"],
        "oficina": {"codigo": "99", "texto": "Cualquier oficina"},
        "tramite": {"codigo": "4010", "texto": "T"},
    }


def test_perfil_existente() -> None:
    p = perfiles.cargar_toml("burgos-huella-tie", PERFILES)
    assert (p.provincia, p.grupo_tramite, p.etiqueta_grupo) == ("Burgos", "policia", "TRÁMITES POLICÍA NACIONAL")
    assert p.oficina == perfiles.Opcion("99", "Cualquier oficina")
    assert p.tramite.codigo == "4010"


def test_perfil_inexistente(tmp_path: Path) -> None:
    with pytest.raises(ErrorUsuario, match="no existe el perfil"):
        perfiles.cargar_toml("no-existe", PERFILES)
    with pytest.raises(ErrorUsuario, match="no válido"):
        perfiles.cargar_toml("../etc/passwd", PERFILES)
    (tmp_path / "otro.toml").write_text('id = "distinto"\n', encoding="utf-8")
    with pytest.raises(ErrorUsuario, match="declara id"):
        perfiles.cargar_toml("otro", tmp_path)


@pytest.mark.parametrize(
    ("cambio", "error"),
    [
        ({"grupo_tramite": "otro"}, "grupo_tramite"),
        ({"documento": "dni"}, "documento"),
        ({"campos": ["nie"]}, "campos"),
        ({"campos": ["nie", "nombre", "telefono"]}, "campos"),
        ({"oficina": "Cualquier oficina"}, "tabla con codigo"),
        ({"tramite": {"codigo": "abc", "texto": "T"}}, "numérico"),
        ({"tramite": {"codigo": "4010"}}, "texto"),
        ({"provincia": ""}, "provincia"),
        ({"oficina": {"codigo": "4", "texto": "CNP COMISARIA BURGOS, Avenida Castilla y León, 3, BURGOS"}},
         "no soportado"),
        ({"oficina": {"codigo": "99", "texto": "Otra"}}, "no soportado"),
    ],
)
def test_perfil_invalido(cambio: dict[str, Any], error: str) -> None:
    with pytest.raises(ErrorUsuario, match=error):
        perfiles.validar({**base(), **cambio}, "p.toml")


def test_perfil_coincide_con_el_html_real() -> None:
    """Códigos y textos del perfil de Burgos frente a las fixtures de index y citar."""
    p = perfiles.cargar_toml("burgos-huella-tie", PERFILES)
    index = analizar(leer("index.html"))
    [provincia] = [o for o in index.desplegables["form"] if o.texto == p.provincia]
    assert provincia.valor.startswith(urls.PREFIJO + "citar?")

    citar = analizar(leer("citar"))
    assert citar.valor("prov_selecc") == p.provincia
    assert perfiles.Opcion("99", "Cualquier oficina") in [
        perfiles.Opcion(o.valor, o.texto) for o in citar.desplegables["sede"]
    ]
    [grupo] = [id_ for id_, texto in citar.etiquetas.items() if texto == p.etiqueta_grupo]
    assert grupo == "tramiteGrupo[1]"
    opciones = {o.valor: o.texto for o in citar.desplegables[grupo]}
    assert opciones[p.tramite.codigo] == p.tramite.texto


@pytest.mark.parametrize("perfil_id", ["burgos-huella-tie", "burgos-recogida-tie", "burgos-certificado-ue",
                                       "burgos-asignacion-nie", "burgos-regreso"])
def test_tramites_de_burgos_en_su_citar(perfil_id: str) -> None:
    """Los cinco trámites de Burgos (2e-2): código y texto como en el desplegable real."""
    p = perfiles.cargar_toml(perfil_id, PERFILES)
    citar = analizar(leer("citar"))
    opciones = {o.valor: o.texto for o in citar.desplegables["tramiteGrupo[1]"]}
    assert opciones[p.tramite.codigo] == p.tramite.texto


def test_perfil_de_madrid_coincide_con_su_citar_real() -> None:
    """madrid-huella-tie frente al index y al citar reales de Madrid (10/12/2026)."""
    p = perfiles.cargar_toml("madrid-huella-tie", PERFILES)
    index = analizar(leer("index.html"))
    [provincia] = [o for o in index.desplegables["form"] if o.texto == p.provincia]
    assert provincia.valor.startswith("/icpplustiem/citar?")
    citar = analizar(leer("citar_madrid"))
    assert citar.valor("prov_selecc") == p.provincia
    sede = [perfiles.Opcion(o.valor, o.texto) for o in citar.desplegables["sede"]]
    assert sede[0] == p.oficina == perfiles.Opcion("99", "Cualquier oficina")
    assert len(sede) == 48  # «Cualquier oficina» y 47 oficinas
    [grupo] = [id_ for id_, texto in citar.etiquetas.items() if texto == p.etiqueta_grupo]
    assert grupo == "tramiteGrupo[1]"
    opciones = {o.valor: o.texto for o in citar.desplegables[grupo]}
    assert opciones[p.tramite.codigo] == p.tramite.texto


def test_perfil_de_barcelona_coincide_con_su_citar_real() -> None:
    p = perfiles.cargar_toml("barcelona-huella-tie", PERFILES)
    index = analizar(leer("index.html"))
    [provincia] = [o for o in index.desplegables["form"] if o.texto == p.provincia]
    assert provincia.valor.startswith("/icpplustieb/citar?")
    citar = analizar(leer("citar_barcelona"))
    assert citar.valor("prov_selecc") == p.provincia
    sede = [perfiles.Opcion(o.valor, o.texto) for o in citar.desplegables["sede"]]
    assert sede[0] == p.oficina == perfiles.Opcion("99", "Cualquier oficina")
    assert len(sede) == 30  # «Cualquier oficina» y 29 oficinas
    [grupo] = [id_ for id_, texto in citar.etiquetas.items() if texto == p.etiqueta_grupo]
    assert grupo == "tramiteGrupo[1]"
    opciones = {o.valor: o.texto for o in citar.desplegables[grupo]}
    assert opciones[p.tramite.codigo] == p.tramite.texto


@pytest.mark.parametrize("provincia", ["madrid", "barcelona"])
@pytest.mark.parametrize("alias", ["recogida-tie", "asignacion-nie", "certificado-ue", "regreso"])
def test_tramites_de_madrid_y_barcelona_en_su_citar(provincia: str, alias: str) -> None:
    """Los otros cuatro trámites de Madrid y Barcelona (14/12/2026): código y texto como en
    su citar real; documento y campos, los de Burgos (acEntrada visto con `reconocer` el
    14/12/2026), salvo el regreso de Barcelona, que no pide año ni caducidad."""
    p = perfiles.cargar_toml(f"{provincia}-{alias}", PERFILES)
    burgos = perfiles.cargar_toml(f"burgos-{alias}", PERFILES)
    assert p.provincia == provincia.capitalize()
    assert p.oficina == perfiles.Opcion("99", "Cualquier oficina")
    citar = analizar(leer(f"citar_{provincia}"))
    assert citar.valor("prov_selecc") == p.provincia
    [grupo] = [id_ for id_, texto in citar.etiquetas.items() if texto == p.etiqueta_grupo]
    opciones = {o.valor: o.texto for o in citar.desplegables[grupo]}
    assert opciones[p.tramite.codigo] == p.tramite.texto
    assert p.tramite.codigo == burgos.tramite.codigo
    campos = ("nie", "nombre") if p.id == "barcelona-regreso" else burgos.campos
    assert (p.grupo_tramite, p.documento, p.campos) == (burgos.grupo_tramite, burgos.documento, campos)


def test_perfiles_con_pasaporte_y_datos_nuevos() -> None:
    asignacion = perfiles.cargar_toml("burgos-asignacion-nie", PERFILES)
    assert asignacion.documento == "pasaporte" and "anno_nacimiento" in asignacion.campos
    regreso = perfiles.cargar_toml("burgos-regreso", PERFILES)
    assert regreso.documento == "nie" and {"anno_nacimiento", "caducidad_tarjeta"} <= set(regreso.campos)
    assert "nacionalidad" not in regreso.campos


def test_todos_los_toml_son_validos() -> None:
    """Semilla de la 0025: test_perfiles_base.py comprueba que la base lleva lo mismo."""
    ficheros = sorted(PERFILES.glob("*.toml"))
    assert len(ficheros) == 16
    for fichero in ficheros:
        assert perfiles.leer_toml(fichero).id == fichero.stem


def test_leer_toml_rechaza_lo_que_no_vale(tmp_path: Path) -> None:
    (tmp_path / "roto.toml").write_text("id = 'roto'\n", encoding="utf-8")
    (tmp_path / "latin1.toml").write_bytes("id = 'latin1'\n# trámite\n".encode("latin-1"))
    (tmp_path / "sintaxis.toml").write_text("id = \n", encoding="utf-8")
    with pytest.raises(ErrorUsuario, match="grupo_tramite"):
        perfiles.leer_toml(tmp_path / "roto.toml")
    with pytest.raises(ErrorUsuario, match="no se puede leer"):
        perfiles.leer_toml(tmp_path / "latin1.toml")
    with pytest.raises(ErrorUsuario, match="TOML inválido"):
        perfiles.leer_toml(tmp_path / "sintaxis.toml")
    with pytest.raises(ErrorUsuario, match="no se puede leer"):
        perfiles.leer_toml(tmp_path / "no-existe.toml")
    (tmp_path / "malo.toml").write_text(
        (PERFILES / "burgos-huella-tie.toml").read_text(encoding="utf-8").replace(
            'id = "burgos-huella-tie"', 'id = "Con Mayúsculas"'), encoding="utf-8")
    with pytest.raises(ErrorUsuario, match="id de perfil no válido"):
        perfiles.leer_toml(tmp_path / "malo.toml")


# Cada perfil de Burgos frente al acEntrada real de su trámite (reconocimiento del 08/12/2026).
ACENTRADA_DE_BURGOS = {
    "burgos-huella-tie": "acEntrada",
    "burgos-recogida-tie": "acEntrada_sin_nacionalidad",
    "burgos-certificado-ue": "acEntrada_nie_dni_pasaporte",
    "burgos-asignacion-nie": "acEntrada_asignacion_nie",
    "burgos-regreso": "acEntrada_regreso",
}


@pytest.mark.parametrize(("perfil_id", "pagina"), ACENTRADA_DE_BURGOS.items())
def test_acentrada_coincide_con_su_perfil(perfil_id: str, pagina: str) -> None:
    assert perfiles.diferencias_acentrada(perfiles.cargar_toml(perfil_id, PERFILES), leer(pagina)) == []


def test_acentrada_que_no_coincide() -> None:
    """El caso del regreso de Barcelona (14/12/2026): un perfil con año y caducidad frente a
    un formulario que solo pide documento y nombre (la forma de la 04c)."""
    regreso = perfiles.cargar_toml("burgos-regreso", PERFILES)
    diferencias = perfiles.diferencias_acentrada(regreso, leer("acEntrada_nie_dni_pasaporte"))
    assert diferencias == ["el perfil lleva anno_nacimiento, caducidad_tarjeta y la página no lo pide"]
    # Al revés: la página pide la nacionalidad y el perfil no la lleva.
    recogida = perfiles.cargar_toml("burgos-recogida-tie", PERFILES)
    assert perfiles.diferencias_acentrada(recogida, leer("acEntrada")) == [
        "la página pide nacionalidad y el perfil no"
    ]
    # Documento: la recogida de TIE solo ofrece N.I.E.; con pasaporte no vale.
    con_pasaporte = dataclasses.replace(recogida, documento="pasaporte")
    assert perfiles.diferencias_acentrada(con_pasaporte, leer("acEntrada_sin_nacionalidad")) == [
        "la página no ofrece pasaporte (ofrece: nie)"
    ]
    # Una página que no es acEntrada.
    assert "¿es acEntrada?" in perfiles.diferencias_acentrada(recogida, leer("citar"))[0]
