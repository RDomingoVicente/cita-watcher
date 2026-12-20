"""Dos listas de migraciones (02/12/2026): la del motor y la del CMS (db/migrations-cms).

El motor solo mira la suya; el CMS exige las dos exactas; las del CMS nunca cambian el
esquema `public` (solo permisos de cita_cms y objetos del esquema `cms`).
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest

from cita_watcher import cli, db
from cita_watcher.errores import ErrorMigracion

from .conftest import MIGRACIONES, RAIZ

MIGRACIONES_CMS = RAIZ / "db" / "migrations-cms"

# Esquema public: tablas, columnas, restricciones, índices, vistas y funciones. Sin la
# tabla de registro de la lista del CMS, que crea `migrar --cms`.
INSTANTANEA_PUBLIC = """
SELECT 'columna', c.table_name, c.column_name, c.data_type || ' ' || c.is_nullable || ' ' || coalesce(c.column_default, '')
FROM information_schema.columns c
WHERE c.table_schema = 'public' AND c.table_name <> 'schema_migrations_cms'
UNION ALL
SELECT 'restriccion', conrelid::regclass::text, conname, pg_get_constraintdef(oid)
FROM pg_constraint WHERE connamespace = 'public'::regnamespace AND conrelid::regclass::text <> 'schema_migrations_cms'
UNION ALL
SELECT 'indice', tablename, indexname, indexdef
FROM pg_indexes WHERE schemaname = 'public' AND tablename <> 'schema_migrations_cms'
UNION ALL
SELECT 'vista', viewname, '', definition FROM pg_views WHERE schemaname = 'public'
UNION ALL
SELECT 'funcion', p.proname, '', pg_get_function_identity_arguments(p.oid)
FROM pg_proc p WHERE p.pronamespace = 'public'::regnamespace
ORDER BY 1, 2, 3, 4  -- el 4: funciones sobrecargadas (digest de pgcrypto) en orden fijo
"""


def instantanea(conn: psycopg.Connection) -> list[tuple[str, ...]]:
    return conn.execute(INSTANTANEA_PUBLIC).fetchall()


@pytest.fixture
def lista_cms(tmp_path: Path, conn: psycopg.Connection):  # type: ignore[no-untyped-def]
    """Una lista del CMS de ejemplo; al terminar, la base queda sin rastro de ella."""
    directorio = tmp_path / "migrations-cms"
    directorio.mkdir()
    (directorio / "0001_prueba.sql").write_text(
        "GRANT SELECT ON busqueda TO cita_cms;\nCREATE VIEW cms.v_prueba AS SELECT 1 AS x;\n", encoding="utf-8"
    )
    yield directorio
    conn.execute("DROP VIEW IF EXISTS cms.v_prueba")
    conn.execute("DROP TABLE IF EXISTS schema_migrations_cms")


def test_el_motor_no_mira_la_lista_del_cms_y_el_cms_exige_las_dos(
    conn: psycopg.Connection, lista_cms: Path, tmp_path: Path
) -> None:
    with pytest.raises(ErrorMigracion, match="esquema del CMS.*pendientes: 0001_prueba.sql"):
        db.comprobar_cms(conn, MIGRACIONES, lista_cms)
    assert db.migrar(conn, lista_cms, pista=db.CMS, dir_motor=MIGRACIONES) == ["0001_prueba.sql"]
    assert db.migrar(conn, lista_cms, pista=db.CMS, dir_motor=MIGRACIONES) == []  # idempotente
    # El motor, igual que antes: su lista exacta, sin ver la del CMS.
    db.comprobar_migraciones(conn, MIGRACIONES)
    assert db.estado_migraciones(conn, MIGRACIONES).al_dia
    db.comprobar_cms(conn, MIGRACIONES, lista_cms)
    # Un CMS que no conoce la migración aplicada (más viejo que la base): no arranca.
    vacio = tmp_path / "vacio"
    vacio.mkdir()
    with pytest.raises(ErrorMigracion, match="ausentes en la imagen: 0001"):
        db.comprobar_cms(conn, MIGRACIONES, vacio)
    # cita_cms lee su lista con su propio rol; cita_ro también (lee todo menos titular).
    assert conn.execute(
        "SELECT has_table_privilege('cita_cms', 'schema_migrations_cms', 'SELECT'), "
        "has_table_privilege('cita_ro', 'schema_migrations_cms', 'SELECT'), "
        "has_table_privilege('cita_cms', 'schema_migrations_cms', 'INSERT')"
    ).fetchone() == (True, True, False)


def test_el_cms_no_arranca_ni_migra_si_el_motor_no_es_el_suyo(
    conn: psycopg.Connection, lista_cms: Path, tmp_path: Path
) -> None:
    """Un CMS que necesita una migración del motor que la base no tiene: hay que actualizar
    los dos (modo completo de ./actualizar)."""
    motor = tmp_path / "motor"
    motor.mkdir()
    for f in MIGRACIONES.glob("*.sql"):
        (motor / f.name).write_bytes(f.read_bytes())
    (motor / "9999_futura.sql").write_text("SELECT 1;\n", encoding="utf-8")
    with pytest.raises(ErrorMigracion, match="actualiza los dos"):
        db.comprobar_cms(conn, motor, lista_cms)
    with pytest.raises(ErrorMigracion, match="no se migra el CMS.*9999_futura.sql"):
        db.migrar(conn, lista_cms, pista=db.CMS, dir_motor=motor)
    assert conn.execute("SELECT to_regclass('public.schema_migrations_cms')").fetchone() == (None,)


@pytest.fixture
def base_limpia(nombre_bd: str) -> Iterator[psycopg.Connection]:
    """Base propia con la lista del motor: los GRANT de las migraciones reales del CMS no
    se deshacen al borrar schema_migrations_cms y no deben llegar a la base compartida
    (test_cita_cms_permisos_justos mira la del motor sola)."""
    nombre = f"{nombre_bd}_cms"
    with psycopg.connect(autocommit=True) as admin:
        admin.execute(f'CREATE DATABASE "{nombre}"')
    try:
        with psycopg.connect(dbname=nombre, autocommit=True) as c:
            db.migrar(c, MIGRACIONES)
            yield c
    finally:
        with psycopg.connect(autocommit=True) as admin:
            admin.execute(f'DROP DATABASE IF EXISTS "{nombre}" WITH (FORCE)')


def test_las_migraciones_del_cms_no_cambian_el_esquema_public(base_limpia: psycopg.Connection) -> None:
    """La regla de db/migrations-cms/README.md, con las migraciones reales del CMS."""
    antes = instantanea(base_limpia)
    assert db.migrar(base_limpia, MIGRACIONES_CMS, pista=db.CMS, dir_motor=MIGRACIONES)
    assert instantanea(base_limpia) == antes
    db.comprobar_cms(base_limpia, MIGRACIONES, MIGRACIONES_CMS)


def _columnas(conn: psycopg.Connection, tabla: str, privilegio: str) -> set[str]:
    return {
        c for (c,) in conn.execute(
            """
            SELECT a.attname FROM pg_attribute a
            WHERE a.attrelid = %(t)s::regclass AND a.attnum > 0 AND NOT a.attisdropped
              AND has_column_privilege('cita_cms', %(t)s::regclass, a.attname, %(p)s)
            """,
            {"t": tabla, "p": privilegio},
        )
    }


def test_permisos_de_la_2c_clientes(base_limpia: psycopg.Connection) -> None:
    """0001_clientes: el CMS lee las columnas cifradas (descifra y enmascara dentro de la
    base), inserta y borra titulares, y lee sus reservas. 0002: los edita (no el alias) y
    deja constancia en titular_evento."""
    c = base_limpia
    assert _columnas(c, "titular", "SELECT") == {"id", "alias", "nacionalidad", "creado"}
    db.migrar(c, MIGRACIONES_CMS, pista=db.CMS, dir_motor=MIGRACIONES)
    # 0006 (motor 0024, 08/12/2026): tipo de documento, año de nacimiento y caducidad.
    nuevas = {"tipo_documento", "anno_nacimiento_cif", "caducidad_tarjeta_cif"}
    assert _columnas(c, "titular", "SELECT") == {
        "id", "alias", "nacionalidad", "creado", "nie_cif", "nombre_cif", "movil_cif", "email_cif", "consentimiento",
    } | nuevas
    assert _columnas(c, "titular", "INSERT") == {
        "alias", "nie_cif", "nombre_cif", "nacionalidad", "movil_cif", "email_cif", "consentimiento",
    } | nuevas
    # 0002_editar_clientes (03/12/2026): edita los datos, nunca el alias ni el id.
    assert _columnas(c, "titular", "UPDATE") == {
        "nie_cif", "nombre_cif", "nacionalidad", "movil_cif", "email_cif", "consentimiento",
    } | nuevas
    privilegios = c.execute(
        """
        SELECT has_table_privilege('cita_cms', 'titular', 'DELETE'),
               has_table_privilege('cita_cms', 'sesion_reserva', 'SELECT'),
               has_table_privilege('cita_cms', 'cita_reservada', 'SELECT'),
               has_table_privilege('cita_cms', 'sesion_reserva', 'INSERT'),
               has_table_privilege('cita_cms', 'cita_reservada', 'DELETE'),
               has_table_privilege('cita_cms', 'titular_evento', 'SELECT'),
               has_table_privilege('cita_cms', 'titular_evento', 'INSERT'),
               has_table_privilege('cita_cms', 'titular_evento', 'UPDATE'),
               has_table_privilege('cita_cms', 'titular_evento', 'DELETE')
        """
    ).fetchone()
    assert privilegios == (True, True, True, False, False, True, True, False, False)


def test_la_instantanea_detecta_un_cambio_en_public(conn: psycopg.Connection) -> None:
    """El test de la regla sirve: una columna nueva en una tabla del motor cambia la instantánea."""
    antes = instantanea(conn)
    with conn.transaction(force_rollback=True):
        conn.execute("ALTER TABLE busqueda ADD COLUMN intrusa integer")
        assert instantanea(conn) != antes


def test_migrar_cms_desde_la_cli(
    conn: psycopg.Connection, lista_cms: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("MIGRATIONS_CMS_DIR", str(lista_cms))
    assert cli.main(["migrar", "--cms"]) == 0
    assert "migraciones del CMS aplicadas: 0001_prueba.sql" in capsys.readouterr().out
    assert cli.main(["migrar", "--cms"]) == 0
    assert "ninguna (al día)" in capsys.readouterr().out
    db.comprobar_migraciones(conn, MIGRACIONES)  # el motor sigue al día


def test_permisos_de_la_2d_citas(base_limpia: psycopg.Connection) -> None:
    """0003_citas: anulación y asistencia de la cita, cerrar una reserva parada y los
    estados ANULADA y archivada de la búsqueda. Nada más de esas tablas."""
    c = base_limpia
    db.migrar(c, MIGRACIONES_CMS, pista=db.CMS, dir_motor=MIGRACIONES)
    assert _columnas(c, "cita_reservada", "UPDATE") == {"anulada", "motivo_anulacion", "origen_anulacion", "asistencia"}
    assert _columnas(c, "sesion_reserva", "UPDATE") == {"cerrada", "detalle"}
    assert _columnas(c, "busqueda", "UPDATE") == {"activa", "anulada", "archivada", "accion", "motor"}  # 0011, 0012
    assert c.execute(
        "SELECT has_table_privilege('cita_cms', 'cita_reservada', 'INSERT'), "
        "has_table_privilege('cita_cms', 'cita_reservada', 'DELETE'), "
        "has_table_privilege('cita_cms', 'sesion_reserva', 'DELETE')"
    ).fetchone() == (False, False, False)


def test_permisos_de_la_2d_parametros(base_limpia: psycopg.Connection) -> None:
    """0004_parametros: versión nueva (INSERT) y cerrar la vigente (UPDATE de la vigencia);
    nunca cambiar el valor de una versión guardada ni borrar."""
    c = base_limpia
    db.migrar(c, MIGRACIONES_CMS, pista=db.CMS, dir_motor=MIGRACIONES)
    assert _columnas(c, "parametro", "INSERT") == {"nombre", "vigencia", "valor", "origen"}
    assert _columnas(c, "parametro", "UPDATE") == {"vigencia"}
    assert c.execute("SELECT has_table_privilege('cita_cms', 'parametro', 'DELETE')").fetchone() == (False,)


def test_permisos_de_la_2d_actividad(base_limpia: psycopg.Connection) -> None:
    """0005_actividad: lectura de los avisos de ntfy (motor 0021); nada de escritura."""
    c = base_limpia
    db.migrar(c, MIGRACIONES_CMS, pista=db.CMS, dir_motor=MIGRACIONES)
    assert c.execute(
        "SELECT has_table_privilege('cita_cms', 'aviso', 'SELECT'), "
        "has_table_privilege('cita_cms', 'aviso', 'INSERT, UPDATE, DELETE, TRUNCATE')"
    ).fetchone() == (True, False)


def test_permisos_de_la_2e_catalogo(base_limpia: psycopg.Connection) -> None:
    """0007_catalogo (2e-3): lee el catálogo, lo importa (nunca borra), da de alta trámites y
    reescribe sus códigos, y marca qué provincias recorre el crawler. Nada más."""
    c = base_limpia
    tablas = ("provincia", "provincia_tramite", "tramite", "tramite_codigo", "catalogo_rechazo")
    for t in tablas:
        assert c.execute("SELECT has_table_privilege('cita_cms', %s, 'SELECT')", (t,)).fetchone() == (False,), t
    db.migrar(c, MIGRACIONES_CMS, pista=db.CMS, dir_motor=MIGRACIONES)
    for t in tablas:
        assert c.execute("SELECT has_table_privilege('cita_cms', %s, 'SELECT')", (t,)).fetchone() == (True,), t
    assert _columnas(c, "provincia", "INSERT") == {"nombre", "p", "base_path", "capturada", "fuente"}
    assert _columnas(c, "provincia", "UPDATE") == {
        "p", "base_path", "capturada", "fuente", "objetivo",
        "fallo_estado", "fallo_paso", "fallo_mensaje", "fallo_instante",
    }
    assert _columnas(c, "provincia_tramite", "INSERT") == {"provincia_id", "codigo", "grupo", "texto", "visto"}
    assert _columnas(c, "provincia_tramite", "UPDATE") == {"grupo", "texto", "visto", "ausente"}
    assert _columnas(c, "tramite", "INSERT") == {"alias", "nombre", "grupo"}
    assert _columnas(c, "tramite", "UPDATE") == {"documento", "campos"}  # 0009 (2f-2): la plantilla
    assert _columnas(c, "tramite_codigo", "INSERT") == {"alias", "codigo", "prioridad"}
    assert _columnas(c, "tramite_codigo", "UPDATE") == set()
    assert c.execute(
        "SELECT has_table_privilege('cita_cms', 'tramite_codigo', 'DELETE'), "
        "has_table_privilege('cita_cms', 'tramite', 'DELETE'), "
        "has_table_privilege('cita_cms', 'provincia', 'DELETE'), "
        "has_table_privilege('cita_cms', 'provincia_tramite', 'DELETE'), "
        "has_table_privilege('cita_cms', 'catalogo_rechazo', 'INSERT, UPDATE, DELETE, TRUNCATE')"
    ).fetchone() == (True, False, False, False, False)


def test_permisos_de_la_2f_perfiles(base_limpia: psycopg.Connection) -> None:
    """0008_perfiles (2f-1): el CMS lee los perfiles (motor 0025). 0009 (2f-2): los da de
    alta y les abre versiones (cierra la vigente: UPDATE solo de la vigencia); nunca
    cambia el contenido ni la verificación de una versión, ni borra."""
    c = base_limpia
    for t in ("perfil", "perfil_version"):
        assert c.execute("SELECT has_table_privilege('cita_cms', %s, 'SELECT')", (t,)).fetchone() == (False,), t
    db.migrar(c, MIGRACIONES_CMS, pista=db.CMS, dir_motor=MIGRACIONES)
    for t in ("perfil", "perfil_version"):
        assert c.execute(
            "SELECT has_table_privilege('cita_cms', %s, 'SELECT'), "
            "has_table_privilege('cita_cms', %s, 'DELETE, TRUNCATE')",
            (t, t),
        ).fetchone() == (True, False), t
    assert _columnas(c, "perfil", "INSERT") == {"id"}
    assert _columnas(c, "perfil", "UPDATE") == set()
    assert _columnas(c, "perfil_version", "INSERT") == {
        "perfil_id", "vigencia", "provincia", "grupo", "oficina_codigo", "oficina_texto", "tramite_codigo",
        "tramite_texto", "documento", "campos", "origen",
    }
    assert _columnas(c, "perfil_version", "UPDATE") == {"vigencia"}


def test_permisos_de_la_2f_reconocimientos(base_limpia: psycopg.Connection) -> None:
    """0010_reconocimiento (2f-3): el CMS lee las peticiones (motor 0027), las crea y las
    cancela (estado, terminado y mensaje); el resultado lo pone el motor. Nunca borra."""
    c = base_limpia
    assert c.execute("SELECT has_table_privilege('cita_cms', 'reconocimiento', 'SELECT')").fetchone() == (False,)
    db.migrar(c, MIGRACIONES_CMS, pista=db.CMS, dir_motor=MIGRACIONES)
    assert c.execute(
        "SELECT has_table_privilege('cita_cms', 'reconocimiento', 'SELECT'), "
        "has_table_privilege('cita_cms', 'reconocimiento', 'DELETE, TRUNCATE')"
    ).fetchone() == (True, False)
    assert _columnas(c, "reconocimiento", "INSERT") == {"perfil_id", "perfil_version_id", "origen", "motor"}  # 0012
    assert _columnas(c, "reconocimiento", "UPDATE") == {"estado", "terminado", "mensaje"}
    # Lo que el CMS necesita del motor para pedirlo, ya concedido antes: leer el catálogo y el
    # perfil, y cancelar la pendiente al abrir una versión nueva (datos.perfiles.guardar).
    for t in ("perfil_version", "provincia", "icp_recorrido"):
        assert c.execute("SELECT has_table_privilege('cita_cms', %s, 'SELECT')", (t,)).fetchone() == (True,), t


def test_permisos_de_la_3d_accion(base_limpia: psycopg.Connection) -> None:
    """0011_busqueda_accion (3d): el CMS cambia qué hace la búsqueda ante una cita (motor
    0029) y nada más de la búsqueda; el evento lo inserta con el permiso de la 0013 del motor."""
    c = base_limpia
    assert "accion" not in _columnas(c, "busqueda", "UPDATE")
    db.migrar(c, MIGRACIONES_CMS, pista=db.CMS, dir_motor=MIGRACIONES)
    assert "accion" in _columnas(c, "busqueda", "UPDATE")
    assert _columnas(c, "busqueda", "UPDATE") - {"activa", "anulada", "archivada"} == {"accion", "motor"}  # motor: 0012
    assert c.execute("SELECT has_table_privilege('cita_cms', 'busqueda_evento', 'INSERT')").fetchone() == (True,)


def test_permisos_de_la_4b_motores(base_limpia: psycopg.Connection) -> None:
    """0012_motores (4b): el CMS lee los motores (motor 0032), cambia el motor de una búsqueda
    y lo elige al pedir un reconocimiento. No da de alta motores ni los cambia."""
    c = base_limpia
    assert c.execute("SELECT has_table_privilege('cita_cms', 'motor', 'SELECT')").fetchone() == (False,)
    assert "motor" not in _columnas(c, "busqueda", "UPDATE")
    db.migrar(c, MIGRACIONES_CMS, pista=db.CMS, dir_motor=MIGRACIONES)
    assert c.execute(
        "SELECT has_table_privilege('cita_cms', 'motor', 'SELECT'), "
        "has_table_privilege('cita_cms', 'motor', 'INSERT, UPDATE, DELETE, TRUNCATE')"
    ).fetchone() == (True, False)
    assert "motor" in _columnas(c, "busqueda", "UPDATE")
    assert "motor" in _columnas(c, "reconocimiento", "INSERT")
    assert c.execute("SELECT has_table_privilege('cita_cms', 'busqueda', 'INSERT')").fetchone() == (True,)


def test_permisos_de_la_4c_logs(base_limpia: psycopg.Connection) -> None:
    """0013_log_motor (4c): el CMS lee log_motor (motor 0034) y no escribe en ella; cita_ro
    también la lee (no lleva datos personales)."""
    c = base_limpia
    assert c.execute("SELECT has_table_privilege('cita_cms', 'log_motor', 'SELECT')").fetchone() == (False,)
    db.migrar(c, MIGRACIONES_CMS, pista=db.CMS, dir_motor=MIGRACIONES)
    assert c.execute(
        "SELECT has_table_privilege('cita_cms', 'log_motor', 'SELECT'), "
        "has_table_privilege('cita_cms', 'log_motor', 'INSERT, UPDATE, DELETE, TRUNCATE'), "
        "has_table_privilege('cita_ro', 'log_motor', 'SELECT'), "
        "has_table_privilege('cita_ro', 'log_motor', 'INSERT, UPDATE, DELETE, TRUNCATE')"
    ).fetchone() == (True, False, True, False)


def test_permisos_de_la_4d_justificante(base_limpia: psycopg.Connection) -> None:
    """0014_justificante (4d): el CMS lee los justificantes (datos personales en claro) y no
    escribe; cita_ro no los ve. La columna de estado de sesion_reserva sí la lee cita_ro."""
    c = base_limpia
    assert c.execute("SELECT has_table_privilege('cita_cms', 'justificante', 'SELECT')").fetchone() == (False,)
    db.migrar(c, MIGRACIONES_CMS, pista=db.CMS, dir_motor=MIGRACIONES)
    assert c.execute(
        "SELECT has_table_privilege('cita_cms', 'justificante', 'SELECT'), "
        "has_table_privilege('cita_cms', 'justificante', 'INSERT, UPDATE, DELETE, TRUNCATE'), "
        "has_table_privilege('cita_ro', 'justificante', 'SELECT, INSERT, UPDATE, DELETE, TRUNCATE'), "
        "has_column_privilege('cita_ro', 'sesion_reserva', 'justificante', 'SELECT'), "
        "has_column_privilege('cita_cms', 'sesion_reserva', 'justificante', 'SELECT')"
    ).fetchone() == (True, False, False, True, True)
