from datetime import UTC, datetime, time

import pytest

from cita_watcher.datos.horarios import AVISO_CADENCIA, Horario, analizar_dias, analizar_hora, formatear_dias
from cita_watcher.errores import ErrorUsuario
from cita_watcher.tiempo import instante_local


@pytest.mark.parametrize(
    ("texto", "dias"),
    [
        ("1-5", (1, 2, 3, 4, 5)),
        ("1,3,5", (1, 3, 5)),
        ("6-7", (6, 7)),
        ("1-3,6", (1, 2, 3, 6)),
        ("5,1,1", (1, 5)),
        ("1-7", (1, 2, 3, 4, 5, 6, 7)),
        ("4", (4,)),
    ],
)
def test_analizar_dias(texto: str, dias: tuple[int, ...]) -> None:
    assert analizar_dias(texto) == dias


@pytest.mark.parametrize("texto", ["", "0", "8", "1-8", "5-1", "lunes", "1,,2", "1-"])
def test_analizar_dias_invalidos(texto: str) -> None:
    with pytest.raises(ErrorUsuario):
        analizar_dias(texto)


def test_formatear_dias() -> None:
    assert formatear_dias((1, 2, 3, 6)) == "1-3,6"
    assert formatear_dias([7, 1]) == "1,7"


@pytest.mark.parametrize("texto", ["24:00", "8", "08:60", "8:5", "-1:00"])
def test_hora_invalida(texto: str) -> None:
    with pytest.raises(ErrorUsuario):
        analizar_hora(texto, "--desde")


def test_hora_valida() -> None:
    assert analizar_hora("7:00", "--desde") == time(7, 0)
    assert analizar_hora("23:59", "--hasta") == time(23, 59)


def horario(**cambios: object) -> Horario:
    base: dict[str, object] = dict(dias=(1, 2), desde=time(8), hasta=time(14, 30), intervalo_min=12, jitter_min=4)
    base.update(cambios)
    return Horario(**base)  # type: ignore[arg-type]


def test_horario_valido() -> None:
    h = horario()
    assert h.describir() == "días 1-2, 08:00–14:30, cada 12±4 min"
    assert h.avisos == [AVISO_CADENCIA]


@pytest.mark.parametrize(
    "cambios",
    [
        dict(desde=time(14, 30), hasta=time(8)),
        dict(desde=time(8), hasta=time(8)),
        dict(intervalo_min=4, jitter_min=0),
        dict(intervalo_min=10, jitter_min=10),
        dict(jitter_min=-1),
        dict(dias=()),
        dict(dias=(0,)),
    ],
)
def test_horario_invalido(cambios: dict[str, object]) -> None:
    with pytest.raises(ErrorUsuario):
        horario(**cambios)


def test_aviso_la_cadencia_la_marcan_las_franjas() -> None:
    # Desde el 1c el intervalo del horario no marca la cadencia (tabla parametro).
    assert horario(intervalo_min=8, jitter_min=4).avisos == [AVISO_CADENCIA]


def test_instante_local_madrid() -> None:
    invierno = instante_local("2026-12-01 08:00")
    assert invierno.astimezone(UTC) == datetime(2026, 12, 1, 7, 0, tzinfo=UTC)
    verano = instante_local("2027-07-01 08:00")
    assert verano.astimezone(UTC) == datetime(2027, 7, 1, 6, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    "texto",
    [
        "2027-03-28 02:30",  # no existe (paso a verano)
        "2026-10-25 02:30",  # ambigua (paso a invierno)
        "2026-13-01 08:00",
        "01/12/2026 08:00",
        "2026-12-01",
    ],
)
def test_instante_local_invalido(texto: str) -> None:
    with pytest.raises(ErrorUsuario):
        instante_local(texto)


def test_intervalo_y_jitter_son_legado_opcional() -> None:
    """02/12/2026: el CMS no los pide y en la CLI son opcionales (ya no marcan la cadencia)."""
    h = Horario((1, 2, 3), time(8), time(14))
    assert (h.intervalo_min, h.jitter_min) == (5, 0)
