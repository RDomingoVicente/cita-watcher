# Despliegue en el NAS

Dos stacks hermanos en el NAS (docs/tareas/etapa-1-nas.md):

| Stack | Directorio | Contenedores | Puerto (solo IP del tailnet) |
|---|---|---|---|
| ntfy (avisos) | `/volume1/docker/ntfy` (de `deploy/ntfy/`) | `cita-ntfy` | 8422 (HTTPS) |
| motor | `/volume1/docker/cita-watcher` (de `deploy/`) | `cita-db`, `cita-watcher`, `cita-cms` | 8423 (noVNC y `captcha.html`, HTTPS); 8424 (CMS); PostgreSQL solo en el 5432 de la IP del tailnet, con TLS y solo para los motores remotos (el `127.0.0.1:5435` se quitó el 20/12/2026; a mano, `docker exec -it cita-db psql -U cita -d cita`) |

El watcher lleva bajo supervisord la pantalla virtual (Xvfb), x11vnc, noVNC (websockify)
y `vigilar`. Cuando hay cita, la reserva se para en el CAPTCHA: llega un aviso con un botón
a `captcha.html`, la persona escribe el CAPTCHA desde el móvil y el watcher termina la
reserva.

Nombre del NAS en el tailnet: `rdv-nas.tail1aac93.ts.net`; su IP es `100.102.118.77`. Es
la misma que usa energia-monitor.

## Regla: un solo motor a la vez

El suelo entre consultas (`intervalo.minimo_s`) se cuenta en la base de datos. El HP y el
NAS tienen bases distintas y salen por la misma IP de casa: si `vigilar` corre en los dos,
ICP recibe el doble de peticiones sin que ninguno lo sepa.

- Antes de arrancar el motor del NAS, se para el del HP (en el HP, desde el repo):
  ```sh
  herramientas/vigilar.sh parar
  herramientas/vigilar.sh estado      # debe decir que no corre
  ```
- Mientras el NAS vigile, en el HP no se lanza `vigilar`, `probar` ni el crawler del
  catálogo (`herramientas/catalogo.sh`).
- Para volver al HP, primero `docker compose stop watcher` en el NAS.

Desde la etapa 4 (migración 0032) puede haber varios motores **en la misma base**, cada uno
en un sitio con su IP (el del NAS se llama `NAS`; el del local, `TPV-BAR-RESTAURANTE`, con
Podman: `deploy/podman/README.md`). Ahí la regla la comprueba el propio motor: si otro
motor vivo sale por su misma IP, no toca ICP. El HP no comparte base con el
NAS, así que con él sigue valiendo lo de arriba.

**`CITA_MOTOR` en el `.env`** (obligatorio desde la versión con la 0032): el nombre de este
motor, `CITA_MOTOR=NAS` en el NAS. Sin él, `vigilar` no arranca y `./cita salud` dice
«falta CITA_MOTOR». Añadirlo **antes** de `./actualizar` a esa versión.

## ACL de DSM: quitarlas en los directorios de los contenedores

`/volume1/docker` tiene ACL de DSM que heredan los directorios nuevos (el `+` en `ls -l`):
escritura para `administrators` y `ContainerManager`, y solo lectura para los demás.
Con ACL, el `chown` no basta y el UID 10001 no puede escribir. ntfy no arrancaba:
«unable to open database file: no such file or directory» (30/11/2026).

En cada directorio que monta un contenedor que corre como 10001 (`certs`, `cache` y
`lib` de ntfy; `certs`, `citas`, `capturas` y `logs` del motor), se quitan las ACL y se dejan
permisos Unix normales:

```sh
synoacltool -del <dir>
chown 10001:10001 <dir> && chmod 0750 <dir>      # citas: 0700
ls -ldn <dir>                                    # sin «+»
```

Para comprobar que el contenedor puede escribir:
`docker run --rm --user 10001:10001 --entrypoint sh -v $PWD/<dir>:/d <imagen> -c 'touch /d/p && rm /d/p && echo ok'`.

## Certificado de Tailscale

Los dos stacks usan el certificado del nombre del NAS en el tailnet, igual que
energia-monitor. Cada stack tiene su copia en `certs/`, que está en `.gitignore`. Los contenedores corren como UID/GID 10001, que debe poder leer la clave.

Primera vez, como root en el NAS, en cada directorio (`ntfy` y `cita-watcher`). Como en
`renew-ts-cert.sh`, `tailscale cert` escribe el certificado vigente en un directorio
temporal y de ahí se instala con su dueño y sus permisos:

```sh
cd /volume1/docker/ntfy        # o /volume1/docker/cita-watcher
mkdir -p certs
T=$(mktemp -d)
/var/packages/Tailscale/target/bin/tailscale cert --cert-file $T/c.crt --key-file $T/c.key rdv-nas.tail1aac93.ts.net
install -m 0444 -o 10001 -g 10001 $T/c.crt certs/server.crt
install -m 0400 -o 10001 -g 10001 $T/c.key certs/server.key
rm -rf $T
chown 10001:10001 certs && chmod 0750 certs
```

Si los ficheros faltan o no se pueden leer:
- **ntfy** no arranca.
- **El watcher** arranca noVNC sin TLS y lo dice en el log («noVNC sin TLS»). El botón del
  aviso, que es `https://`, no abrirá la página.

### Renovación

tailscaled renueva el certificado por su cuenta. `/volume1/scripts/renew-ts-cert.sh` se
lanza desde el Programador de tareas de DSM, saca el certificado vigente y lo propaga a
cada servicio que lo usa: Gitea, Harbor y, con `deploy_ct`, los servicios en contenedor.

`deploy_ct <dir> <contenedor> [orden…]` solo actúa si el certificado ha cambiado. Copia
`server.crt` y `server.key` conservando el dueño y los permisos de los ficheros que ya
hay; por eso la primera copia es a mano (sección anterior). Después:

