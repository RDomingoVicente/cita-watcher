"""Motores (fase 4b de la etapa 4; motor 0032 y 0033, CMS 0012). Solo lectura: el alta de
un motor sigue en la CLI (`motor alta`, en el NAS); el CMS solo cambia el motor de una
búsqueda (`datos.busquedas.cambiar_motor`) y lo elige al pedir un reconocimiento.

Estado de cada motor según su latido (lo escribe el coordinador de `vigilar` en cada
vuelta, como mucho cada 60 s): «vivo» si es más reciente que el latido reciente del motor
(3 min), «sin latido» si es más viejo y «nunca arrancado» si no tiene.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta

import psycopg

import cita_watcher
from cita_watcher import motores
from cita_watcher.datos import parametros

VIVO = "vivo"
SIN_LATIDO = "sin_latido"
NUNCA = "nunca"


@dataclass
class Ficha:
    nombre: str
    sitio: str | None
    estado: str  # VIVO | SIN_LATIDO | NUNCA
    latido: datetime | None
    arranque: datetime | None
    version: str | None
    version_distinta: bool  # no es la del CMS
    ip_salida: str | None
    asn: int | None
    asn_esperado: int | None  # el del motor; None: el de asn.esperado
    salida_vista: datetime | None
    salida_mal: bool  # problema de salida abierto
    parado: bool  # aviso «Motor parado» abierto (0033)
    breaker_hasta: datetime | None
    aperturas_24h: int
    consultas_1h: int
    en_curso: int
    activas: int
    total: int
    busquedas: list[tuple[str, bool]] = field(default_factory=list)  # (nombre, activa)
    reconocimientos: int = 0  # en cola


def nombres(conn: psycopg.Connection) -> list[str]:
    return [f[0] for f in conn.execute("SELECT nombre FROM motor ORDER BY nombre")]


def fichas(conn: psycopg.Connection) -> list[Ficha]:
    filas = conn.execute(
        """
        SELECT m.nombre, m.sitio, m.latido, m.arranque, m.version, host(m.ip_salida), m.asn, m.asn_esperado,
               m.salida_vista,
               m.latido > clock_timestamp() - %(reciente)s,
               EXISTS (SELECT 1 FROM aviso_problema a WHERE a.clave = 'salida' AND a.motor = m.nombre
                       AND a.resuelto IS NULL),
               EXISTS (SELECT 1 FROM aviso_problema a WHERE a.clave = 'parado' AND a.motor = m.nombre
                       AND a.resuelto IS NULL),
               (SELECT max(e.abierto + e.espera) FROM breaker_evento e WHERE e.motor = m.nombre
                  AND e.cerrado IS NULL AND e.abierto + e.espera > clock_timestamp()),
               (SELECT count(*) FROM breaker_evento e WHERE e.motor = m.nombre
                  AND e.abierto > clock_timestamp() - interval '24 hours'),
               (SELECT count(*) FROM icp_recorrido r WHERE r.motor = m.nombre
                  AND r.inicio > clock_timestamp() - interval '1 hour'),
               (SELECT count(*) FROM reconocimiento c WHERE c.motor = m.nombre AND c.estado = 'pendiente'),
               -- En curso, como icp.intervalo.en_curso (el CMS no importa icp/): sin fin y más
               -- recientes que motor.consulta_max_s.
               (SELECT count(*) FROM icp_recorrido r WHERE r.motor = m.nombre AND r.fin IS NULL
                  AND r.inicio > clock_timestamp() - %(consulta_max)s)
        FROM motor m ORDER BY m.nombre
        """,
        {"reciente": motores.LATIDO_RECIENTE,
         "consulta_max": timedelta(seconds=parametros.cargar(conn).motor_consulta_max_s)},
    ).fetchall()
    por_motor: dict[str, list[tuple[str, bool]]] = {}
    for motor, nombre, activa in conn.execute("SELECT motor, nombre, activa FROM busqueda ORDER BY nombre"):
        por_motor.setdefault(motor, []).append((nombre, activa))
    resultado = []
    for (nombre, sitio, latido, arranque, version, ip, asn, asn_esperado, vista, vivo, salida_mal, parado,
         breaker_hasta, aperturas, consultas, reconocimientos, en_curso) in filas:
        busquedas = por_motor.get(nombre, [])
        resultado.append(Ficha(
            nombre=nombre, sitio=sitio, estado=VIVO if vivo else (SIN_LATIDO if latido else NUNCA),
            latido=latido, arranque=arranque, version=version,
            version_distinta=version is not None and version != cita_watcher.__version__,
            ip_salida=ip, asn=asn, asn_esperado=asn_esperado, salida_vista=vista, salida_mal=salida_mal,
            parado=parado, breaker_hasta=breaker_hasta, aperturas_24h=aperturas, consultas_1h=consultas,
            en_curso=en_curso, activas=sum(1 for _, a in busquedas if a), total=len(busquedas),
            busquedas=busquedas, reconocimientos=reconocimientos,
        ))
    return resultado


def late(conn: psycopg.Connection, nombre: str) -> bool:
    return motores.late(conn, nombre)
