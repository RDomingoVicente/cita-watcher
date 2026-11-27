#!/bin/sh
# Dentro del contenedor de la PoC (lo lanza herramientas/vigilar.sh): pantalla virtual,
# VNC y noVNC para el relevo humano en el CAPTCHA, y después vigilar.
#
# - Xvfb :99: la pantalla en la que se dibuja el Firefox del watcher.
# - x11vnc: comparte :99 solo en localhost del contenedor, con contraseña (VNC_PASSWORD;
#   VNC solo usa los 8 primeros caracteres).
# - websockify + noVNC en :6080: lo que abre el móvil. vigilar.sh publica ese puerto
#   solo en la IP de Tailscale del HP. Sirve una copia de noVNC más captcha.html
#   (herramientas/novnc-captcha.html, la página del móvil) y zona.json, que escribe
#   el watcher en el paso 3 con la posición del CAPTCHA (CITA_NOVNC_WEB).
# Sin VNC_PASSWORD no se arranca noVNC (nunca un VNC sin contraseña) y vigilar sigue.
set -eu

# Mismo tamaño que la pantalla de la huella del navegador (CITA_PANTALLA, icp/navegador.py):
# si la ventana es mayor que Xvfb, lo que sobra no se ve en noVNC (27/11/2026).
PANTALLA="${CITA_PANTALLA:-1920x1080}"
export CITA_PANTALLA="$PANTALLA"
Xvfb :99 -screen 0 "${PANTALLA}x24" -nolisten tcp >/tmp/xvfb.log 2>&1 &
sleep 2

if [ -n "${VNC_PASSWORD:-}" ]; then
  x11vnc -storepasswd "$VNC_PASSWORD" /tmp/vncpass >/dev/null 2>&1
  x11vnc -display :99 -rfbauth /tmp/vncpass -localhost -rfbport 5900 -forever -shared \
    -quiet -bg -o /tmp/x11vnc.log
  WEB=/tmp/novnc-web
  rm -rf "$WEB" && mkdir -p "$WEB"
  cp -r /usr/share/novnc/. "$WEB/"
  cp /app/herramientas/novnc-captcha.html "$WEB/captcha.html"
  export CITA_NOVNC_WEB="$WEB"
  websockify --web "$WEB" 6080 localhost:5900 >/tmp/websockify.log 2>&1 &
  echo "noVNC en marcha (puerto 6080 del contenedor)"
else
  echo "aviso: sin VNC_PASSWORD no se arranca noVNC; el relevo en el CAPTCHA no será posible" >&2
fi

export DISPLAY=:99
exec python -u -m cita_watcher vigilar