- **sin orden**, reinicia el contenedor (`docker restart`);
- **con orden**, no lo reinicia: la ejecuta dentro (`docker exec`). Si el contenedor está
  parado no falla, porque el certificado nuevo se carga al arrancar.

Los dos stacks entran en el script así, al instalarlos (paso 1e; la fase 1 del
30/11/2026 solo añadió energia-monitor):

```sh
deploy_ct /volume1/docker/ntfy/certs cita-ntfy
deploy_ct /volume1/docker/cita-watcher/certs cita-watcher \
  supervisorctl -c /etc/supervisor/cita-watcher.conf restart websockify
```

- **ntfy** se reinicia sin más: tarda un segundo y la caché de mensajes se conserva.
- **El CMS** (`cita-cms`, 8424; etapa 2) se reinicia sin más: no lleva reservas. Comparte
  `certs/` con el watcher, así que **un `deploy_ct` propio no serviría**: la línea del
  watcher ya deja el certificado nuevo en la carpeta y `deploy_ct` solo actúa si cambia.
  El script guarda la huella antes de la línea del watcher y, si ha cambiado, hace
  `docker restart cita-cms`; su comprobación final es `ct:cita-cms:8000` (nas-scripts,
  05fe457, 09/12/2026).
- **La base (`cita-db`, 4e)** tampoco se reinicia: comparte `certs/` con el watcher y
  recarga el certificado en caliente. En el script, junto al reinicio de `cita-cms` y con
  la misma huella: `docker exec cita-db sh /cita/ssl.sh recargar` (copia el certificado
  con el dueño `postgres` y lanza `pg_reload_conf()`; las conexiones abiertas siguen).
- **El watcher no se reinicia nunca.** Un `docker restart` pararía `vigilar` y cortaría una
  reserva en curso, quizá con la persona escribiendo el CAPTCHA. Solo websockify (noVNC,
  8423) usa el certificado y no lo recarga solo, así que se reinicia únicamente ese
  programa. Como mucho se corta una sesión de noVNC abierta en ese momento.

El script está versionado en el repo `homelab/nas-scripts` (se edita allí y se copia al
NAS). Al final comprueba que ningún certificado caduca en menos de 14 días y que cada
servicio sirve el certificado desplegado. Los contenedores se comprueban por su IP de la
red de Docker y su puerto interno: `cita-ntfy:8443` y `cita-watcher:6080`. Desde el propio
NAS, el puerto publicado en la IP del tailnet no responde. Si algo falla, el script
termina con error.

Para comprobarlo a mano desde un equipo del tailnet:

```sh
echo | openssl s_client -connect rdv-nas.tail1aac93.ts.net:8423 2>/dev/null | openssl x509 -noout -enddate
echo | openssl s_client -connect rdv-nas.tail1aac93.ts.net:8422 2>/dev/null | openssl x509 -noout -enddate
```

## Stack de ntfy (`/volume1/docker/ntfy`)

Copiar `deploy/ntfy/compose.yaml`, `server.yml` y `.env.example` del repo y después:

```sh
cd /volume1/docker/ntfy
cp .env.example .env && chmod 600 .env       # y rellenar (ver abajo)
mkdir -p cache lib
synoacltool -del cache; synoacltool -del lib  # sección «ACL de DSM»
chown 10001:10001 cache lib && chmod 0750 cache lib
# certs/: sección «Certificado de Tailscale»
docker compose up -d
docker compose ps                             # cita-ntfy «healthy»
```

Cómo rellenar el `.env`. Los comandos de generación están en `.env.example`:

- `NTFY_HASH_RICARDO`: hash de la contraseña que se escribirá en la app del Pixel.
- `NTFY_HASH_WATCHER` y `NTFY_HASH_NAS`: hashes de contraseñas aleatorias que se olvidan.
  `watcher` (el motor) y `nas` (las alertas de `renew-ts-cert.sh`) entran solo con token.
- `NTFY_TOKEN_WATCHER`: un `tk_…` nuevo. **El mismo valor** va en `NTFY_TOKEN` del `.env`
  del motor.
- `NTFY_TOKEN_NAS`: otro `tk_…`, para `renew-ts-cert.sh` (tema `nas`).
- **Los hashes van entre comillas simples.** Si no, compose toma los `$` por variables y
  ntfy no arranca («password hash invalid»).

Permisos: `ricardo` lee `cita*` y `nas`; `watcher` solo publica en `cita*`; `nas` solo
publica en `nas`. Sin usuario no se lee ni se publica nada (probado en local el
30/11/2026). Los usuarios, los permisos y los tokens se declaran en el `.env` y se vuelven
a aplicar en cada arranque. Para cambiar una contraseña, se cambia el hash y se lanza
`docker compose up -d`.

### Suscribir el Pixel

1. App ntfy → Ajustes → Usuarios → añadir el servidor
   `https://rdv-nas.tail1aac93.ts.net:8422`, con el usuario `ricardo` y su contraseña.
2. Suscribirse en ese servidor (no en ntfy.sh) a `cita` (citas y reservas), a
   `cita-estado` (avisos de estado) y a `nas` (alertas del certificado). `cita-prueba` es
   opcional y solo lo usa `aviso-prueba`.
3. En `cita`: notificaciones de prioridad máxima insistentes. En los ajustes de Android de
   la app, permitir que esas notificaciones salten el «No molestar».
4. Tailscale siempre activo en el Pixel: el servidor solo se alcanza por el tailnet.

## Stack del motor (`/volume1/docker/cita-watcher`)

