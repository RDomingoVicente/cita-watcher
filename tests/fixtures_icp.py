"""Acceso a las fixtures de ICP y variantes con un titular ficticio inyectado."""

from __future__ import annotations

import re
from pathlib import Path

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "icp"
FICHEROS = {
    "index.html": "01-index.html",
    "citar": "02-citar.html",
    # citar real de Madrid (/icpplustiem/, reconocimiento de huellas del 10/12/2026): 47
    # oficinas, «Cualquier oficina» por defecto, 4010 en tramiteGrupo[1]. Ofuscada y sin
    # ;jsessionid.
    "citar_madrid": "02b-citar-madrid.html",
    # citar real de Barcelona (/icpplustieb/, 10/12/2026): 29 oficinas; por lo demás, como
    # el de Madrid. Ofuscada y sin ;jsessionid.
    "citar_barcelona": "02c-citar-barcelona.html",
    "acInfo": "03-acInfo.html",
    # acInfo real sin Cl@ve (recogida de TIE en Burgos, 08/12/2026, reconocimiento 2e-2):
    # solo input#btnEntrar «Entrar»; también la de asignación de NIE.
    "acInfo_sin_clave": "03b-acInfo-sin-clave.html",
    "acEntrada": "04-acEntrada.html",
    # acEntrada real de recogida de TIE (Burgos, 08/12/2026, reconocimiento 2e-2): NIE y
    # nombre, sin desplegable de nacionalidad. Ofuscada.
    "acEntrada_sin_nacionalidad": "04b-acEntrada-sin-nacionalidad.html",
    # acEntrada real del certificado UE (Burgos, 08/12/2026, reconocimiento 2e-2): N.I.E.
    # (marcado), D.N.I. o pasaporte y nombre, sin nacionalidad. Ofuscada.
    "acEntrada_nie_dni_pasaporte": "04c-acEntrada-nie-dni-pasaporte.html",
    # acEntrada real de asignación de NIE (Burgos, 08/12/2026): documento (D.N.I. marcado),
    # nombre, nacionalidad y año de nacimiento. Ofuscada.
    "acEntrada_asignacion_nie": "04d-acEntrada-asignacion-nie.html",
    # acEntrada real de regreso (Burgos, 08/12/2026): documento (N.I.E. marcado o
    # pasaporte), nombre, año de nacimiento y caducidad de la tarjeta, sin nacionalidad.
    "acEntrada_regreso": "04e-acEntrada-regreso.html",
    "acValidarEntrada": "05-acValidarEntrada.html",
    "acCitar": "06-acCitar-sin-cita.html",
    # acCitar real «sin cita» (23/11/2026): título «Información» y botón «Aceptar» (enviar()
    # → POST index.html), que es lo que usa flujo.repetir. Sin línea de identidad.
    "acCitar_informacion": "06b-acCitar-informacion.html",
    "acCitar_informacion": "06b-acCitar-informacion.html",
    # acCitar real CON cita (24-25/11/2026): «Paso 1 de 5», select#idSede y «Siguiente».
    "acCitar_hay_cita": "06c-acCitar-hay-cita.html",
    "acCitar_hay_cita_badajoz": "06d-acCitar-hay-cita-badajoz.html",
    # Pasos 2 y 3 de la reserva, REALES (HAY_CITA en Badajoz, 25/11/2026), ofuscados.
    # 07: teléfono y correo (con línea de identidad). 08: los 3 huecos y el CAPTCHA.
    "acVerFormulario": "07-acVerFormulario.html",
    "acOfertarCita": "08-acOfertarCita.html",
    # Paso 4 REAL (primera reserva completa, 27/11/2026), ofuscado: chkTotal, enviarCorreo,
    # btnConfirmar (envia() → acGrabarCita, sin diálogo). Sin línea de identidad.
    "acVerificarCita": "09-acVerificarCita.html",
    "challenge_f5": "f5-challenge-tspd.html",
    # Cargador de F5 visto en ICP real (fase 1 de prueba_icp_real.py, 22/11/2026): DOM
    # tras ejecutar los scripts, ya ofuscado y sin datos personales.
    "challenge_f5_cargador": "f5-challenge-loader.html",
}

# Titular ficticio (el mismo que en los tests de integración).
NIE = "Y7654321G"
NOMBRE = "Zacarías Quintanilla Ébano"
MOVIL = "612345678"
EMAIL = "ficticio@ejemplo.test"

# Pasos 2 a 4 de la reserva: páginas reales (FICHEROS). Paso 5 (justificante): SINTÉTICO;
# la página real lleva datos personales y solo se guarda sin ofuscar en citas/. La
# variante con código por SMS (09b) también es sintética.
RESERVA_REAL = ("acVerFormulario", "acOfertarCita", "acVerificarCita")
RESERVA = FIXTURES / "reserva-sintetica"
RESERVA_SINTETICA = {
    "acGrabarCita": "10-acGrabarCita.html",
}


def leer_reserva(fichero: str) -> str:
    """Página sintética de la reserva con el titular ficticio en sus marcadores."""
    return (
        (RESERVA / fichero).read_text(encoding="utf-8")
        .replace("{{IDENTIDAD}}", f"{NOMBRE.upper()} - {NIE}")
        .replace("{{MOVIL}}", MOVIL)
        .replace("{{EMAIL}}", EMAIL)
    )


def leer(pagina: str) -> str:
    return (FIXTURES / FICHEROS[pagina]).read_text(encoding="utf-8")


# Sustitutos que icp/reserva.py pone al guardar el móvil y el correo del titular.
MOVIL_GUARDADO = "600000000"
EMAIL_GUARDADO = "prueba@example.invalid"


def con_titular_si_hay(pagina: str) -> str:
    """Como con_titular, pero deja la página tal cual si no tiene línea de identidad. Si la
    página real se guardó con el contacto sustituido (paso 4), vuelve a poner el del
    titular ficticio: así los tests comprueban que se quita al guardar."""
    try:
        html = con_titular(pagina)
    except AssertionError:
        html = leer(pagina)
    return html.replace(MOVIL_GUARDADO, MOVIL).replace(EMAIL_GUARDADO, EMAIL)


def con_titular(pagina: str, identidad: str | None = None) -> str:
    """La fixture con el titular ficticio en la línea de identidad (como la vería ICP)."""
    identidad = identidad or f"{NOMBRE.upper()} - {NIE}"
    html, n = re.subn(
        r"(Identidad del usuario de cita</legend>\s*<span>)[^<]*(</span>)",
        lambda m: m.group(1) + identidad + m.group(2),
        leer(pagina),
    )
    assert n == 1, "la fixture no tiene la línea de identidad"
    return html
