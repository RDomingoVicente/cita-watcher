# Motor remoto con Podman (fase 4e de la etapa 4)

Un motor de cita-watcher en otro sitio (otra conexión, otra IP de salida) que vigila sus
búsquedas con la **base del NAS**: la misma imagen `watcher`, en Podman rootless, como un
servicio de systemd del usuario (quadlet). Sin base ni CMS propios: todo lo ve el CMS del
NAS (Motores, Búsquedas, Actividad, Logs y los justificantes). Diseño:
docs/tareas/etapa-4-motores-distribuidos.md. Primer motor: `TPV-BAR-RESTAURANTE`, en el
ordenador del local (Debian 13, Podman 5.4.2, 2 CPU, comparte con un Odoo).

**Sin verificar en real** hasta el primer despliegue (lo hace el usuario): TLS y `pg_hba`
del NAS desde fuera, Podman rootless con Xvfb y Firefox en ese ordenador, y cómo trata F5
dos IPs de la misma persona.

## Ficheros

| Fichero | Qué es |
| --- | --- |
| `cita-motor.container.in` | plantilla del quadlet (la rellenan `instalar` y `actualizar`) |
| `.env.example` | variables del motor (copiar a `.env`) |
| `instalar` | una vez: requisitos, directorios, quadlet y timer del certificado |
| `actualizar` | `parar`, o descargar una versión y arrancar |
| `certificado`, `cita-cert.service`, `cita-cert.timer` | certificado de Tailscale para noVNC, a diario |
| `comun.sh` | funciones de los scripts |

## 1. En el NAS (una vez)

1. Desplegar la versión de la etapa 4 (deploy/README.md, «Desplegar la etapa 4»): base
   publicada en la IP del tailnet con TLS.
2. Alta del motor con su usuario de base:
   ```sh
   ./cita motor alta TPV-BAR-RESTAURANTE --sitio "local" --asn 3352 --remoto
   ```
   Enseña `CITA_MOTOR`, `PGUSER` y `PGPASSWORD` **una sola vez**: van al `.env` del motor
   remoto y a ningún otro sitio. Si se pierde la contraseña: `./cita motor clave
   TPV-BAR-RESTAURANTE` (la anterior deja de valer). Para quitarle el acceso: `./cita motor
   baja TPV-BAR-RESTAURANTE` (corta sus conexiones; el motor y su historial se quedan).

El usuario `cita_motor_…` solo puede lo que hace `vigilar` (migración 0036): nunca cambiar
tablas ni migrar, leer justificantes, borrar logs (la purga la hace el NAS), ni dar de alta
titulares o búsquedas.

## 2. En el ordenador remoto (una vez)

Todo por Tailscale; nada se abre a internet. Los pasos con `sudo` los hace tu usuario
habitual del ordenador; el resto, el usuario `cita` (paso 2.3).

### 2.1 Paquetes y comprobaciones (con tu usuario, con sudo)

```sh
sudo apt install podman passt uidmap dbus-user-session systemd-container
podman --version          # 4.4 o posterior (Debian 13: 5.4.2)
tailscale status          # este ordenador conectado al tailnet
tailscale ping rdv-nas    # llega al NAS
```

En la consola de administración de Tailscale (Machines → este ordenador):
- **Nombre fijo**, que no cambie al reinstalar (el del local: `odoo-preprod`).
- **Disable key expiry** en el menú `⋯`: si la clave caduca, el motor se queda sin base.
- **HTTPS activado** en el tailnet (DNS → HTTPS Certificates). Ya lo está: lo usa el NAS.

**ACL de Tailscale: con la política por defecto, nada que hacer** (comprobado el
20/12/2026). La política del tailnet tiene la regla general `"src": ["*"], "dst": ["*"],
"ip": ["*"]`, así que este ordenador ya llega a lo que necesita y el móvil ya llega a él:

