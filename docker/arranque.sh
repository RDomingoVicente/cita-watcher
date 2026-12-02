#!/bin/sh
# Arranque del contenedor watcher (paso 1d en el NAS, docs/tareas/etapa-1-nas.md).
#
# No migra: las migraciones se lanzan a mano tras la copia de seguridad (deploy/README.md).
# Prepara lo que en el HP hacía herramientas/arranque-poc.sh y lanza supervisord con:
#
# - xvfb:       pantalla virtual :99, del tamaño de la huella del navegador (CITA_PANTALLA;
#               si la ventana es mayor que Xvfb, lo que sobra no se ve en noVNC, 27/11/2026).
# - x11vnc:     comparte :99 solo en localhost del contenedor, con contraseña (VNC_PASSWORD;
#               VNC solo usa los 8 primeros caracteres).
# - websockify: noVNC en el puerto 6080, con TLS si hay certificado en /certs (patrón de
#               energia-monitor), y la página del móvil captcha.html. compose lo publica
#               solo en la IP de Tailscale del NAS.
# - vigilar:    con DISPLAY=:99 (Firefox con ventana, como en el HP).
#
# Sin VNC_PASSWORD no se arranca ni x11vnc ni websockify (nunca un VNC sin contraseña):
# vigilar sí, y el relevo en el CAPTCHA no será posible (se dice en el log).
#
# Variables para los tests (tests/test_arranque.py), con su valor de producción por
# defecto: CITA_SUPERVISOR_D, CITA_NOVNC_SRC, CITA_CAPTCHA_HTML, CITA_VNC_PASSFILE,
# CITA_NOVNC_CERT, CITA_NOVNC_KEY y CITA_ARRANQUE_SOLO_PREPARAR (1 = no lanza supervisord).
set -eu

PANTALLA="${CITA_PANTALLA:-1920x1080}"
export CITA_PANTALLA="$PANTALLA"

PROGRAMAS="${CITA_SUPERVISOR_D:-/tmp/cita-supervisor.d}"  # [include] de supervisord.conf
WEB="${CITA_NOVNC_WEB:-/tmp/novnc-web}"
NOVNC_SRC="${CITA_NOVNC_SRC:-/usr/share/novnc}"
CAPTCHA="${CITA_CAPTCHA_HTML:-/app/novnc/captcha.html}"
PASSFILE="${CITA_VNC_PASSFILE:-/tmp/vncpass}"
CERT="${CITA_NOVNC_CERT:-/certs/server.crt}"
CLAVE="${CITA_NOVNC_KEY:-/certs/server.key}"

rm -rf "$PROGRAMAS"
mkdir -p "$PROGRAMAS"

if [ -n "${VNC_PASSWORD:-}" ]; then
  # Contraseña en un fichero solo legible por el usuario del contenedor.
  ( umask 077 && x11vnc -storepasswd "$VNC_PASSWORD" "$PASSFILE" >/dev/null 2>&1 )
  rm -rf "$WEB"
  mkdir -p "$WEB"
  cp -r "$NOVNC_SRC/." "$WEB/"
  cp "$CAPTCHA" "$WEB/captcha.html"
  # El watcher escribe aquí zona.json (posición del CAPTCHA) para captcha.html.
  export CITA_NOVNC_WEB="$WEB"

  if [ -r "$CERT" ] && [ -r "$CLAVE" ]; then
    TLS="--ssl-only --cert $CERT --key $CLAVE"
    echo "noVNC con TLS ($CERT)"
  else
    TLS=""
    echo "aviso: sin certificado legible en $CERT y $CLAVE: noVNC sin TLS (solo alcanzable por Tailscale)" >&2
  fi

  cat >"$PROGRAMAS/vnc.conf" <<EOF
; Generado por arranque.sh (hay VNC_PASSWORD). No editar.
[program:x11vnc]
; Espera (hasta 30 s) a que Xvfb cree el display :99: si no, x11vnc sale con error al
; arrancar el contenedor y supervisord lo reintenta (visto en el NAS el 02/12/2026).
command=sh -c 'for i in \$(seq 1 150); do [ -e /tmp/.X11-unix/X99 ] && break; sleep 0.2; done; exec x11vnc -display :99 -rfbauth $PASSFILE -localhost -rfbport 5900 -forever -shared -quiet'
priority=20
autorestart=true
startsecs=2
startretries=10
stdout_logfile=/tmp/x11vnc.log
redirect_stderr=true

; Tras renovar el certificado: supervisorctl -c /etc/supervisor/cita-watcher.conf restart websockify
; (no toca vigilar: una reserva en curso sigue).
[program:websockify]
command=websockify $TLS --web $WEB 6080 localhost:5900
priority=30
autorestart=true
startsecs=2
startretries=10
stdout_logfile=/dev/stdout
stdout_logfile_maxbytes=0
redirect_stderr=true
EOF
  echo "noVNC preparado (puerto 6080 del contenedor)"
else
  echo "aviso: sin VNC_PASSWORD no se arranca noVNC; el relevo en el CAPTCHA no será posible" >&2
fi

if [ "${CITA_ARRANQUE_SOLO_PREPARAR:-}" = "1" ]; then
  exit 0
fi
exec supervisord -c /etc/supervisor/cita-watcher.conf
