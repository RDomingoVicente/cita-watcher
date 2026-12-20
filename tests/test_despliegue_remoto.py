"""Fase 4e de la etapa 4: lo que se puede comprobar sin NAS ni Podman de los ficheros de
despliegue de los motores remotos (deploy/postgres/, deploy/podman/, compose.yaml y
actualizar). El TLS, pg_hba y Podman de verdad los prueba el usuario en el despliegue."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

DEPLOY = Path(__file__).resolve().parent.parent / "deploy"
SCRIPTS = [
    DEPLOY / "actualizar",
    DEPLOY / "postgres" / "ssl.sh",
    DEPLOY / "podman" / "comun.sh",
    DEPLOY / "podman" / "instalar",
    DEPLOY / "podman" / "actualizar",
    DEPLOY / "podman" / "certificado",
]


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda p: str(p.relative_to(DEPLOY)))
def test_sintaxis_de_los_scripts(script: Path) -> None:
    subprocess.run(["sh", "-n", str(script)], check=True)


def _reglas_hba() -> list[list[str]]:
    lineas = (DEPLOY / "postgres" / "pg_hba.conf").read_text(encoding="utf-8").splitlines()
    return [ln.split() for ln in lineas if ln.strip() and not ln.lstrip().startswith("#")]


def test_pg_hba_los_motores_solo_con_tls() -> None:
    reglas = _reglas_hba()
    de_motor = [r for r in reglas if len(r) > 2 and r[2] == "+cita_motor"]
    assert de_motor == [
        ["hostssl", "all", "+cita_motor", "all", "scram-sha-256"],
        ["host", "all", "+cita_motor", "all", "reject"],
    ]
    # Antes de cualquier regla general que pudiera dejarlos entrar sin TLS.
    primera_general = next(i for i, r in enumerate(reglas) if r[0] == "host" and r[2] == "all" and r[-1] != "reject")
    assert reglas.index(de_motor[1]) < primera_general
    assert not any(r[-1] in ("trust", "password", "md5") for r in reglas if r[0] != "local")
    # Por el puerto publicado (la puerta de enlace) solo los motores; dentro de la red,
    # watcher y cms; nada más.
    assert reglas[-3:] == [
        ["host", "all", "all", "10.203.70.1/32", "reject"],
        ["host", "all", "all", "10.203.70.0/24", "scram-sha-256"],
        ["host", "all", "all", "all", "reject"],
    ]


def test_la_subred_del_compose_es_la_del_pg_hba() -> None:
    compose = (DEPLOY / "compose.yaml").read_text(encoding="utf-8")
    red = compose.split("\nnetworks:\n", 1)[1]
    assert "subnet: 10.203.70.0/24" in red and "gateway: 10.203.70.1" in red


def test_compose_publica_la_base_solo_en_el_tailnet() -> None:
    compose = (DEPLOY / "compose.yaml").read_text(encoding="utf-8")
    db = compose.split("\n  db:\n", 1)[1].split("\n  watcher:\n", 1)[0]
    puertos = re.findall(r'- "([^"]*):5432"', db)
    assert puertos == ["${NOVNC_BIND}:${PG_PUERTO_REMOTO:-5432}"]  # sin el 127.0.0.1:5435
    assert 'entrypoint: ["sh", "/cita/ssl.sh"]' in db and 'command: ["postgres"]' in db
    assert "./postgres:/cita:ro" in db and "./certs:/certs:ro" in db
    assert "0.0.0.0" not in compose.replace("nunca 0.0.0.0", "").replace("nunca en 0.0.0.0", "")


def test_quadlet_todo_se_rellena() -> None:
    plantilla = (DEPLOY / "podman" / "cita-motor.container.in").read_text(encoding="utf-8")
    comun = (DEPLOY / "podman" / "comun.sh").read_text(encoding="utf-8")
    marcas = set(re.findall(r"@([A-Z_]+)@", plantilla))
    assert marcas == {"IMAGEN", "DIR", "MEMORIA", "NAS_NOMBRE", "NAS_TS_IP", "TS_IP"}
    for marca in marcas:
        assert f"s|@{marca}@|" in comun, marca
    assert "PGSSLMODE=verify-full" in plantilla
    assert "CITA_JUSTIFICANTE_LOCAL=borrar" in plantilla and "CITA_LOGS_BASE=1" in plantilla
    assert "UserNS=keep-id:uid=10001,gid=10001" in plantilla
    assert "0.0.0.0" not in plantilla.replace("nunca 0.0.0.0", "")
    assert re.search(r"^PublishPort=@TS_IP@:", plantilla, re.MULTILINE)
    # Podman rechaza uid=/gid= en Tmpfs= («unknown mount option», 20/12/2026).
    tmpfs = re.findall(r"^Tmpfs=.*$", plantilla, re.MULTILINE)
    assert tmpfs and not any("uid=" in t or "gid=" in t for t in tmpfs)
    assert "destination=/home/app" in plantilla and "chown=true" in plantilla


def test_env_de_ejemplo_sin_comillas_ni_secretos() -> None:
    env = (DEPLOY / "podman" / ".env.example").read_text(encoding="utf-8")
    valores = dict(ln.split("=", 1) for ln in env.splitlines() if ln and not ln.startswith("#"))
    assert not any(v.startswith(("'", '"')) for v in valores.values())  # Podman no las quita
    for secreto in ("PGPASSWORD", "CITA_CLAVE_DATOS", "NTFY_TOKEN", "VNC_PASSWORD"):
        assert valores[secreto] == "", secreto
    assert valores["PGUSER"].startswith("cita_motor_")
    assert valores["CITA_MOTOR"] == "TPV-BAR-RESTAURANTE"


def test_el_remoto_nunca_usa_el_dueno_de_la_base() -> None:
    comun = (DEPLOY / "podman" / "comun.sh").read_text(encoding="utf-8")
    assert "cita_motor_*) ;;" in comun


def test_actualizar_del_nas_para_con_remotos_vivos() -> None:
    texto = (DEPLOY / "actualizar").read_text(encoding="utf-8")
    assert "remotos_vivos" in texto and "FORZAR" in texto
    # La comprobación va antes de la copia y la migración.
    resto = texto.split('vivos="$(remotos_vivos)"', 1)[1]
    assert resto.index("exit 1") < resto.index("copia_base") < resto.index("migrar")
