# Imagen base: Playwright para Python 1.65.2 (Ubuntu noble, Python 3.12, Firefox
# incluido). Versión y digest fijados; el paquete playwright de pyproject.toml debe
# coincidir con esta versión.
FROM mcr.microsoft.com/playwright/python:v1.65.2-noble@sha256:38dd67fc654b56b3cba611e4c8eb71cd33750e1cd29eea2a5dc00b484817a75f AS base
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1
# Pantalla virtual, VNC y noVNC para la sesión de reserva (se configuran en el paso
# 1d) y supervisord como proceso principal.
RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        xvfb x11vnc novnc websockify supervisor \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY pyproject.toml ./
COPY src ./src
RUN pip install --no-cache-dir .
COPY db ./db
COPY perfiles ./perfiles
ENV MIGRATIONS_DIR=/app/db/migrations \
    CITA_PERFILES_DIR=/app/perfiles

# Etapa de tests: docker build --target test .
# Los tests de integración se saltan aquí (sin PGHOST); el CI los ejecuta aparte.
FROM base AS test
COPY tests ./tests
COPY herramientas ./herramientas
RUN pip install --no-cache-dir pytest && pytest -q -rs

# Etapa de ejecución (por defecto)
FROM base AS runtime
# UID y GID fijos (10001): los volúmenes de citas/ y capturas/ se entregan a ese dueño.
RUN groupadd --system --gid 10001 app \
    && useradd --system --uid 10001 --gid 10001 --create-home --home-dir /home/app app
COPY docker/supervisord.conf /etc/supervisor/cita-watcher.conf
COPY docker/arranque.sh /usr/local/bin/arranque.sh
USER app
CMD ["/usr/local/bin/arranque.sh"]
