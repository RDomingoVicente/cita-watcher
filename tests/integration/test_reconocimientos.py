"""Reconocer perfiles desde el motor (fase 2f-3, plan aprobado el 15/12/2026; migración
0027): la cola de peticiones, `reconocer.atender` con una sesión falsa y cómo las atiende
`vigilar`. Sin ICP."""

from __future__ import annotations

import dataclasses
import json
import threading
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg
import pytest

from cita_watcher import breaker, cli, perfiles, reconocer, recorrido, vigilar
from cita_watcher.datos import catalogo, parametros
from cita_watcher.datos import perfiles as datos_perfiles
from cita_watcher.datos import reconocimientos as rec
from cita_watcher.errores import ErrorUsuario
from cita_watcher.icp import clasificador as cl
from cita_watcher.icp import intervalo
from cita_watcher.icp.flujo import Resultado
from cita_watcher.salida import PreviaFallida, Salida
from cita_watcher.trabajador import Pantalla

from ..fixtures_icp import leer
from .conftest import PERFILES, TABLAS_DATOS
from .test_recorrido import SesionFalsa
from .coordinacion import SesionAbierta, con_sesion_abierta, coordinador, en_el_trabajador, sin_avisos
from .test_vigilar import activa

POLICIA = "TRÁMITES POLICÍA NACIONAL"
RECOGIDA = "POLICIA - RECOGIDA DE TARJETA DE IDENTIDAD DE EXTRANJERO (TIE)"


def _provincia(nombre: str, p: int, base_path: str) -> dict:
    return {nombre: {"p": p, "base_path": base_path, "capturado": "2026-12-01T10:00:00+00:00", "fuente": "icp",
                     "tramites": [{"codigo": "4036", "grupo": POLICIA, "texto": RECOGIDA}]}}


def _prueba(perfil_id: str, **cambios: object) -> perfiles.Perfil:
    # Recogida de TIE en Burgos: nie y nombre (lo que pide 04b-acEntrada-sin-nacionalidad).
    return dataclasses.replace(perfiles.cargar_toml("burgos-recogida-tie", PERFILES), id=perfil_id, **cambios)  # type: ignore[arg-type]


