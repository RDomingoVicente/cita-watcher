"""recorrido.ejecutar con una sesión y una comprobación de salida falsas (sin red ni
navegador): registro en `consulta`, breaker, rachas de ERROR_ICP, HAY_CITA y
PREVIA_FALLIDA."""

from __future__ import annotations

from datetime import UTC, datetime, time
from pathlib import Path

import psycopg
import pytest

from cita_watcher import breaker, recorrido
from cita_watcher.datos import busquedas, horarios, parametros
from cita_watcher.icp import clasificador as cl
from cita_watcher.icp.flujo import Resultado
from cita_watcher.salida import PreviaFallida, Salida

from .conftest import NIE_FICTICIO, alta_titular


class SesionFalsa:
    def __init__(self, resultados: list[Resultado]) -> None:
        self.resultados = list(resultados)
        self.abierta = False
        self.consultas = 0
        self.cierres = 0
        self.datos = None
        self.repetible = True

    def consultar(self, permiso: object, hasta: str = "acCitar") -> Resultado:
        self.abierta = True
        self.consultas += 1
        r = self.resultados.pop(0)
        self.repetible = r.detalle.get("repetible", True) is not False  # como Sesion
        return r

    def agotada(self) -> bool:
        return False

    def cerrar(self) -> None:
        self.abierta = False
        self.cierres += 1


def resultado(estado: str, **extra: object) -> Resultado:
    ahora = datetime.now(UTC)
    return Resultado(estado=estado, paso_alcanzado="acCitar", inicio=ahora, fin=ahora, **extra)  # type: ignore[arg-type]


class Banco:
    """Una búsqueda activa y lo necesario para llamar a recorrido.ejecutar."""

    def __init__(self, conn: psycopg.Connection, resultados: list[Resultado]) -> None:
        alta_titular(conn)
        busquedas.alta(conn, "b1", "burgos-huella-tie", "tf")
        horarios.establecer(conn, "b1", horarios.Horario((1, 2, 3, 4, 5, 6, 7), time(0), time(23, 59), 5, 0))
        busquedas.activar(conn, "b1")
        self.conn = conn
        [self.objetivo] = recorrido.objetivos(conn)
        self.estado = recorrido.EstadoBusqueda()
        self.params = parametros.cargar(conn)
        self.sesion = SesionFalsa(resultados)
        self.salidas = 0
        self.creadas = 0

    def comprobar(self, asn: int) -> Salida:
        self.salidas += 1
        return Salida("83.58.51.9", asn)

    def crear(self, perfil: object, datos: object) -> SesionFalsa:
        self.creadas += 1
        self.sesion.datos = datos  # type: ignore[assignment]
        return self.sesion

    def consulta(self, **extra: object) -> recorrido.Consulta:
        self.conn.execute("DELETE FROM icp_recorrido")  # el suelo global no es lo que se prueba
        # Pausa del breaker cumplida (desde la 0031 la base no da turno en plena pausa); sigue
        # abierto, así que la escalada y breaker.memoria_s se prueban igual.
        self.conn.execute(
            "UPDATE breaker_evento SET abierto = abierto - espera WHERE cerrado IS NULL"
            " AND abierto + espera > clock_timestamp()"
        )
        return recorrido.ejecutar(
            self.conn, self.objetivo, self.estado, self.params,
            comprobar=self.comprobar, crear_sesion=self.crear, **extra,  # type: ignore[arg-type]
        )

    def estados(self) -> list[str]:
        return [f[0] for f in self.conn.execute("SELECT estado FROM consulta ORDER BY id")]


