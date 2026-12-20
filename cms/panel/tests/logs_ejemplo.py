"""Logs ficticios de los motores en la tabla `log_motor` (fase 2d-3b; en la base desde la 4c).

Los usan los tests del CMS y `herramientas/cms.sh ejemplos|linea` (dentro del contenedor
del CMS, con la conexión de superusuario a la base local):

    python -m panel.tests.logs_ejemplo                       ayer y hoy (se sustituyen)
    python -m panel.tests.logs_ejemplo linea [NIVEL] [texto]   una línea ahora (directo)
"""

from __future__ import annotations

import sys
from datetime import UTC, date, datetime, time, timedelta

import psycopg

from cita_watcher.tiempo import MADRID

MOTOR = "NAS"
BUSQUEDA = "burgos-huella"
OTRA = "badajoz-huella"
TRAZA = 'Traceback (most recent call last):\n  File "recorrido.py", line 1, in ejecutar\nTimeoutError: página lenta'

Fila = tuple[datetime, str, str, str, str | None, str, str | None, str]  # instante, nivel, …, motor


def linea(instante: datetime, nivel: str, componente: str, mensaje: str, busqueda: str | None = None,
          orden: str = "vigilar", traza: str | None = None, motor: str = MOTOR) -> Fila:
    return (instante, nivel, componente, mensaje, busqueda, orden, traza, motor)


def _dia(d: date, hasta: datetime | None) -> list[Fila]:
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
    if hasta is not None:
        filas = [f for f in filas if f[0] <= hasta]
    return sorted(filas, key=lambda f: f[0])


def insertar(conn: psycopg.Connection, filas: list[Fila]) -> None:
    with conn.cursor() as cur:
        cur.executemany(
            "INSERT INTO log_motor (instante, nivel, componente, mensaje, busqueda, orden, traza, motor, recibido) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, clock_timestamp() - interval '1 minute')",
            filas,
        )


def escribir(conn: psycopg.Connection, ahora: datetime | None = None) -> dict[date, list[Fila]]:
    """Ayer y hoy (hasta ahora, más una línea de hace 10 min). Borra antes todo `log_motor`."""
    ahora = (ahora or datetime.now(MADRID)).astimezone(MADRID)
    hoy, ayer = ahora.date(), ahora.date() - timedelta(days=1)
    por_dia = {
        ayer: _dia(ayer, None),
        hoy: _dia(hoy, ahora) + [linea(ahora - timedelta(minutes=10), "INFO", "vigilar",
                                       "aviso busquedas recibido; plan: 2 activa(s)")],
    }
    conn.execute("DELETE FROM log_motor")
    for filas in por_dia.values():
        insertar(conn, sorted(filas, key=lambda f: f[0]))
    return por_dia


def anadir(conn: psycopg.Connection, nivel: str = "INFO", mensaje: str = "línea de prueba",
           ahora: datetime | None = None, motor: str = MOTOR, recibida: bool = True) -> int:
    """Una línea de ahora; con `recibida`, ya fuera del margen del directo. Devuelve su id."""
    ahora = (ahora or datetime.now(UTC)).astimezone(MADRID)
    recibido = "clock_timestamp() - interval '1 minute'" if recibida else "clock_timestamp()"
    fila = conn.execute(
        "INSERT INTO log_motor (instante, nivel, componente, mensaje, busqueda, orden, motor, recibido) "
        f"VALUES (%s, %s, 'vigilar', %s, %s, 'vigilar', %s, {recibido}) RETURNING id",
        (ahora, nivel.upper(), mensaje, BUSQUEDA, motor),
    ).fetchone()
    return int(fila[0])


if __name__ == "__main__":
    with psycopg.connect(autocommit=True) as c:
        if len(sys.argv) >= 2 and sys.argv[1] == "linea":
            print("línea", anadir(c, *(sys.argv[2:4])))
        elif len(sys.argv) == 1:
            for d, filas in escribir(c).items():
                print(f"{d.isoformat()}: {len(filas)} líneas")
        else:
            print(__doc__, file=sys.stderr)
            sys.exit(2)
