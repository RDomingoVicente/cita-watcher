import dataclasses
from collections.abc import Callable
from datetime import date, time

import psycopg
import pytest

from cita_watcher import perfiles, recorrido
from cita_watcher.datos import busquedas, horarios, titulares
from cita_watcher.datos import perfiles as datos_perfiles
from cita_watcher.datos.nie import enmascarar_nie
from cita_watcher.errores import ErrorConfiguracion, ErrorUsuario
from cita_watcher.perfiles import Perfil

from .conftest import (
    CLAVE,
    PERFILES,
    EMAIL_FICTICIO,
    MOVIL_FICTICIO,
    NIE_FICTICIO,
    NOMBRE_FICTICIO,
    alta_titular,
    respuestas,
)


def test_cifrado_ida_y_vuelta(conn: psycopg.Connection) -> None:
    alta_titular(conn)
    fila = conn.execute("SELECT nie_cif, nombre_cif, nacionalidad FROM titular WHERE alias = 'tf'").fetchone()
    assert fila is not None
    nie_cif, nombre_cif, nacionalidad = fila
    assert NIE_FICTICIO.encode() not in nie_cif and b"7654321" not in nie_cif
    assert NOMBRE_FICTICIO.encode() not in nombre_cif and b"Quintanilla" not in nombre_cif
    assert nacionalidad == "MARRUECOS"
    datos = titulares.descifrar(conn, CLAVE, "tf")
    assert (datos.nie, datos.nombre, datos.nacionalidad) == (NIE_FICTICIO, NOMBRE_FICTICIO, "MARRUECOS")
    with pytest.raises(ErrorConfiguracion):
        titulares.descifrar(conn, "otra-clave-distinta-0000", "tf")


def test_nombre_sin_normalizar(conn: psycopg.Connection) -> None:
    alta_titular(conn, nombre="  ÁLVARO  de la  Peña  ")
    # Solo se quitan los espacios de los extremos.
    assert titulares.descifrar(conn, CLAVE, "tf").nombre == "ÁLVARO  de la  Peña"


def test_clave_distinta_con_titulares_existentes(conn: psycopg.Connection) -> None:
    alta_titular(conn)
    with pytest.raises(ErrorConfiguracion, match="no descifra"):
        titulares.alta_interactiva(conn, "otra-clave-distinta-0000", respuestas(), escribir=lambda _: None)
    with pytest.raises(ErrorConfiguracion):
        titulares.listar(conn, "otra-clave-distinta-0000")


def test_listar_enmascarado(conn: psycopg.Connection) -> None:
    alta_titular(conn)
    busquedas.alta(conn, "b1", "burgos-huella-tie", "tf")
    [fila] = titulares.listar(conn, CLAVE)
    assert fila.alias == "tf"
    assert fila.nie_mascara == enmascarar_nie(NIE_FICTICIO) == "Y76*****" + NIE_FICTICIO[-1]
    assert fila.nombre_mascara == "Z*** Q*** É***"
    assert fila.nombre_parcial == "Zacarías Q*** É***"  # CMS: el nombre de pila entero
    assert fila.busquedas == 1


def test_movil_email_cifrado_ida_y_vuelta(conn: psycopg.Connection) -> None:
    alta_titular(conn)
    fila = conn.execute("SELECT movil_cif, email_cif FROM titular WHERE alias = 'tf'").fetchone()
    assert fila is not None
    movil_cif, email_cif = fila
    assert MOVIL_FICTICIO.encode() not in movil_cif
    assert EMAIL_FICTICIO.encode() not in email_cif and b"ficticio" not in email_cif
    datos = titulares.descifrar(conn, CLAVE, "tf")
    assert (datos.movil, datos.email) == (MOVIL_FICTICIO, EMAIL_FICTICIO)


def test_listar_enmascara_movil_email(conn: psycopg.Connection) -> None:
    alta_titular(conn)
    [fila] = titulares.listar(conn, CLAVE)
    assert fila.movil_mascara == "******" + MOVIL_FICTICIO[-3:]
    assert fila.email_mascara == EMAIL_FICTICIO[0] + "***@" + EMAIL_FICTICIO.split("@", 1)[1]


