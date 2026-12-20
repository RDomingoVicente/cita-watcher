"""Recorrido completo por la CLI con un titular ficticio.

Comprueba que su NIE y su nombre no aparecen en ningún listado, mensaje ni log, ni
en claro en ninguna columna de la base. Única excepción permitida: el nombre en la
línea «Nombre:» de la confirmación interactiva del alta.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg
import pytest

from cita_watcher import cli, logs, recorrido, vigilar
from cita_watcher.datos import busquedas
from cita_watcher.datos.nie import palabras_nombre, sin_acentos
from cita_watcher.icp import reserva
from cita_watcher.icp.flujo import DatosEntrada
from cita_watcher.salida import Salida
from cita_watcher.trabajador import Pantalla

from .conftest import (
    EMAIL_FICTICIO,
    MOVIL_FICTICIO,
    NACIONALIDAD_FICTICIA,
    NIE_FICTICIO,
    NOMBRE_FICTICIO,
    respuestas,
)
from .coordinacion import coordinador
from .test_reserva import Banco, resultado_reserva


def fragmentos_prohibidos() -> list[str]:
    """NIE y sus cifras, palabras del nombre (con y sin acentos), móvil y email.

    Del email se prohíbe el valor completo y la parte local; el dominio se muestra en el
    enmascarado (f***@dominio), así que no se incluye.
    """
    palabras = [p for p in re.split(r"\s+", NOMBRE_FICTICIO) if len(p) >= 3]
    local_email = EMAIL_FICTICIO.split("@", 1)[0]
    return [
        NIE_FICTICIO,
        NIE_FICTICIO[1:8],
        *palabras,
        *palabras_nombre(NOMBRE_FICTICIO),
        MOVIL_FICTICIO,
        EMAIL_FICTICIO,
        local_email,
    ]


def comprobar_limpio(texto: str, donde: str) -> None:
    normal = sin_acentos(texto)
    for fragmento in fragmentos_prohibidos():
        assert fragmento not in texto and sin_acentos(fragmento) not in normal, (
            f"dato personal en {donde}"
        )


def test_flujo_completo_sin_datos_personales(
    conn: psycopg.Connection, entorno: str, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    # Logs JSON (fase 2d-3b): cada orden de la CLI los escribe aquí; se comprueban al final.
    # Y en log_motor (4c): la tabla entra en la comprobación de todo el esquema del final.
    monkeypatch.setenv("CITA_LOGS_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("CITA_LOGS_BASE", "1")
    monkeypatch.setattr(
        "builtins.input",
        respuestas("tf", "", NIE_FICTICIO, NOMBRE_FICTICIO, NACIONALIDAD_FICTICIA, "", "", MOVIL_FICTICIO, EMAIL_FICTICIO, "", "si"),
    )
    assert cli.main(["titular", "alta"]) == 0
    alta = capsys.readouterr()
    comprobar_limpio(alta.err, "stderr del alta")
    # En la confirmación: NIE enmascarado y nombre en claro solo en su línea.
    assert NIE_FICTICIO not in alta.out and NIE_FICTICIO[1:8] not in alta.out
    lineas_con_nombre = [linea for linea in alta.out.splitlines() if "Quintanilla" in linea]
    assert len(lineas_con_nombre) == 1 and lineas_con_nombre[0].strip().startswith("Nombre:")

    for orden in (
        ["busqueda", "alta", "--nombre", "huella-burgos-tf", "--perfil", "burgos-huella-tie", "--titular", "tf"],
        ["busqueda", "horario", "huella-burgos-tf", "--dias", "1-7", "--desde", "07:00", "--hasta", "23:00",
         "--intervalo", "20", "--jitter", "5"],
    ):
        assert cli.main(orden) == 0, orden

    # vigilar provisional en paralelo: recibe el aviso de la activación y relee el plan.
    # Nivel propio: cada orden de la CLI reconfigura el logging raíz a WARNING.
    logs.configurar()
    logging.getLogger("cita_watcher.vigilar").setLevel(logging.INFO)
    acumulado = capsys.readouterr()
    salida_out, salida_err = acumulado.out, acumulado.err
    with psycopg.connect(dbname=entorno, autocommit=True) as conn_vigilar:
        # Ejecutor falso: el test no toca ni la red ni ICP (vigilar real, desde el 1c).
        hilo = threading.Thread(
            target=vigilar.ejecutar, args=(conn_vigilar,),
            kwargs={"max_avisos": 1, "ejecutor": lambda *_: None},
        )
        hilo.start()
        limite = time.monotonic() + 10
        while "plan inicial" not in salida_err and time.monotonic() < limite:
            time.sleep(0.05)
            salida_err += capsys.readouterr().err
        assert "plan inicial: ninguna búsqueda activa" in salida_err  # ya escucha
        assert cli.main(["busqueda", "activar", "huella-burgos-tf"]) == 0
        hilo.join(timeout=10)
        assert not hilo.is_alive(), "vigilar no recibió el aviso"

    resto = [
        ["busqueda", "horario", "huella-burgos-tf", "--dias", "1-5", "--desde", "08:00", "--hasta", "14:30",
         "--intervalo", "12", "--jitter", "4", "--efectivo", "2099-01-05 08:00"],
        ["busqueda", "listar"],
        ["busqueda", "listar", "--titular", "tf"],
        ["busqueda", "horarios", "huella-burgos-tf"],
        ["busqueda", "horario", "huella-burgos-tf", "--cancelar-programado"],
        ["busqueda", "desactivar", "--titular", "tf"],
        ["busqueda", "activar", "--titular", "tf"],
        ["titular", "listar"],
        ["salud"],
    ]
    for orden in resto:
        assert cli.main(orden) == 0, orden
    # Errores: tampoco repiten datos.
    monkeypatch.setattr("builtins.input", respuestas("otro", "", NIE_FICTICIO))  # NIE duplicado
    assert cli.main(["titular", "alta"]) == 1
    monkeypatch.setattr("builtins.input", respuestas("tf"))
    assert cli.main(["titular", "baja", "tf"]) == 0

    final = capsys.readouterr()
    salida_out += final.out
    salida_err += final.err
    assert "huella-burgos-tf" in salida_out and "Y76*****" in salida_out
    assert "vigilar: consultas a ICP" in salida_err and "1 activa(s): huella-burgos-tf" in salida_err
    comprobar_limpio(salida_out, "stdout")
    comprobar_limpio(salida_err, "stderr/logs")
    ficheros = list((tmp_path / "logs").glob("*.jsonl"))
    assert ficheros, "no se escribieron logs JSON"
    json_logs = "".join(f.read_text(encoding="utf-8") for f in ficheros)
    assert "plan inicial" in json_logs
    comprobar_limpio(json_logs, "logs JSON")
    monkeypatch.delenv("CITA_LOGS_DIR")
    monkeypatch.delenv("CITA_LOGS_BASE")
    logs.configurar()  # suelta el fichero antes de que se borre tmp_path y vacía la cola de log_motor
    en_base = [f[0] for f in conn.execute("SELECT mensaje FROM log_motor WHERE motor = 'NAS'")]
    assert any("plan inicial" in m for m in en_base), "no se escribieron logs en log_motor"

    # Ninguna columna de ninguna tabla contiene los datos en claro (titular ya borrado,
    # pero se comprueba igual todo el esquema).
    tablas = [
        f[0]
        for f in conn.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"
        )
    ]
    for tabla in tablas:
        for (fila,) in conn.execute(f'SELECT t::text FROM "{tabla}" t'):
            comprobar_limpio(fila, f"tabla {tabla}")


def test_titular_cifrado_en_la_base(conn: psycopg.Connection, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "builtins.input",
        respuestas("tf", "", NIE_FICTICIO, NOMBRE_FICTICIO, NACIONALIDAD_FICTICIA, "", "", MOVIL_FICTICIO, EMAIL_FICTICIO, "", "si"),
    )
    assert cli.main(["titular", "alta"]) == 0
    for (fila,) in conn.execute("SELECT t::text FROM titular t"):
        comprobar_limpio(fila, "tabla titular")


@pytest.mark.parametrize("caso", ["parada", "fallo_de_la_reserva"])
def test_reserva_en_su_trabajador_sin_datos_personales(
    conn: psycopg.Connection, entorno: str, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path, caso: str,
) -> None:
    """Fases 3a y 3b: la reserva en el hilo del trabajador de su búsqueda (sus logs y sus
    avisos) tampoco deja datos del titular, ni cuando falla con un error que los lleva en el
    mensaje. Con el coordinador y la consulta real de recorrido (sesión falsa)."""
    monkeypatch.setenv("CITA_LOGS_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("CITA_CAPTURAS_DIR", str(tmp_path / "capturas"))
    monkeypatch.setenv("CITA_CITAS_DIR", str(tmp_path / "citas"))
    logs.configurar()
    logging.getLogger("cita_watcher").setLevel(logging.INFO)
    if caso == "parada":
        rr: Any = resultado_reserva(reserva.PARADA, paso="acOfertarCita", motivo="faltan elementos esperados")
    else:
        rr = psycopg.OperationalError(f"sin base para {NIE_FICTICIO} ({NOMBRE_FICTICIO})")
    b = Banco(conn, rr)
    pantalla = Pantalla(respaldo=b.notificar)

    def ejecutor(c: psycopg.Connection, o: recorrido.Objetivo, e: recorrido.EstadoBusqueda, p: Any) -> None:
        c.execute("DELETE FROM icp_recorrido")
        recorrido.ejecutar(
            c, o, e, p, comprobar=lambda asn: Salida("83.58.51.9", asn), crear_sesion=lambda pf, d: b.sesion,
            notificar=b.notificar, en_segundo_plano=vigilar.gancho_reserva(pantalla, o, e, p, c, b.notificar),
        )

    with coordinador(conn, ejecutor, b.notificar, pantalla=pantalla) as c:
        assert c.ciclo(b.params, datetime.now(UTC))[1] is True
        c.asentar()
        limite = time.monotonic() + 10
        while pantalla.en_curso() is not None and time.monotonic() < limite:
            time.sleep(0.01)
        c.asentar()
    assert b.avisos, "la reserva no avisó"
    salida = capsys.readouterr()
    comprobar_limpio(salida.out + salida.err, "stdout/stderr")
    comprobar_limpio(repr(b.avisos), "avisos")
    json_logs = "".join(f.read_text(encoding="utf-8") for f in (tmp_path / "logs").glob("*.jsonl"))
    assert "reserva" in json_logs
    comprobar_limpio(json_logs, "logs JSON")
    monkeypatch.delenv("CITA_LOGS_DIR")
    logs.configurar()


def test_detectar_sin_datos_personales(
    conn: psycopg.Connection, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    """Fase 3d: el aviso de una búsqueda en modo `detectar` sale antes de cerrar la sesión,
    con el ofuscador del titular, y ni él ni los logs llevan sus datos."""
    monkeypatch.setenv("CITA_LOGS_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("CITA_CAPTURAS_DIR", str(tmp_path / "capturas"))
    monkeypatch.setenv("CITA_CITAS_DIR", str(tmp_path / "citas"))
    logs.configurar()
    logging.getLogger("cita_watcher").setLevel(logging.INFO)
    b = Banco(conn, resultado_reserva(reserva.RESERVADA))
    busquedas.cambiar_accion(conn, "b1", busquedas.DETECTAR)
    b.objetivo = recorrido.objetivos(conn, nombre="b1")[0]
    b.sesion.datos = DatosEntrada(NIE_FICTICIO, NOMBRE_FICTICIO, "999", NACIONALIDAD_FICTICIA)
    c = recorrido.ejecutar(
        conn, b.objetivo, b.estado, b.params,
        comprobar=lambda asn: Salida("83.58.51.9", asn), crear_sesion=lambda p, d: b.sesion,
        notificar=b.notificar,
    )
    assert c.aviso and "solo aviso" in c.aviso and b.estado.sesion is None
    [aviso] = b.avisos
    assert NIE_FICTICIO not in aviso.pop("ofuscador").texto(NIE_FICTICIO)  # el del titular, no el genérico
    salida = capsys.readouterr()
    comprobar_limpio(salida.out + salida.err, "stdout/stderr")
    comprobar_limpio(repr(aviso), "avisos")
    json_logs = "".join(f.read_text(encoding="utf-8") for f in (tmp_path / "logs").glob("*.jsonl"))
    assert "solo aviso" in json_logs
    comprobar_limpio(json_logs, "logs JSON")
    monkeypatch.delenv("CITA_LOGS_DIR")
    logs.configurar()
