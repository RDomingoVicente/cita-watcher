#!/usr/bin/env bash
# Catálogo de trámites en local: completa el catálogo de la base de pruebas (cita, en
# cita-prueba-pg; tablas de la 0023) contra ICP real, dentro de tmux (sesión «catalogo»), con
# log en capturas-prueba/catalogo-AAAAMMDD.log.
#
#   herramientas/catalogo.sh arrancar [N]   hasta N provincias (por defecto, todas las pendientes)
#   herramientas/catalogo.sh provincia NOMBRE        captura el citar de una provincia (también
#                                                   Madrid y Barcelona, que las tandas no cogen)
#   herramientas/catalogo.sh reconocer PROVINCIA ALIAS  hasta acEntrada sin enviar nada (2e-2);
#                                                   HTML ofuscado en capturas-prueba/reconocimiento/
#   herramientas/catalogo.sh estado         provincias (capturadas, fallidas), rechazo y log
#   herramientas/catalogo.sh exportar       la base → herramientas/catalogo/tramites.json (para el NAS)
#   herramientas/catalogo.sh parar          Ctrl-C al crawler y cierra la sesión de tmux
#
# La primera vez (base sin catálogo), arrancar importa la semilla de git:
# herramientas/catalogo/provincias.toml y tramites.json.
#
# Toca ICP real: lo lanza el usuario (CLAUDE.md, «Reglas para ICP»). Todo lo que protege a
# ICP lo hace herramientas/catalogo_tramites.py, no este script:
#   - comprobación de salida (ASN) antes de cada provincia;
#   - suelo global (intervalo.minimo_s) y, entre provincias, catalogo.espera_s (0008: 180 s);
#   - ante WAF_RECHAZO (rechazo del F5 o «Too Many Requests») para y no vuelve a tocar ICP
#     hasta pasado catalogo.pausa_rechazo_s (0008: 12 h; tabla catalogo_rechazo);
#   - las tandas se saltan las provincias de aplicaciones sin verificar (Madrid, Barcelona)
#     o fuera de la lista cerrada y las que fallaron.
# Este script solo prepara el entorno: base de pruebas, migraciones (0008) y tmux.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SESION=catalogo
SESION_VIGILAR=cita
BD=cita-prueba-pg
LOG_DIR="$REPO/capturas-prueba"
MAX_POR_DEFECTO=60  # más que provincias hay: «todas las pendientes»