def test_movil_no_espanol_tres_veces_no_guarda(conn: psycopg.Connection) -> None:
    with pytest.raises(ErrorUsuario, match="demasiados intentos"):
        titulares.alta_interactiva(
            conn,
            CLAVE,
            respuestas("tf", "", NIE_FICTICIO, NOMBRE_FICTICIO, "MARRUECOS", "", "", "912345678", "12345", "812345678"),
            escribir=lambda _: None,
        )
    assert conn.execute("SELECT count(*) FROM titular").fetchone() == (0,)


def test_nie_invalido_tres_veces_no_guarda_ni_repite_el_valor(conn: psycopg.Connection) -> None:
    mensajes: list[str] = []
    with pytest.raises(ErrorUsuario, match="demasiados intentos"):
        titulares.alta_interactiva(
            conn, CLAVE, respuestas("tf", "", "Y7654321A", "Y765432", "Q7654321A"), escribir=mensajes.append
        )
    assert conn.execute("SELECT count(*) FROM titular").fetchone() == (0,)
    assert not any("765432" in m for m in mensajes)


def test_alias_que_revela_el_nombre_se_vuelve_a_pedir(conn: psycopg.Connection) -> None:
    alias = titulares.alta_interactiva(
        conn,
        CLAVE,
        respuestas(
            "quintanilla", "", NIE_FICTICIO, NOMBRE_FICTICIO, "MARRUECOS", "", "", MOVIL_FICTICIO, EMAIL_FICTICIO, "",
            "tf", "si"
        ),
        escribir=lambda _: None,
    )
    assert alias == "tf"


def test_alias_con_aspecto_de_documento(conn: psycopg.Connection) -> None:
    with pytest.raises(ErrorUsuario, match="demasiados intentos"):
        titulares.alta_interactiva(conn, CLAVE, respuestas("y7654321", "x12345678", "Mal Alias"), escribir=lambda _: None)


def test_nie_duplicado(conn: psycopg.Connection) -> None:
    alta_titular(conn)
    with pytest.raises(ErrorUsuario, match="alias tf"):
        alta_titular(conn, alias="otro")


def test_cancelar_en_la_confirmacion(conn: psycopg.Connection) -> None:
    with pytest.raises(ErrorUsuario, match="cancelado"):
        titulares.alta_interactiva(
            conn,
            CLAVE,
            respuestas("tf", "", NIE_FICTICIO, NOMBRE_FICTICIO, "MARRUECOS", "", "", MOVIL_FICTICIO, EMAIL_FICTICIO, "", "no"),
            escribir=lambda _: None,
        )
    assert conn.execute("SELECT count(*) FROM titular").fetchone() == (0,)


def test_nacionalidad_con_catalogo(conn: psycopg.Connection) -> None:
    with pytest.raises(ErrorUsuario, match="demasiados intentos"):
        titulares.alta_interactiva(
            conn, CLAVE, respuestas("tf", "", NIE_FICTICIO, NOMBRE_FICTICIO, "Marruecos.", "Atlantis", "x"),
            escribir=lambda _: None,
        )
    alta_titular(conn, nacionalidad="marruecos")
    assert titulares.descifrar(conn, CLAVE, "tf").nacionalidad == "MARRUECOS"
    assert titulares.codigo_pais(conn, "MARRUECOS") == "348"
    # También por código del desplegable.
    alta_titular(conn, alias="otro", nie="X1234567L", nombre="Otra Persona", nacionalidad="212")
    assert titulares.descifrar(conn, CLAVE, "otro").nacionalidad == "COLOMBIA"


def test_listar_marca_nacionalidad_fuera_del_catalogo(conn: psycopg.Connection) -> None:
    alta_titular(conn)
    assert titulares.listar(conn, CLAVE)[0].nacionalidad_en_catalogo
    # Titular dado de alta antes de la 0002 con texto libre.
    conn.execute("UPDATE titular SET nacionalidad = 'Marruecos (texto libre)'")
    [fila] = titulares.listar(conn, CLAVE)
    assert not fila.nacionalidad_en_catalogo
    assert titulares.codigo_pais(conn, fila.nacionalidad) is None


