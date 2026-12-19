"""Comprobación de salud (healthcheck del contenedor).

- Base de datos accesible y esquema igual al que espera la imagen (paso 1a).
- Parámetros de la tabla `parametro` válidos.
- Vigilancia al día (paso 1c): cada búsqueda activa que esté dentro de su ventana debe
  tener una consulta más reciente que dos veces la cadencia máxima de la franja actual más
  un margen. No cuenta si el breaker está abierto ni si la última fue HAY_CITA (la sesión
  está en manos de la persona).
- Avisos que no hacen fallar el healthcheck: breaker abierto, problemas de los avisos de
  estado aún abiertos (`aviso_problema`, 0009) y caducidad próxima del certificado
  intermedio de RapidSSL (docs/contexto.md, «Certificado de ICP»).
- Desde la 0032 (fase 4a), solo lo de este motor (CITA_MOTOR): su breaker y sus búsquedas.
"""

from __future__ import annotations

import os
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg

from cita_watcher import breaker, config, db, planificador, problemas, recorrido
from cita_watcher.datos import consultas, parametros
from cita_watcher.errores import ErrorConfiguracion, ErrorMigracion
from cita_watcher.tiempo import local

MARGEN_S = 120  # sobre dos veces la cadencia máxima de la franja
AVISO_CERTIFICADO = timedelta(days=60)
CERTIFICADO_POR_DEFECTO = "/app/certs/RapidSSL_TLS_RSA_CA_G1.pem"


def _vigilancia(conn: psycopg.Connection, ahora: datetime) -> tuple[list[str], list[str]]:
    """(problemas que hacen fallar el healthcheck, avisos)."""
    params = parametros.cargar(conn)
    motor = config.motor()
    hasta = breaker.abierto_hasta(conn, motor)
    if hasta is not None:
        return [], [f"breaker abierto hasta {local(hasta)}"]
    problemas: list[str] = []
    franja = planificador.franja_actual(ahora, params.franjas, params.por_defecto)
    limite = timedelta(seconds=2 * franja.max_s + MARGEN_S)
    for obj in recorrido.objetivos(conn, motor=motor):
        if not planificador.en_ventana(obj.horario, ahora):
            continue
        ultima = consultas.ultima(conn, obj.busqueda_id)
        if ultima is None:
            continue  # aún no ha consultado nunca (recién activada)
        estado, _ = consultas.racha(conn, obj.busqueda_id)
        if estado == "HAY_CITA":
            continue
        if ahora - ultima > limite:
            problemas.append(
                f"{obj.nombre}: última consulta {local(ultima)}, más antigua de lo previsto "
                f"para la franja {franja.nombre}"
            )
    return problemas, []


def _certificado(ahora: datetime) -> list[str]:
    ruta = Path(os.environ.get("CITA_CERT_INTERMEDIO", CERTIFICADO_POR_DEFECTO))
    if not ruta.is_file():
        return []
    try:
        salida = subprocess.run(
            ["openssl", "x509", "-enddate", "-noout", "-in", str(ruta)],
            capture_output=True, text=True, timeout=10, check=True,
        ).stdout
        fecha = " ".join(salida.strip().removeprefix("notAfter=").split())
        caduca = datetime.strptime(fecha, "%b %d %H:%M:%S %Y GMT").replace(tzinfo=UTC)
    except (OSError, subprocess.SubprocessError, ValueError):
        return ["no se pudo leer la caducidad del certificado intermedio"]
    if caduca - ahora < AVISO_CERTIFICADO:
        return [f"el certificado intermedio de RapidSSL caduca el {caduca:%Y-%m-%d}: revisar"]
    return []


def comprobar() -> tuple[bool, str]:
    ahora = datetime.now(UTC)
    try:
        with db.conectar(connect_timeout=5) as conn:
            db.comprobar_migraciones(conn)
            fallos, avisos = _vigilancia(conn, ahora)
            abiertos = problemas.abiertos(conn)
    except psycopg.Error as exc:
        return False, f"base de datos no accesible ({type(exc).__name__})"
    except ErrorMigracion as exc:
        return False, str(exc)
    except ErrorConfiguracion as exc:
        return False, f"configuración no válida: {exc}"
    if fallos:
        return False, "; ".join(fallos)
    if abiertos:
        avisos.append("problemas abiertos: " + ", ".join(f"{c} desde {local(d)}" for c, d in abiertos))
    return True, "; ".join(["base de datos accesible y esquema al día", *avisos, *_certificado(ahora)])