# Como la función W de ~/.bashrc. Con «-it» como primer argumento, con terminal.
contenedor() {
  local tty=()
  if [ "${1:-}" = "-it" ]; then tty=(-it); shift; fi
  ( cd "$REPO"
    set -a; . ./deploy/.env; set +a
    docker run --rm "${tty[@]}" --network cita-prueba --security-opt label=disable \
      -e PGHOST=$BD -e PGUSER=postgres -e PGPASSWORD=prueba -e PGDATABASE=cita \
      -e CITA_CLAVE_DATOS -e ASN_ESPERADO -e HOME=/tmp -e PYTHONPATH=/app/src \
      -e CITA_MOTOR="${CITA_MOTOR:-NAS}" \
      -e CITA_RECONOCIMIENTO_DIR=/out/reconocimiento \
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
  local max="${1:-$MAX_POR_DEFECTO}"
  [[ "$max" =~ ^[1-9][0-9]*$ ]] || { echo "error: N debe ser un entero positivo" >&2; exit 2; }
  [ -f "$REPO/deploy/.env" ] || { echo "error: falta deploy/.env" >&2; exit 1; }
  if tmux has-session -t $SESION 2>/dev/null; then
    echo "ya hay una sesión tmux «$SESION» (¿catálogo en marcha?): tmux attach -t $SESION" >&2
    exit 1
  fi
  # vigilar y el crawler piden turno en la misma base: si vigilar lo coge en medio, el
  # crawler se corta con IntervaloNoCumplido. No se para vigilar desde aquí.
  if tmux has-session -t $SESION_VIGILAR 2>/dev/null \
     || docker ps --format '{{.Command}}' | grep -q 'cita_watcher vigilar'; then
    echo "error: vigilar está en marcha; páralo antes: herramientas/vigilar.sh parar" >&2
    exit 1
  fi
  base
  echo "migraciones:"
  contenedor python -m cita_watcher migrar
  semilla
  mkdir -p "$LOG_DIR"
  local log="$LOG_DIR/catalogo-$(date +%Y%m%d).log"
  printf '\n===== arranque %s (máx. %s provincias) =====\n' "$(date '+%Y-%m-%d %H:%M:%S %Z')" "$max" >>"$log"
  tmux new-session -d -s $SESION \
    "$(declare -f contenedor); REPO='$REPO' BD='$BD'; \
     contenedor -it sh -c 'Xvfb :99 -screen 0 1920x1080x24 -nolisten tcp >/tmp/xvfb.log 2>&1 & sleep 2; \
       DISPLAY=:99 python -u herramientas/catalogo_tramites.py --todas --max $max' 2>&1 | tee -a '$log'; \
     echo; echo 'catálogo terminado. Pulsa Enter para cerrar.'; read -r _"
  echo
  echo "catálogo lanzado en tmux («$SESION»). Log: $log"
  echo "  ver:    tmux attach -t $SESION   (salir sin pararlo: Ctrl-b y luego d)"
  echo "  estado: $0 estado"
  echo "  parar:  $0 parar"
}

# Una sola ejecución en primer plano (provincia o reconocer): mismas comprobaciones que
# arrancar, sin tmux. Log en el mismo fichero.
una() {
  [ -f "$REPO/deploy/.env" ] || { echo "error: falta deploy/.env" >&2; exit 1; }
  if tmux has-session -t $SESION 2>/dev/null; then
    echo "error: hay una tanda del catálogo en marcha (tmux «$SESION»): $0 parar" >&2
    exit 1
  fi
  if tmux has-session -t $SESION_VIGILAR 2>/dev/null \
     || docker ps --format '{{.Command}}' | grep -q 'cita_watcher vigilar'; then
    echo "error: vigilar está en marcha; páralo antes: herramientas/vigilar.sh parar" >&2
    exit 1
  fi
  base
  contenedor python -m cita_watcher migrar >/dev/null
  semilla
  mkdir -p "$LOG_DIR"
  local log="$LOG_DIR/catalogo-$(date +%Y%m%d).log"
  printf '\n===== %s: %s =====\n' "$(date '+%Y-%m-%d %H:%M:%S %Z')" "$*" >>"$log"
  # Los argumentos van como posicionales del sh (nombres con espacios o tildes).
  contenedor -it sh -c 'Xvfb :99 -screen 0 1920x1080x24 -nolisten tcp >/tmp/xvfb.log 2>&1 & sleep 2;
    DISPLAY=:99 exec python -u herramientas/catalogo_tramites.py "$@"' sh "$@" 2>&1 | tee -a "$log"
}

semilla() {
  local n
  n="$(docker exec $BD psql -U postgres -d cita -tAc "SELECT count(*) FROM provincia")"
  if [ "$n" = "0" ]; then
    echo "catálogo vacío: importo la semilla de git (provincias.toml y tramites.json)"
    contenedor python -m cita_watcher catalogo importar herramientas/catalogo/tramites.json \
      --provincias herramientas/catalogo/provincias.toml --aplicar | tail -n 3
  fi
}

exportar() {
  base
  contenedor python -m cita_watcher catalogo exportar herramientas/catalogo/tramites.json
}

parar() {
  if ! tmux has-session -t $SESION 2>/dev/null; then
    echo "no hay sesión tmux «$SESION»"
    return 0
  fi
  echo "parando el catálogo (Ctrl-C)…"
  tmux send-keys -t $SESION C-c
  for _ in $(seq 30); do
    docker ps --format '{{.Command}}' | grep -q 'catalogo_tramites' || break
    sleep 1
  done
  tmux kill-session -t $SESION 2>/dev/null || true
  if docker ps --format '{{.Command}}' | grep -q 'catalogo_tramites'; then
    echo "aviso: el contenedor del catálogo sigue vivo; revísalo con: docker ps" >&2
    exit 1
  fi
  echo "catálogo parado."
}

estado() {
  echo -n "tmux «$SESION»: "; tmux has-session -t $SESION 2>/dev/null && echo "sí" || echo "no"
  base
  docker exec $BD psql -U postgres -d cita -tA -F' ' -c "
    SELECT 'capturadas: ' || count(*) FILTER (WHERE capturada IS NOT NULL) || ' de ' || count(*) FILTER (WHERE objetivo)
           || ' objetivo; pendientes: ' || count(*) FILTER (WHERE objetivo AND capturada IS NULL AND fallo_estado IS NULL)
    FROM provincia;
    SELECT 'fallida: ' || nombre || ' (' || fallo_estado || ', ' || to_char(fallo_instante, 'YYYY-MM-DD HH24:MI') || '): '
           || coalesce(fallo_mensaje, '') FROM provincia WHERE fallo_estado IS NOT NULL ORDER BY nombre;
    SELECT 'último WAF_RECHAZO: ' || to_char(instante, 'YYYY-MM-DD HH24:MI') || ' en ' || provincia || ' (' || coalesce(tipo, '?') || ')'
    FROM catalogo_rechazo ORDER BY instante DESC LIMIT 1;"
  local log
  log="$(ls -1t "$LOG_DIR"/catalogo-*.log 2>/dev/null | head -1 || true)"
  if [ -n "$log" ]; then
    echo "últimas líneas de $log:"
    tail -n 12 "$log"
  fi
}

case "${1:-}" in
  arrancar) shift; arrancar "$@" ;;
  parar) parar ;;
  estado) estado ;;
  provincia) [ $# -eq 2 ] || { echo "uso: $0 provincia NOMBRE" >&2; exit 2; }; una --provincia "$2" ;;
  reconocer) [ $# -eq 3 ] || { echo "uso: $0 reconocer PROVINCIA ALIAS" >&2; exit 2; }
             una --reconocer "$2" --tramite "$3" ;;
  exportar) exportar ;;
  *) echo "uso: $0 arrancar [N]|provincia NOMBRE|reconocer PROVINCIA ALIAS|parar|estado|exportar" >&2; exit 2 ;;
esac
