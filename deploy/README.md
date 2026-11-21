# Despliegue en el NAS

Estado: **paso 1a**. El stack tiene la base de datos y el watcher con `vigilar`
**provisional** (no contacta con ICP: solo escucha los cambios de búsquedas y registra el
plan en el log). noVNC, ntfy y los volúmenes de Firefox, citas y capturas llegan en los
pasos 1b–1d.

Directorio: `/volume1/docker/cita-watcher`, con `compose.yaml`, `cita` y `.env` copiados
de este directorio.

## Primera instalación

```sh
cd /volume1/docker/cita-watcher
cp .env.example .env        # y rellenar; chmod 600 .env
chmod +x cita
mkdir -p pgdata copias
docker compose pull
docker compose up -d
```

La primera vez el watcher arranca sin esquema: `vigilar` termina con error y
`salud` da «no sano» (ver la siguiente sección). Se migra y se reinicia:

```sh
docker compose run --rm watcher python -m cita_watcher migrar
docker compose restart watcher
```

`CITA_CLAVE_DATOS` (mínimo 16 caracteres; `openssl rand -base64 32`) cifra el NIE y el
nombre de los titulares. Si se pierde, los titulares no se pueden descifrar: guardarla
fuera del NAS. No se cambia con titulares dados de alta; el alta y el listado fallan si la
clave no descifra los existentes.

## Migraciones: siempre a mano, tras la copia de seguridad

El contenedor **no migra al arrancar**. Al actualizar la imagen:

1. Copia de seguridad de la base:
   ```sh
   docker compose exec -T db pg_dump -U cita -Fc cita > copias/cita-$(date +%F).dump
   ```
2. Cambiar `WATCHER_TAG` en `.env` y `docker compose pull`.
3. Migrar con la imagen nueva:
   ```sh
   docker compose run --rm watcher python -m cita_watcher migrar
   ```
4. `docker compose up -d` (el `.env` ha cambiado: un `restart` no relee las variables).

Si la versión del esquema (`schema_migrations`) no es exactamente la que espera la imagen
(migraciones pendientes, una migración aplicada que ha cambiado o una migración en la base
que la imagen no conoce):

- `vigilar` termina al momento con un error que dice qué falta y qué orden lanzar.
  supervisord lo reintenta 3 veces y lo deja en `FATAL`; el contenedor sigue arriba.
- `python -m cita_watcher salud` (el healthcheck) da «no sano»: el contenedor aparece
  como `unhealthy`.
- Las órdenes de `./cita` terminan con el mismo error, salvo `migrar`.

Tras migrar, `docker compose restart watcher` vuelve a lanzar `vigilar`.

`migrar` también da login al rol de solo lectura `cita_ro` con `CITA_RO_PASSWORD` (si está
vacía, `cita_ro` queda sin login).

## Uso diario: `./cita`

`./cita <orden>` equivale a `docker compose exec watcher python -m cita_watcher <orden>`.
Las órdenes escriben en PostgreSQL y `vigilar` recibe el cambio al momento (`NOTIFY
cita_busquedas`), sin reiniciar nada.

```sh
./cita titular alta                 # pide alias, NIE, nombre y nacionalidad por consola
./cita busqueda alta --nombre huella-burgos-db --perfil burgos-huella-tie --titular db-huella
./cita busqueda horario huella-burgos-db --dias 1-7 --desde 07:00 --hasta 23:00 --intervalo 20 --jitter 5
./cita busqueda activar huella-burgos-db
./cita busqueda listar
./cita busqueda horarios huella-burgos-db
./cita busqueda desactivar --titular db-huella
```

Referencia completa: `docs/tareas/etapa-1-monitor.md` (E1.1). `./cita titular alta` es
interactivo: necesita un terminal (no usar `-T` ni redirigir la entrada).

`titular baja` borra la fila con un `DELETE` real y ejecuta `VACUUM titular`. Eso **no es
un borrado seguro**: puede quedar rastro en el WAL, en el disco o en las copias de
seguridad. La protección de los datos es el cifrado.

## PostgreSQL y los logs

La base de datos usa la configuración de logs por defecto. **No activar `log_statement`**
(ni `log_min_duration_statement` ni `auto_explain` con parámetros): los parámetros de las
consultas incluyen `CITA_CLAVE_DATOS` y el NIE en claro.

El puerto 5435 solo escucha en `127.0.0.1` del NAS (psql, copias). **Pendiente de
confirmar que está libre** (`ss -ltn`).

## Desarrollo en local (Fedora)

`compose.local.yaml` es un override solo para desarrollo: sustituye el bind mount
`./pgdata` por un volumen con nombre (SELinux lo bloquea con «Permission denied») y
construye el watcher desde el repo. En el NAS no se usa: allí solo `compose.yaml`.

```sh
cd deploy
cp .env.example .env        # HARBOR_REGISTRY=localhost basta; claves de prueba
docker compose -f compose.yaml -f compose.local.yaml up -d --build
docker compose -f compose.yaml -f compose.local.yaml run --rm watcher python -m cita_watcher migrar
docker compose -f compose.yaml -f compose.local.yaml restart watcher
```

`./cita` no añade el override: en local, usar `docker compose -f compose.yaml -f
compose.local.yaml exec watcher python -m cita_watcher <orden>`.

## Comprobaciones

```sh
docker compose ps                                 # watcher «healthy»
docker compose exec watcher python -m cita_watcher salud
docker compose logs -f watcher                    # «aviso cita_busquedas recibido; plan: …»
docker compose exec watcher supervisorctl -c /etc/supervisor/cita-watcher.conf status
```
