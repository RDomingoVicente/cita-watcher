"""problemas.py (etapa-1-nas, parte D): deduplicación de los avisos de estado."""

from __future__ import annotations

import psycopg
import pytest

from cita_watcher import problemas
from cita_watcher.datos import parametros

DIA = 86400


def atrasar_aviso(conn: psycopg.Connection, problema_id: int, segundos: int) -> None:
    conn.execute(
        "UPDATE aviso_problema SET ultimo_aviso = ultimo_aviso - make_interval(secs => %s) WHERE id = %s",
        (segundos, problema_id),
    )


def test_parametro_sembrado(conn: psycopg.Connection) -> None:
    assert parametros.cargar(conn).avisos_recordatorio_s == DIA


def test_nuevo_y_despues_nada(conn: psycopg.Connection) -> None:
    a = problemas.activar(conn, problemas.WAF, DIA, {"busqueda": "b1"})
    assert a.accion == problemas.NUEVO
    problemas.avisado(conn, a.id)
    b = problemas.activar(conn, problemas.WAF, DIA, {"busqueda": "b2"})
    assert (b.id, b.accion) == (a.id, problemas.NADA)
    fila = conn.execute("SELECT avisos, detalle, resuelto FROM aviso_problema").fetchone()
    assert fila == (1, {"busqueda": "b2"}, None)  # el detalle es el último visto


def test_sin_avisar_se_vuelve_a_intentar(conn: psycopg.Connection) -> None:
    a = problemas.activar(conn, problemas.SALIDA, DIA)
    # ntfy falló: no se llama a avisado
    assert problemas.activar(conn, problemas.SALIDA, DIA) == problemas.Activo(a.id, problemas.NUEVO)


def test_recordatorio_pasado_el_plazo(conn: psycopg.Connection) -> None:
    a = problemas.activar(conn, problemas.racha(7), DIA)
    problemas.avisado(conn, a.id)
    atrasar_aviso(conn, a.id, DIA - 60)
    assert problemas.activar(conn, problemas.racha(7), DIA).accion == problemas.NADA
    atrasar_aviso(conn, a.id, 120)
    assert problemas.activar(conn, problemas.racha(7), DIA).accion == problemas.RECORDAR
    problemas.avisado(conn, a.id)
    assert problemas.activar(conn, problemas.racha(7), DIA).accion == problemas.NADA
    fila = conn.execute("SELECT avisos, notificado < ultimo_aviso FROM aviso_problema").fetchone()
    assert fila == (2, True)


def test_resolver_y_volver_a_aparecer(conn: psycopg.Connection) -> None:
    a = problemas.activar(conn, problemas.pagina(3), DIA)
    problemas.avisado(conn, a.id)
    sin_avisar = problemas.activar(conn, problemas.racha(3), DIA)
    [r1, r2] = problemas.resolver(conn, problemas.WAF, problemas.pagina(3), problemas.racha(3))
    assert (r1.clave, r1.notificado) == ("pagina:3", True)
    assert (r2.clave, r2.notificado) == ("racha:3", False)
    assert problemas.resolver(conn, problemas.pagina(3)) == []  # ya cerrado
    assert problemas.abiertos(conn) == []
    nuevo = problemas.activar(conn, problemas.pagina(3), DIA)
    assert nuevo.accion == problemas.NUEVO and nuevo.id not in (a.id, sin_avisar.id)
    assert conn.execute("SELECT count(*) FROM aviso_problema").fetchone() == (3,)  # histórico


def test_claves_independientes_y_abiertos(conn: psycopg.Connection) -> None:
    problemas.activar(conn, problemas.SALIDA, DIA)
    problemas.activar(conn, problemas.WAF, DIA)
    problemas.resolver(conn, problemas.pagina(1))
    assert [c for c, _ in problemas.abiertos(conn)] == ["salida", "waf"]


def test_clave_no_valida(conn: psycopg.Connection) -> None:
    with pytest.raises(psycopg.errors.CheckViolation):
        problemas.activar(conn, "otra cosa", DIA)
