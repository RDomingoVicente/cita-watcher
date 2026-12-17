"""Planificador: franjas horarias (hora de Madrid), cadencia con jitter y a quién le toca.

Las franjas son las mismas que siembra la migración 0004. El lunes 23/11/2026 es lunes;
el 28/11/2026, sábado.
"""

from datetime import UTC, datetime, time, timedelta

import pytest

from cita_watcher.datos.horarios import Horario
from cita_watcher.errores import ErrorConfiguracion
from cita_watcher.planificador import (
    POR_FRANJA,
    POR_NAVEGADOR_NUEVO,
    POR_SUELO,
    YA,
    Candidata,
    franja_actual,
    franja_desde_json,
    en_ventana,
    motivo,
    proxima,
    siguiente,
)
from cita_watcher.tiempo import MADRID

FRANJAS = tuple(
    franja_desde_json(f)
    for f in [
        {"nombre": "caliente", "dias": [1, 2, 3, 4, 5], "desde": "07:58", "hasta": "09:30", "min_s": 22, "max_s": 43},
        {"nombre": "caliente", "dias": [1, 2, 3, 4, 5], "desde": "10:55", "hasta": "12:30", "min_s": 22, "max_s": 43},
        {"nombre": "templada", "dias": [1, 2, 3, 4, 5], "desde": "06:30", "hasta": "07:58", "min_s": 120, "max_s": 300},
        {"nombre": "valle", "dias": [1, 2, 3, 4, 5], "desde": "15:00", "hasta": "24:00", "min_s": 600, "max_s": 900},
        {"nombre": "valle", "dias": [1, 2, 3, 4, 5], "desde": "00:00", "hasta": "06:30", "min_s": 600, "max_s": 900},
        {"nombre": "valle", "dias": [6, 7], "desde": "00:00", "hasta": "24:00", "min_s": 600, "max_s": 900},
    ]
)
POR_DEFECTO = franja_desde_json({"nombre": "templada", "min_s": 120, "max_s": 300}, con_horario=False)


def madrid(dia: int, hora: int, minuto: int = 0) -> datetime:
    return datetime(2026, 11, dia, hora, minuto, tzinfo=MADRID)


@pytest.mark.parametrize(
    ("instante", "nombre", "min_s"),
    [
        (madrid(23, 8, 0), "caliente", 22),
        (madrid(23, 7, 58), "caliente", 22),
        (madrid(23, 7, 57), "templada", 120),
        (madrid(23, 6, 30), "templada", 120),
        (madrid(23, 6, 29), "valle", 600),
        (madrid(23, 9, 29), "caliente", 22),
        (madrid(23, 9, 30), "templada", 120),  # hueco 09:30–10:55: por defecto
        (madrid(23, 10, 55), "caliente", 22),
        (madrid(23, 12, 30), "templada", 120),  # hueco 12:30–15:00: por defecto
        (madrid(23, 15, 0), "valle", 600),
        (madrid(23, 23, 59), "valle", 600),
        (madrid(23, 0, 0), "valle", 600),
        (madrid(28, 9, 0), "valle", 600),  # sábado en hora caliente
        (madrid(29, 11, 0), "valle", 600),  # domingo
    ],
)
def test_franja_actual(instante: datetime, nombre: str, min_s: float) -> None:
    franja = franja_actual(instante, FRANJAS, POR_DEFECTO)
    assert (franja.nombre, franja.min_s) == (nombre, min_s)


def test_franja_con_instante_en_utc() -> None:
    # 07:00 UTC = 08:00 en Madrid en noviembre (CET): franja caliente.
    assert franja_actual(datetime(2026, 11, 23, 7, 0, tzinfo=UTC), FRANJAS, POR_DEFECTO).nombre == "caliente"


def test_cadencia_dentro_del_rango() -> None:
    caliente = FRANJAS[0]
    assert caliente.cadencia_s(0) == 22
    assert caliente.cadencia_s(0.5) == pytest.approx(32.5)
    assert caliente.cadencia_s(0.999) < 43


def test_proxima() -> None:
    assert proxima(None, FRANJAS[0], 0.5) is None  # nunca ha consultado: ya
    ultima = madrid(23, 8, 0)
    assert proxima(ultima, FRANJAS[0], 0.0) == ultima + timedelta(seconds=22)


@pytest.mark.parametrize(
    "datos",
    [
        {"dias": [1], "desde": "08:00", "hasta": "09:00", "min_s": 1, "max_s": 2},  # sin nombre
        {"nombre": "x", "dias": [1], "desde": "08:00", "hasta": "09:00", "min_s": 5, "max_s": 2},
        {"nombre": "x", "dias": [1], "desde": "08:00", "hasta": "09:00", "min_s": 0, "max_s": 2},
        {"nombre": "x", "dias": [0], "desde": "08:00", "hasta": "09:00", "min_s": 1, "max_s": 2},
        {"nombre": "x", "dias": [True], "desde": "08:00", "hasta": "09:00", "min_s": 1, "max_s": 2},
        {"nombre": "x", "dias": [], "desde": "08:00", "hasta": "09:00", "min_s": 1, "max_s": 2},
        {"nombre": "x", "dias": [1], "desde": "09:00", "hasta": "08:00", "min_s": 1, "max_s": 2},
        {"nombre": "x", "dias": [1], "desde": "08:00", "hasta": "25:00", "min_s": 1, "max_s": 2},
        {"nombre": "x", "dias": [1], "desde": "8:00", "hasta": "09:00", "min_s": 1, "max_s": 2},
        {"nombre": "x", "dias": [1], "desde": "08:00", "hasta": "09:00", "min_s": "rápido", "max_s": 2},
        "no es un objeto",
    ],
)
def test_franja_no_valida(datos: object) -> None:
    with pytest.raises(ErrorConfiguracion):
        franja_desde_json(datos)


