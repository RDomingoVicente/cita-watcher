#!/bin/sh
# Arranque del contenedor watcher. No migra: las migraciones se lanzan a mano tras la
# copia de seguridad (deploy/README.md). vigilar comprueba el esquema al empezar.
set -eu
exec supervisord -c /etc/supervisor/cita-watcher.conf