def test_sin_cita_registra_y_mantiene_la_sesion(conn: psycopg.Connection) -> None:
    b = Banco(conn, [resultado(cl.SIN_CITA, mensaje="En este momento no hay citas disponibles."),
                     resultado(cl.SIN_CITA)])
    c = b.consulta()
    assert c.estado == cl.SIN_CITA and c.consulta_id is not None
    assert conn.execute("SELECT host(ip_salida), asn, paso_alcanzado FROM consulta").fetchone() == (
        "83.58.51.9", 3352, "acCitar",
    )
    assert b.estado.sesion is b.sesion and b.sesion.abierta
    assert b.sesion.datos is not None  # datos del titular descifrados para acEntrada
    assert conn.execute("SELECT sesion_nueva FROM icp_recorrido").fetchone() == (True,)  # 0015
    b.consulta()
    assert (b.creadas, b.sesion.consultas, b.sesion.cierres) == (1, 2, 0)  # misma sesión
    assert conn.execute("SELECT sesion_nueva FROM icp_recorrido").fetchone() == (False,)  # reutilizada
    assert b.salidas == 1  # la comprobación de salida se reutiliza dentro de salida.revalidar_s
    assert b.estados() == ["SIN_CITA", "SIN_CITA"]
    assert conn.execute("SELECT count(*) FROM icp_recorrido").fetchone() == (1,)  # un turno por consulta


def test_sin_cita_sin_aceptar_cierra_la_sesion_sin_aviso(conn: psycopg.Connection) -> None:
    """acCitar sin «Aceptar» (01/12/2026): SIN_CITA normal, sesión cerrada al momento y la
    siguiente consulta abre otra; sin DESCONOCIDO, breaker ni aviso."""
    avisos = Avisos()
    b = Banco(conn, [resultado(cl.SIN_CITA, detalle={"repetible": False}),
                     resultado(cl.SIN_CITA, detalle={"repetible": False})])
    assert b.consulta(notificar=avisos).estado == cl.SIN_CITA
    assert b.estado.sesion is None and b.sesion.cierres == 1
    b.consulta(notificar=avisos)
    assert (b.creadas, b.sesion.cierres) == (2, 2)
    assert b.estados() == ["SIN_CITA", "SIN_CITA"]
    assert conn.execute("SELECT detalle->>'repetible' FROM consulta ORDER BY id").fetchall() == [
        ("false",), ("false",),
    ]
    assert breaker.abierto_hasta(conn) is None
    assert avisos.enviados == []


@pytest.mark.parametrize("encendido", [False, True])
def test_repetir_sin_aceptar_llega_a_la_sesion(
    conn: psycopg.Connection, monkeypatch: pytest.MonkeyPatch, encendido: bool
) -> None:
    """sesion.repetir_sin_aceptar (0012) pasa de la tabla `parametro` a la Sesion que abre
    recorrido; encendido, la variante sin «Aceptar» ya no cierra la sesión (v0.3.5)."""
    b = Banco(conn, [resultado(cl.SIN_CITA, detalle={"repetible": False})])
    if encendido:
        parametros.fijar(conn, "sesion.repetir_sin_aceptar", "true")
        b.params = parametros.cargar(conn)
    opciones: dict[str, object] = {}

    def sesion(*_: object, **kw: object) -> SesionFalsa:
        opciones.update(kw)
        b.sesion.repetible = True
        return b.sesion

    def consultar(permiso: object, hasta: str = "acCitar") -> Resultado:
        b.sesion.abierta = True
        r = b.sesion.resultados.pop(0)
        b.sesion.repetible = encendido  # como Sesion con y sin el parámetro
        return r

    monkeypatch.setattr(recorrido.sesion_icp, "Sesion", sesion)
    monkeypatch.setattr(b.sesion, "consultar", consultar)
    conn.execute("DELETE FROM icp_recorrido")
    recorrido.ejecutar(conn, b.objetivo, b.estado, b.params, comprobar=b.comprobar,
                       abrir_contexto=lambda: None)  # type: ignore[arg-type]
    assert opciones["repetir_sin_aceptar"] is encendido
    assert (b.estado.sesion is not None) is encendido and b.sesion.cierres == (0 if encendido else 1)


def test_waf_rechazo_abre_el_breaker_y_cierra_la_sesion(conn: psycopg.Connection) -> None:
    b = Banco(conn, [resultado(cl.WAF_RECHAZO, support_id="123456789")])
    assert b.consulta().estado == cl.WAF_RECHAZO
    assert b.estado.sesion is None and b.sesion.cierres == 1
    assert breaker.abierto_hasta(conn) is not None
    assert conn.execute("SELECT support_id FROM consulta").fetchone() == ("123456789",)