HORARIO_LV = Horario(dias=(1, 2, 3, 4, 5), desde=time(6), hasta=time(15), intervalo_min=5, jitter_min=0)


def test_en_ventana() -> None:
    assert en_ventana(HORARIO_LV, madrid(23, 9, 0))
    assert not en_ventana(HORARIO_LV, madrid(23, 15, 0))  # «hasta» excluido
    assert not en_ventana(HORARIO_LV, madrid(28, 9, 0))  # sábado
    assert not en_ventana(None, madrid(23, 9, 0))  # sin horario vigente


def test_siguiente_elige_la_que_antes_toca_y_salta_las_de_fuera_de_ventana() -> None:
    ahora = madrid(23, 8, 0)
    caliente = franja_actual(ahora, FRANJAS, POR_DEFECTO)
    sabados = Horario(dias=(6,), desde=time(6), hasta=time(15), intervalo_min=5, jitter_min=0)
    candidatas = [
        Candidata(1, HORARIO_LV, ahora - timedelta(seconds=10), 0.0),  # toca a los +12 s
        Candidata(2, HORARIO_LV, ahora - timedelta(seconds=30), 0.0),  # ya le tocaba
        Candidata(3, sabados, None, 0.0),  # fuera de su ventana
    ]
    assert siguiente(candidatas, caliente, ahora, None, 20) == (2, ahora)


def test_siguiente_respeta_el_suelo_global() -> None:
    ahora = madrid(23, 8, 0)
    caliente = franja_actual(ahora, FRANJAS, POR_DEFECTO)
    candidatas = [Candidata(1, HORARIO_LV, None, 0.0)]  # nunca ha consultado
    ultima_global = ahora - timedelta(seconds=5)
    assert siguiente(candidatas, caliente, ahora, ultima_global, 20) == (1, ultima_global + timedelta(seconds=20))


def test_la_que_espera_para_abrir_navegador_no_tapa_a_la_de_sesion_abierta() -> None:
    """0015: la 1 necesita sesión nueva y no puede hasta +8 min; la 2, con su navegador
    abierto, consulta antes aunque le toque más tarde por su cadencia."""
    ahora = madrid(23, 8, 0)
    caliente = franja_actual(ahora, FRANJAS, POR_DEFECTO)
    candidatas = [
        Candidata(1, HORARIO_LV, None, 0.0, no_antes=ahora + timedelta(minutes=8)),
        Candidata(2, HORARIO_LV, ahora - timedelta(seconds=10), 0.0),  # toca a los +12 s
    ]
    assert siguiente(candidatas, caliente, ahora, None, 20) == (2, ahora + timedelta(seconds=12))
    # Sola, la 1 espera a su «no antes de».
    assert siguiente(candidatas[:1], caliente, ahora, None, 20) == (1, ahora + timedelta(minutes=8))


def test_al_entrar_en_franja_caliente_no_se_espera_la_cadencia_de_valle() -> None:
    # Última consulta a las 07:50 (templada, 2–5 min); a las 07:58 manda la caliente.
    ahora = madrid(23, 7, 58)
    caliente = franja_actual(ahora, FRANJAS, POR_DEFECTO)
    candidatas = [Candidata(1, HORARIO_LV, madrid(23, 7, 50), 0.5)]
    assert siguiente(candidatas, caliente, ahora, madrid(23, 7, 50), 20) == (1, ahora)


def test_sin_candidatas_en_ventana() -> None:
    assert siguiente([], FRANJAS[0], madrid(23, 8, 0), None, 20) is None


# --- motivo de la espera (log de vigilar, fase 3a) ------------------------------------


def test_motivo_de_la_espera() -> None:
    ahora = madrid(23, 8, 0)
    caliente = franja_actual(ahora, FRANJAS, POR_DEFECTO)  # 22–43 s; con u = 0, 22 s
    reciente = ahora - timedelta(seconds=10)
    # La cadencia de la franja manda (toca a los +12 s; el suelo, a los +10 s).
    assert motivo(Candidata(1, HORARIO_LV, reciente, 0.0), caliente, ahora, reciente, 20) == POR_FRANJA
    # El suelo global manda: nunca ha consultado, pero otra consultó hace 5 s.
    assert motivo(Candidata(1, HORARIO_LV, None, 0.0), caliente, ahora, ahora - timedelta(seconds=5), 20) == POR_SUELO
    # El mínimo entre navegadores nuevos manda.
    nueva = Candidata(1, HORARIO_LV, None, 0.0, no_antes=ahora + timedelta(minutes=8))
    assert motivo(nueva, caliente, ahora, ahora - timedelta(seconds=5), 20) == POR_NAVEGADOR_NUEVO
    # Nada que esperar.
    assert motivo(Candidata(1, HORARIO_LV, None, 0.0), caliente, ahora, None, 20) == YA


def test_motivo_coincide_con_el_instante_de_siguiente() -> None:
    """El motivo explica el instante que da `siguiente`, no otro."""
    ahora = madrid(23, 8, 0)
    caliente = franja_actual(ahora, FRANJAS, POR_DEFECTO)
    c = Candidata(1, HORARIO_LV, ahora - timedelta(seconds=1), 0.0, no_antes=ahora + timedelta(seconds=30))
    assert siguiente([c], caliente, ahora, None, 20) == (1, ahora + timedelta(seconds=30))
    assert motivo(c, caliente, ahora, None, 20) == POR_NAVEGADOR_NUEVO