def test_baja_confirmacion_incorrecta_no_borra(conn: psycopg.Connection) -> None:
    alta_titular(conn)
    with pytest.raises(ErrorUsuario, match="confirmación incorrecta"):
        titulares.baja(conn, "tf", respuestas("t"), escribir=lambda _: None)
    assert titulares.existe(conn, "tf")


def test_baja_borra_datos_y_conserva_consultas(conn: psycopg.Connection, oyente: Callable[[], int]) -> None:
    alta_titular(conn)
    busquedas.alta(conn, "b1", "burgos-huella-tie", "tf")
    busquedas.alta(conn, "b2", "burgos-huella-tie", "tf")
    horarios.establecer(conn, "b1", horarios.Horario((1, 2, 3, 4, 5, 6, 7), time(7), time(23), 20, 5))
    busquedas.activar(conn, "b1")
    conn.execute(
        """
        INSERT INTO consulta (busqueda_id, horario_id, inicio, fin, estado, mensaje)
        SELECT b.id, h.id, now(), now(), 'SIN_CITA', 'En este momento no hay citas disponibles'
        FROM busqueda b JOIN busqueda_horario h ON h.busqueda_id = b.id WHERE b.nombre = 'b1'
        """
    )
    oyente()  # descarta los avisos anteriores

    afectadas = titulares.baja(conn, "tf", respuestas("tf"), escribir=lambda _: None)

    assert afectadas == ["b1", "b2"]
    assert oyente() == 1
    assert conn.execute("SELECT count(*) FROM titular").fetchone() == (0,)
    assert conn.execute("SELECT nombre, activa, titular_id FROM busqueda ORDER BY nombre").fetchall() == [
        ("b1", False, None),
        ("b2", False, None),
    ]
    assert conn.execute("SELECT count(*) FROM consulta").fetchone() == (1,)
    assert conn.execute("SELECT busqueda, titular FROM v_consulta").fetchall() == [("b1", None)]
    assert conn.execute(
        "SELECT count(*) FROM busqueda_evento WHERE evento = 'titular_baja'"
    ).fetchone() == (2,)
    # Sin titular no se puede reactivar, ni aunque tenga horario.
    with pytest.raises(ErrorUsuario, match="no tiene titular"):
        busquedas.activar(conn, "b1")
    # El alias queda libre.
    alta_titular(conn)



# --- Alta compartida con el CMS (fase 2c): validar_alta + guardar, y borrar ---------------

HOY = date(2026, 12, 3)
CAMPOS = {
    "alias": "tf", "nie": NIE_FICTICIO, "nombre": NOMBRE_FICTICIO, "nacionalidad": "marruecos",
    "movil": "+34 612 345 678", "email": EMAIL_FICTICIO, "consentimiento": "2026-12-01",
}


def test_validar_alta_y_guardar(conn: psycopg.Connection, oyente: Callable[[], int]) -> None:
    datos, errores = titulares.validar_alta(conn, CLAVE, CAMPOS, HOY)
    assert errores == {} and datos is not None
    assert (datos.nacionalidad, datos.movil, datos.consentimiento) == ("MARRUECOS", MOVIL_FICTICIO, date(2026, 12, 1))
    oyente()
    assert titulares.guardar(conn, CLAVE, datos) == "tf"
    assert oyente() == 1
    guardado = titulares.descifrar(conn, CLAVE, "tf")
    assert (guardado.nie, guardado.nombre, guardado.movil) == (NIE_FICTICIO, NOMBRE_FICTICIO, MOVIL_FICTICIO)
    [fila] = titulares.listar(conn, CLAVE)
    assert fila.consentimiento == date(2026, 12, 1)
    # Guardar dos veces el mismo alias: error de usuario, no de la base.
    with pytest.raises(ErrorUsuario, match="ya existe un cliente con el alias tf"):
        titulares.guardar(conn, CLAVE, datos)


