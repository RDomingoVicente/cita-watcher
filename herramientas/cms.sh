#!/usr/bin/env bash
# CMS en local (etapa 2), contra el PostgreSQL de pruebas del HP (cita-prueba-pg).
#
#   herramientas/cms.sh construir   imágenes cita-cms:test y cita-cms:dev (cms/Dockerfile)
#   herramientas/cms.sh base        crea la base cita_cms_dev (migraciones + datos ficticios); si ya existe, la migra
#   herramientas/cms.sh ejemplos    añade a cita_cms_dev citas ficticias en cada estado (fase 2d-1) y el
#                                   catálogo de ejemplo (2e-3), si la base es de antes
#                                   y avisos de ntfy y un problema resuelto (fase 2d-3); logs
#                                   ficticios del motor de ayer y hoy en $CMS_LOGS (fase 2d-3b)
#   herramientas/cms.sh test        tests del CMS (base temporal test_cita_cms_dev)
#   herramientas/cms.sh arrancar    CMS en http://127.0.0.1:8424/ (pide la contraseña)
#   herramientas/cms.sh arrancar --tailscale
#                                   CMS en http://<IP de Tailscale del HP>:8424/, solo en esa IP
#                                   (para probarlo desde el móvil o el PC por el tailnet)
#   CMS_CITAS=<dir> herramientas/cms.sh arrancar
#                                   monta <dir> (solo lectura) como la carpeta citas/ del NAS:
#                                   justificante de ejemplo-reservada en
#                                   <dir>/20261203-090000-ejemplo-reservada/justificante.png
#                                   Docker sin root: el 10001 del contenedor es en el HP el
#                                   <inicio de /etc/subuid> + 10000 (534288 en el HP). Permiso
#                                   solo para él, con ACL: setfacl -m u:534288:x en ~, <dir> y
#                                   la carpeta; setfacl -m u:534288:r en el PNG (0600).
#   herramientas/cms.sh linea [NIVEL] [texto]
#                                   añade una línea de log ahora (para ver el directo en Logs)
#   CMS_LOGS=<dir>                  carpeta de logs del motor que monta el CMS (solo lectura);
#                                   por defecto /tmp/cita-cms-logs, legible para el 10001 del
#                                   contenedor sin tocar permisos de ~ (Docker sin root)
#   herramientas/cms.sh parar       para el CMS local (y cualquier contenedor que ocupe el 8424)
#   herramientas/cms.sh borrar      borra la base cita_cms_dev (pide confirmación)
#
# El CMS corre en el contenedor «cita-cms-local». Antes de servir, `arrancar` comprueba en
# un paso aparte la contraseña del rol y `preparar` (esquema, usuario): si algo falla, el
# motivo sale en la terminal en lugar del «unable to upgrade to tcp» de podman.
#
# Seguridad:
#   - Solo la base cita_cms_dev, con los datos ficticios de cms/panel/tests/datos.py. La de
#     la PoC (cita) no se toca y su CITA_CLAVE_DATOS no se usa: el CMS local cifra con la
#     clave ficticia de esos datos (CLAVE_DEV, que no es secreta).
#   - Contra esta base no corre ningún motor: activar una búsqueda aquí nunca llega a ICP.
#     El CMS tampoco habla con ICP.
#   - Escucha solo en 127.0.0.1 o, con --tailscale, solo en la IP de Tailscale del HP (nunca
#     en la red local ni en 0.0.0.0). Sin TLS (CMS_SIN_TLS=1, CMS_COOKIES_SEGURAS=0): por el
#     tailnet el tráfico ya va cifrado (WireGuard). En el NAS va siempre con TLS.
#   - src/, cms/, db/ y perfiles/ se montan: no hace falta reconstruir al cambiar código.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BD_CONTENEDOR=cita-prueba-pg
BD=cita_cms_dev
PUERTO=8424
PASSWORD_ROL=cms-local-no-secreta
NOMBRE_CONTENEDOR=cita-cms-local
CLAVE_DEV=clave-ficticia-tests-cms-0123456789  # = panel/tests/datos.CLAVE
LOGS="${CMS_LOGS:-/tmp/cita-cms-logs}"

# Contenedores que publican el puerto del CMS (también los de antes del nombre fijo).
en_el_puerto() {
  docker ps --format '{{.Names}} {{.Ports}}' | awk -v p=":$PUERTO->" 'index($0, p) { print $1 }'
}

