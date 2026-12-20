import shutil
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest

from datetime import time

from cita_watcher import db, salud, vigilar
from cita_watcher.datos import busquedas, horarios
from cita_watcher.errores import ErrorMigracion

from .conftest import MIGRACIONES, alta_titular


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
        # titular: cifrado; justificante (0035, 4d): datos personales en claro.
        assert fila[0] is (nombre not in ("titular", "justificante")), f"SELECT de cita_ro sobre {nombre}"
        assert fila[1] is False, f"cita_ro puede escribir en {nombre}"


def test_cita_ro_con_login(conn: psycopg.Connection, entorno: str) -> None:
    db.configurar_rol_ro(conn, "ro-de-pruebas")
    with psycopg.connect(dbname=entorno, user="cita_ro", password="ro-de-pruebas", autocommit=True) as ro:
        ro.execute("SELECT * FROM v_consulta").fetchall()
        ro.execute("SELECT * FROM v_disponibilidad_franja").fetchall()
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            ro.execute("SELECT * FROM titular")


# --- cita_cms (0013, etapa 2a) ------------------------------------------------------------

# Lo que el CMS lee en la fase 2a. Cada fase siguiente amplía esta lista en su migración.
LECTURA_CMS = {
    "schema_migrations", "busqueda", "busqueda_evento", "busqueda_horario", "consulta",
    "cita_ofertada", "breaker_evento", "parametro", "aviso_problema", "icp_recorrido",
    "pais_icp", "v_consulta", "v_consulta_dia",
    "schema_migrations_cms",  # lista del CMS (02/12/2026), si existe en la base
}
ESCRITURA_CMS = {
    "busqueda": {"INSERT"}, "busqueda_evento": {"INSERT"},
    "busqueda_horario": {"INSERT", "DELETE"},  # 0016 (2b)
}


def test_cita_cms_permisos_justos(conn: psycopg.Connection) -> None:
    relaciones = conn.execute(
        """
        SELECT c.relname, c.oid FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'public' AND c.relkind IN ('r', 'v', 'm', 'p')
        """
    ).fetchall()
    for nombre, oid in relaciones:
        fila = conn.execute(
            """
            SELECT has_table_privilege('cita_cms', %(oid)s, 'SELECT'),
                   array(SELECT p FROM unnest(ARRAY['INSERT', 'UPDATE', 'DELETE', 'TRUNCATE']) p
                         WHERE has_table_privilege('cita_cms', %(oid)s, p))
            """,
            {"oid": oid},
        ).fetchone()
        assert fila is not None
        assert fila[0] is (nombre in LECTURA_CMS), f"SELECT de cita_cms sobre {nombre}"
        assert set(fila[1]) == ESCRITURA_CMS.get(nombre, set()), f"escritura de cita_cms sobre {nombre}"
    columnas = dict(
        conn.execute(
            """
            SELECT a.attname, has_column_privilege('cita_cms', 'titular'::regclass, a.attname, 'SELECT')
            FROM pg_attribute a WHERE a.attrelid = 'titular'::regclass AND a.attnum > 0 AND NOT a.attisdropped
            """
        ).fetchall()
    )
    assert {c for c, puede in columnas.items() if puede} == {"id", "alias", "nacionalidad", "creado"}
    assert not any(puede for c, puede in columnas.items() if c.endswith("_cif"))
    actualizables = {
        c for (c,) in conn.execute(
            """
            SELECT a.attname FROM pg_attribute a
            WHERE a.attrelid = 'busqueda'::regclass AND a.attnum > 0 AND NOT a.attisdropped
              AND has_column_privilege('cita_cms', 'busqueda'::regclass, a.attname, 'UPDATE')
            """
        )
    }
    assert actualizables == {"activa"}
    assert {
        c for (c,) in conn.execute(
            """
            SELECT a.attname FROM pg_attribute a
            WHERE a.attrelid = 'busqueda_horario'::regclass AND a.attnum > 0 AND NOT a.attisdropped
              AND has_column_privilege('cita_cms', 'busqueda_horario'::regclass, a.attname, 'UPDATE')
            """
        )
    } == {"vigencia"}  # 0016: cerrar la vigente
    assert conn.execute("SELECT has_schema_privilege('cita_cms', 'cms', 'CREATE')").fetchone() == (True,)
    assert conn.execute("SELECT has_schema_privilege('cita_cms', 'public', 'CREATE')").fetchone() == (False,)
    assert conn.execute("SELECT has_schema_privilege('cita_ro', 'cms', 'USAGE')").fetchone() == (False,)