def test_validar_alta_un_error_por_campo_sin_repetir_valores(conn: psycopg.Connection) -> None:
    vacio, errores = titulares.validar_alta(conn, CLAVE, {}, HOY)
    # Vacíos valen el tipo (NIE), el año y la caducidad (0024: opcionales).
    assert vacio is None and set(errores) == set(titulares.CAMPOS_ALTA) - {"tipo_documento", "anno_nacimiento", "caducidad_tarjeta"}
    malos = {
        "alias": "Mal Alias", "tipo_documento": "dni", "nie": "Y7654321A", "nombre": " ", "nacionalidad": "Atlantis",
        "anno_nacimiento": "85", "caducidad_tarjeta": "31/02/2027",
        "movil": "912345678", "email": "sin-arroba", "consentimiento": "2026-12-04",
    }
    _, errores = titulares.validar_alta(conn, CLAVE, malos, HOY)
    assert set(errores) == set(titulares.CAMPOS_ALTA)
    assert "futura" in errores["consentimiento"]
    for valor in malos.values():
        if valor.strip():
            assert not any(valor in m for m in errores.values()), valor
    assert conn.execute("SELECT count(*) FROM titular").fetchone() == (0,)


def test_validar_alta_con_lo_que_ya_hay_en_la_base(conn: psycopg.Connection) -> None:
    alta_titular(conn)
    # Alias ocupado y NIE ya dado de alta (con su alias, que no es dato personal).
    _, errores = titulares.validar_alta(conn, CLAVE, CAMPOS, HOY)
    assert errores["alias"] == "ya existe un cliente con el alias tf"
    assert errores["nie"] == "ese NIE ya está dado de alta con el alias tf"
    # Alias que revela el nombre.
    otro = {**CAMPOS, "alias": "quintanilla", "nie": "X1234567L"}
    _, errores = titulares.validar_alta(conn, CLAVE, otro, HOY)
    assert set(errores) == {"alias"} and "parte del documento o del nombre" in errores["alias"]
    with pytest.raises(ErrorConfiguracion, match="no descifra"):
        titulares.validar_alta(conn, "otra-clave-distinta-0000", CAMPOS, HOY)


@pytest.mark.parametrize(
    ("texto", "mensaje"),
    [("", "indica la fecha"), ("03/12/2026", "AAAA-MM-DD"), ("2026-12-04", "futura"), ("1999-12-31", "no válida")],
)
def test_consentimiento_no_valido(texto: str, mensaje: str) -> None:
    with pytest.raises(ErrorUsuario, match=mensaje):
        titulares.validar_consentimiento(texto, HOY)


def test_consentimiento_en_la_cli(conn: psycopg.Connection) -> None:
    assert titulares.validar_consentimiento("", HOY, vacio_es_hoy=True) == HOY
    alta_titular(conn)  # la CLI con la fecha vacía: hoy
    assert titulares.listar(conn, CLAVE)[0].consentimiento == titulares.hoy_madrid()


def test_borrar_sin_preguntas(conn: psycopg.Connection, oyente: Callable[[], int]) -> None:
    alta_titular(conn)
    busquedas.alta(conn, "b2", "burgos-huella-tie", "tf")
    busquedas.alta(conn, "b1", "burgos-huella-tie", "tf")
    assert titulares.busquedas_de(conn, "tf") == ["b1", "b2"]
    oyente()
    assert titulares.borrar(conn, "tf", origen="cms") == ["b1", "b2"]
    assert oyente() == 1
    assert not titulares.existe(conn, "tf")
    assert conn.execute(
        "SELECT count(*) FROM busqueda_evento WHERE evento = 'titular_baja' AND origen = 'cms'"
    ).fetchone() == (2,)
    with pytest.raises(ErrorUsuario, match="no existe el titular tf"):
        titulares.borrar(conn, "tf")


# --- Búsqueda por nombre o NIE y alias propuesto (03/12/2026) ----------------------------