servidor() {
  if [ "$(docker inspect -f '{{.State.Running}}' $BD_CONTENEDOR 2>/dev/null)" != "true" ]; then
    echo "arrancando $BD_CONTENEDOR…"
    docker start $BD_CONTENEDOR >/dev/null
    sleep 3
  fi
}

contenedor() {
  local imagen=$1; shift
  local extra=()
  if [ "${1:-}" = "-it" ]; then extra=(-it); shift; fi
  docker run --rm "${extra[@]}" --network cita-prueba --security-opt label=disable \
    -e PGHOST=$BD_CONTENEDOR -e PGUSER=postgres -e PGPASSWORD=prueba -e PGDATABASE=$BD \
    -e CITA_CMS_PASSWORD=$PASSWORD_ROL -e CITA_CLAVE_DATOS=$CLAVE_DEV -e CMS_SECRET_KEY="${CMS_SECRET_KEY:-$(head -c 32 /dev/urandom | base64)}" \
    -e PYTHONPATH=/app/src -e HOME=/tmp \
    -v "$REPO/src:/app/src:ro" -v "$REPO/db:/app/db:ro" -v "$REPO/perfiles:/app/perfiles:ro" \
    -v "$REPO/cms:/app/cms:ro" \
    "${PUBLICAR[@]}" "${ENTORNO[@]}" "$imagen" "$@"
}
PUBLICAR=()
ENTORNO=()

case "${1:-}" in
  construir)
    cd "$REPO"
    docker build --load -f cms/Dockerfile --target test -t cita-cms:test .
    docker build --load -f cms/Dockerfile -t cita-cms:dev . ;;
  base)
    servidor
    if docker exec $BD_CONTENEDOR psql -U postgres -tAc "SELECT 1 FROM pg_database WHERE datname = '$BD'" | grep -q 1; then
      # Ya existe: solo las migraciones pendientes (las de cada fase); los datos se quedan.
      contenedor cita-cms:test python -c "
import psycopg
from cita_watcher import db
with psycopg.connect(autocommit=True) as c:
    hechas = db.migrar(c) + db.migrar(c, pista=db.CMS)
    db.configurar_rol(c, db.ROL_CMS, '$PASSWORD_ROL')
print('la base $BD ya existía; migraciones aplicadas ahora:', ', '.join(hechas) or 'ninguna')
print('(herramientas/cms.sh borrar para empezar de cero)')
"
      exit 0
    fi
    docker exec $BD_CONTENEDOR psql -U postgres -c "CREATE DATABASE $BD" >/dev/null
    contenedor cita-cms:test python -c "
import psycopg
from cita_watcher import db
from panel.tests import datos
with psycopg.connect(autocommit=True) as c:
    print('migraciones:', ', '.join(db.migrar(c) + db.migrar(c, pista=db.CMS)))
    db.configurar_rol(c, db.ROL_CMS, '$PASSWORD_ROL')
    datos.crear(c)
print('base $BD con datos ficticios')
" ;;
  ejemplos)
    servidor
    contenedor cita-cms:test python -c "
import psycopg
from panel.tests import datos
with psycopg.connect(autocommit=True) as c:
    print('citas de ejemplo:', ', '.join(datos.crear_citas(c)) or 'ya estaban')
    print('avisos y problemas de ejemplo:', 'añadidos' if datos.crear_actividad(c) else 'ya estaban')
    datos.crear_catalogo(c)  # 2e-3/2f-2: idempotente; las bases de antes de la 2e-3 no lo tenían
    print('catálogo de ejemplo: Burgos, Badajoz y Santa Cruz de Tenerife')
