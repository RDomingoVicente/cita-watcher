"""Reglas de CLAUDE.md comprobadas sobre el código fuente (análisis con ast).

Nada de navegar hacia atrás o recargar, scripts de inicio, stealth, proxies ni cambios
de navigator.webdriver; PermisoRecorrido solo lo construye intervalo.reservar; el botón
de Cl@ve solo se nombra en el clasificador (para reconocer acInfo), nunca para pulsarlo.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[1] / "src" / "cita_watcher"
FICHEROS = sorted(SRC.rglob("*.py"))

NOMBRES_PROHIBIDOS = {
    "go_back", "go_forward", "reload", "add_init_script", "expose_function", "expose_binding",
    "proxy", "set_extra_http_headers", "user_agent",
}
TEXTOS_PROHIBIDOS = ("webdriver", "stealth", "captcha_solver", "2captcha", "anticaptcha")


def _docstrings(arbol: ast.AST) -> set[int]:
    ids: set[int] = set()
    for nodo in ast.walk(arbol):
        if isinstance(nodo, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            cuerpo = nodo.body
            if cuerpo and isinstance(cuerpo[0], ast.Expr) and isinstance(cuerpo[0].value, ast.Constant):
                ids.add(id(cuerpo[0].value))
    return ids


def _relativo(f: Path) -> str:
    return str(f.relative_to(SRC))


@pytest.mark.parametrize("fichero", FICHEROS, ids=_relativo)
def test_sin_apis_prohibidas(fichero: Path) -> None:
    arbol = ast.parse(fichero.read_text(encoding="utf-8"))
    docstrings = _docstrings(arbol)
    for nodo in ast.walk(arbol):
        if isinstance(nodo, ast.Attribute):
            assert nodo.attr not in NOMBRES_PROHIBIDOS, f"{nodo.attr} en {_relativo(fichero)}:{nodo.lineno}"
        elif isinstance(nodo, ast.Name):
            assert nodo.id not in NOMBRES_PROHIBIDOS, f"{nodo.id} en {_relativo(fichero)}:{nodo.lineno}"
        elif isinstance(nodo, ast.keyword) and nodo.arg:
            assert nodo.arg not in NOMBRES_PROHIBIDOS, f"{nodo.arg}= en {_relativo(fichero)}"
        elif isinstance(nodo, (ast.Import, ast.ImportFrom)):
            modulos = [a.name for a in nodo.names] + [getattr(nodo, "module", None) or ""]
            assert not any("stealth" in m for m in modulos), _relativo(fichero)
        elif isinstance(nodo, ast.Constant) and isinstance(nodo.value, str) and id(nodo) not in docstrings:
            texto = nodo.value.lower()
            for prohibido in TEXTOS_PROHIBIDOS:
                assert prohibido not in texto, f"«{prohibido}» en {_relativo(fichero)}:{nodo.lineno}"


def test_permiso_recorrido_solo_desde_intervalo() -> None:
    for fichero in FICHEROS:
        if fichero.name == "intervalo.py":
            continue
        for nodo in ast.walk(ast.parse(fichero.read_text(encoding="utf-8"))):
            if isinstance(nodo, ast.Call):
                nombre = getattr(nodo.func, "id", None) or getattr(nodo.func, "attr", None)
                assert nombre != "PermisoRecorrido", f"PermisoRecorrido construido en {_relativo(fichero)}"


def test_boton_clave_solo_en_el_clasificador() -> None:
    for fichero in FICHEROS:
        if fichero.name == "clasificador.py":
            continue
        assert "btnAccesoClave" not in fichero.read_text(encoding="utf-8"), _relativo(fichero)


def test_cliente_unico_acceso_a_playwright() -> None:
    """Solo el paquete icp importa Playwright (el flujo, en el paso siguiente, usa el cliente)."""
    for fichero in FICHEROS:
        if "playwright" in fichero.read_text(encoding="utf-8") and fichero.parent.name != "icp":
            raise AssertionError(f"Playwright fuera de icp/: {_relativo(fichero)}")
