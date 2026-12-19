#!/usr/bin/env bash
# Pruebas en local: arranca, para o muestra `vigilar` dentro de tmux (sesión «cita").
#
#   herramientas/vigilar.sh arrancar   base de pruebas en marcha + vigilar en tmux
#   herramientas/vigilar.sh parar      Ctrl-C a vigilar y cierra la sesión de tmux
#   herramientas/vigilar.sh estado     base, tmux y últimas líneas del log
#   herramientas/vigilar.sh vnc        comprueba que noVNC responde en la IP de Tailscale
#   herramientas/vigilar.sh aviso      manda un aviso de prueba por ntfy (tema <NTFY_TEMA>-prueba)
#
# noVNC (relevo humano en el CAPTCHA del paso 3): el puerto 6080 se publica SOLO en la IP
# de Tailscale del HP; sin Tailscale activo no se arranca. Variables en deploy/.env:
# NTFY_TEMA, NTFY_URL (opcional), NOVNC_URL y VNC_PASSWORD.
#
# Pensado para retomar tras reiniciar o mover el portátil. Solo arranca; la comprobación
# de salida (ASN) la hace vigilar antes de cada sesión: fuera de la red esperada no
# consulta a ICP y lo dice en el log.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SESION=cita
BD=cita-prueba-pg
LOG_DIR="$REPO/capturas-prueba"

NOVNC_PUERTO=6080

# IP de Tailscale del HP (vacía si Tailscale no está activo).
ip_tailscale() {
  tailscale ip -4 2>/dev/null | head -n1 || true
}

# Igual que la función W de ~/.bashrc. Con «-it» como primer argumento, con terminal
# (vigilar: así Ctrl-C llega a python); sin él, para órdenes cortas fuera de una terminal.
# Con «--novnc IP» (tras -it), publica noVNC solo en esa IP.
contenedor() {
  local tty=() pub=()
  if [ "${1:-}" = "-it" ]; then tty=(-it); shift; fi
  if [ "${1:-}" = "--novnc" ]; then pub=(-p "$2:$NOVNC_PUERTO:6080"); shift 2; fi
  ( cd "$REPO"
    set -a; . ./deploy/.env; set +a
    docker run --rm "${tty[@]}" "${pub[@]}" --network cita-prueba --security-opt label=disable \
      -e PGHOST=$BD -e PGUSER=postgres -e PGPASSWORD=prueba -e PGDATABASE=cita \
      -e CITA_CLAVE_DATOS -e HOME=/tmp -e PYTHONPATH=/app/src \
      -e CITA_MOTOR="${CITA_MOTOR:-NAS}" \
      -e NTFY_URL -e NTFY_TEMA -e NTFY_TOKEN -e NOVNC_URL -e VNC_PASSWORD \
      -e CITA_PANTALLA="${CITA_PANTALLA:-1920x1080}" \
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
  local ip
  ip="$(ip_tailscale)"
  if [ -z "$ip" ]; then
    echo "error: Tailscale no está activo (tailscale ip -4): sin él no hay noVNC para el CAPTCHA" >&2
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
    "$(declare -f contenedor); REPO='$REPO' BD='$BD' NOVNC_PUERTO='$NOVNC_PUERTO'; \
     contenedor -it --novnc '$ip' sh /app/herramientas/arranque-poc.sh 2>&1 | tee -a '$log'; \
     echo; echo 'vigilar terminado. Pulsa Enter para cerrar.'; read -r _"
  echo
  echo "vigilar lanzado en tmux («$SESION»). Log: $log"
  echo "  móvil: http://$ip:$NOVNC_PUERTO/captcha.html   PC: http://$ip:$NOVNC_PUERTO/vnc.html (solo por Tailscale)"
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

vnc() {
  local ip codigo
  ip="$(ip_tailscale)"
  [ -n "$ip" ] || { echo "error: Tailscale no está activo" >&2; exit 1; }
  codigo="$(curl -s -o /dev/null -w '%{http_code}' --max-time 5 "http://$ip:$NOVNC_PUERTO/vnc.html" || true)"
  if [ "$codigo" = "200" ]; then
    echo "noVNC responde: http://$ip:$NOVNC_PUERTO/captcha.html (móvil) y /vnc.html?autoconnect=1 (PC)"
  else
    echo "noVNC no responde en $ip:$NOVNC_PUERTO (HTTP ${codigo:-sin respuesta}); ¿vigilar en marcha? ¿VNC_PASSWORD en deploy/.env?" >&2
    exit 1
  fi
}

aviso() {
  [ -f "$REPO/deploy/.env" ] || { echo "error: falta deploy/.env" >&2; exit 1; }
  contenedor python -m cita_watcher aviso-prueba
}

case "${1:-}" in
  arrancar) arrancar ;;
  parar) parar ;;
  estado) estado ;;
  vnc) vnc ;;
  aviso) aviso ;;
  *) echo "uso: $0 arrancar|parar|estado|vnc|aviso" >&2; exit 2 ;;
esac
