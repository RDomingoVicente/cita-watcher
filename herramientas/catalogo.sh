#!/usr/bin/env bash
# Catálogo de trámites en local: completa herramientas/catalogo/tramites.json contra ICP
# real, dentro de tmux (sesión «catalogo»), con log en capturas-prueba/catalogo-AAAAMMDD.log.
#
#   herramientas/catalogo.sh arrancar [N]   hasta N provincias (por defecto, todas las pendientes)
#   herramientas/catalogo.sh estado         capturadas, fallidas, rechazo y últimas líneas del log
#   herramientas/catalogo.sh parar          Ctrl-C al crawler y cierra la sesión de tmux
#
# Toca ICP real: lo lanza el usuario (CLAUDE.md, «Reglas para ICP»). Todo lo que protege a
# ICP lo hace herramientas/catalogo_tramites.py, no este script:
#   - comprobación de salida (ASN) antes de cada provincia;
#   - suelo global (intervalo.minimo_s) y, entre provincias, catalogo.espera_s (0008: 180 s);
#   - ante WAF_RECHAZO (rechazo del F5 o «Too Many Requests») para y no vuelve a tocar ICP
#     hasta pasado catalogo.pausa_rechazo_s (0008: 12 h; herramientas/catalogo/rechazo.json);
#   - se salta las provincias de aplicaciones fuera de la lista cerrada y las de fallidas.json.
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
  local cat="$REPO/herramientas/catalogo"
  echo -n "tmux «$SESION»: "; tmux has-session -t $SESION 2>/dev/null && echo "sí" || echo "no"
  python3 - "$cat" <<'EOF'
import json, sys, tomllib
from pathlib import Path
d = Path(sys.argv[1])
prov = tomllib.loads((d / "provincias.toml").read_text(encoding="utf-8"))["provincia"]
tram = json.loads((d / "tramites.json").read_text(encoding="utf-8")) if (d / "tramites.json").exists() else {}
fall = json.loads((d / "fallidas.json").read_text(encoding="utf-8")) if (d / "fallidas.json").exists() else {}
obj = [p for p in prov if p["objetivo"]]
pend = [p["nombre"] for p in obj if p["nombre"] not in tram and p["nombre"] not in fall]
print(f"capturadas: {len(tram)} de {len(obj)} objetivo; pendientes: {len(pend)}")
for n, f in sorted(fall.items()):
    print(f"fallida: {n} ({f['estado']}, {f['fecha']}): {f.get('mensaje') or ''}")
if (d / "rechazo.json").exists():
    r = json.loads((d / "rechazo.json").read_text(encoding="utf-8"))
    print(f"último WAF_RECHAZO: {r['fecha']} en {r['provincia']} ({r['tipo']})")
EOF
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
  *) echo "uso: $0 arrancar [N]|parar|estado" >&2; exit 2 ;;
esac