Copiar del repo `deploy/compose.yaml`, `deploy/cita`, `deploy/actualizar`,
`deploy/.env.example` y, desde la etapa 4, la carpeta `deploy/postgres/` (como `postgres/`).
Ninguno va en las imágenes: cada cambio en ellos se copia a mano (cómo, en «Desplegar la
etapa 4»).

El servicio `watcher` monta `/tmp` y `/home/app` en memoria (`tmpfs`, hasta 1,5 GB de RAM):
con el perfil de Firefox de cada sesión en el disco del NAS, el challenge de F5 no se
resolvía a tiempo y llegaban los `WAF_RECHAZO` (02/12/2026, docs/contexto.md). No quitarlo.

### Primera instalación (o empezar de cero)

Decisión del 29/11/2026: la base de la v0.1.0 solo tenía datos de prueba del paso 1a, así
que se borra. Antes se hace una copia por si acaso:

```sh
cd /volume1/docker/cita-watcher
mkdir -p copias
docker compose exec -T db pg_dump -U cita -Fc cita > copias/cita-v0.1.0-$(date +%F).dump
docker compose down
mv pgdata pgdata-v0.1.0            # borrar cuando todo funcione
```

Después:

```sh
cp .env.example .env && chmod 600 .env       # y rellenar (ver abajo)
chmod +x cita
mkdir -p pgdata copias citas capturas logs
synoacltool -del citas; synoacltool -del capturas; synoacltool -del logs   # sección «ACL de DSM»
chown 10001:10001 citas capturas logs
chmod 0700 citas && chmod 0750 capturas logs # citas: justificantes con datos personales
# certs/: sección «Certificado de Tailscale»
docker compose pull
docker compose up -d db
docker compose run --rm watcher python -m cita_watcher migrar
docker compose up -d
./cita parametro fijar reserva.automatica false   # ver abajo
./cita aviso-prueba                               # debe llegar a cita-prueba en el Pixel
```

Cómo rellenar el `.env` del motor. La explicación de cada variable está en `.env.example`:

- `WATCHER_TAG`: la versión publicada en Harbor.
- `POSTGRES_PASSWORD`, `CITA_RO_PASSWORD` y `CITA_CLAVE_DATOS`.
  - `CITA_CLAVE_DATOS` cifra el NIE y el nombre de los titulares: mínimo 16 caracteres,
    generada con `openssl rand -base64 32`.
  - Si se pierde, los titulares no se pueden descifrar: guardarla fuera del NAS.
  - No se cambia con titulares dados de alta: el alta y el listado fallan si la clave no
    descifra los existentes.
- `NTFY_URL=https://rdv-nas.tail1aac93.ts.net:8422`, `NTFY_TEMA=cita` y `NTFY_TOKEN`, el
  token de `watcher` del stack de ntfy. El DNS de Docker no resuelve el nombre del tailnet:
  compose lo fija a `NOVNC_BIND` con `extra_hosts`.
- `NOVNC_URL='https://rdv-nas.tail1aac93.ts.net:8423/captcha.html'`, entre comillas
  simples.
- `NOVNC_BIND=100.102.118.77`.
- `VNC_PASSWORD`: solo cuentan los 8 primeros caracteres. Sin ella no se arranca noVNC y
  no hay relevo en el CAPTCHA.

**Reserva automática apagada al principio** (decisión del 29/11/2026). La migración la deja
encendida (`reserva.automatica = true`). En el NAS se apaga hasta probar desde allí el
relevo completo con una cita real; mientras tanto, ante `HAY_CITA` llega el aviso y la
sesión queda para la persona. Para encenderla: `./cita parametro fijar reserva.automatica true`.
**Encendida en el NAS el 03/12/2026** (v0.3.5): el HAY_CITA de Badajoz de las 00:00 no se
pudo reservar a mano desde el móvil (la sede, en el desplegable de noVNC). La v0.3.5 no
tiene el plazo de la persona (0014): tras un HAY_CITA que queda para la persona, `vigilar`
no vuelve a consultar esa búsqueda hasta `supervisorctl … restart vigilar`.

### Comprobaciones

```sh
docker compose ps                                   # cita-watcher «healthy»
./cita salud                                        # también lista los problemas de estado abiertos
docker compose logs -f watcher
docker exec cita-watcher supervisorctl -c /etc/supervisor/cita-watcher.conf status
```

El `status` de supervisorctl debe mostrar `xvfb`, `x11vnc`, `websockify` y `vigilar` en
`RUNNING`. Para ver la pantalla del navegador:
- desde el móvil: `https://rdv-nas.tail1aac93.ts.net:8423/captcha.html`;
- desde el PC: `.../vnc.html?autoconnect=1&resize=scale`.

En los dos casos pide la contraseña de VNC.

### Actualizar la imagen; migraciones siempre a mano

El contenedor **no migra al arrancar**. Recrearlo corta una reserva en curso: antes de
actualizar, comprobar que no hay un aviso «HAY CITA» o de CAPTCHA pendiente.

1. Copia de seguridad de la base:
   ```sh
   docker compose exec -T db pg_dump -U cita -Fc cita > copias/cita-$(date +%F).dump
   ```
2. Cambiar `WATCHER_TAG` en `.env` y lanzar `docker compose pull`.
3. Migrar con la imagen nueva:
   ```sh
   docker compose run --rm watcher python -m cita_watcher migrar
   ```
4. `docker compose up -d`. Hace falta porque el `.env` ha cambiado y un `restart` no
   relee las variables.

**Todo lo anterior lo hace `./actualizar`** (copia, `pull`, migraciones, `up -d` y la
versión que queda corriendo), con el entorno limpio (`env -i`). Así solo cuenta el
`.env`, haya lo que haya en el shell. Sin editar el `.env` a mano. Dos modos (decisión
del 02/12/2026):

