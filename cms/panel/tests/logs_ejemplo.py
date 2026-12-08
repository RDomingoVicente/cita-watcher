"""Logs ficticios del motor (fase 2d-3b), en el formato de src/cita_watcher/logs.py.

Solo la stdlib: lo usan los tests del CMS y `herramientas/cms.sh`, que lo lanza en el HP
(fuera del contenedor) para escribir en la carpeta que el CMS local monta en solo lectura.

    python3 cms/panel/tests/logs_ejemplo.py <dir>                      ayer y hoy
    python3 cms/panel/tests/logs_ejemplo.py <dir> linea [NIVEL] [texto]  una línea ahora (directo)
"""

from __future__ import annotations

import json
import sys
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

MADRID = ZoneInfo("Europe/Madrid")
BUSQUEDA = "burgos-huella"
OTRA = "badajoz-huella"
TRAZA = 'Traceback (most recent call last):\n  File "recorrido.py", line 1, in ejecutar\nTimeoutError: página lenta'


def _t(instante: datetime) -> str:
    return instante.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def linea(instante: datetime, nivel: str, componente: str, mensaje: str, busqueda: str | None = None,
          orden: str = "vigilar", traza: str | None = None) -> str:
    d: dict[str, str] = {"t": _t(instante), "nivel": nivel, "componente": componente, "orden": orden}
    if busqueda:
        d["busqueda"] = busqueda
    d["mensaje"] = mensaje
    if traza:
        d["traza"] = traza
    return json.dumps(d, ensure_ascii=False) + "\n"


def _dia(d: date, hasta: datetime | None) -> list[str]:
    """Un día corriente de `vigilar`: arranque, consultas de dos búsquedas, un aviso, un error."""
    def en(h: int, m: int, s: int = 0) -> datetime:
        return datetime.combine(d, time(h, m, s), tzinfo=MADRID)

    filas = [
        linea(en(0, 0, 5), "WARNING", "vigilar", "vigilar: consultas a ICP según las franjas de la tabla parametro"),
        linea(en(0, 0, 5), "INFO", "vigilar", f"plan inicial: 2 activa(s): {BUSQUEDA}, {OTRA}"),
    ]
    for h in range(7, 23):
        filas.append(linea(en(h, 2), "INFO", "recorrido", "SIN_CITA en acCitar (18.4 s)", BUSQUEDA))
        filas.append(linea(en(h, 31), "INFO", "recorrido", "SIN_CITA en acCitar (21.0 s)", OTRA))
    filas += [
        linea(en(9, 40), "WARNING", "breaker", "WAF_RECHAZO: breaker abierto 15 min (support ID 18446744073709551615)", BUSQUEDA),
        linea(en(9, 55), "INFO", "breaker", "breaker cerrado"),
        linea(en(12, 10), "ERROR", "recorrido", "ERROR_RED: la página no cargó", OTRA, traza=TRAZA),
        linea(en(13, 0), "INFO", "salida", "salida verificada: AS3352"),
        linea(en(18, 5), "INFO", "cli", "consulta de prueba", BUSQUEDA, orden="probar"),
    ]
    filas.sort(key=lambda x: json.loads(x)["t"])
    if hasta is not None:
        filas = [f for f in filas if json.loads(f)["t"] <= _t(hasta)]
    return filas


def escribir(base: Path, ahora: datetime | None = None) -> list[Path]:
    """Ayer y hoy (hasta ahora, más una línea de hace 10 min). Sobrescribe esos dos días."""
    ahora = (ahora or datetime.now(MADRID)).astimezone(MADRID)
    base.mkdir(parents=True, exist_ok=True)
    hoy, ayer = ahora.date(), ahora.date() - timedelta(days=1)
    escritos = []
    for d, filas in ((ayer, _dia(ayer, None)),
                     (hoy, _dia(hoy, ahora) + [linea(ahora - timedelta(minutes=10), "INFO", "vigilar",
                                                     "aviso busquedas recibido; plan: 2 activa(s)")])):
        f = base / f"{d.isoformat()}.jsonl"
        f.write_text("".join(sorted(filas, key=lambda x: json.loads(x)["t"])), encoding="utf-8")
        f.chmod(0o644)
        escritos.append(f)
    return escritos


def anadir(base: Path, nivel: str = "INFO", mensaje: str = "línea de prueba", ahora: datetime | None = None) -> Path:
    ahora = (ahora or datetime.now(MADRID)).astimezone(MADRID)
    f = base / f"{ahora.date().isoformat()}.jsonl"
    with f.open("a", encoding="utf-8") as fh:
        fh.write(linea(ahora, nivel.upper(), "vigilar", mensaje, BUSQUEDA))
    f.chmod(0o644)
    return f


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[2] == "linea":
        print(anadir(Path(sys.argv[1]), *(sys.argv[3:5])))
    elif len(sys.argv) == 2:
        base = Path(sys.argv[1])
        for f in escribir(base):
            print(f)
        base.chmod(0o755)
    else:
        print(__doc__, file=sys.stderr)
        sys.exit(2)
