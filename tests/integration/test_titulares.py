from collections.abc import Callable
from datetime import time

import psycopg
import pytest

from cita_watcher.datos import busquedas, horarios, titulares
from cita_watcher.datos.nie import enmascarar_nie
from cita_watcher.errores import ErrorConfiguracion, ErrorUsuario

from .conftest import (
    CLAVE,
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
            respuestas("tf", NIE_FICTICIO, NOMBRE_FICTICIO, "MARRUECOS", "912345678", "12345", "812345678"),
            escribir=lambda _: None,
        )
    assert conn.execute("SELECT count(*) FROM titular").fetchone() == (0,)


def test_nie_invalido_tres_veces_no_guarda_ni_repite_el_valor(conn: psycopg.Connection) -> None:
    mensajes: list[str] = []
    with pytest.raises(ErrorUsuario, match="demasiados intentos"):
        titulares.alta_interactiva(
            conn, CLAVE, respuestas("tf", "Y7654321A", "Y765432", "Q7654321A"), escribir=mensajes.append
        )
    assert conn.execute("SELECT count(*) FROM titular").fetchone() == (0,)
    assert not any("765432" in m for m in mensajes)


def test_alias_que_revela_el_nombre_se_vuelve_a_pedir(conn: psycopg.Connection) -> None:
    alias = titulares.alta_interactiva(
        conn,
        CLAVE,
        respuestas(
            "quintanilla", NIE_FICTICIO, NOMBRE_FICTICIO, "MARRUECOS", MOVIL_FICTICIO, EMAIL_FICTICIO, "tf", "si"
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
            respuestas("tf", NIE_FICTICIO, NOMBRE_FICTICIO, "MARRUECOS", MOVIL_FICTICIO, EMAIL_FICTICIO, "no"),
            escribir=lambda _: None,
        )
    assert conn.execute("SELECT count(*) FROM titular").fetchone() == (0,)


def test_nacionalidad_con_catalogo(conn: psycopg.Connection) -> None:
    with pytest.raises(ErrorUsuario, match="demasiados intentos"):
        titulares.alta_interactiva(
            conn, CLAVE, respuestas("tf", NIE_FICTICIO, NOMBRE_FICTICIO, "Marruecos.", "Atlantis", "x"),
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