| Desde | Hacia | Puerto | Para qué |
| --- | --- | --- | --- |
| este ordenador | NAS | 5432 | la base (TLS) |
| este ordenador | NAS | 8422 | ntfy: sus avisos |
| el Pixel (`pixel-10`) y el PC (`fedora-hp-rdv-1`) | **este ordenador** | **8423** | noVNC y `captcha.html`: el botón «Abrir» de sus avisos |

Comprobación, desde este ordenador:
```sh
nc -zv rdv-nas.tail1aac93.ts.net 5432      # open
nc -zv rdv-nas.tail1aac93.ts.net 8422      # open
```

**No poner etiqueta (`tag:…`) a este ordenador**: con la política por defecto no restringe
nada, y un equipo etiquetado deja de pertenecer a tu usuario (pierde, por ejemplo, el SSH de
Tailscale por `autogroup:self`). La base no depende de la ACL: `pg_hba` solo deja entrar
desde el tailnet a los usuarios `cita_motor_*`, con TLS y su contraseña.

Si algún día se restringe la política (quitar la regla general), la tabla de arriba es lo
mínimo que hay que permitir para el motor, además de todo lo que usen los demás proyectos
del tailnet; conviene hacerlo con la sección `"tests"` de la política, que lo comprueba al
guardar.

El aviso de una cita que encuentra este motor llega por el ntfy del NAS, a la misma
suscripción del móvil. Pero su botón abre el noVNC **de este ordenador** (`NOVNC_URL` del
`.env`), no el del NAS. Comprobación desde el móvil, con el motor arrancado (paso 2.9):
abrir `https://<TS_NOMBRE>:8423/captcha.html`. Tiene que pedir la contraseña de VNC de este
motor (`VNC_PASSWORD`), no la del NAS.

### 2.2 Usuario propio del motor

Un usuario solo para esto (no el de Odoo ni el tuyo), que siga corriendo sin sesión
abierta y que pueda sacar el certificado de Tailscale de este ordenador:

```sh
sudo useradd -m -s /bin/bash cita
sudo loginctl enable-linger cita
grep cita /etc/subuid /etc/subgid      # tiene que salir una línea en cada uno
# si no sale:
sudo usermod --add-subuids 100000-165535 --add-subgids 100000-165535 cita
sudo tailscale set --operator=cita
```

### 2.3 Entrar como `cita`

Podman rootless y `systemctl --user` necesitan una sesión de verdad del usuario. **No
basta con `sudo su cita`.** Hay dos formas:

```sh
sudo machinectl shell cita@          # recomendada
# o bien, si no hay machinectl:
sudo -iu cita
export XDG_RUNTIME_DIR=/run/user/$(id -u)
```

Comprobación: `systemctl --user status` tiene que responder, sin el error «Failed to
connect to bus».

### 2.4 Copiar los ficheros

Desde el ordenador donde tienes el repositorio, copia la carpeta `deploy/podman/` al
ordenador remoto con tu usuario habitual (`<remoto>` es su nombre en el tailnet):

```sh
scp -r deploy/podman <tu-usuario>@<remoto>:/tmp/cita-motor
```

Después, en el ordenador remoto, se la pasas al usuario `cita`:

```sh
sudo cp -r /tmp/cita-motor /home/cita/cita-motor
sudo chown -R cita:cita /home/cita/cita-motor
rm -rf /tmp/cita-motor
```

### 2.5 El `.env`

Como `cita`, en `~/cita-motor`:

```sh
cd ~/cita-motor
cp .env.example .env
chmod 600 .env
nano .env
```

**Sin comillas en ningún valor**: Podman no las quita. Cada variable:

| Variable | Valor | De dónde sale |
| --- | --- | --- |
| `CITA_MOTOR` | `TPV-BAR-RESTAURANTE` | el alta del paso 1 |
| `HARBOR_REGISTRY` | el mismo que en el NAS | `grep HARBOR_REGISTRY .env` en el NAS |
| `HARBOR_PROJECT` | `cita` | |
| `WATCHER_TAG` | vacío: lo pone `./actualizar vX.Y.Z` | |
| `PGHOST` | `rdv-nas.tail1aac93.ts.net` | el nombre del certificado del NAS; no vale la IP (`verify-full`) |
| `PGPORT`, `PGDATABASE` | `5432`, `cita` | |
| `PGUSER`, `PGPASSWORD` | `cita_motor_tpv_bar_restaurante` y la contraseña | lo que enseñó `motor alta --remoto` (o `motor clave`) |
| `NAS_TS_IP` | `100.102.118.77` | `tailscale ip -4 rdv-nas` |
| `CITA_CLAVE_DATOS` | la misma que en el NAS | el `.env` del NAS. Pásala por SSH o a mano, nunca por correo ni por chat |
| `TS_NOMBRE` | el nombre completo de este ordenador, `….ts.net` | `tailscale status --self` (columna DNS) o la consola de Tailscale |
| `ASN_ESPERADO` | `3352` | Telefónica, la salida de este local |
| `NTFY_URL`, `NTFY_TEMA`, `NTFY_TOKEN` | como en el NAS | `grep NTFY_ .env` en el NAS (el token de `watcher`) |
| `NOVNC_URL` | `https://<TS_NOMBRE>:8423/captcha.html` | el noVNC de este ordenador, no el del NAS |
| `VNC_PASSWORD` | una nueva para este noVNC | solo cuentan los 8 primeros caracteres |
| `CITA_PANTALLA`, `MEMORIA` | `1920x1080`, `3g` | |

### 2.6 Acceso a Harbor

Mejor con una **cuenta robot de Harbor con solo pull** del proyecto `cita`. Guarda las
credenciales en `~/.config` y no en `/run/user`, que se borra al reiniciar:

```sh
mkdir -p ~/.config/containers
podman login --authfile ~/.config/containers/auth.json <HARBOR_REGISTRY>
```

### 2.7 Instalar

```sh
./instalar
```

Comprueba Podman, `linger` y el `.env` (y que `PGUSER` no sea el dueño de la base). Crea
`citas/` (0700), `capturas/`, `logs/` y `certs/`, deja el servicio en
`~/.config/containers/systemd/cita-motor.container` y activa el timer del certificado.
**No arranca el motor.**

Comprobaciones:

```sh
ls -l certs/                                 # server.crt y server.key (0600)
systemctl --user list-timers cita-cert.timer
```

Si `certs/` está vacío, falta el `tailscale set --operator=cita` (paso 2.2) o HTTPS en el
tailnet. noVNC iría sin TLS y el enlace del aviso no abriría.

### 2.8 Probar la conexión con la base (antes de arrancar)

Con la versión que tiene desplegada el NAS:

```sh
IMG=<HARBOR_REGISTRY>/cita/watcher:vX.Y.Z
podman pull $IMG
podman run --rm --env-file .env --add-host rdv-nas.tail1aac93.ts.net:100.102.118.77 \
  -e PGSSLMODE=verify-full -e PGSSLROOTCERT=/etc/ssl/certs/ca-certificates.crt \
  $IMG python -m cita_watcher salud
```

Tiene que decir «base de datos accesible y esquema al día». Si no, consulta la sección 6.

### 2.9 Arrancar

```sh
./actualizar vX.Y.Z      # la misma versión que el NAS
```

Fija `WATCHER_TAG`, descarga la imagen, arranca el servicio, espera 60 s y dice «corriendo:
motor X.Y.Z (TPV-BAR-RESTAURANTE), sano». Después:

```sh
systemctl --user status cita-motor           # active (running)
podman ps                                    # cita-motor, (healthy)
journalctl --user -u cita-motor -n 50        # «vigilar: consultas a ICP… (motor TPV-BAR-RESTAURANTE)»
```