def test_buscar_por_nombre_nie_o_alias(conn: psycopg.Connection) -> None:
    alta_titular(conn)  # tf: Zacarías Quintanilla Ébano
    alta_titular(conn, alias="c-0001", nie="X1234567L", nombre="Eulalia Bermejo Quiñones")
    casos = {
        "quintanilla": ["tf"], "ZACARIAS ébano": ["tf"], "quiñones eulalia": ["c-0001"],
        NIE_FICTICIO.lower(): ["tf"], "x 123-4567": ["c-0001"], "c-00": ["c-0001"],
        "zacarias eulalia": [], "q": [], "12": [], "": [],
    }
    for texto, esperado in casos.items():
        assert titulares.buscar(conn, CLAVE, texto) == esperado, texto
    with pytest.raises(ErrorConfiguracion):
        titulares.buscar(conn, "otra-clave-distinta-0000", "quintanilla")


def test_siguiente_alias(conn: psycopg.Connection) -> None:
    assert titulares.siguiente_alias(conn) == "c-0001"
    alta_titular(conn, alias="c-0007")
    alta_titular(conn, alias="c-otro", nie="X1234567L", nombre="Otra Persona")
    assert titulares.siguiente_alias(conn) == "c-0008"
    assert not titulares.alias_revela_datos("c-0008")


def test_alias_vacio_en_la_cli_es_el_propuesto(conn: psycopg.Connection) -> None:
    alias = titulares.alta_interactiva(
        conn, CLAVE,
        respuestas("", "", NIE_FICTICIO, NOMBRE_FICTICIO, "MARRUECOS", "", "", MOVIL_FICTICIO, EMAIL_FICTICIO, "", "si"),
        escribir=lambda _: None,
    )
    assert alias == "c-0001"


# --- Edición (03/12/2026) -------------------------------------------------------------------

HOY_EDICION = date(2026, 12, 3)


def _con_consulta(conn: psycopg.Connection, busqueda: str) -> int:
    return conn.execute(
        """
        INSERT INTO consulta (busqueda_id, inicio, fin, estado)
        SELECT id, now(), now(), 'HAY_CITA' FROM busqueda WHERE nombre = %s RETURNING id
        """,
        (busqueda,),
    ).fetchone()[0]  # type: ignore[index]


def test_editar_todo_sin_busquedas(conn: psycopg.Connection, oyente: Callable[[], int]) -> None:
    alta_titular(conn)
    assert titulares.editables(conn, "tf").campos == titulares.CAMPOS_EDICION
    cambios, errores = titulares.validar_edicion(
        conn, CLAVE, "tf",
        {"nie": "x1234567-l", "nombre": "Otra Persona Distinta", "nacionalidad": "colombia",
         "movil": "", "email": "nuevo@ejemplo.test", "consentimiento": "2026-11-30"},
        hoy=HOY_EDICION,
    )
    assert errores == {}
    assert cambios == {"nie": "X1234567L", "nombre": "Otra Persona Distinta", "nacionalidad": "COLOMBIA",
                       "email": "nuevo@ejemplo.test", "consentimiento": date(2026, 11, 30)}
    oyente()
    assert titulares.editar(conn, CLAVE, "tf", cambios) == ["nie", "nombre", "nacionalidad", "email", "consentimiento"]
    assert oyente() == 1
    datos = titulares.descifrar(conn, CLAVE, "tf")
    assert (datos.nie, datos.nombre, datos.nacionalidad, datos.movil, datos.email) == (
        "X1234567L", "Otra Persona Distinta", "COLOMBIA", MOVIL_FICTICIO, "nuevo@ejemplo.test",
    )
    instante, campos = titulares.ultima_edicion(conn, "tf")  # type: ignore[misc]
    assert campos == ["nie", "nombre", "nacionalidad", "email", "consentimiento"]
    # El registro no lleva valores; con la baja, se borra.
    texto = str(conn.execute("SELECT * FROM titular_evento").fetchall())
    assert "X1234567L" not in texto and "Otra" not in texto and "nuevo@" not in texto
    titulares.borrar(conn, "tf")
    assert conn.execute("SELECT count(*) FROM titular_evento").fetchone() == (0,)