```sh
# Completo: motor y CMS (recrea los dos: reinicia vigilar). Para cambios del motor.
./actualizar v0.4.2      # fija WATCHER_TAG (y CMS_TAG, si el CMS está activado) y actualiza
./actualizar             # igual, con las versiones del .env

# Solo el CMS: recrea solo el contenedor cms; vigilar no se entera.
./actualizar cms v0.4.1  # fija CMS_TAG
./actualizar cms latest  # el CMS sí puede ir en latest
./actualizar cms         # con el CMS_TAG del .env
```

- **El motor va siempre con versión fija**: `./actualizar latest` y un `WATCHER_TAG=latest`
  en el `.env` se rechazan, para que un `pull` nunca traiga un motor nuevo por sorpresa.
- **Dos listas de migraciones**: las del motor (`db/migrations`) las aplica la imagen del
  motor (`migrar`); las del CMS (`db/migrations-cms`: solo permisos de `cita_cms` y el
  esquema `cms`), la del CMS (función `migrar_cms` de `actualizar`, con el usuario dueño
  de la base). El motor no mira la lista del CMS; el CMS exige las dos exactas.
- **Si el CMS nuevo necesita un cambio del motor** (una migración del motor que la base no
  tiene), `./actualizar cms` para antes de recrear nada, deja el `.env` como estaba y pide
  el modo completo.
- Volver atrás (`./actualizar v0.3.5`) solo funciona si la versión anterior no tiene
  menos migraciones: el esquema no se deshace.
- Con `latest` para el CMS, comprobar antes en Harbor que `latest` ya apunta a la versión
  nueva (el CI publica cada tag `v*` también como `latest`). La versión que corre no se ve
  en el `.env`: `./actualizar` la muestra al final.

**Migraciones del CMS a mano.** Lo que hace `migrar_cms`, por si hay que lanzarlo suelto
(desde `/volume1/docker/cita-watcher`, como root). Con `db.migrar` directamente: `python
-m cita_watcher migrar --cms` **no funciona con la imagen del CMS**, porque la CLI del motor
importa Playwright y esa imagen no lo lleva (09/12/2026, primer despliegue del CMS: el
motor quedó migrado y el CMS no arrancaba hasta lanzar esto).

```sh
env -i PATH="$PATH" HOME=/root \
  PGUSER="$(sed -n 's/^POSTGRES_USER=//p' .env | tail -n1 | grep . || echo cita)" \
  PGPASSWORD="$(sed -n 's/^POSTGRES_PASSWORD=//p' .env | tail -n1)" \
  docker compose run --rm --no-deps -T -e PGUSER -e PGPASSWORD cms python -c '
from cita_watcher import db
with db.conectar() as c: print("migraciones del CMS:", db.migrar(c, pista=db.CMS))'
docker restart cita-cms
```

**Ojo con las variables del shell.** Docker Compose da prioridad a las variables del shell
sobre el `.env`. Si en la sesión se lanzó `set -a; . ./.env`, un cambio posterior en el
`.env` no se aplica: el 30/11/2026, `WATCHER_TAG=latest` se quedó en el shell y el `pull`
de la v0.3.1 bajó otra vez la v0.3.0.
- Cargar el `.env` solo dentro de un subshell: `( set -a; . ./.env; set +a; … )`.
- Si ya está cargado: `unset $(grep -oE '^[A-Z_]+' .env)`, o abrir una sesión nueva.
- Comprobar siempre con `docker compose config | grep image`.

Si la versión del esquema (`schema_migrations`) no es la que espera la imagen:

- `vigilar` termina con un error que dice qué orden lanzar. supervisord lo reintenta 3
  veces y lo deja en `FATAL`, pero el contenedor sigue arriba.
- `salud` da «no sano» y el contenedor aparece como `unhealthy`.
- Las órdenes de `./cita` fallan igual, salvo `migrar`.

Tras migrar, se relanza `vigilar` sin reiniciar el contenedor:
`docker exec cita-watcher supervisorctl -c /etc/supervisor/cita-watcher.conf restart vigilar`.

`migrar` también da login al rol de solo lectura `cita_ro` con `CITA_RO_PASSWORD`. Si está
vacía, `cita_ro` queda sin login.

### Desplegar la etapa 4 (motores, 4a a 4e): pasos extra

Decisión del usuario (20/12/2026): una sola versión con la etapa 4 completa, para parar
`vigilar` una sola vez. La primera versión con las migraciones 0032 a 0036 (motor) y 0012
a 0014 (CMS) pide, además de lo de siempre:

Antes de empezar: sin reserva en curso (ningún aviso «HAY CITA» ni CAPTCHA pendiente),
como en cualquier `./actualizar`, y con el CI de la versión en verde.

**0. Copiar los ficheros nuevos al NAS** (no van en las imágenes). Desde el PC, en el
repositorio y con el tag de la versión (`git checkout vX.Y.Z`). Se copian a `/tmp` del
NAS con tu usuario (SSH en el 40022; `-O` porque DSM no tiene SFTP):

```sh
scp -O -P 40022 -r deploy/compose.yaml deploy/actualizar deploy/cita deploy/postgres <tu-usuario>@rdv-nas:/tmp/
```

En el NAS (`ssh -p 40022 <tu-usuario>@rdv-nas`, luego `sudo -i`):

```sh
cd /volume1/docker/cita-watcher
cp -p compose.yaml compose.yaml.bak-$(date +%F)          # para volver atrás
cp /tmp/compose.yaml /tmp/actualizar /tmp/cita . && cp -r /tmp/postgres .
rm -rf /tmp/compose.yaml /tmp/actualizar /tmp/cita /tmp/postgres
chmod +x actualizar cita
synoacltool -del postgres 2>/dev/null; chmod 0755 postgres; chmod 0644 postgres/*
ls -l postgres/ssl.sh postgres/pg_hba.conf certs/server.crt certs/server.key   # los cuatro
docker compose config >/dev/null && echo "compose ok"
```

