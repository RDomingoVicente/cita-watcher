#!/usr/bin/env bash
# Pruebas en local: arranca, para o muestra `vigilar` dentro de tmux (sesión «cita").
#
#   herramientas/vigilar.sh arrancar   base de pruebas en marcha + vigilar en tmux
#   herramientas/vigilar.sh parar      Ctrl-C a vigilar y cierra la sesión de tmux
#   herramientas/vigilar.sh estado     base, tmux y últimas líneas del log
#
# Pensado para retomar tras reiniciar o mover el portátil. Solo arranca; la comprobación
# de salida (ASN) la hace vigilar antes de cada sesión: fuera de la red esperada no
# consulta a ICP y lo dice en el log.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SESION=cita
BD=cita-prueba-pg
LOG_DIR="$REPO/capturas-prueba"

# Igual que la función W de ~/.bashrc. Con «-it» como primer argumento, con terminal
# (vigilar: así Ctrl-C llega a python); sin él, para órdenes cortas fuera de una terminal.
contenedor() {
  local tty=()
  if [ "${1:-}" = "-it" ]; then tty=(-it); shift; fi
  ( cd "$REPO"
    set -a; . ./deploy/.env; set +a
    docker run --rm "${tty[@]}" --network cita-prueba --security-opt label=disable \
      -e PGHOST=$BD -e PGUSER=postgres -e PGPASSWORD=prueba -e PGDATABASE=cita \
      -e CITA_CLAVE_DATOS -e HOME=/tmp -e PYTHONPATH=/app/src \
      -e CITA_CITAS_DIR=/out/citas -e CITA_CAPTURAS_DIR=/out/capturas \
      -v "$PWD/src:/app/src:ro" -v "$PWD/db:/app/db:ro" -v "$PWD/perfiles:/app/perfiles:ro" \
      -v "$PWD/herramientas:/app/herramientas" -v "$PWD/capturas-prueba:/out" \
      --user 0:0 cita-watcher:dev "$@" )
}

base() {
  if [ "$(docker inspect -f '{{.State.Running}}' $BD 2>/dev/null)" != "true" ]; then
    echo "arrancando la base de pruebas ($BD)…"
    docker start $BD >/dev/null
  fi
  for _ in $(seq 30); do
    docker exec $BD pg_isready -q -U postgres && return 0
    sleep 1
  done
  echo "error: $BD no responde" >&2
  exit 1
}

arrancar() {
  [ -f "$REPO/deploy/.env" ] || { echo "error: falta deploy/.env" >&2; exit 1; }
  if tmux has-session -t $SESION 2>/dev/null; then
    echo "ya hay una sesión tmux «$SESION» (¿vigilar en marcha?): tmux attach -t $SESION" >&2
    exit 1
  fi
  base
  echo "búsquedas:"
  contenedor python -m cita_watcher busqueda listar
  mkdir -p "$LOG_DIR"
  # El log en el anfitrión con la fecha local; vigilar escribe las horas en UTC.
  local log="$LOG_DIR/vigilar-$(date +%Y%m%d).log"
  printf '\n===== arranque %s =====\n' "$(date '+%Y-%m-%d %H:%M:%S %Z')" >>"$log"
  tmux new-session -d -s $SESION \
    "$(declare -f contenedor); REPO='$REPO' BD='$BD'; \
     contenedor -it sh -c 'Xvfb :99 -screen 0 1280x1024x24 -nolisten tcp >/tmp/xvfb.log 2>&1 & sleep 2; \
       DISPLAY=:99 python -u -m cita_watcher vigilar' 2>&1 | tee -a '$log'; \
     echo; echo 'vigilar terminado. Pulsa Enter para cerrar.'; read -r _"
  echo
  echo "vigilar lanzado en tmux («$SESION»). Log: $log"
  echo "  ver:   tmux attach -t $SESION   (salir sin pararlo: Ctrl-b y luego d)"
  echo "  parar: $0 parar"
}

parar() {
  if ! tmux has-session -t $SESION 2>/dev/null; then
    echo "no hay sesión tmux «$SESION»"
    return 0
  fi
  echo "parando vigilar (Ctrl-C)…"
  tmux send-keys -t $SESION C-c
  for _ in $(seq 30); do
    docker ps --format '{{.Command}}' | grep -q 'cita_watcher vigilar' || break
    sleep 1
  done
  tmux kill-session -t $SESION 2>/dev/null || true
  if docker ps --format '{{.Command}}' | grep -q 'cita_watcher vigilar'; then
    echo "aviso: el contenedor de vigilar sigue vivo; revísalo con: docker ps" >&2
    exit 1
  fi
  echo "vigilar parado."
}

estado() {
  echo -n "base de pruebas: "; docker inspect -f '{{.State.Status}}' $BD 2>/dev/null || echo "no existe"
  echo -n "tmux «$SESION»: "; tmux has-session -t $SESION 2>/dev/null && echo "sí" || echo "no"
  local log
  log="$(ls -1t "$LOG_DIR"/vigilar-*.log 2>/dev/null | head -1 || true)"
  if [ -n "$log" ]; then
    echo "últimas líneas de $log:"
    tail -n 15 "$log"
  fi
}

case "${1:-}" in
  arrancar) arrancar ;;
  parar) parar ;;
  estado) estado ;;
  *) echo "uso: $0 arrancar|parar|estado" >&2; exit 2 ;;
esac
