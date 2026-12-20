"""Fase 4e de la etapa 4: usuario de base de un motor remoto (grupo `cita_motor`, 0036).

Lo importante: los flujos reales de `vigilar` (arranque, latido, consulta, reserva con
justificante, reconocimiento, breaker, avisos, logs, salud) funcionan conectados con el
usuario `cita_motor_b`, y lo que no le toca (DDL, leer justificantes, purgar logs, dar de
alta titulares, cambiar parámetros…) se le niega. Además: `motor alta --remoto`,
`motor clave`, `motor baja`, que el usuario sea el de su motor y que solo purgue el NAS."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import psycopg
import pytest

from cita_watcher import avisos, breaker, cli, logs, motores, problemas, recorrido, salud, vigilar
from cita_watcher.datos import busquedas, citas, justificantes, parametros, perfiles, reconocimientos
from cita_watcher.errores import ErrorConfiguracion
from cita_watcher.icp import intervalo, reserva
from cita_watcher.perfiles import VERIFICACIONES
from cita_watcher.salida import Salida
from cita_watcher.trabajador import Pantalla

from .test_reserva import Banco, resultado_reserva

Conectar = Callable[[], psycopg.Connection]
ROL = "cita_motor_b"


@pytest.fixture
def remoto(conn: psycopg.Connection, entorno: str) -> Iterator[Conectar]:
    """Motor B dado de alta con acceso remoto. Devuelve cómo conectarse con su usuario."""
    motores.alta(conn, "B", "pruebas")
    usuario, clave = motores.dar_acceso(conn, "B")
    assert usuario == ROL

    def conectar() -> psycopg.Connection:
        return psycopg.connect(dbname=entorno, user=usuario, password=clave, autocommit=True)

    yield conectar
    # Los roles son del clúster: se quita al terminar (antes, sus conexiones).
    conn.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE usename = %s", (ROL,))
    conn.execute(f"DROP ROLE IF EXISTS {ROL}")


@pytest.fixture
def directorios(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("CITA_CAPTURAS_DIR", str(tmp_path / "capturas"))
    monkeypatch.setenv("CITA_CITAS_DIR", str(tmp_path / "citas"))
    monkeypatch.setenv("CITA_JUSTIFICANTE_LOCAL", "borrar")
    monkeypatch.setenv("CITA_MOTOR", "B")
    return tmp_path


def _negado(c: psycopg.Connection, sentencia: str, *args: Any) -> None:
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        c.execute(sentencia, args or None)


# --- usuario y acceso ----------------------------------------------------------------------


def test_alta_remoto_crea_el_usuario_y_la_clave_vale(
    conn: psycopg.Connection, entorno: str, capsys: pytest.CaptureFixture[str]
) -> None:
    try:
        assert cli.main(["motor", "alta", "c-1", "--sitio", "pruebas", "--remoto"]) == 0
        salida = capsys.readouterr().out
        assert "CITA_MOTOR=C-1" in salida and "PGUSER=cita_motor_c_1" in salida
        clave = salida.split("PGPASSWORD=", 1)[1].split()[0]
        with psycopg.connect(dbname=entorno, user="cita_motor_c_1", password=clave, autocommit=True) as c:
            assert c.execute("SELECT pg_has_role('cita_motor', 'MEMBER')").fetchone() == (True,)
        assert motores.tiene_acceso(conn, "C-1") is True
        assert motores.tiene_acceso(conn, "NAS") is None
    finally:
        conn.execute("DROP ROLE IF EXISTS cita_motor_c_1")


def test_clave_nueva_y_baja(conn: psycopg.Connection, entorno: str, remoto: Conectar,
                            capsys: pytest.CaptureFixture[str]) -> None:
    viejo = remoto()
    assert cli.main(["motor", "clave", "b"]) == 0
    clave = capsys.readouterr().out.split("PGPASSWORD=", 1)[1].split()[0]
    with pytest.raises(psycopg.OperationalError):
        remoto()  # la contraseña anterior ya no vale
    with psycopg.connect(dbname=entorno, user=ROL, password=clave, autocommit=True) as c:
        c.execute("SELECT 1")
    assert cli.main(["motor", "baja", "B"]) == 0
    assert "sin acceso" in capsys.readouterr().out
    assert motores.tiene_acceso(conn, "B") is False
    with pytest.raises(psycopg.OperationalError):
        psycopg.connect(dbname=entorno, user=ROL, password=clave)
    with pytest.raises(psycopg.OperationalError):  # su conexión abierta se cortó
        viejo.execute("SELECT 1")
    assert motores.ver(conn, "B").nombre == "B"  # el motor sigue
    assert cli.main(["motor", "baja", "NAS"]) == 0
    assert "nada que quitar" in capsys.readouterr().out


def test_el_usuario_tiene_que_ser_el_de_su_motor(conn: psycopg.Connection, remoto: Conectar) -> None:
    with remoto() as c:
        with pytest.raises(ErrorConfiguracion, match="no es el del motor NAS"):
            motores.arrancar(c, "NAS", "0.0.0")
        motores.arrancar(c, "B", "0.0.0")
    motores.comprobar_rol(conn, "B")  # el dueño de la base (el NAS) puede ser cualquiera
    assert motores.ver(conn, "B").version == "0.0.0"


def test_lo_que_no_puede_hacer(conn: psycopg.Connection, remoto: Conectar) -> None:
    with remoto() as c:
        assert c.execute(
            "SELECT has_schema_privilege('public', 'CREATE'), has_database_privilege(current_database(), 'CREATE')"
        ).fetchone() == (False, False)
        _negado(c, "CREATE TABLE intrusa (x int)")
        _negado(c, "SELECT * FROM justificante")
        _negado(c, "DELETE FROM log_motor")
        _negado(c, "DELETE FROM titular")
        _negado(c, "INSERT INTO titular (alias) VALUES ('x')")
        _negado(c, "UPDATE titular SET alias = alias")
        _negado(c, "INSERT INTO busqueda (nombre) VALUES ('x')")
        _negado(c, "UPDATE busqueda SET motor = 'B'")
        _negado(c, "DELETE FROM busqueda")
        _negado(c, "INSERT INTO parametro (nombre) VALUES ('x')")
        _negado(c, "UPDATE parametro SET valor = valor")
        _negado(c, "UPDATE perfil_version SET provincia = provincia")
        _negado(c, "INSERT INTO perfil (id) VALUES ('x')")
        _negado(c, "UPDATE motor SET nombre = nombre")
        _negado(c, "INSERT INTO motor (nombre) VALUES ('X')")
        _negado(c, "UPDATE cita_reservada SET anulada = now()")
        _negado(c, "INSERT INTO schema_migrations (version, nombre, hash) VALUES ('9999', 'x', 'x')")
        _negado(c, "TRUNCATE consulta")
        assert motores.puede_purgar(c) is False
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            motores.dar_acceso(c, "B")
    assert motores.puede_purgar(conn) is True


def test_lee_todo_menos_justificante_y_no_es_superusuario(conn: psycopg.Connection) -> None:
    """Como con cita_ro: cada migración concede el SELECT de sus tablas nuevas."""
    relaciones = conn.execute(
        """
        SELECT c.relname, has_table_privilege('cita_motor', c.oid, 'SELECT')
        FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'public' AND c.relkind IN ('r', 'v', 'm', 'p')
        """
    ).fetchall()
    assert len(relaciones) > 20
    for nombre, puede in relaciones:
        assert puede is (nombre != "justificante"), f"SELECT de cita_motor sobre {nombre}"
    assert conn.execute(
        "SELECT rolcanlogin, rolsuper, rolcreaterole, rolcreatedb FROM pg_roles WHERE rolname = 'cita_motor'"
    ).fetchone() == (False, False, False, False)
    assert conn.execute("SELECT has_schema_privilege('cita_motor', 'cms', 'USAGE')").fetchone() == (False,)


# --- los flujos de vigilar con el usuario remoto ---------------------------------------------


def test_arranque_y_vuelta_de_vigilar(conn: psycopg.Connection, remoto: Conectar, directorios: Path) -> None:
    """Arranque de vigilar (migraciones, arranque, LISTEN, abandonar) y una vuelta del
    coordinador (latido, justificantes pendientes, purga, motor parado) como motor B."""
    conn.execute("UPDATE motor SET latido = clock_timestamp() - interval '1 hour' WHERE nombre = 'NAS'")
    with remoto() as c:
        vigilar.ejecutar(c, ejecutor=lambda *_a: None, max_consultas=0, motor_icp="B",
                        notificar=lambda *a, **k: True, conectar=remoto)
        assert motores.ver(conn, "B").version is not None
        _insertar_log_viejo(conn)
        params = parametros.cargar(c)
        co = vigilar.Coordinador(c, lambda *_a: None, notificar_de=lambda _c: (lambda *a, **k: True),
                                 conectar=remoto, motor="B")
        try:
            co.ciclo(params, vigilar.datetime.now(vigilar.UTC))
        finally:
            co.parar(5)
    assert conn.execute("SELECT count(*) FROM log_motor WHERE mensaje = 'vieja'").fetchone() == (1,)  # no purga


def _insertar_log_viejo(conn: psycopg.Connection) -> None:
    conn.execute(
        "INSERT INTO log_motor (motor, instante, nivel, componente, mensaje) "
        "VALUES ('NAS', clock_timestamp() - interval '400 days', 'INFO', 'vigilar', 'vieja')"
    )


def test_consulta_y_reserva_con_justificante(conn: psycopg.Connection, remoto: Conectar, directorios: Path) -> None:
    """La consulta HAY_CITA y la reserva completa en el hilo del trabajador, todo con el
    usuario remoto: consulta, recorrido, sesión de reserva, cita, búsqueda desactivada,
    justificante subido (sin poder leerlo) y copia local borrada."""
    carpeta = directorios / "citas" / "20261220-101500-b1"
    carpeta.mkdir(parents=True)
    (carpeta / "justificante.png").write_bytes(b"\x89PNG\r\n\x1a\npng")
    (carpeta / "justificante.html").write_text("<p>justificante</p>", encoding="utf-8")
    b = Banco(conn, resultado_reserva(reserva.RESERVADA, justificante=str(carpeta)))
    busquedas.cambiar_motor(conn, "b1", "B")
    pantalla = Pantalla(respaldo=b.notificar)

    def ejecutor(c: psycopg.Connection, o: recorrido.Objetivo, e: recorrido.EstadoBusqueda, p: Any) -> None:
        recorrido.ejecutar(
            c, o, e, p, comprobar=lambda asn: Salida("83.58.51.9", asn), crear_sesion=lambda pf, d: b.sesion,
            notificar=b.notificar, en_segundo_plano=vigilar.gancho_reserva(pantalla, o, e, p, c, b.notificar),
        )

    with remoto() as rc:
        motores.arrancar(rc, "B", "0.0.0")
        co = vigilar.Coordinador(rc, ejecutor, notificar_de=lambda _c: b.notificar, pantalla=pantalla,
                                 conectar=remoto, motor="B")
        try:
            assert co.ciclo(b.params, vigilar.datetime.now(vigilar.UTC))[1] is True
            co.asentar()
            limite = time.monotonic() + 15
            while time.monotonic() < limite and (
                pantalla.en_curso() is not None
                or not any(a["titulo"].startswith("CITA RESERVADA") for a in b.avisos)
            ):
                time.sleep(0.02)
            co.asentar()
        finally:
            co.parar(5)
    assert any(a["titulo"].startswith("CITA RESERVADA") for a in b.avisos), b.avisos
    assert conn.execute("SELECT motor, justificante FROM sesion_reserva").fetchone() == ("B", "en_base")
    assert conn.execute("SELECT motor, png IS NOT NULL FROM justificante").fetchone() == ("B", True)
    assert conn.execute("SELECT count(*) FROM cita_reservada").fetchone() == (1,)
    assert conn.execute("SELECT activa FROM busqueda WHERE nombre = 'b1'").fetchone() == (False,)
    assert conn.execute("SELECT motor, fin IS NOT NULL FROM icp_recorrido").fetchall() == [("B", True)]
    assert not carpeta.exists()


def test_reconocimiento_breaker_avisos_y_logs(conn: psycopg.Connection, remoto: Conectar, directorios: Path) -> None:
    # Pedido a mano (como `perfil reconocer --motor B`), sin depender de la verificación
    # de los perfiles sembrados.
    rid = conn.execute(
        "INSERT INTO reconocimiento (perfil_id, perfil_version_id, origen, motor) "
        "SELECT perfil_id, id, 'cli', 'B' FROM perfil_version WHERE upper_inf(vigencia) "
        "ORDER BY perfil_id LIMIT 1 RETURNING id"
    ).fetchone()[0]  # type: ignore[index]
    with remoto() as c:
        # Reconocimiento: la cola, empezar, terminar y la verificación (sin bajarla).
        r = reconocimientos.siguiente(c, "B")
        assert r is not None and r.id == rid
        assert reconocimientos.empezar(c, rid)
        antes = conn.execute(
            "SELECT verificacion, verificado FROM perfil_version WHERE id = %s", (r.perfil_version_id,)
        ).fetchone()
        try:
            perfiles.subir_verificacion(c, r.perfil_version_id, VERIFICACIONES[1])
        finally:  # los perfiles sembrados no se vacían entre tests
            conn.execute("UPDATE perfil_version SET verificacion = %s, verificado = %s WHERE id = %s",
                         (*antes, r.perfil_version_id))  # type: ignore[misc]
        assert reconocimientos.terminar(c, rid, "coincide", paso="acEntrada")
        assert reconocimientos.abandonar(c, "B") == 0
        # Turno ante ICP y abandono al arrancar.
        permiso = intervalo.reservar(c, "vigilar", None, sesion_nueva=True, motor="B")
        intervalo.terminar(c, permiso)
        intervalo.abandonar(c, "B")
        # Breaker (LOCK TABLE) y problemas, también el «parado» de otro motor.
        breaker.abrir(c, "WAF_RECHAZO", 60, motor="B")
        assert breaker.cerrar(c, motor="B")
        a = problemas.activar(c, problemas.WAF, 3600, {"x": 1}, motor="B")
        problemas.avisado(c, a.id)
        problemas.activar(c, problemas.PARADO, 3600, {}, motor="NAS")
        assert len(problemas.resolver(c, problemas.WAF, problemas.PARADO, motor="B")) == 1
        problemas.resolver(c, problemas.PARADO, motor="NAS")
        # Aviso registrado (el registrador nunca lanza: se mira la tabla).
        avisos.registrador(c)(avisos.Intento("estado", 3, "prueba remota", None))
        # Salida: IP y ASN vistos.
        motores.comprobar_salida(c, "B", lambda asn: Salida("83.58.51.10", 3352), 3352)
        motores.latir(c, "B")
    assert conn.execute("SELECT estado FROM reconocimiento WHERE id = %s", (rid,)).fetchone() == ("coincide",)
    assert conn.execute("SELECT count(*) FROM aviso WHERE titulo = 'prueba remota'").fetchone() == (1,)
    assert conn.execute("SELECT host(ip_salida) FROM motor WHERE nombre = 'B'").fetchone() == ("83.58.51.10",)
    # Logs: el manejador con COPY y su propia conexión remota.
    h = logs.BaseDatos("B", orden="vigilar", conectar=remoto)
    try:
        h.emit(logs.logging.LogRecord("cita_watcher.vigilar", logs.logging.INFO, __file__, 1, "desde B", None, None))
        assert h.vaciar(10)
    finally:
        h.close()
    assert h.descartadas == 0
    assert conn.execute("SELECT motor FROM log_motor WHERE mensaje = 'desde B'").fetchone() == ("B",)


def test_salud_y_justificante_con_el_usuario_remoto(
    conn: psycopg.Connection, remoto: Conectar, directorios: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with remoto() as c:
        usuario, clave = c.info.user, c.info.password
    monkeypatch.setenv("PGUSER", usuario)
    monkeypatch.setenv("PGPASSWORD", clave)
    ok, texto = salud.comprobar()
    assert ok, texto
    # Subir dos veces el mismo justificante, sin poder leer la tabla.
    Banco(conn, resultado_reserva(reserva.RESERVADA))  # titular y búsqueda b1
    [(cid,)] = conn.execute(
        "INSERT INTO consulta (busqueda_id, inicio, fin, estado) SELECT id, now(), now(), 'HAY_CITA' "
        "FROM busqueda WHERE nombre = 'b1' RETURNING id"
    ).fetchall()
    carpeta = directorios / "citas" / "20261220-101500-b1"
    carpeta.mkdir(parents=True)
    (carpeta / "justificante.html").write_text("<p>j</p>", encoding="utf-8")
    with remoto() as c:
        citas.abrir_sesion(c, cid)
        citas.cerrar_sesion(c, cid, resultado="confirmada", paso="acGrabarCita", detalle=None,
                            dir_capturas=str(carpeta))
        justificantes.subir(c, cid, str(carpeta), "B", directorios / "citas")
        justificantes.subir(c, cid, str(carpeta), "B", directorios / "citas")
        assert citas.cerrar_por_plazo(c, cid) is False  # ya cerrada
        assert justificantes.pendientes(c, "B") == []
    assert conn.execute("SELECT count(*) FROM justificante").fetchone() == (1,)