Qué cambia con el `compose.yaml` nuevo:
- **Motor (4c):** lleva `CITA_LOGS_BASE: "1"`, así que los logs también van a la tabla
  `log_motor`. `logs/` sigue como respaldo del motor.
- **CMS (4c):** ya no monta `./logs`; la pestaña Logs lee de la base. Lo anterior al
  despliegue no se ve en el CMS, solo en esos ficheros.
- **Base (4e):** el servicio `db` se llama `cita-db` y arranca con `postgres/ssl.sh`, que
  da TLS con el certificado de `certs/` y el `pg_hba` de `postgres/`. Además publica el
  5432 en `NOVNC_BIND` (la IP del NAS en el tailnet) para los motores remotos. **Sin
  `postgres/`, la base no arranca** y con ella todo el stack: por eso el `ls` de arriba.

**1. `.env` del NAS**, antes de `./actualizar`:
   ```sh
   CITA_MOTOR=NAS
   ```
   Sin esa línea, `vigilar` no arranca («falta CITA_MOTOR») y `./cita salud` lo dice.
   Opcional: `PG_PUERTO_REMOTO` (por defecto, 5432), el puerto de la base en el tailnet.

**2. Actualizar:** `./actualizar vX.Y.Z`. Es el modo completo (motor y CMS van juntos, las
   migraciones lo exigen). Hace la copia, migra de la 0032 a la 0036 y del CMS 0012 a la
   0014, y recrea `db` (ahora `cita-db`), `watcher` y `cms`. La base se reinicia unos
   segundos. La primera vez no hay motores remotos, así que no se detiene por eso.

**3. Comprobar el motor y el CMS:**
   ```sh
   docker compose ps          # cita-db, cita-watcher y cita-cms «healthy»
   ./cita motor listar        # NAS, con latido de hace menos de un minuto y la versión nueva
   ./cita motor ver NAS       # IP y ASN de salida tras la primera consulta; acceso remoto: no
   ```
   - **Motores:** en el CMS aparece la sección «Motores». Con un solo motor, Búsquedas y la
     cabecera se ven como antes.
   - **Logs:** en Actividad › Logs salen las líneas del motor desde el arranque. Si no
     sale ninguna: `docker compose logs watcher | grep "sin guardar en la base"`.
   - **Justificantes (4d):** nada que hacer. `CITA_JUSTIFICANTE_LOCAL` sin poner equivale
     a `conservar`, y el CMS sigue montando `citas/` para los antiguos. Desde esta versión
     la tabla `justificante` lleva datos personales en claro y va en las copias de
     `copias/` (sección «Datos personales en disco»).

**4. Comprobar el TLS de la base (4e):**
   ```sh
   docker compose logs db | grep ssl.sh       # no debe decir «sin certificado»
   docker exec cita-db psql -U cita -d cita -Atc "SHOW ssl"          # on
   docker exec cita-db psql -U cita -d cita -Atc "SHOW hba_file"     # /cita/pg_hba.conf
   ```
   Desde el PC, en el tailnet:
   ```sh
   openssl s_client -starttls postgres -connect rdv-nas.tail1aac93.ts.net:5432 </dev/null 2>/dev/null | grep -E "subject=|Verify return code"
   #   subject=CN = rdv-nas.tail1aac93.ts.net   y   Verify return code: 0 (ok)
   psql "host=rdv-nas.tail1aac93.ts.net dbname=cita user=cita sslmode=require"
   #   psql: … pg_hba.conf rejects connection for host "10.203.70.1", user "cita" …
   ```
   El `psql` como `cita` tiene que fallar **sin pedir contraseña**. Docker en el NAS no
   conserva la IP de origen: todo lo que llega al puerto publicado entra desde la puerta
   de enlace de la red del stack (`10.203.70.1`, subred fija en `compose.yaml`), y
   `pg_hba.conf` solo deja pasar por ahí a los usuarios `cita_motor_*` con TLS. Si pide
   contraseña, no la escribas (Ctrl+C): el `compose.yaml` o el `pg_hba.conf` del NAS no son
   los del repo. Lo comprobado el 20/12/2026, antes de este cambio, fue justo eso: pedía
   contraseña.

   **Ya desplegado con el `compose.yaml` anterior** (con el 5435 y sin subred fija): copiar
   `compose.yaml` y `postgres/pg_hba.conf` nuevos (paso 0) y recrear la red, que corta
   `vigilar` medio minuto (sin reserva en curso):
   ```sh
   docker network inspect $(docker network ls -q) --format '{{.Name}} {{range .IPAM.Config}}{{.Subnet}} {{end}}'
   ip -4 route | awk '{print $1}'
   #   10.203.70.0/24 no puede caer dentro de ninguna de las dos listas (ojo con las /16 o
   #   /8 que la contengan: un grep del texto no basta). Se eligió fuera de los rangos que
   #   Docker reparte (172.17–31 y 192.168) y de la LAN (10.11.12.0/24, 192.168.1.0/24).
   #   La primera elección, 172.30.70.0/24, chocaba con una /16 de otro stack (20/12/2026).
   docker compose down && docker compose up -d
   docker network inspect cita-watcher_default --format '{{range .IPAM.Config}}{{.Subnet}} {{.Gateway}}{{end}}'
   #   10.203.70.0/24 10.203.70.1
   ```
   No hace falta imagen nueva ni `./actualizar`: son ficheros que no van en las imágenes.

**5. Renovación del certificado de la base.** En `renew-ts-cert.sh` (repo
   `homelab/nas-scripts`), junto al reinicio de `cita-cms`, se añade: si ha cambiado la
   huella del certificado de `cita-watcher/certs`, lanzar
   `docker exec cita-db sh /cita/ssl.sh recargar`. Copia el certificado y recarga
   PostgreSQL sin cortar conexiones (sección «Renovación»).

