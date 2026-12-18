"""Arranque del contenedor (docker/arranque.sh) y supervisord (docker/supervisord.conf).

Paso 1d en el NAS (docs/tareas/etapa-1-nas.md). Sin red ni ICP: arranque.sh se ejecuta con
CITA_ARRANQUE_SOLO_PREPARAR=1 (prepara y sale, sin lanzar supervisord) y con las rutas en
un directorio temporal.
"""

from __future__ import annotations

import configparser
import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

RAIZ = Path(__file__).resolve().parents[1]
ARRANQUE = RAIZ / "docker" / "arranque.sh"
SUPERVISORD = RAIZ / "docker" / "supervisord.conf"
CAPTCHA = RAIZ / "herramientas" / "novnc-captcha.html"
PASSWORD = "clave-vnc-de-prueba"

necesita_x11vnc = pytest.mark.skipif(shutil.which("x11vnc") is None, reason="sin x11vnc (va en la imagen)")


def arrancar(tmp: Path, **entorno: str) -> subprocess.CompletedProcess[str]:
    novnc = tmp / "novnc-src"
    novnc.mkdir(exist_ok=True)
    (novnc / "vnc.html").write_text("<html>noVNC</html>", encoding="utf-8")
    env = {
        "PATH": os.environ["PATH"],
        "CITA_ARRANQUE_SOLO_PREPARAR": "1",
        "CITA_SUPERVISOR_D": str(tmp / "supervisor.d"),
        "CITA_NOVNC_WEB": str(tmp / "web"),
        "CITA_NOVNC_SRC": str(novnc),
        "CITA_CAPTCHA_HTML": str(CAPTCHA),
        "CITA_VNC_PASSFILE": str(tmp / "vncpass"),
        "CITA_NOVNC_CERT": str(tmp / "certs" / "server.crt"),
        "CITA_NOVNC_KEY": str(tmp / "certs" / "server.key"),
        **entorno,
    }
    return subprocess.run(["sh", str(ARRANQUE)], env=env, capture_output=True, text=True, timeout=30, check=True)


def test_sin_password_no_prepara_vnc(tmp_path: Path) -> None:
    r = arrancar(tmp_path)
    assert "sin VNC_PASSWORD no se arranca noVNC" in r.stderr
    assert list((tmp_path / "supervisor.d").iterdir()) == []
    assert not (tmp_path / "vncpass").exists()
    assert not (tmp_path / "web").exists()


@necesita_x11vnc
def test_con_password_prepara_vnc_y_captcha_sin_tls(tmp_path: Path) -> None:
    r = arrancar(tmp_path, VNC_PASSWORD=PASSWORD)
    web = tmp_path / "web"
    assert (web / "vnc.html").exists()
    assert (web / "captcha.html").read_text(encoding="utf-8") == CAPTCHA.read_text(encoding="utf-8")
    conf = (tmp_path / "supervisor.d" / "vnc.conf").read_text(encoding="utf-8")
    assert "-localhost" in conf and f"-rfbauth {tmp_path / 'vncpass'}" in conf
    assert "--cert" not in conf and "--ssl-only" not in conf
    assert "noVNC sin TLS" in r.stderr
    # La contraseña nunca en claro: ni en la configuración ni en la salida.
    assert PASSWORD not in conf and PASSWORD not in r.stdout + r.stderr
    modo = stat.S_IMODE((tmp_path / "vncpass").stat().st_mode)
    assert modo & 0o077 == 0, oct(modo)


@necesita_x11vnc
def test_con_certificado_websockify_va_con_tls(tmp_path: Path) -> None:
    certs = tmp_path / "certs"
    certs.mkdir()
    (certs / "server.crt").write_text("certificado", encoding="utf-8")
    (certs / "server.key").write_text("clave", encoding="utf-8")
    r = arrancar(tmp_path, VNC_PASSWORD=PASSWORD)
    conf = (tmp_path / "supervisor.d" / "vnc.conf").read_text(encoding="utf-8")
    assert f"--ssl-only --cert {certs / 'server.crt'} --key {certs / 'server.key'}" in conf
    assert "noVNC con TLS" in r.stdout


@necesita_x11vnc
def test_vnc_conf_es_valido_para_supervisord(tmp_path: Path) -> None:
    arrancar(tmp_path, VNC_PASSWORD=PASSWORD)
    c = configparser.RawConfigParser()
    c.read(tmp_path / "supervisor.d" / "vnc.conf", encoding="utf-8")
    assert set(c.sections()) == {"program:x11vnc", "program:websockify"}
    assert int(c["program:x11vnc"]["priority"]) < int(c["program:websockify"]["priority"])
    assert "/tmp/.X11-unix/X99" in c["program:x11vnc"]["command"]  # espera a Xvfb (02/12/2026)
    assert "6080 localhost:5900" in c["program:websockify"]["command"]


def leer_supervisord() -> configparser.RawConfigParser:
    c = configparser.RawConfigParser()
    c.read(SUPERVISORD, encoding="utf-8")
    return c


def test_supervisord_arranca_xvfb_antes_que_vigilar_con_display() -> None:
    c = leer_supervisord()
    xvfb, vigilar = c["program:xvfb"], c["program:vigilar"]
    assert "Xvfb :99" in xvfb["command"] and "%(ENV_CITA_PANTALLA)s" in xvfb["command"]
    assert "-nolisten tcp" in xvfb["command"]
    assert int(xvfb["priority"]) < int(vigilar["priority"])
    assert vigilar["environment"] == 'DISPLAY=":99"'
    assert vigilar["command"] == "python -m cita_watcher vigilar"


def test_parada_de_vigilar_dentro_del_plazo_de_supervisord() -> None:
    """Fase 3b: con SIGTERM, vigilar espera a sus trabajadores hasta PARADA_S; supervisord
    no puede matarlo antes. Pasado su plazo, SIGKILL al grupo (también a los Firefox)."""
    from cita_watcher import vigilar

    v = leer_supervisord()["program:vigilar"]
    assert v["stopsignal"] == "TERM"
    assert vigilar.PARADA_S + 5 <= int(v["stopwaitsecs"])
    assert v["stopasgroup"] == "true" and v["killasgroup"] == "true"


def test_supervisord_incluye_lo_que_genera_arranque() -> None:
    c = leer_supervisord()
    assert c["include"]["files"] == "/tmp/cita-supervisor.d/*.conf"
    assert "/tmp/cita-supervisor.d" in ARRANQUE.read_text(encoding="utf-8")  # valor por defecto
    # VNC nunca en el fichero fijo: solo lo genera arranque.sh si hay VNC_PASSWORD.
    assert "program:x11vnc" not in c.sections() and "program:websockify" not in c.sections()


def test_tini_es_el_pid_1_del_contenedor() -> None:
    """v0.3.5: con supervisord como PID 1, cada cierre de Firefox dejaba «reaped unknown
    pid» en el log. tini recoge los huérfanos y supervisord queda detrás."""
    dockerfile = (RAIZ / "Dockerfile").read_text(encoding="utf-8")
    assert 'ENTRYPOINT ["/usr/bin/tini", "--"]' in dockerfile
    assert " tini " in dockerfile.split("apt-get install", 1)[1].split("rm -rf", 1)[0] + " "
