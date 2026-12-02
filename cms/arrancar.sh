#!/bin/sh
# Arranque del contenedor del CMS: comprobar el esquema, migrar las tablas de Django (en
# `cms`), fijar el usuario y servir con uvicorn.
#
# TLS con el certificado de Tailscale de /certs (el mismo que noVNC), como ntfy y noVNC:
# así las cookies van marcadas como seguras. Sin certificado legible, el CMS no arranca
# salvo con CMS_SIN_TLS=1 (solo para probar en local por http://127.0.0.1).
set -eu

CERT="${CMS_CERT:-/certs/server.crt}"
CLAVE="${CMS_KEY:-/certs/server.key}"

python manage.py preparar

if [ -r "$CERT" ] && [ -r "$CLAVE" ]; then
    exec uvicorn cms.asgi:application --host 0.0.0.0 --port 8000 --no-server-header \
        --ssl-certfile "$CERT" --ssl-keyfile "$CLAVE"
elif [ "${CMS_SIN_TLS:-0}" = "1" ]; then
    echo "aviso: CMS sin TLS (CMS_SIN_TLS=1): solo para pruebas en local" >&2
    exec uvicorn cms.asgi:application --host 0.0.0.0 --port 8000 --no-server-header
else
    echo "error: sin certificado legible en $CERT y $CLAVE; el CMS no arranca sin TLS" >&2
    exit 1
fi