**6. Cualquier proveedor.** Si se va a admitir cualquier proveedor (ver «Cambio de
   proveedor»), fijar `asn.esperado` a 0 **después** de desplegar: las versiones
   anteriores rechazan el 0.

**7. Motor remoto**, cuando todo lo anterior esté bien:
   ```sh
   ./cita motor alta TPV-BAR-RESTAURANTE --sitio local --asn 3352 --remoto
   ```
   Apunta `PGUSER` y `PGPASSWORD`: se enseñan una sola vez. Después sigue
   `deploy/podman/README.md` en el ordenador del local. Con la política por defecto de
   Tailscale no hay que tocar la ACL (sección «Acceso»).

**Si la base no arranca** tras el paso 2 (`docker compose logs db`):
- `can't open /cita/ssl.sh`: falta `postgres/` (paso 0). Cópiala y lanza
  `docker compose up -d`.
- `could not load private key file`: `certs/server.key` vacío o ilegible. Revisa
  «Certificado de Tailscale».
- `could not load pg_hba.conf`: `postgres/pg_hba.conf` no se puede leer (permisos del
  paso 0).

**Cada actualización con motores remotos**, desde esta versión:
1. En cada remoto, `./actualizar parar`.
2. En el NAS, `./actualizar vX.Y.Z`. Si ve un remoto que ha latido hace menos de 2 min,
   para; `FORZAR=1` sigue igualmente.
3. En cada remoto, `./actualizar vX.Y.Z`.

Al final, el `actualizar` del NAS lista los motores con su versión.

### Cambio de proveedor (ISP): ASN de salida

Antes de consultar ICP, el motor comprueba por qué red sale (IP y ASN). Si no es la
esperada, no consulta («Salida no verificada»). Desde el 19/12/2026 (4b) hay dos formas
de trabajar:

- **ASN exacto** (como hasta ahora, `asn.esperado = 3352`, Movistar): al cambiar de
  proveedor, el motor deja de consultar hasta que se cambie el número.
- **Cualquier ASN** (`asn.esperado = 0`): vale la red que tenga la línea, siempre que la
  salida se pueda verificar. Si el ASN de un motor cambia respecto a su comprobación
  anterior, llega **«Salida cambiada · NAS»** («Sale por AS12479 (antes AS3352)…») y sigue
  consultando. Si no es el proveedor nuevo (una VPN, el móvil, un nodo de salida de
  Tailscale), hay que pararlo: `docker compose stop watcher`. Un cambio de IP con el mismo
  ASN (IP dinámica) no avisa.

Pasar a cualquier ASN (una vez, con la versión de la 4b o posterior desplegada):

```sh
./cita parametro fijar asn.esperado 0
./cita parametro listar | grep asn     # comprobar
```

Lo que manda, por orden:

1. El ASN propio de un motor, si se dio al hacer `motor alta --asn N`. Ninguno lo tiene ahora.
   Si se le dio, ese motor sigue exigiendo ese ASN aunque el parámetro sea 0.
2. El parámetro `asn.esperado` de la base (lo de arriba).
3. `ASN_ESPERADO` del `.env`: **solo** si no se puede leer la base. Cambiarlo en el `.env`
   o en `compose.yaml` no sirve mientras exista el parámetro.

El día del cambio de línea:

- La IP fija del NAS (95.123.36.176) cambia. No hay que tocar nada: el motor guarda la que
  ve en cada comprobación (`./cita motor ver NAS`) y la comprobación de IP duplicada entre
  motores usa esa.
- Llegará un «Salida cambiada · NAS» con el ASN nuevo: es lo esperado.
- Lo que no depende del motor y puede necesitar cambios: el acceso remoto por Tailscale
  sigue igual (no depende de la IP pública), pero cualquier regla del router o del
  proveedor (redirecciones de puertos, DNS dinámico) hay que rehacerla en el router nuevo.
- Para volver a exigir un ASN concreto: `./cita parametro fijar asn.esperado <ASN nuevo>`
  (se mira con `curl -s https://ipinfo.io/org` desde el NAS).

### Uso diario: `./cita`

`./cita <orden>` equivale a `docker compose exec -e DISPLAY=:99 watcher python -m cita_watcher <orden>`
(`DISPLAY` es el Xvfb del contenedor: sin él, `./cita probar` no abre el navegador).
Las órdenes escriben en PostgreSQL y `vigilar` recibe el cambio al momento (`NOTIFY
cita_busquedas`), sin reiniciar nada.

```sh
./cita titular alta                 # interactivo: necesita terminal (sin -T ni redirecciones)
./cita busqueda alta --nombre huella-burgos --perfil burgos-huella-tie --titular <alias>
./cita busqueda horario huella-burgos --dias 1-7 --desde 00:00 --hasta 23:59
./cita busqueda activar huella-burgos
./cita busqueda listar
./cita parametro listar             # frecuencias, breaker, reserva…
./cita aviso-prueba
```

La referencia completa está en `docs/tareas/etapa-1-monitor.md` (E1.1 y E1.8).

`titular baja` borra la fila con un `DELETE` real y ejecuta `VACUUM titular`. Eso **no es
un borrado seguro**: puede quedar rastro en el WAL, en el disco o en las copias de
seguridad. La protección de los datos es el cifrado.

### Cita anulada en ICP: volver a vigilar

Tras una reserva, las búsquedas del titular quedan en pausa y el motor no reserva otra cita
mientras le conste una de hoy en adelante y sin anular (`cita_reservada`).

**Desde la v0.4.0, con el CMS:** en Citas, la cita → «Ya la anulé en ICP: registrarlo»
(motivo y alias). La cita queda ANULADA y deja de contar; la búsqueda queda ANULADA y
nunca vuelve sola a buscar: «Pasar a pausada» (y activarla a mano) o «Borrar» (se archiva:
su historial y el justificante se conservan).

