# Imagen del CMS (etapa 2): Django + uvicorn + psycopg. Se construye desde la raíz del repo:
#   docker build -f cms/Dockerfile -t cita-cms:dev .
#
# La imagen del motor no cambia: el CMS usa el paquete cita_watcher (datos/, perfiles, db)
# instalado sin dependencias, así que no arrastra Playwright ni Firefox. Nunca habla con ICP.
FROM python:3.12-slim@sha256:05a994d2344eb364cc186910f4fc8786a38215f39f00d0acc25bff33a08f4177 AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app
COPY cms/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt && rm /tmp/requirements.txt

# Motor sin sus dependencias (playwright): solo se importan datos/, perfiles, db y afines.
COPY pyproject.toml ./
COPY src ./src
RUN pip install --no-cache-dir --no-deps . && rm -rf src build

# Migraciones (para comprobar que el esquema es el de esta imagen) y perfiles (trámites
# hasta la fase 2e).
COPY db ./db
COPY perfiles ./perfiles
COPY cms ./cms
ENV MIGRATIONS_DIR=/app/db/migrations \
    MIGRATIONS_CMS_DIR=/app/db/migrations-cms \
    CITA_PERFILES_DIR=/app/perfiles
WORKDIR /app/cms

# Etapa de tests: necesitan PostgreSQL, así que no se lanzan en el build; el CI los
# ejecuta en el job integration (manage.py test, con PGHOST de un PostgreSQL efímero).
FROM base AS test
CMD ["python", "manage.py", "test", "panel", "-v", "2"]

# Etapa de ejecución (por defecto)
FROM base AS runtime
RUN groupadd --system --gid 10001 app \
    && useradd --system --uid 10001 --gid 10001 --no-create-home --home-dir /nonexistent app
USER app
EXPOSE 8000
CMD ["/app/cms/arrancar.sh"]
