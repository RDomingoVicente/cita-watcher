import shutil
from pathlib import Path

import psycopg
import pytest

from cita_watcher import db, salud, vigilar
from cita_watcher.errores import ErrorMigracion

from .conftest import MIGRACIONES


def copia(tmp_path: Path) -> Path:
    destino = tmp_path / "migrations"
    shutil.copytree(MIGRACIONES, destino)
    return destino


def test_migrar_es_idempotente(conn: psycopg.Connection, migraciones_aplicadas: list[str]) -> None:
    assert "0001_inicial.sql" in migraciones_aplicadas
    assert db.migrar(conn, MIGRACIONES) == []
    assert db.estado_migraciones(conn, MIGRACIONES).al_dia
    db.comprobar_migraciones(conn, MIGRACIONES)
    fila = conn.execute("SELECT hash FROM schema_migrations WHERE version = '0001'").fetchone()
    assert fila and fila[0] == db.hash_migracion(MIGRACIONES / "0001_inicial.sql")


def test_migracion_modificada_se_detecta_y_no_se_migra(conn: psycopg.Connection, tmp_path: Path) -> None:
    directorio = copia(tmp_path)
    f = directorio / "0001_inicial.sql"
    f.write_text(f.read_text(encoding="utf-8") + "\n-- cambio\n", encoding="utf-8")
    assert db.estado_migraciones(conn, directorio).modificadas == ["0001_inicial.sql"]
    with pytest.raises(ErrorMigracion, match="modificadas"):
        db.migrar(conn, directorio)
    with pytest.raises(ErrorMigracion):
        db.comprobar_migraciones(conn, directorio)


def test_migracion_pendiente_para_vigilar_y_salud(
    conn: psycopg.Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    directorio = copia(tmp_path)
    (directorio / "9999_futura.sql").write_text("SELECT 1;\n", encoding="utf-8")
    monkeypatch.setenv("MIGRATIONS_DIR", str(directorio))
    assert db.estado_migraciones(conn).pendientes == ["9999_futura.sql"]
    with pytest.raises(ErrorMigracion, match="pendientes: 9999_futura.sql"):
        vigilar.ejecutar(conn, max_avisos=0)
    sano, motivo = salud.comprobar()
    assert not sano and "9999_futura.sql" in motivo


def test_base_mas_nueva_que_la_imagen(conn: psycopg.Connection, tmp_path: Path) -> None:
    vacio = tmp_path / "vacio"
    vacio.mkdir()
    # Todas las aplicadas (sin fijarlas a mano: cada migración nueva rompía este test).
    assert db.estado_migraciones(conn, vacio).desconocidas == sorted(f.name[:4] for f in MIGRACIONES.glob("*.sql"))
    with pytest.raises(ErrorMigracion, match="ausentes en la imagen"):
        db.migrar(conn, vacio)


def test_salud_al_dia(conn: psycopg.Connection) -> None:
    assert salud.comprobar() == (True, "base de datos accesible y esquema al día")


def test_cita_ro_lee_todo_menos_titular_y_no_escribe(conn: psycopg.Connection) -> None:
    relaciones = conn.execute(
        """
        SELECT c.relname, c.oid FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'public' AND c.relkind IN ('r', 'v', 'm', 'p')
        """
    ).fetchall()
    assert {"titular", "busqueda", "v_consulta", "v_disponibilidad_franja", "v_cita_reservada"} <= {
        r[0] for r in relaciones
    }
    for nombre, oid in relaciones:
        fila = conn.execute(
            """
            SELECT has_table_privilege('cita_ro', %(oid)s, 'SELECT'),
                   has_table_privilege('cita_ro', %(oid)s, 'INSERT, UPDATE, DELETE, TRUNCATE')
            """,
            {"oid": oid},
        ).fetchone()
        assert fila is not None
        assert fila[0] is (nombre != "titular"), f"SELECT de cita_ro sobre {nombre}"
        assert fila[1] is False, f"cita_ro puede escribir en {nombre}"


def test_cita_ro_con_login(conn: psycopg.Connection, entorno: str) -> None:
    db.configurar_rol_ro(conn, "ro-de-pruebas")
    with psycopg.connect(dbname=entorno, user="cita_ro", password="ro-de-pruebas", autocommit=True) as ro:
        ro.execute("SELECT * FROM v_consulta").fetchall()
        ro.execute("SELECT * FROM v_disponibilidad_franja").fetchall()
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            ro.execute("SELECT * FROM titular")