**Hasta la v0.4.0 (NAS en v0.3.5, sin CMS):** se borra a mano esa fila; el registro de la
reserva (`sesion_reserva`) y el justificante de `citas/` se quedan:

```sh
docker compose exec -T db pg_dump -U cita -Fc cita > copias/cita-$(date +%F-%H%M).dump
docker compose exec -T db psql -U cita -d cita -c "SELECT r.id, r.fecha_cita, r.hora_cita, r.oficina FROM cita_reservada r JOIN consulta c ON c.id = r.consulta_id JOIN busqueda b ON b.id = c.busqueda_id WHERE b.nombre = '<búsqueda>'"
docker compose exec -T db psql -U cita -d cita -c "DELETE FROM cita_reservada WHERE id = <id>"
./cita busqueda activar <búsqueda>
```

### Datos personales en disco

- `citas/`: los justificantes, que son los únicos ficheros con datos personales. Dueño
  10001 y permisos 0700. Fuera de cualquier copia que salga del NAS. El CMS (v0.4.0) los
  lee en solo lectura con el mismo usuario 10001 que el motor: no hace falta ningún permiso
  más. Si un justificante no se puede leer, la ficha de la cita sale sin él y el log del CMS
  dice «no puede leer el justificante de la carpeta …»: revisar dueño y permisos, nunca
  abrir `citas/` a otros usuarios.
- `capturas/`: el HTML ofuscado de las páginas inesperadas (sin NIE ni nombre).
- `logs/` (v0.4.0): logs del motor en JSON por líneas, un fichero por día de Madrid
  (`AAAA-MM-DD.jsonl`), sin datos personales. `vigilar` borra los de más de
  `logs.retencion_dias` días (30). Si el directorio no existe o no es del 10001, el motor
  sigue (solo por stderr) y lo dice una vez en `docker compose logs watcher`. Desde la 4c
  es el respaldo local: el CMS lee la tabla `log_motor` (misma retención; desde la 4e la
  purga siempre el motor del NAS).
- `copias/` y `pgdata/` llevan el NIE y el nombre **cifrados** en `titular`. La clave
  (`CITA_CLAVE_DATOS`) no debe viajar con ellos. **Desde la 4d también llevan los
  justificantes en claro** (tabla `justificante`, decisión del usuario del 19/12/2026):
  `copias/` y `pgdata/` tampoco salen del NAS, igual que `citas/`.

### PostgreSQL y los logs

La base usa la configuración de logs por defecto. **No activar `log_statement`**, ni
`log_min_duration_statement`, ni `auto_explain` con parámetros: los parámetros de las
consultas incluyen `CITA_CLAVE_DATOS` y el NIE en claro.

Accesos (desde el 20/12/2026):
- **Desde el propio NAS:** solo con `docker exec` (`docker exec -it cita-db psql -U cita
  -d cita`). Las copias de `./actualizar` y `./cita` ya iban así. El `127.0.0.1:5435` de
  antes se quitó: por un puerto publicado, Docker en el NAS no conserva la IP de origen y
  `pg_hba` no podría distinguir el NAS de un equipo del tailnet.
- **`watcher` y `cms`:** por la red interna del stack (`10.203.70.0/24`, fija en
  `compose.yaml`).
- **Motores remotos:** el 5432 de la IP del tailnet, solo con TLS y solo los usuarios
  `cita_motor_*`. Llegan desde la puerta de enlace (`10.203.70.1`), y por ahí `pg_hba`
  rechaza a todos los demás (`cita`, `cita_cms`, `cita_ro`) sin pedir contraseña.

La subred de `compose.yaml` y las dos direcciones de `postgres/pg_hba.conf` van juntas: si
se cambia una, la otra (hay un test).

## CMS (etapa 2, servicio `cms`)

**Desplegado el 09/12/2026 con la v0.4.2** (la v0.4.0 y la v0.4.1 no pasaron el CI y no
se desplegaron). El CMS va en el mismo stack que el motor
(`deploy/compose.yaml`, contenedor `cita-cms`), con su propia imagen `cita/cms`. La
primera vez van juntos (las migraciones 0013–0024 son del motor); después, los
cambios solo del CMS se despliegan con `./actualizar cms`, sin reiniciar `vigilar`.

El CMS nunca habla con ICP: lee la base con el rol `cita_cms` y escribe con las mismas
funciones que la CLI (`cita_watcher.datos`). Desde la fase 2c da de alta y de baja clientes:
usa la misma `CITA_CLAVE_DATOS` que el motor (compose se la pasa del `.env`) y no arranca
sin ella o si no descifra a los titulares. Escucha solo en la IP del tailnet, con TLS
(el certificado de `certs/`, el mismo que noVNC); sin certificado no arranca.

El servicio va en el perfil `cms` de compose: mientras el `.env` no tenga
`COMPOSE_PROFILES=cms`, `docker compose` solo gestiona `db` y `watcher`, y copiar el
`compose.yaml` nuevo no cambia nada del motor. `./actualizar` actualiza los dos juntos y
`./actualizar cms`, solo el CMS (sección «Actualizar la imagen»).

Variables nuevas del `.env` (explicadas en `.env.example`): `CMS_TAG` (la fija
`./actualizar`), `CITA_CMS_PASSWORD` (login del rol, que da `migrar`), `CMS_SECRET_KEY`
(las dos, aleatorias: `openssl rand -hex 32` y `openssl rand -hex 48`),
`CMS_USUARIO` y `CMS_PASSWORD` (el único usuario; `preparar` la fija en cada arranque).
Opcionales: `CMS_BIND`, `CMS_PUERTO` (8424) y `CMS_HOSTS`.

