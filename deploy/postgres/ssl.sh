#!/bin/sh
# Arranque de PostgreSQL con TLS para los motores remotos (fase 4e de la etapa 4,
# deploy/README.md). Es el entrypoint del servicio `db` de compose.yaml:
#
#   ssl.sh postgres …   (arranque) copia el certificado de Tailscale de /certs a un sitio
#                       del contenedor con el dueño y los permisos que PostgreSQL exige a la
#                       clave (postgres, 0600), y arranca con ssl=on y el pg_hba propio. Sin
#                       certificado arranca sin TLS y lo dice: los motores remotos no entran
#                       (pg_hba solo los admite con TLS), el NAS y el CMS sí.
#   ssl.sh recargar     (renovación del certificado, renew-ts-cert.sh) vuelve a copiarlo y
#                       recarga la configuración sin cortar conexiones (pg_reload_conf).
set -eu

ORIGEN="${CITA_PG_CERTS:-/certs}"
DESTINO=/var/lib/postgresql/ssl
HBA=/cita/pg_hba.conf

copiar() {
    [ -s "$ORIGEN/server.crt" ] && [ -s "$ORIGEN/server.key" ] || return 1
    mkdir -p "$DESTINO"
    cp "$ORIGEN/server.crt" "$DESTINO/server.crt"
    cp "$ORIGEN/server.key" "$DESTINO/server.key"
    chown -R postgres:postgres "$DESTINO"
    chmod 0700 "$DESTINO"
    chmod 0644 "$DESTINO/server.crt"
    chmod 0600 "$DESTINO/server.key"
}

if [ "${1:-}" = recargar ]; then
    copiar || { echo "ssl.sh: falta $ORIGEN/server.crt o server.key; nada que recargar" >&2; exit 1; }
    gosu postgres psql -U "${POSTGRES_USER:-postgres}" -d "${POSTGRES_DB:-postgres}" -qAtc "SELECT pg_reload_conf()" >/dev/null
    echo "ssl.sh: certificado copiado y configuración recargada"
    exit 0
fi

if copiar; then
    set -- "$@" -c ssl=on -c "ssl_cert_file=$DESTINO/server.crt" -c "ssl_key_file=$DESTINO/server.key" \
        -c ssl_min_protocol_version=TLSv1.2
else
    echo "ssl.sh: AVISO: sin certificado en $ORIGEN (server.crt y server.key): PostgreSQL sin TLS;" >&2
    echo "        los motores remotos no podrán conectarse (pg_hba solo los admite con TLS)." >&2
fi
exec docker-entrypoint.sh "$@" -c "hba_file=$HBA"