def test_un_exito_cierra_el_breaker(conn: psycopg.Connection) -> None:
    b = Banco(conn, [resultado(cl.SIN_CITA)])
    breaker.abrir(conn, cl.WAF_RECHAZO, 900)
    # Pausa cumplida: con el breaker en plena pausa, la base ya no da turno (0031).
    conn.execute("UPDATE breaker_evento SET abierto = abierto - interval '1 hour'")
    b.consulta()
    assert breaker.abierto_hasta(conn) is None


def test_error_icp_avisa_al_umbral_sin_breaker(conn: psycopg.Connection) -> None:
    b = Banco(conn, [resultado(cl.ERROR_ICP) for _ in range(3)])
    avisos = [b.consulta().aviso for _ in range(3)]
    assert avisos[:2] == [None, None] and avisos[2] is not None and "3 ERROR_ICP" in avisos[2]
    assert breaker.abierto_hasta(conn) is None
    assert b.sesion.cierres == 3  # cada error cierra la sesión
    assert b.estados() == ["ERROR_ICP"] * 3


def test_sesion_caducada_cierra_sin_breaker(conn: psycopg.Connection) -> None:
    b = Banco(conn, [resultado(cl.SESION_CADUCADA)])
    b.consulta()
    assert b.estado.sesion is None and breaker.abierto_hasta(conn) is None


def test_desconocido_pausa_con_su_espera(conn: psycopg.Connection) -> None:
    b = Banco(conn, [resultado(cl.DESCONOCIDO)])
    b.consulta()
    fila = conn.execute("SELECT causa, espera FROM breaker_evento").fetchone()
    assert fila is not None and fila[0] == cl.DESCONOCIDO and fila[1].total_seconds() == b.params.breaker_desconocido_s