Primer despliegue (con la copia de seguridad y sin reserva en curso, como en «Actualizar
la imagen»). Antes, copiar al NAS el `compose.yaml` y el `actualizar` del repositorio: no
van en las imágenes.

```sh
# .env (una sola vez): COMPOSE_PROFILES=cms y las variables del CMS
# logs/ (una sola vez): logs JSON del motor (hasta la 4c el CMS los leía de aquí)
mkdir -p logs && synoacltool -del logs; chown 10001:10001 logs && chmod 0750 logs
./actualizar v0.4.2      # copia, pull de las dos, migrar (login de cita_cms), migraciones del CMS, up -d
```

Después: `https://rdv-nas.tail1aac93.ts.net:8424/` desde un equipo del tailnet, y el
reinicio de `cita-cms` en `renew-ts-cert.sh` (sección «Renovación»: no con un `deploy_ct`
propio). Para cambiar la contraseña del
usuario: editar `CMS_PASSWORD` y `docker compose up -d cms`.

## Arranque del NAS: Docker antes que Tailscale

Los puertos 8422 y 8423 se publican en la IP del tailnet. Si al arrancar el NAS Docker
levanta un contenedor antes de que exista la interfaz `tailscale0`, la publicación falla
(«cannot assign requested address») y Docker **no lo reintenta**.

El remedio es el de energia-monitor: añadir los dos stacks a su tarea de arranque de DSM
(Panel de control → Programador de tareas; evento: arranque; usuario: root). Queda así:

```sh
#!/bin/sh
# Espera a que Tailscale tenga su IP y levanta los stacks que publican en ella.
for i in $(seq 1 60); do
    ip -4 addr show tailscale0 2>/dev/null | grep -q '100.102.118.77' && break
    sleep 5
done
cd /volume1/docker/energia-monitor && docker compose up -d
cd /volume1/docker/ntfy && docker compose up -d
cd /volume1/docker/cita-watcher && docker compose up -d
```

Tras reiniciar el NAS, `docker compose ps` debe mostrar `cita-ntfy`, `cita-db`,
`cita-watcher` y `cita-cms` como `healthy`. Desde la 4e la base también publica en la IP del
tailnet (5432): sin esta espera tampoco arrancaría.

## Acceso: solo por el tailnet

Nada se publica en `0.0.0.0`: compose exige `NOVNC_BIND` y `NTFY_BIND`. Comprobación de
aceptación: desde fuera del tailnet, los puertos cerrados.

**ACL de Tailscale** (comprobado el 20/12/2026): el tailnet usa la **política por defecto**,
con la regla general `"src": ["*"], "dst": ["*"], "ip": ["*"]`, y la comparten otros
proyectos (etiquetas `tag:pinariasoft-staging` y `tag:odoowatch*`). En Tailscale las reglas
solo permiten: mientras exista la regla general, añadir otras no cierra nada, y quitarla
obliga a permitir uno a uno todo lo que se usa (Gitea, Harbor, SSH, energia-monitor, los
puertos de este stack, el TPV de `odoo-preprod`…). Decisión del usuario: **dejarla como
está**. El acceso a lo de este stack lo protegen:
- noVNC (8423): la contraseña de VNC;
- el CMS (8424): su usuario y contraseña;
- ntfy (8422): sus tokens;
- la base (5432): `pg_hba`, que desde el tailnet solo deja entrar a los usuarios
  `cita_motor_*`, con TLS y su contraseña (sección «PostgreSQL y los logs»).

Lo que necesita cada motor remoto, que hoy ya permite la regla general: llegar al 5432 y
al 8422 del NAS, y que el Pixel y el PC lleguen a **su** 8423 (el botón «Abrir» de sus avisos
va a su noVNC, no al del NAS). Tabla en `deploy/podman/README.md`, paso 2.1. Si algún día se
restringe la política, esa tabla es lo mínimo para los motores; para limitar puertos del
NAS, ver «Limitar el puerto… (ACL de Tailscale)» en el `deploy/README.md` de
energia-monitor.

## Desarrollo en local (HP, Fedora)

`compose.local.yaml` es un override solo para desarrollo y en el NAS no se usa:

- sustituye el bind mount `./pgdata` por un volumen con nombre, porque SELinux lo bloquea
  con «Permission denied»;
- construye el watcher desde el repo;
- desactiva la etiqueta de SELinux en el watcher (`label=disable`, como la PoC). Sin eso,
  el contenedor no puede ni escribir ni hacer `chown` en `citas/`, `capturas/` y `certs/`.

Con un `.env.local` aparte, para no tocar el `.env` de la PoC: `HARBOR_REGISTRY=localhost`,
claves nuevas y `NOVNC_BIND` con la IP de Tailscale del HP. La base no tiene puerto en
`127.0.0.1`: para psql, `$C exec db psql -U cita -d cita`.

```sh
cd deploy
C="docker compose --env-file .env.local -f compose.yaml -f compose.local.yaml"
mkdir -p citas capturas logs
$C build watcher
$C up -d db
$C run --rm watcher python -m cita_watcher migrar
$C up -d watcher
# Docker rootless: tu usuario es root dentro, y 10001 no puede escribir en los volúmenes
docker exec -u 0 cita-watcher sh -c 'chown 10001:10001 /citas /capturas /logs && chmod 0700 /citas'
$C down            # al terminar (la base queda en el volumen pgdata-local)
```

Cuidados en el HP:
- Sin búsquedas activas, para no tocar ICP. Nunca a la vez que la PoC si esta vigila
  (regla de un solo motor).
- `./cita` no añade el override. En local, usar `$C exec watcher python -m cita_watcher <orden>`.
- Sin certificado, noVNC va sin TLS: `http://<HP en el tailnet>:8423/captcha.html`.