"
    echo "logs de ejemplo (ayer y hoy, se sobrescriben):"
    python3 "$REPO/cms/panel/tests/logs_ejemplo.py" "$LOGS" ;;
  linea)
    [ -d "$LOGS" ] || { echo "error: no existe $LOGS (herramientas/cms.sh ejemplos)" >&2; exit 1; }
    python3 "$REPO/cms/panel/tests/logs_ejemplo.py" "$LOGS" linea "${2:-INFO}" "${3:-línea de prueba}" ;;
  test)
    servidor
    contenedor cita-cms:test python manage.py test panel -v 2 ;;
  arrancar)
    servidor
    OCUPADO="$(en_el_puerto)"
    if [ -n "$OCUPADO" ]; then
      echo "error: ya hay un CMS en el puerto $PUERTO (contenedor: $OCUPADO)." >&2
      echo "       Páralo con: herramientas/cms.sh parar" >&2
      exit 1
    fi
    # La contraseña de un rol vale para todo el servidor PostgreSQL y `test` pone la suya:
    # se vuelve a fijar la de la base local antes de arrancar.
    docker exec $BD_CONTENEDOR psql -U postgres -d $BD -v ON_ERROR_STOP=1 -qc \
      "ALTER ROLE cita_cms LOGIN PASSWORD '$PASSWORD_ROL'" >/dev/null \
      || { echo "error: no se pudo fijar la contraseña de cita_cms (¿falta herramientas/cms.sh base?)" >&2; exit 1; }
    if [ -z "${CMS_PASSWORD:-}" ]; then
      read -r -s -p "Contraseña para el usuario admin del CMS local (≥ 8 caracteres): " CMS_PASSWORD; echo
    fi
    # Lo comprueba también `preparar`, pero si el contenedor muere al arrancar, podman con
    # -it solo dice «unable to upgrade to tcp, received 500» y el motivo se pierde.
    if [ ${#CMS_PASSWORD} -lt 8 ]; then
      echo "error: la contraseña del CMS debe tener al menos 8 caracteres" >&2; exit 1
    fi
    IP=127.0.0.1
    HOSTS=""
    if [ "${2:-}" = "--tailscale" ]; then
      IP="$(tailscale ip -4 2>/dev/null | head -n1 || true)"
      [ -n "$IP" ] || { echo "error: Tailscale no está activo (tailscale ip -4)" >&2; exit 1; }
      NOMBRE="$(tailscale status --json 2>/dev/null \
        | python3 -c 'import json,sys; print(json.load(sys.stdin)["Self"]["DNSName"].rstrip("."))' || true)"
      HOSTS="$IP${NOMBRE:+,$NOMBRE}"
    elif [ -n "${2:-}" ]; then
      echo "uso: $0 arrancar [--tailscale]" >&2; exit 2
    fi
    ENTORNO=(-e CMS_USUARIO=admin -e CMS_PASSWORD="$CMS_PASSWORD" -e CMS_SIN_TLS=1 -e CMS_COOKIES_SEGURAS=0
             -e CMS_PGUSER=cita_cms -e CMS_HOSTS="$HOSTS")
    # Paso aparte y sin -it: si `preparar` falla, su error se ve aquí.
    echo "comprobando esquema y usuario (manage.py preparar)…"
    contenedor cita-cms:dev python manage.py preparar \
      || { echo "error: preparar ha fallado (mensaje justo encima); el CMS no se arranca" >&2; exit 1; }
    if [ -n "${CMS_CITAS:-}" ]; then
      [ -d "$CMS_CITAS" ] || { echo "error: CMS_CITAS=$CMS_CITAS no es un directorio" >&2; exit 1; }
      ENTORNO+=(-e CITA_CITAS_DIR=/citas -v "$(cd "$CMS_CITAS" && pwd):/citas:ro")
      echo "justificantes desde $CMS_CITAS (solo lectura)"
    fi
    if [ -d "$LOGS" ]; then
      ENTORNO+=(-e CITA_LOGS_DIR=/logs -v "$(cd "$LOGS" && pwd):/logs:ro")
      echo "logs del motor desde $LOGS (solo lectura)"
    else
      echo "sin logs de ejemplo ($LOGS): herramientas/cms.sh ejemplos los crea"
    fi
    PUBLICAR=(--name "$NOMBRE_CONTENEDOR" -p "$IP:$PUERTO:8000")
    echo "CMS local en http://$IP:$PUERTO/   (usuario admin; Ctrl-C para parar)"
    [ -n "${NOMBRE:-}" ] && echo "  también: http://$NOMBRE:$PUERTO/"
    contenedor cita-cms:dev -it ;;
  parar)
    OCUPADO="$(en_el_puerto)"
    [ -n "$OCUPADO" ] || { echo "no hay ningún CMS en el puerto $PUERTO"; exit 0; }
    for c in $OCUPADO; do docker stop "$c" >/dev/null && echo "parado: $c"; done ;;
  borrar)
    servidor
    read -r -p "¿Borrar la base $BD (solo datos ficticios)? [s/N] " r
    [ "$r" = "s" ] || exit 0
    docker exec $BD_CONTENEDOR psql -U postgres -c "DROP DATABASE IF EXISTS $BD WITH (FORCE)" ;;
  *) echo "uso: $0 construir|base|ejemplos|linea|test|arrancar [--tailscale]|parar|borrar" >&2; exit 2 ;;
esac