# Lo que db/migrations-cms/0006_titular_datos_tramite.sql deja leer a cita_cms: busquedas.alta
# lo necesita desde la 2e-2 (titulares.faltan_para solo mira si hay valor, sin descifrar).
COLUMNAS_CMS_0006 = "tipo_documento, anno_nacimiento_cif, caducidad_tarjeta_cif"


@pytest.fixture
def lectura_cms_0006(conn: psycopg.Connection) -> Iterator[None]:
    """El permiso de lectura de la 0006 del CMS, solo durante el test: la base compartida
    lleva únicamente la lista del motor (test_cita_cms_permisos_justos la mira sola)."""
    conn.execute(f"GRANT SELECT ({COLUMNAS_CMS_0006}) ON titular TO cita_cms")
    conn.execute("GRANT SELECT ON perfil, perfil_version TO cita_cms")  # CMS 0008 (2f-1): busquedas.alta
    try:
        yield
    finally:
        conn.execute(f"REVOKE SELECT ({COLUMNAS_CMS_0006}) ON titular FROM cita_cms")
        conn.execute("REVOKE SELECT ON perfil, perfil_version FROM cita_cms")


@pytest.mark.usefixtures("lectura_cms_0006")
def test_cita_cms_con_login_usa_las_funciones_de_datos(conn: psycopg.Connection, entorno: str) -> None:
    """Con su propio login, el CMS da de alta, activa y pausa (datos/), y no ve datos cifrados."""
    alta_titular(conn, "cms-tf")
    db.configurar_rol(conn, db.ROL_CMS, "cms-de-pruebas")
    with psycopg.connect(dbname=entorno, user="cita_cms", password="cms-de-pruebas", autocommit=True) as cms:
        assert cms.execute("SHOW search_path").fetchone() == ("cms, public",)
        busquedas.alta(cms, "cms-prueba", "burgos-huella-tie", "cms-tf", origen="cms")
        # 0016: ventana nueva, programada y cancelada, con el rol del CMS.
        horarios.establecer(cms, "cms-prueba", horarios.Horario((1, 2, 3, 4, 5), time(8), time(14)))
        futuro = cms.execute("SELECT now() + interval '1 day'").fetchone()[0]  # type: ignore[index]
        horarios.establecer(cms, "cms-prueba", horarios.Horario((6, 7), time(9), time(13)), futuro)
        horarios.cancelar_programado(cms, "cms-prueba")
        assert [f.estado for f in horarios.historial(cms, "cms-prueba")] == ["vigente"]
        assert busquedas.activar(cms, "cms-prueba", origen="cms").cambiadas == ["cms-prueba"]
        assert busquedas.desactivar(cms, "cms-prueba", origen="cms").cambiadas == ["cms-prueba"]
        assert cms.execute("SELECT alias FROM titular").fetchall() == [("cms-tf",)]
        cms.execute("SELECT * FROM v_consulta_dia").fetchall()
        cms.execute("CREATE TABLE cms.prueba_django (id integer)")  # Django crea aquí sus tablas
        for prohibido in (
            "SELECT nie_cif FROM titular",
            "SELECT * FROM titular",
            "INSERT INTO consulta (busqueda_id, inicio, estado) VALUES (1, now(), 'SIN_CITA')",
            "UPDATE busqueda SET perfil = 'otro'",
            "UPDATE busqueda_horario SET desde = '00:00'",
            "DELETE FROM busqueda",
            "CREATE TABLE public.intrusa (id integer)",
        ):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                cms.execute(prohibido)
    eventos = conn.execute(
        "SELECT evento, origen FROM busqueda_evento e JOIN busqueda b ON b.id = e.busqueda_id "
        "WHERE b.nombre = 'cms-prueba' ORDER BY e.id"
    ).fetchall()
    assert eventos == [("alta", "cms"), ("activada", "cms"), ("desactivada", "cms")]
    conn.execute("DROP TABLE cms.prueba_django")


def test_configurar_rol_rechaza_roles_desconocidos_y_contrasena_vacia(conn: psycopg.Connection) -> None:
    with pytest.raises(ValueError, match="desconocido"):
        db.configurar_rol(conn, "postgres", "x")
    with pytest.raises(ValueError, match="vacía"):
        db.configurar_rol(conn, db.ROL_CMS, "")
