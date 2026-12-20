# Imagen base: Playwright para Python 1.65.2 (Ubuntu noble, Python 3.12, Firefox
# incluido). Versión y digest fijados; el paquete playwright de pyproject.toml debe
# coincidir con esta versión.
FROM mcr.microsoft.com/playwright/python:v1.65.2-noble@sha256:38dd67fc654b56b3cba611e4c8eb71cd33750e1cd29eea2a5dc00b484817a75f AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# Pantalla virtual, VNC y noVNC para el relevo en el CAPTCHA (docker/arranque.sh y
# docker/supervisord.conf) y supervisord como proceso principal.
RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        xvfb x11vnc novnc websockify supervisor libnss3-tools tini \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Plantilla de perfil de Firefox con el intermedio que ICP no envía (docs/contexto.md,
# «Certificado de ICP»). Sin él, el Firefox de Playwright (sin precarga de intermedios)
# da SEC_ERROR_UNKNOWN_ISSUER. Se importa con confianza ",,": solo completa la cadena
# hasta DigiCert Global Root G2, que ya trae Firefox. Si la huella no coincide, el
# build falla.
ARG HUELLA_RAPIDSSL=4422e963ee53cd58cc9f85cd40bf5ffec0095fdf1a154535661c1c06bcadc69b
COPY docker/certs/RapidSSL_TLS_RSA_CA_G1.pem /app/certs/
RUN test "$(openssl x509 -in /app/certs/RapidSSL_TLS_RSA_CA_G1.pem -outform der | sha256sum | cut -d' ' -f1)" = "$HUELLA_RAPIDSSL" \
    && mkdir /app/firefox-perfil \
    && certutil -N -d sql:/app/firefox-perfil --empty-password \
    && certutil -A -d sql:/app/firefox-perfil -n "RapidSSL TLS RSA CA G1" -t ",," -i /app/certs/RapidSSL_TLS_RSA_CA_G1.pem \
    && chmod -R a+rX /app/firefox-perfil

ENV CITA_PERFIL_FIREFOX=/app/firefox-perfil \
    CITA_HUELLA_RAPIDSSL=$HUELLA_RAPIDSSL

COPY pyproject.toml ./
COPY src ./src
RUN pip install --no-cache-dir .

# === NUEVO: Firefox parcheado ===
ENV INVISIBLE_PLAYWRIGHT_CACHE_DIR=/opt/invisible-playwright-cache
# Versión FIJA (30/11/2026): sin fijar, cada build cogía la última (0.58 el 23/11, 0.61 el
# 30/11) con un Firefox parcheado distinto. La 0.61.0 (firefox-71) pasó el challenge de F5
# contra ICP real desde el HP y desde el NAS. Cambiarla solo tras probarla con
# `probar --hasta acInfo`.
RUN pip install --no-cache-dir invisible-playwright==0.61.0 \
    && python -m invisible_playwright fetch \
    && chown -R 10001:10001 /opt/invisible-playwright-cache \
    && chmod -R a+rX /opt/invisible-playwright-cache
# === FIN NUEVO ===

COPY db ./db
# Perfiles TOML: semilla (`perfil importar perfiles/<id>.toml`) y tests; el motor los lee
# de la base desde la 2f-1 (migración 0025).
COPY perfiles ./perfiles
# Página del móvil para el relevo del CAPTCHA; arranque.sh la copia a la carpeta de noVNC.
COPY herramientas/novnc-captcha.html /app/novnc/captcha.html
ENV MIGRATIONS_DIR=/app/db/migrations

# Etapa de tests: podman build --target test .
# Los tests de integración se saltan aquí (sin PGHOST); el CI los ejecuta aparte.
FROM base AS test
COPY tests ./tests
COPY herramientas ./herramientas
COPY docker ./docker
COPY Dockerfile ./Dockerfile
# Despliegue de los motores remotos (4e): solo lo que revisan los tests (deploy/ tiene
# directorios de datos locales que no deben entrar en la imagen).
COPY deploy/compose.yaml deploy/actualizar ./deploy/
COPY deploy/postgres ./deploy/postgres
COPY deploy/podman ./deploy/podman
RUN pip install --no-cache-dir pytest && pytest -q -rs

# Etapa de ejecución (por defecto)
FROM base AS runtime
# UID y GID fijos (10001): los volúmenes de citas/ y capturas/ se entregan a ese dueño.
# La caché de invisible-playwright ya pertenece a 10001:10001 desde la etapa base.
RUN groupadd --system --gid 10001 app \
    && useradd --system --uid 10001 --gid 10001 --create-home --home-dir /home/app app

COPY docker/supervisord.conf /etc/supervisor/cita-watcher.conf
COPY docker/arranque.sh /usr/local/bin/arranque.sh
USER app
# tini como PID 1 (v0.3.5): recoge sin ruido los procesos huérfanos de Firefox al cerrar
# cada sesión, que supervisord, como PID 1, anotaba como «reaped unknown pid» en el log, y
# pasa SIGTERM a supervisord. `docker compose run … python -m cita_watcher migrar` va
# igual, detrás de tini.
ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["/usr/local/bin/arranque.sh"]