def test_hay_cita_guarda_ofertas_y_html_y_deja_la_sesion(
    conn: psycopg.Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CITA_CAPTURAS_DIR", str(tmp_path))
    b = Banco(conn, [resultado(cl.HAY_CITA, ofertas=["CNP Burgos"], html={"acCitar": "<html>ofuscado</html>"})])
    c = b.consulta()
    assert c.estado == cl.HAY_CITA and b.estado.en_manos_de_persona
    assert b.estado.consulta_relevo == c.consulta_id  # para cerrarla al agotarse el plazo (0014)
    assert b.sesion.abierta and b.sesion.cierres == 0  # se queda para la persona
    assert conn.execute("SELECT oficina FROM cita_ofertada").fetchall() == [("CNP Burgos",)]
    assert c.html_ref and Path(c.html_ref, "acCitar.html").read_text(encoding="utf-8") == "<html>ofuscado</html>"
    assert conn.execute("SELECT html_ref FROM consulta").fetchone() == (c.html_ref,)


def test_error_inesperado_registra_el_mensaje_ofuscado(conn: psycopg.Connection) -> None:
    b = Banco(conn, [])

    def revienta(permiso: object, hasta: str = "acCitar") -> Resultado:
        raise RuntimeError(f"fallo del navegador al escribir {NIE_FICTICIO}\nsegunda línea")

    b.sesion.consultar = revienta  # type: ignore[method-assign]
    c = b.consulta()
    assert c.estado == cl.DESCONOCIDO and c.aviso and "fallo del navegador" in c.aviso
    detalle = conn.execute("SELECT detalle FROM consulta").fetchone()[0]  # type: ignore[index]
    assert detalle["error"] == "RuntimeError" and "fallo del navegador" in detalle["mensaje_error"]
    assert NIE_FICTICIO not in detalle["mensaje_error"] and "segunda" not in detalle["mensaje_error"]
    assert breaker.abierto_hasta(conn) is not None


def test_previa_fallida_no_toca_icp(conn: psycopg.Connection) -> None:
    b = Banco(conn, [])

    def falla(asn: int) -> Salida:
        raise PreviaFallida("la salida no es AS3352")

    conn.execute("DELETE FROM icp_recorrido")
    c = recorrido.ejecutar(conn, b.objetivo, b.estado, b.params, comprobar=falla, crear_sesion=b.crear)
    assert c.estado == cl.PREVIA_FALLIDA
    assert b.creadas == 0
    assert conn.execute("SELECT count(*) FROM icp_recorrido").fetchone() == (0,)  # no pidió turno
    assert b.estados() == ["PREVIA_FALLIDA"]


# --- avisos por ntfy (paso 1d) ------------------------------------------------------------


class Avisos:
    def __init__(self, ok: bool = True) -> None:
        self.enviados: list[tuple[str, str, int, str]] = []
        self.ok = ok  # False: ntfy no acepta el aviso

    def __call__(self, titulo: str, cuerpo: str, prioridad: int, canal: str, **_: object) -> bool:
        self.enviados.append((titulo, cuerpo, prioridad, canal))
        return self.ok

    def titulos(self) -> list[tuple[str, int]]:
        return [(t, p) for t, _, p, _ in self.enviados]


def test_waf_rechazo_avisa_en_el_tema_de_estado(conn: psycopg.Connection) -> None:
    b, avisos = Banco(conn, [resultado(cl.WAF_RECHAZO)]), Avisos()
    b.consulta(notificar=avisos)
    [(titulo, cuerpo, prioridad, canal)] = avisos.enviados
    assert (titulo, prioridad, canal) == ("ICP bloqueado", 4, "estado")
    assert "WAF_RECHAZO en b1" in cuerpo and "Sin consultas hasta" in cuerpo


def test_racha_de_errores_avisa_una_vez(conn: psycopg.Connection) -> None:
    b, avisos = Banco(conn, [resultado(cl.ERROR_ICP) for _ in range(4)]), Avisos()
    for _ in range(4):
        b.consulta(notificar=avisos)
    assert [(t, p, c) for t, _, p, c in avisos.enviados] == [("Sin respuesta de ICP", 3, "estado")]


def test_sin_cita_no_avisa(conn: psycopg.Connection) -> None:
    b, avisos = Banco(conn, [resultado(cl.SIN_CITA)]), Avisos()
    b.consulta(notificar=avisos)
    assert avisos.enviados == []


# --- deduplicación de los avisos de estado (etapa-1-nas, parte D) -------------------------


def falla_salida(asn: int) -> Salida:
    raise PreviaFallida("la salida no es AS3352 (ASN [12479])")


def test_previa_fallida_avisa_una_vez_y_al_verificarse(conn: psycopg.Connection) -> None:
    b, avisos = Banco(conn, [resultado(cl.SIN_CITA)]), Avisos()
    for _ in range(3):
        recorrido.ejecutar(conn, b.objetivo, b.estado, b.params, comprobar=falla_salida,
                           crear_sesion=b.crear, notificar=avisos)
    assert avisos.titulos() == [("Salida no verificada", 4)]
    assert all(c == "estado" for *_, c in avisos.enviados)
    b.consulta(notificar=avisos)
    assert avisos.titulos()[1:] == [("Salida verificada", 2)]
    assert "IP 83.58.51.9, AS3352" in avisos.enviados[1][1]
    b.estado.salida = None  # otra comprobación buena: ya no hay nada que resolver
    b.sesion.resultados.append(resultado(cl.SIN_CITA))
    b.consulta(notificar=avisos)
    assert len(avisos.enviados) == 2


def test_waf_escalado_no_repite_y_avisa_al_volver(conn: psycopg.Connection) -> None:
    b, avisos = Banco(conn, [resultado(cl.WAF_RECHAZO), resultado(cl.WAF_RECHAZO), resultado(cl.SIN_CITA)]), Avisos()
    for _ in range(3):
        b.consulta(notificar=avisos)
    assert avisos.titulos() == [("ICP bloqueado", 4), ("ICP de nuevo accesible", 2)]
    assert breaker.abierto_hasta(conn) is None


def test_waf_tras_un_exito_reciente_escala_la_pausa(conn: psycopg.Connection) -> None:
    """NAS, 01/12/2026: WAF 13:21, SIN_CITA 13:36, WAF 13:39. Con breaker.memoria_s (0011),
    la segunda pausa es de 30 min y no de 15."""
    b = Banco(conn, [resultado(cl.WAF_RECHAZO), resultado(cl.SIN_CITA), resultado(cl.WAF_RECHAZO)])
    for _ in range(3):
        b.consulta(notificar=Avisos())
    esperas = [f[0].total_seconds() for f in conn.execute("SELECT espera FROM breaker_evento ORDER BY id")]
    assert esperas == [900, 1800]


def test_waf_recordatorio_al_dia(conn: psycopg.Connection) -> None:
    b, avisos = Banco(conn, [resultado(cl.WAF_RECHAZO), resultado(cl.WAF_RECHAZO)]), Avisos()
    b.consulta(notificar=avisos)
    conn.execute("UPDATE aviso_problema SET ultimo_aviso = ultimo_aviso - interval '2 days'")
    b.consulta(notificar=avisos)
    assert avisos.titulos() == [("ICP bloqueado", 4), ("ICP bloqueado (sigue)", 4)]


def test_racha_avisa_y_se_resuelve(conn: psycopg.Connection) -> None:
    b = Banco(conn, [*(resultado(cl.ERROR_RED) for _ in range(4)), resultado(cl.SIN_CITA)])
    avisos = Avisos()
    for _ in range(5):
        b.consulta(notificar=avisos)
    assert avisos.titulos() == [("Sin respuesta de ICP", 3), ("ICP responde de nuevo · b1", 2)]


def test_pagina_inesperada_avisa_y_se_resuelve(conn: psycopg.Connection) -> None:
    b, avisos = Banco(conn, [resultado(cl.CAPTCHA), resultado(cl.DESCONOCIDO), resultado(cl.SIN_CITA)]), Avisos()
    for _ in range(3):
        b.consulta(notificar=avisos)
    assert avisos.titulos() == [("Página inesperada · b1", 4), ("Página esperada de nuevo · b1", 2)]
    assert "CAPTCHA en acCitar" in avisos.enviados[0][1]


def test_error_inesperado_avisa_pagina_inesperada(conn: psycopg.Connection) -> None:
    b, avisos = Banco(conn, []), Avisos()

    def revienta(permiso: object, hasta: str = "acCitar") -> Resultado:
        raise RuntimeError(f"fallo con {NIE_FICTICIO}")

    b.sesion.consultar = revienta  # type: ignore[method-assign]
    b.consulta(notificar=avisos)
    [(titulo, cuerpo, prioridad, _)] = avisos.enviados
    assert (titulo, prioridad) == ("Página inesperada · b1", 4)
    assert "RuntimeError" in cuerpo and NIE_FICTICIO not in cuerpo


def test_aviso_no_enviado_queda_en_la_consulta_y_se_reintenta(conn: psycopg.Connection) -> None:
    b, caido = Banco(conn, [resultado(cl.WAF_RECHAZO), resultado(cl.WAF_RECHAZO), resultado(cl.SIN_CITA)]), Avisos(ok=False)
    b.consulta(notificar=caido)
    assert conn.execute("SELECT detalle->>'aviso_no_enviado' FROM consulta").fetchone() == ("waf",)
    bien = Avisos()
    b.consulta(notificar=bien)  # siguiente consulta: se intenta otra vez
    assert bien.titulos() == [("ICP bloqueado", 4)]
    b.consulta(notificar=bien)
    assert bien.titulos()[1:] == [("ICP de nuevo accesible", 2)]


def test_resuelto_sin_avisar_no_avisa(conn: psycopg.Connection) -> None:
    b, caido = Banco(conn, [resultado(cl.WAF_RECHAZO), resultado(cl.SIN_CITA)]), Avisos(ok=False)
    b.consulta(notificar=caido)
    bien = Avisos()
    b.consulta(notificar=bien)
    assert bien.enviados == []  # nunca se avisó del problema: tampoco de que se resolvió
    assert conn.execute("SELECT resuelto IS NOT NULL FROM aviso_problema").fetchone() == (True,)