def test_con_busquedas_o_cita_solo_contacto(conn: psycopg.Connection) -> None:
    alta_titular(conn)
    busquedas.alta(conn, "b1", "burgos-huella-tie", "tf")
    permitidos = titulares.editables(conn, "tf")
    assert permitidos.campos == titulares.CAMPOS_SIEMPRE and "búsquedas" in permitidos.motivo
    cambios, errores = titulares.validar_edicion(
        conn, CLAVE, "tf", {"nie": "X1234567L", "nombre": "Otra Persona", "movil": "699000111"}, hoy=HOY_EDICION
    )
    assert cambios == {} and set(errores) == {"nie", "nombre"}
    assert "X1234567L" not in str(errores)
    # editar también lo comprueba (por si cambió entre validar y guardar).
    with pytest.raises(ErrorUsuario, match="búsquedas"):
        titulares.editar(conn, CLAVE, "tf", {"nie": "X1234567L"})
    assert titulares.editar(conn, CLAVE, "tf", {"movil": "699000111"}) == ["movil"]
    assert titulares.descifrar(conn, CLAVE, "tf").movil == "699000111"


def test_con_reserva_en_marcha_nada(conn: psycopg.Connection) -> None:
    alta_titular(conn)
    busquedas.alta(conn, "b1", "burgos-huella-tie", "tf")
    consulta = _con_consulta(conn, "b1")
    conn.execute("INSERT INTO sesion_reserva (consulta_id, abierta) VALUES (%s, now())", (consulta,))
    permitidos = titulares.editables(conn, "tf")
    assert permitidos.campos == () and "reserva en marcha" in permitidos.motivo
    _, errores = titulares.validar_edicion(conn, CLAVE, "tf", {"movil": "699000111"}, hoy=HOY_EDICION)
    assert set(errores) == {"movil"}
    with pytest.raises(ErrorUsuario, match="reserva en marcha"):
        titulares.editar(conn, CLAVE, "tf", {"movil": "699000111"})
    conn.execute("UPDATE sesion_reserva SET cerrada = now(), resultado = 'cancelada'")
    assert titulares.editables(conn, "tf").campos == titulares.CAMPOS_SIEMPRE


def test_validar_edicion_errores(conn: psycopg.Connection) -> None:
    alta_titular(conn)
    alta_titular(conn, alias="pedro-1", nie="X1234567L", nombre="Juan Ruiz Soto")
    casos = [
        ({}, {"general"}),
        ({"nie": NIE_FICTICIO}, {"nie"}),  # ya es de tf
        ({"nombre": "Pedro Gómez"}, {"nombre"}),  # el alias lo revelaría
        ({"nie": "Z0000000Q"}, {"nie"}),  # letra de control
        ({"nacionalidad": "ATLANTIDA"}, {"nacionalidad"}),
        ({"movil": "12345"}, {"movil"}),
        ({"email": "no-es-correo"}, {"email"}),
        ({"consentimiento": "2026-12-25"}, {"consentimiento"}),
    ]
    for campos, esperado in casos:
        cambios, errores = titulares.validar_edicion(conn, CLAVE, "pedro-1", campos, hoy=HOY_EDICION)
        assert cambios == {} and set(errores) == esperado, campos
    # Su propio NIE no es un duplicado.
    cambios, errores = titulares.validar_edicion(conn, CLAVE, "pedro-1", {"nie": "X1234567L"}, hoy=HOY_EDICION)
    assert errores == {} and cambios == {"nie": "X1234567L"}
    with pytest.raises(ErrorUsuario, match="no existe"):
        titulares.editables(conn, "no-existe")


# --- Datos para más trámites (0024, 08/12/2026) ----------------------------------------------

PASAPORTE = "AB1234567"
CAMPOS_PASAPORTE = {
    **CAMPOS, "alias": "pas-1", "tipo_documento": "pasaporte", "nie": "ab 123 4567",
    "anno_nacimiento": "1961", "caducidad_tarjeta": "19/07/2031",
}


def _perfil(campos: tuple[str, ...] = ("nie", "nombre", "nacionalidad"), documento: str = "nie") -> Perfil:
    return dataclasses.replace(perfiles.cargar_toml("burgos-huella-tie", PERFILES), campos=campos, documento=documento)