En el NAS, `./cita motor ver TPV-BAR-RESTAURANTE` muestra el latido, la versión y el acceso
remoto.

## 3. Cada versión

La base es común y la migra el NAS; un motor con otra versión no arranca. Orden:

1. Aquí: `./actualizar parar`. Si hay una reserva abierta, no para: termínala o usa
   `FORZAR=1`.
2. En el NAS: `./actualizar vX.Y.Z`. Si ve un remoto en marcha, para.
3. Aquí: `./actualizar vX.Y.Z`.

## 4. Parar, arrancar y rearrancar

| Qué | Orden (como `cita`, en `~/cita-motor`) |
| --- | --- |
| Parar sin cortar una reserva | `./actualizar parar` |
| Arrancar | `systemctl --user start cita-motor` |
| Rearrancar sin cortar una reserva | `./actualizar parar && systemctl --user start cita-motor` |
| Parar a la fuerza (corta lo que haya) | `systemctl --user stop cita-motor` |
| Estado | `systemctl --user status cita-motor`, `podman ps` |
| Logs | `journalctl --user -u cita-motor -f`, `~/cita-motor/logs/` y el CMS (Logs, filtrando por motor) |

- **Al reiniciar el ordenador** arranca solo, gracias a `linger`, en cuanto Tailscale
  tiene IP. No hace falta entrar.
- **Si se cae**, systemd lo vuelve a arrancar a los 30 s.
- **Si el NAS o Tailscale se caen**, el motor sigue vivo pero no toca ICP (fallo seguro) y
  vuelve solo cuando hay base.
- **Al parar**, `vigilar` tiene 30 s para cerrar de forma ordenada.
- **Nunca reinicies** con un aviso de CAPTCHA pendiente: igual que en el NAS, cortaría la
  reserva.

## 5. Comprobar el primer despliegue (lo hace el usuario)

1. En el CMS, «Motores»: `TPV-BAR-RESTAURANTE` con latido, la versión y su IP de salida,
   distinta de la del NAS. Si fuera la misma, no toca ICP.
2. Un reconocimiento con ese motor: Perfiles › Reconocer, motor TPV-BAR-RESTAURANTE.
3. Una búsqueda asignada a ese motor, con franjas lentas, porque un bloqueo de F5 deja sin
   ICP a todo el local. Revisa Actividad y Logs filtrando por el motor.

## 6. Problemas frecuentes

| Síntoma | Causa probable |
| --- | --- |
| `Failed to connect to bus` | no entraste con `machinectl shell` (paso 2.3) |
| `password authentication failed` | `PGUSER`/`PGPASSWORD` mal copiados; en el NAS, `motor clave` |
| `no pg_hba.conf entry … no encryption` | sin TLS: el NAS arrancó sin certificado (`docker compose logs db \| grep ssl.sh`) |
| `certificate verify failed` / `server certificate … does not match host name` | `PGHOST` no es el nombre del certificado (no vale la IP) o falta `--add-host` |
| `connection refused` / timeout | el NAS no publica el 5432 en el tailnet (`compose.yaml` viejo) o Tailscale caído |
| `la base … migraciones` / no arranca tras actualizar el NAS | versión distinta: `./actualizar` con la misma del NAS |
| `no es el del motor …` | `CITA_MOTOR` y `PGUSER` de motores distintos |
| `unauthorized` al descargar | `podman login` (paso 2.6) |
| `(unhealthy)` sin errores | `journalctl --user -u cita-motor`; `podman exec cita-motor python -m cita_watcher salud` |

## Día a día

- Justificantes: se suben a la base y la copia de `citas/` se borra en cuanto la base lo
  confirma. Si la base no responde, se quedan y se reintenta cada minuto, con el aviso
  «Justificante sin subir».
- La IP de este local es dinámica: si cambia con el mismo ASN, solo se registra. Si
  cambia el ASN (otro proveedor o una VPN), avisa «Salida cambiada».