@pytest.fixture
def cola(conn: psycopg.Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[psycopg.Connection]:
    """Burgos vigilable en el catálogo y el perfil prueba-rec, sin reconocer."""
    monkeypatch.setenv("CITA_CAPTURAS_DIR", str(tmp_path / "capturas"))
    entrada = _provincia("Burgos", 9, "/icpplus") | _provincia("Prueba Canarias", 94, "/icpco")
    catalogo.importar(conn, catalogo.leer_json(json.dumps(entrada)), aplicar=True)
    datos_perfiles.guardar(conn, _prueba("prueba-rec"))
    yield conn
    conn.execute(f"TRUNCATE {', '.join(TABLAS_DATOS)} RESTART IDENTITY CASCADE")
    conn.execute("DELETE FROM perfil_version WHERE perfil_id LIKE 'prueba-%'")
    conn.execute("DELETE FROM perfil WHERE id LIKE 'prueba-%'")


def _estados(conn: psycopg.Connection, perfil_id: str = "prueba-rec") -> list[str]:
    return [e for (e,) in conn.execute("SELECT estado FROM reconocimiento WHERE perfil_id = %s ORDER BY id",
                                       (perfil_id,))]


# --- La cola --------------------------------------------------------------------------------


def test_pedir_y_cancelar(cola: psycopg.Connection) -> None:
    conn = cola
    rid = rec.pedir(conn, "prueba-rec", "cms")
    r = rec.siguiente(conn)
    assert r is not None and (r.id, r.perfil_id, r.origen, r.estado) == (rid, "prueba-rec", "cms", "pendiente")
    assert r.perfil_version_id == datos_perfiles.cargar(conn, "prueba-rec").version_id
    with pytest.raises(ErrorUsuario, match="ya tiene un reconocimiento en cola"):
        rec.pedir(conn, "prueba-rec")
    rec.cancelar(conn, "prueba-rec", "cms")
    assert _estados(conn) == ["cancelado"] and rec.siguiente(conn) is None
    with pytest.raises(ErrorUsuario, match="no tiene ningún reconocimiento en cola"):
        rec.cancelar(conn, "prueba-rec")
    rec.pedir(conn, "prueba-rec")  # cancelado: se puede volver a pedir
    assert _estados(conn) == ["cancelado", "pendiente"]
    assert rec.ultimo(conn, "prueba-rec").estado == "pendiente"  # type: ignore[union-attr]
    assert rec.ultimos(conn)["prueba-rec"].estado == "pendiente"


def test_que_no_se_puede_pedir(cola: psycopg.Connection) -> None:
    conn = cola
    with pytest.raises(ErrorUsuario, match="ya está verificado"):
        rec.pedir(conn, "burgos-huella-tie")
    datos_perfiles.guardar(conn, _prueba("prueba-canarias", provincia="Prueba Canarias"))
    with pytest.raises(ErrorUsuario, match="no se puede vigilar"):
        rec.pedir(conn, "prueba-canarias")
    with pytest.raises(ErrorUsuario, match="no existe el perfil"):
        rec.pedir(conn, "no-existe")
    with pytest.raises(ErrorUsuario, match="no existe el perfil"):
        rec.cancelar(conn, "no-existe")
    assert conn.execute("SELECT count(*) FROM reconocimiento").fetchone() == (0,)


def test_una_abierta_por_perfil_tambien_en_la_base(cola: psycopg.Connection) -> None:
    rec.pedir(cola, "prueba-rec")
    vid = datos_perfiles.cargar(cola, "prueba-rec").version_id
    with pytest.raises(psycopg.errors.UniqueViolation):
        cola.execute("INSERT INTO reconocimiento (perfil_id, perfil_version_id, origen) VALUES "
                     "('prueba-rec', %s, 'cli')", (vid,))


def test_toda_la_provincia(cola: psycopg.Connection) -> None:
    conn = cola
    datos_perfiles.guardar(conn, _prueba("prueba-rec-2"))
    datos_perfiles.guardar(conn, _prueba("prueba-rec-3"))
    rec.pedir(conn, "prueba-rec-3")
    assert rec.por_pedir(conn, "Burgos") == ["prueba-rec", "prueba-rec-2"]  # sin los verificados ni el de la cola
    assert rec.pedir_provincia(conn, "Burgos", "cms") == ["prueba-rec", "prueba-rec-2"]
    assert rec.por_pedir(conn, "Burgos") == []
    with pytest.raises(ErrorUsuario, match="no tiene perfiles sin reconocer"):
        rec.pedir_provincia(conn, "Burgos")
    datos_perfiles.guardar(conn, _prueba("prueba-canarias", provincia="Prueba Canarias"))
    assert rec.por_pedir(conn, "Prueba Canarias") == []  # no vigilable


def test_una_version_nueva_cancela_la_pendiente(cola: psycopg.Connection) -> None:
    rec.pedir(cola, "prueba-rec")
    datos_perfiles.guardar(cola, _prueba("prueba-rec", campos=("nie", "nombre", "nacionalidad")))
    (mensaje,) = cola.execute("SELECT mensaje FROM reconocimiento WHERE estado = 'cancelado'").fetchone()  # type: ignore[misc]
    assert "cambió de versión" in mensaje
    rec.pedir(cola, "prueba-rec")  # la versión nueva, sin reconocer
    assert _estados(cola) == ["cancelado", "pendiente"]


def test_al_arrancar_la_que_estaba_en_curso_queda_como_fallo(cola: psycopg.Connection) -> None:
    rid = rec.pedir(cola, "prueba-rec")
    assert rec.empezar(cola, rid)
    with pytest.raises(ErrorUsuario, match="ya está en curso"):
        rec.cancelar(cola, "prueba-rec")
    assert rec.abandonar(cola) == 1
    r = rec.ultimo(cola, "prueba-rec")
    assert r is not None and r.estado == "fallo" and "se reinició" in (r.mensaje or "")
    assert rec.abandonar(cola) == 0


def test_cli(cola: psycopg.Connection, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["perfil", "reconocer", "prueba-rec"]) == 0
    assert "en cola" in capsys.readouterr().out
    assert cli.main(["perfil", "reconocimientos", "prueba-rec"]) == 0
    assert "pendiente" in capsys.readouterr().out
    assert cli.main(["perfil", "cancelar", "prueba-rec"]) == 0
    assert cli.main(["perfil", "reconocer", "--provincia", "Burgos"]) == 0
    assert "1 reconocimiento(s) en cola: prueba-rec" in capsys.readouterr().out
    assert cli.main(["perfil", "reconocer", "prueba-rec", "--provincia", "Burgos"]) == 1
    assert cli.main(["perfil", "reconocer"]) == 1
    assert _estados(cola) == ["cancelado", "pendiente"]


# --- reconocer.atender (sesión falsa) -------------------------------------------------------


def acentrada(html: str) -> Resultado:
    ahora = datetime.now(UTC)
    return Resultado(estado=None, paso_alcanzado="acEntrada", inicio=ahora, fin=ahora,
                     html={"index.html": "<html>index</html>", "acEntrada": html})


def parada(estado: str, paso: str = "index.html") -> Resultado:
    ahora = datetime.now(UTC)
    return Resultado(estado=estado, paso_alcanzado=paso, inicio=ahora, fin=ahora, mensaje="mensaje de ICP")


class Banco:
    def __init__(self, conn: psycopg.Connection, resultados: list[Resultado]) -> None:
        self.conn = conn
        self.params = parametros.cargar(conn)
        self.sesion = SesionFalsa(resultados)
        self.abiertas: list[perfiles.Perfil] = []
        self.avisos: list[tuple[str, str]] = []

    def crear(self, perfil: perfiles.Perfil) -> SesionFalsa:
        self.abiertas.append(perfil)
        return self.sesion

    def notificar(self, titulo: str, cuerpo: str, *args: Any, **kwargs: Any) -> bool:
        self.avisos.append((titulo, cuerpo))
        return True

    def atender(self, comprobar: Any = lambda asn: Salida("83.58.51.9", asn)) -> str:
        r = rec.siguiente(self.conn)
        assert r is not None
        return reconocer.atender(self.conn, r, self.params, crear_sesion=self.crear, comprobar=comprobar,
                                 notificar=self.notificar)

    def fila(self) -> tuple:
        return self.conn.execute(
            "SELECT estado, paso, estado_icp, diferencias, mensaje, html_ref, empezado IS NOT NULL "
            "FROM reconocimiento ORDER BY id DESC LIMIT 1"
        ).fetchone()  # type: ignore[return-value]


def test_coincide_sube_a_acentrada(cola: psycopg.Connection) -> None:
    b = Banco(cola, [acentrada(leer("acEntrada_sin_nacionalidad"))])
    rec.pedir(cola, "prueba-rec")
    assert b.atender() == rec.COINCIDE
    assert datos_perfiles.cargar(cola, "prueba-rec").verificacion == "acentrada"
    estado, paso, estado_icp, diferencias, _, html_ref, empezado = b.fila()
    assert (estado, paso, estado_icp, diferencias, empezado) == ("coincide", "acEntrada", None, [], True)
    assert sorted(p.name for p in Path(html_ref).iterdir()) == ["acEntrada.html", "index.html"]
    assert [p.id for p in b.abiertas] == ["prueba-rec"]  # el perfil de verdad, sin titular
    assert b.sesion.cierres == 1 and b.avisos == []  # «coincide» no avisa (decisión del 15/12/2026)
    assert cola.execute("SELECT origen, sesion_nueva, busqueda_id FROM icp_recorrido").fetchall() == [
        ("reconocer", True, None)]


def test_no_coincide_guarda_las_diferencias_y_avisa(cola: psycopg.Connection) -> None:
    datos_perfiles.guardar(cola, _prueba("prueba-rec", campos=("nie", "nombre", "nacionalidad")))
    b = Banco(cola, [acentrada(leer("acEntrada_sin_nacionalidad"))])
    rec.pedir(cola, "prueba-rec")
    assert b.atender() == rec.NO_COINCIDE
    assert datos_perfiles.cargar(cola, "prueba-rec").verificacion == "sin_reconocer"
    estado, _, _, diferencias, _, _, _ = b.fila()
    assert estado == "no_coincide" and diferencias == ["el perfil lleva nacionalidad y la página no lo pide"]
    [(titulo, cuerpo)] = b.avisos
    assert titulo == "Perfil no coincide · prueba-rec" and "nacionalidad" in cuerpo


def test_waf_abre_el_breaker(cola: psycopg.Connection) -> None:
    b = Banco(cola, [parada(cl.WAF_RECHAZO)])
    rec.pedir(cola, "prueba-rec")
    assert b.atender() == rec.FALLO
    assert breaker.abierto_hasta(cola) is not None
    estado, paso, estado_icp, _, mensaje, _, _ = b.fila()
    assert (estado, paso, estado_icp) == ("fallo", "index.html", cl.WAF_RECHAZO) and "breaker" in mensaje
    assert [t for t, _ in b.avisos] == ["ICP bloqueado"]  # el mismo problema que en vigilar
    assert cola.execute("SELECT clave FROM aviso_problema WHERE resuelto IS NULL").fetchall() == [("waf",)]


@pytest.mark.parametrize("estado, breaker_abierto", [(cl.DESCONOCIDO, True), (cl.ERROR_ICP, False)])
def test_otros_fallos(cola: psycopg.Connection, estado: str, breaker_abierto: bool) -> None:
    b = Banco(cola, [parada(estado, "acInfo")])
    rec.pedir(cola, "prueba-rec")
    assert b.atender() == rec.FALLO
    assert (breaker.abierto_hasta(cola) is not None) is breaker_abierto
    assert b.fila()[:3] == ("fallo", "acInfo", estado)
    [(titulo, _)] = b.avisos
    assert titulo == "Reconocimiento fallido · prueba-rec"
    assert datos_perfiles.cargar(cola, "prueba-rec").verificacion == "sin_reconocer"


def test_error_del_navegador(cola: psycopg.Connection) -> None:
    class Rota(SesionFalsa):
        def consultar(self, permiso: object, hasta: str = "acCitar") -> Resultado:
            raise RuntimeError("Firefox se cerró\ncon más líneas")

    b = Banco(cola, [])
    b.sesion = Rota([])
    rec.pedir(cola, "prueba-rec")
    assert b.atender() == rec.FALLO
    assert b.sesion.cierres == 1 and breaker.abierto_hasta(cola) is not None
    assert "Firefox se cerró" in b.fila()[4] and "más líneas" not in b.fila()[4]


def test_salida_no_verificada_no_toca_icp(cola: psycopg.Connection) -> None:
    def falla(asn: int) -> Salida:
        raise PreviaFallida("AS distinto")

    b = Banco(cola, [acentrada(leer("acEntrada_sin_nacionalidad"))])
    rec.pedir(cola, "prueba-rec")
    assert b.atender(comprobar=falla) == rec.FALLO
    assert b.abiertas == [] and cola.execute("SELECT count(*) FROM icp_recorrido").fetchone() == (0,)
    assert "salida no verificada" in b.fila()[4]


def test_sin_turno_sigue_pendiente(cola: psycopg.Connection) -> None:
    cola.execute("INSERT INTO icp_recorrido (origen, sesion_nueva) VALUES ('vigilar', true)")
    b = Banco(cola, [acentrada(leer("acEntrada_sin_nacionalidad"))])
    rec.pedir(cola, "prueba-rec")
    with pytest.raises(intervalo.IntervaloNoCumplido):
        b.atender()
    assert b.abiertas == [] and _estados(cola) == ["pendiente"]


def test_ya_verificado_o_version_cambiada_se_cancela(cola: psycopg.Connection) -> None:
    b = Banco(cola, [])
    rec.pedir(cola, "prueba-rec")
    vid = datos_perfiles.cargar(cola, "prueba-rec").version_id
    datos_perfiles.subir_verificacion(cola, vid, "acentrada")  # type: ignore[arg-type]
    assert b.atender() == rec.CANCELADO
    assert "ya estaba verificado" in b.fila()[4]
    datos_perfiles.guardar(cola, _prueba("prueba-rec-2"))
    rec.pedir(cola, "prueba-rec-2")
    pendiente = rec.siguiente(cola)
    otra = dataclasses.replace(pendiente, perfil_version_id=vid)  # type: ignore[type-var]
    assert reconocer.atender(cola, otra, b.params, crear_sesion=b.crear, notificar=b.notificar) == rec.CANCELADO
    assert "cambió de versión" in b.fila()[4]
    assert b.abiertas == [] and cola.execute("SELECT count(*) FROM icp_recorrido").fetchone() == (0,)


# --- vigilar --------------------------------------------------------------------------------


class Reconocedor:
    def __init__(self) -> None:
        self.llamadas: list[str] = []

    def __call__(self, conn: psycopg.Connection, r: rec.Reconocimiento, p: Any) -> None:
        self.llamadas.append(r.perfil_id)
        rec.terminar(conn, r.id, rec.COINCIDE)


def _con(conn: psycopg.Connection, r: Reconocedor, consultas: list[str], pantalla: Pantalla | None = None) -> Any:
    """Coordinador (fase 3b) con un ejecutor falso que apunta las consultas."""
    return coordinador(conn, lambda c, o, e, p: consultas.append(o.nombre), reconocedor=r, pantalla=pantalla)


def _ciclo(c: vigilar.Coordinador) -> tuple[float, bool]:
    espera, hecho, _ = c.ciclo(parametros.cargar(c.conn), datetime.now(UTC))
    c.asentar()
    return espera, hecho


def test_vigilar_atiende_la_peticion(cola: psycopg.Connection) -> None:
    rec.pedir(cola, "prueba-rec")
    r, consultas = Reconocedor(), []
    with _con(cola, r, consultas) as c:
        assert _ciclo(c) == (vigilar.LATIDO_S, True)  # mandado a su trabajador
        assert r.llamadas == ["prueba-rec"] and consultas == []
        assert c.reconocer is not None and c.reconocer.nombre == "reconocer"
        assert _ciclo(c)[1] is False  # ya no queda nada
        assert r.llamadas == ["prueba-rec"]


def test_vigilar_la_pone_por_delante_de_una_busqueda_que_abre_navegador(cola: psycopg.Connection) -> None:
    activa(cola)  # b1, sin consultas: le tocaría ya
    rec.pedir(cola, "prueba-rec")
    r, consultas = Reconocedor(), []
    with _con(cola, r, consultas) as c:
        assert _ciclo(c)[1] is True
        assert r.llamadas == ["prueba-rec"] and consultas == []


def test_vigilar_espera_a_la_sesion_nueva_y_mientras_solo_consulta_con_sesion_abierta(cola: psycopg.Connection) -> None:
    activa(cola)
    cola.execute("INSERT INTO icp_recorrido (inicio, origen, sesion_nueva) VALUES "
                 "(clock_timestamp() - interval '2 minutes', 'vigilar', true)")
    rec.pedir(cola, "prueba-rec")
    r, consultas = Reconocedor(), []
    with _con(cola, r, consultas) as c:
        espera, hecho = _ciclo(c)
        assert (hecho, r.llamadas, consultas) == (False, [], [])  # b1 abriría navegador: espera también
        assert 1.0 <= espera <= vigilar.LATIDO_S
        # Con su sesión abierta, b1 sigue consultando (no abre navegador).
        (b1,) = c.trabajadores
        con_sesion_abierta(c, b1)
        assert _ciclo(c)[1] is True
        assert consultas == ["b1"] and r.llamadas == []


def test_vigilar_no_reconoce_con_el_breaker_ni_con_una_reserva_en_manos_de_la_persona(cola: psycopg.Connection) -> None:
    activa(cola)
    rec.pedir(cola, "prueba-rec")
    r, consultas = Reconocedor(), []
    (b1,) = recorrido.objetivos(cola)

    def en_manos(e: recorrido.EstadoBusqueda) -> None:
        e.sesion = SesionAbierta()
        e.en_manos_de_persona = True

    with _con(cola, r, consultas) as c:
        en_el_trabajador(c, b1.busqueda_id, en_manos)
        assert _ciclo(c)[1] is False
        assert r.llamadas == [] and consultas == []
    breaker.abrir(cola, cl.WAF_RECHAZO, 900)
    with _con(cola, r, consultas) as c:
        assert _ciclo(c)[1] is False
        assert r.llamadas == [] and _estados(cola) == ["pendiente"]


def test_vigilar_al_arrancar_deja_como_fallo_la_que_estaba_en_curso(cola: psycopg.Connection, entorno: str) -> None:
    activa(cola)
    rid = rec.pedir(cola, "prueba-rec")
    rec.empezar(cola, rid)
    with psycopg.connect(dbname=entorno, autocommit=True) as cv:
        vigilar.ejecutar(cv, ejecutor=lambda c, o, e, p: None, max_consultas=1)
    assert _estados(cola) == ["fallo"]


def test_vigilar_no_reconoce_con_una_reserva_en_curso(cola: psycopg.Connection) -> None:
    """Fases 3a y 3b: mientras una reserva tiene la pantalla, el reconocimiento espera (su
    navegador taparía el CAPTCHA en Xvfb); al terminar, se atiende."""
    activa(cola)
    rec.pedir(cola, "prueba-rec")
    r, consultas = Reconocedor(), []
    suelta, dentro = threading.Event(), threading.Event()
    pantalla = Pantalla(respaldo=sin_avisos)
    (b1,) = recorrido.objetivos(cola)

    def espera(_c: psycopg.Connection, _n: Any) -> None:
        dentro.set()
        suelta.wait(10)

    # La reserva, en otro hilo (en vigilar, el del trabajador de b1).
    hilo = threading.Thread(
        target=pantalla.reservar, args=(b1, recorrido.EstadoBusqueda(), espera, cola, sin_avisos)
    )
    with _con(cola, r, consultas, pantalla) as c:
        hilo.start()
        try:
            assert dentro.wait(10)
            assert _ciclo(c)[1] is False
            assert r.llamadas == [] and consultas == [] and _estados(cola) == ["pendiente"]
        finally:
            suelta.set()
            hilo.join(10)
        assert _ciclo(c)[1] is True
        assert r.llamadas == ["prueba-rec"]
