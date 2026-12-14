"""Navegador de cada recorrido: plantilla de perfil con el intermedio de ICP (sin red).

Lo que no se puede probar aquí (el CI no contacta con ICP) es que ICP real cargue con
este perfil: eso lo verifica el usuario con herramientas/prueba_icp_real.py.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import ssl
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest

pytest.importorskip("invisible_playwright")

from cita_watcher import perfiles  # noqa: E402
from cita_watcher.errores import ErrorConfiguracion  # noqa: E402
from cita_watcher.icp import navegador  # noqa: E402
from cita_watcher.icp.cliente import ClienteICP  # noqa: E402
from cita_watcher.icp.flujo import recorrer  # noqa: E402
from cita_watcher.icp.intervalo import PermisoRecorrido  # noqa: E402

from .servidor_icp import Servidor  # noqa: E402

RAIZ = Path(__file__).resolve().parents[1]
# En el repo, docker/certs/; en la imagen (sin docker/ ni Dockerfile), /app/certs/ y la
# huella en CITA_HUELLA_RAPIDSSL.
PEMS = (RAIZ / "docker" / "certs" / "RapidSSL_TLS_RSA_CA_G1.pem", Path("/app/certs/RapidSSL_TLS_RSA_CA_G1.pem"))
NOMBRE_CERT = "RapidSSL TLS RSA CA G1"
_ids = iter(range(3_000_000, 4_000_000))


def huella(pem: str) -> str:
    return hashlib.sha256(ssl.PEM_cert_to_DER_cert(pem)).hexdigest()


def huella_fijada() -> str:
    dockerfile = RAIZ / "Dockerfile"
    if dockerfile.is_file():
        m = re.search(r"^ARG HUELLA_RAPIDSSL=([0-9a-f]{64})$", dockerfile.read_text(), re.M)
        assert m, "falta ARG HUELLA_RAPIDSSL en el Dockerfile"
        return m.group(1)
    if os.environ.get("CITA_HUELLA_RAPIDSSL"):
        return os.environ["CITA_HUELLA_RAPIDSSL"]
    pytest.skip("sin Dockerfile ni CITA_HUELLA_RAPIDSSL")


def pem() -> Path:
    for p in PEMS:
        if p.is_file():
            return p
    pytest.skip("sin el PEM del intermedio")


def plantilla_o_saltar() -> Path:
    try:
        return navegador.plantilla_perfil()
    except ErrorConfiguracion:
        pytest.skip("sin plantilla de perfil de Firefox (se crea en la imagen)")


def test_pem_del_repo_coincide_con_la_huella_fijada() -> None:
    assert huella(pem().read_text()) == huella_fijada()


def test_plantilla_con_el_intermedio_y_sin_confianza_de_raiz() -> None:
    plantilla = plantilla_o_saltar()
    if shutil.which("certutil") is None:
        pytest.skip("sin certutil")
    lista = subprocess.run(["certutil", "-L", "-d", f"sql:{plantilla}"], capture_output=True, text=True, check=True)
    lineas = [l for l in lista.stdout.splitlines() if l.startswith(NOMBRE_CERT)]
    assert len(lineas) == 1 and lineas[0].split()[-1] == ",,", lista.stdout  # solo para completar la cadena
    exportado = subprocess.run(["certutil", "-L", "-d", f"sql:{plantilla}", "-n", NOMBRE_CERT, "-a"],
                         capture_output=True, text=True, check=True).stdout
    assert huella(exportado) == huella_fijada()


def test_sin_plantilla_es_error_de_configuracion(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CITA_PERFIL_FIREFOX", str(tmp_path))
    with pytest.raises(ErrorConfiguracion):
        navegador.plantilla_perfil()


def test_perfil_nuevo_en_cada_recorrido_y_borrado_al_cerrar(monkeypatch: pytest.MonkeyPatch) -> None:
    plantilla_o_saltar()
    creados: list[Path] = []
    original = navegador.tempfile.mkdtemp

    def mkdtemp(**kw: str) -> str:
        ruta = Path(original(**kw))
        if ruta.name.startswith("cita-firefox-"):
            creados.append(ruta)
        return str(ruta)        

    monkeypatch.setattr(navegador.tempfile, "mkdtemp", mkdtemp)
    for _ in range(2):
        with navegador.contexto_recorrido() as contexto:
            assert (creados[-1] / "cert9.db").is_file()
            assert not contexto.cookies()
    assert len(creados) == 2 and creados[0] != creados[1]
    assert not any(d.exists() for d in creados)


def test_recorrido_hasta_acinfo_con_el_navegador_del_recorrido() -> None:
    plantilla_o_saltar()
    perfil = perfiles.cargar_toml("burgos-huella-tie", RAIZ / "perfiles")
    servidor = Servidor()
    with navegador.contexto_recorrido() as contexto:
        contexto.route("**/*", servidor)  # antes que el del cliente (ver icp/cliente.py)
        c = ClienteICP(contexto, PermisoRecorrido(next(_ids), datetime.now(UTC), "probar"), pausa_s=(0, 0))
        r = recorrer(c, perfil, None, "acInfo")
    assert (r.estado, r.paso_alcanzado) == (None, "acInfo")
    assert not c.violaciones

# --- tamaño de pantalla (CITA_PANTALLA, 27/11/2026) -------------------------------------


@pytest.mark.parametrize(("texto", "tamano"), [("1920x1080", (1920, 1080)), (" 1280X1024 ", (1280, 1024)), ("", None)])
def test_pantalla_desde_el_entorno(monkeypatch: pytest.MonkeyPatch, texto: str, tamano: tuple[int, int] | None) -> None:
    monkeypatch.setenv("CITA_PANTALLA", texto)
    assert navegador.pantalla() == tamano


@pytest.mark.parametrize("texto", ["1920", "grande", "1920x", "19x10"])
def test_pantalla_no_valida(monkeypatch: pytest.MonkeyPatch, texto: str) -> None:
    monkeypatch.setenv("CITA_PANTALLA", texto)
    with pytest.raises(ErrorConfiguracion, match="CITA_PANTALLA"):
        navegador.pantalla()
