# Funciones comunes de instalar, actualizar y certificado (deploy/podman/README.md).
# Se cargan con `. ./comun.sh` desde el directorio del motor (~/cita-motor).

DIR="$(pwd)"
QUADLET_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/containers/systemd"
UNIDADES_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"

valor() { sed -n "s/^$1=//p" .env | tail -n 1 | sed "s/^['\"]//; s/['\"]\$//"; }
fijar() {
    if grep -q "^$1=" .env; then sed -i "s|^$1=.*|$1=$2|" .env; else printf '%s=%s\n' "$1" "$2" >> .env; fi
}
es_version() { case "$1" in v[0-9]*.[0-9]*.[0-9]*) return 0 ;; *) return 1 ;; esac; }
falla() { echo "error: $*" >&2; exit 1; }

requerir_env() {
    [ -f .env ] || falla "falta .env en $DIR (copia .env.example y rellénalo)"
    for v in CITA_MOTOR HARBOR_REGISTRY PGHOST PGUSER PGPASSWORD CITA_CLAVE_DATOS NAS_TS_IP TS_NOMBRE; do
        [ -n "$(valor "$v")" ] || falla "falta $v en .env"
    done
    case "$(valor PGUSER)" in cita_motor_*) ;; *) falla "PGUSER tiene que ser el usuario del motor (cita_motor_…), nunca el dueño de la base" ;; esac
}

imagen() {
    tag="$(valor WATCHER_TAG)"
    es_version "$tag" || falla "WATCHER_TAG=${tag:-(vacío)}: el motor va con versión fija (vX.Y.Z)"
    echo "$(valor HARBOR_REGISTRY)/$(valor HARBOR_PROJECT | grep . || echo cita)/watcher:$tag"
}

ip_tailscale() { tailscale ip -4 2>/dev/null | head -n 1; }

# Nombre de este ordenador en el tailnet, sin el punto final que trae `tailscale status`
# (con él, `tailscale cert` responde «invalid domain»).
nombre_ts() { valor TS_NOMBRE | sed 's/\.$//'; }

# Rellena la plantilla del quadlet y recarga systemd (no arranca nada).
escribir_quadlet() {
    ts_ip="$(ip_tailscale)"
    [ -n "$ts_ip" ] || falla "Tailscale no tiene IP en este ordenador (tailscale up)"
    img="$(imagen)" || exit 1   # dentro de $(…) en sed, un fallo no pararía el script
    mkdir -p "$QUADLET_DIR"
    sed -e "s|@IMAGEN@|$img|" -e "s|@DIR@|$DIR|g" -e "s|@MEMORIA@|$(valor MEMORIA | grep . || echo 3g)|" \
        -e "s|@NAS_NOMBRE@|$(valor PGHOST)|" -e "s|@NAS_TS_IP@|$(valor NAS_TS_IP)|" -e "s|@TS_IP@|$ts_ip|" \
        cita-motor.container.in > "$QUADLET_DIR/cita-motor.container"
    systemctl --user daemon-reload
}

version_corriendo() {
    podman exec cita-motor python -c 'import cita_watcher; print(cita_watcher.__version__)' 2>/dev/null || echo "?"
}