def test_pasaporte_y_datos_opcionales_cifrados(conn: psycopg.Connection) -> None:
    datos, errores = titulares.validar_alta(conn, CLAVE, CAMPOS_PASAPORTE, HOY)
    assert errores == {} and datos is not None
    titulares.guardar(conn, CLAVE, datos)
    fila = conn.execute(
        "SELECT tipo_documento, nie_cif, anno_nacimiento_cif, caducidad_tarjeta_cif FROM titular WHERE alias = 'pas-1'"
    ).fetchone()
    assert fila is not None and fila[0] == "pasaporte"
    assert PASAPORTE.encode() not in fila[1] and b"1961" not in fila[2] and b"2031" not in fila[3]
    guardado = titulares.descifrar(conn, CLAVE, "pas-1")
    assert (guardado.tipo_documento, guardado.nie, guardado.anno_nacimiento, guardado.caducidad_tarjeta) == (
        "pasaporte", PASAPORTE, 1961, date(2031, 7, 19))
    [fila_listado] = titulares.listar(conn, CLAVE)
    assert (fila_listado.tipo_documento, fila_listado.con_anno_nacimiento, fila_listado.con_caducidad_tarjeta) == (
        "pasaporte", True, True)
    assert "1961" not in repr(fila_listado) and "2031" not in repr(fila_listado)
    # Mismo número con el mismo tipo: duplicado. Un NIE de siempre sigue sin año ni caducidad.
    _, errores = titulares.validar_alta(conn, CLAVE, {**CAMPOS_PASAPORTE, "alias": "pas-2"}, HOY)
    assert errores == {"nie": "ese pasaporte ya está dado de alta con el alias pas-1"}
    alta_titular(conn)
    nie = titulares.descifrar(conn, CLAVE, "tf")
    assert (nie.tipo_documento, nie.anno_nacimiento, nie.caducidad_tarjeta) == ("nie", None, None)


def test_alta_interactiva_con_pasaporte(conn: psycopg.Connection) -> None:
    mensajes: list[str] = []
    alias = titulares.alta_interactiva(
        conn, CLAVE,
        respuestas("pas-1", "pasaporte", PASAPORTE, NOMBRE_FICTICIO, "MARRUECOS", "1961", "19/07/2031",
                   MOVIL_FICTICIO, EMAIL_FICTICIO, "", "si"),
        escribir=mensajes.append, hoy=HOY,
    )
    datos = titulares.descifrar(conn, CLAVE, alias)
    assert (datos.tipo_documento, datos.nie, datos.anno_nacimiento) == ("pasaporte", PASAPORTE, 1961)
    # La confirmación no muestra el número, el año ni la fecha.
    assert not any(PASAPORTE in m or "1961" in m or "2031" in m for m in mensajes)


def test_faltan_para_y_alta_de_busqueda(conn: psycopg.Connection) -> None:
    alta_titular(conn)
    datos, _ = titulares.validar_alta(conn, CLAVE, CAMPOS_PASAPORTE, HOY)
    titulares.guardar(conn, CLAVE, datos)  # type: ignore[arg-type]
    assert titulares.faltan_para(conn, "tf", _perfil()) == []
    con_datos = _perfil(("nie", "nombre", "anno_nacimiento", "caducidad_tarjeta"))
    assert titulares.faltan_para(conn, "tf", con_datos) == [
        "el trámite pide el año de nacimiento y el cliente no lo tiene",
        "el trámite pide la fecha de caducidad de la tarjeta y el cliente no lo tiene",
    ]
    assert titulares.faltan_para(conn, "pas-1", _perfil(("nie", "nombre", "anno_nacimiento"), "pasaporte")) == []
    assert titulares.faltan_para(conn, "pas-1", _perfil()) == [
        "el trámite se pide con NIE y el cliente está dado de alta con pasaporte"]
    # El alta de una búsqueda lo comprueba (los perfiles de hoy piden NIE).
    with pytest.raises(ErrorUsuario, match="no se puede crear la búsqueda: el trámite se pide con NIE"):
        busquedas.alta(conn, "b-pas", "burgos-huella-tie", "pas-1")
    assert conn.execute("SELECT count(*) FROM busqueda").fetchone() == (0,)
    busquedas.alta(conn, "b-nie", "burgos-huella-tie", "tf")
    with pytest.raises(ErrorUsuario, match="no existe el titular"):
        titulares.faltan_para(conn, "no-existe", _perfil())


def test_datos_entrada_no_abre_sesion_si_el_titular_no_sirve(conn: psycopg.Connection, entorno: str) -> None:
    datos, _ = titulares.validar_alta(conn, CLAVE, CAMPOS_PASAPORTE, HOY)
    titulares.guardar(conn, CLAVE, datos)  # type: ignore[arg-type]
    with pytest.raises(ErrorUsuario, match="no sirve para burgos-huella-tie: el trámite se pide con NIE"):
        recorrido.datos_entrada(conn, "pas-1", datos_perfiles.cargar(conn, "burgos-huella-tie"))
    alta_titular(conn)
    entrada = recorrido.datos_entrada(conn, "tf", datos_perfiles.cargar(conn, "burgos-huella-tie"))
    assert entrada.nie == NIE_FICTICIO


def test_editar_tipo_de_documento_y_datos_opcionales(conn: psycopg.Connection) -> None:
    alta_titular(conn)
    # Cambiar el tipo sin escribir el número: error en el número.
    cambios, errores = titulares.validar_edicion(conn, CLAVE, "tf", {"tipo_documento": "pasaporte"}, hoy=HOY_EDICION)
    assert cambios == {} and set(errores) == {"nie"} and "número" in errores["nie"]
    # El número se valida con el tipo nuevo (un pasaporte no lleva letra de control).
    cambios, errores = titulares.validar_edicion(
        conn, CLAVE, "tf", {"tipo_documento": "pasaporte", "nie": PASAPORTE, "anno_nacimiento": "1961"},
        hoy=HOY_EDICION,
    )
    assert errores == {}
    assert cambios == {"tipo_documento": "pasaporte", "nie": PASAPORTE, "anno_nacimiento": 1961}
    assert titulares.editar(conn, CLAVE, "tf", cambios) == ["tipo_documento", "nie", "anno_nacimiento"]
    datos = titulares.descifrar(conn, CLAVE, "tf")
    assert (datos.tipo_documento, datos.nie, datos.anno_nacimiento) == ("pasaporte", PASAPORTE, 1961)
    texto = str(conn.execute("SELECT * FROM titular_evento").fetchall())
    assert PASAPORTE not in texto and "1961" not in texto
    # El mismo tipo que ya tiene no es un cambio; el número se valida como pasaporte.
    cambios, errores = titulares.validar_edicion(
        conn, CLAVE, "tf", {"tipo_documento": "pasaporte", "nie": "AB12"}, hoy=HOY_EDICION)
    assert set(errores) == {"nie"}


def test_con_busquedas_se_pueden_anadir_anno_y_caducidad(conn: psycopg.Connection) -> None:
    alta_titular(conn)
    busquedas.alta(conn, "b1", "burgos-huella-tie", "tf")
    cambios, errores = titulares.validar_edicion(
        conn, CLAVE, "tf", {"anno_nacimiento": "1961", "caducidad_tarjeta": "2031-07-19", "tipo_documento": "pasaporte"},
        hoy=HOY_EDICION,
    )
    assert set(errores) == {"tipo_documento"} and "búsquedas" in errores["tipo_documento"]
    cambios, errores = titulares.validar_edicion(
        conn, CLAVE, "tf", {"anno_nacimiento": "1961", "caducidad_tarjeta": "2031-07-19"}, hoy=HOY_EDICION)
    assert errores == {}
    assert titulares.editar(conn, CLAVE, "tf", cambios) == ["anno_nacimiento", "caducidad_tarjeta"]
    datos = titulares.descifrar(conn, CLAVE, "tf")
    assert (datos.anno_nacimiento, datos.caducidad_tarjeta) == (1961, date(2031, 7, 19))
