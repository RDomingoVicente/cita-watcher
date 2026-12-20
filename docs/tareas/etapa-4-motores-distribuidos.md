# Etapa 4: motores distribuidos (varios sitios, un solo CMS)

**Estado: diseño aprobado el 19/12/2026 (preguntas respondidas: ver «Respuestas»). 4a
implementada el 19/12/2026 (tests en verde el 19/12). 4b implementada el 19/12/2026
(tests en verde el 20/12). 4c implementada el 20/12/2026 (tests en verde el 20/12, en `main`).
4d implementada el 20/12/2026 (tests en verde el 20/12, en `main`). 4e implementada el
20/12/2026 (tests en verde el 20/12, en `main`; TLS, pg_hba y Podman sin verificar en real).
Despliegue: una sola versión con la etapa 4 completa (decisión del usuario, 20/12/2026).**

## Objetivo

Varios motores, cada uno en un sitio con su propia IP de salida (el NAS y otro ordenador
de la casa, unidos por Tailscale), controlados por el mismo CMS y con una sola base. El
NAS sigue teniendo su motor. En el otro sitio el motor corre con Podman.

## Decisiones del usuario (19/12/2026)

1. **Reparto de búsquedas:** cada búsqueda la vigila **un solo motor**. No es redundancia
   (no hay dos motores sobre la misma búsqueda).
2. **El NAS sigue teniendo motor**, además de la base, el CMS y ntfy.
3. **Justificantes centralizados en el NAS:** los de los motores remotos se ven y se
   descargan desde el CMS, igual que los del NAS.
4. **Logs del remoto en el CMS:** la pestaña Logs muestra también los de los motores
   remotos.

### Cambio de criterio respecto a la etapa 3

La etapa 3 dejó fuera (16/12/2026) «repartir las peticiones entre varias IPs para no
llegar al límite por IP del F5». El reparto de búsquedas entre sitios con distinta IP es,
en la práctica, eso. El usuario lo decide el 19/12/2026 y asume el riesgo, como con la
frecuencia dinámica (24/11/2026). Las salvaguardas que se proponen para acotarlo:

- Cada motor respeta **todos** los límites de una IP (suelo, sesión nueva, breaker,
  concurrencia), contados por motor.
- Una búsqueda **nunca cambia de motor sola**: ni por un `WAF_RECHAZO` ni por el breaker.
  Solo la reasigna una persona desde el CMS (o la CLI). Así un bloqueo de F5 no se
  «esquiva» moviendo la búsqueda a otra IP.
- Dos motores **nunca salen por la misma IP** (ver «Salida»).

Hay que actualizar CLAUDE.md («Un solo motor a la vez» pasa a «un motor por IP de
salida») y docs/contexto.md cuando se apruebe.

## Prerrequisito: el ritmo de la etapa 3 (resuelto el 19/12/2026)

El 19/12/2026 (sábado), con `motor.concurrencia_max` = 1, el NAS hizo unas 70 consultas
por hora (cada búsqueda cada ~100 s). Lo explican las franjas: el usuario las había
cambiado en el CMS. El coordinador respeta la frecuencia; no es un fallo de la etapa 3.
Con varias búsquedas en un motor, el ritmo total de la IP es la suma de todas.

## Arquitectura

```
┌──────────── NAS (nodo central) ────────────┐
│  cms ──▶ PostgreSQL (única) ◀── motor-nas ──┼──▶ ICP (IP de casa)
│              ▲   5432 TLS                   │
│  ntfy ◀──────┼────────── avisos ────────┐   │
└──────────────┼──────────────────────────┼───┘
               │ Tailscale                │
┌──────────────┴── otro ordenador (Podman)┼───┐
│  motor-pc (misma imagen watcher) ───────┘   │──▶ ICP (IP del otro sitio)
│  Xvfb + noVNC propio (CAPTCHA)              │
└─────────────────────────────────────────────┘
```

- **NAS:** `db`, `cms`, `ntfy` y `watcher` (motor `nas`), como hoy. Postgres se publica
  además en la IP del NAS en el tailnet (nunca en 0.0.0.0), con TLS y `pg_hba` limitado a
  las IPs de Tailscale de los motores.
- **Motor remoto:** la **misma imagen** `watcher`, en Podman rootless (quadlet de systemd).
  Sin base ni CMS. Configuración en su `.env`: `CITA_MOTOR=pc`, `PGHOST` con el nombre del
  NAS en Tailscale, `PGSSLMODE=verify-full`, rol propio, `CITA_CLAVE_DATOS`, `NOVNC_URL`
  de su propio noVNC y `NTFY_URL` del ntfy del NAS.
- **El CMS solo habla con la base.** Las órdenes a los motores (activar, reasignar,
  reconocer) son escrituras en la base y `NOTIFY`, como hoy.
- **Una base, no una por motor:** con varias, el CMS tendría que combinarlas, los
  titulares cifrados estarían duplicados y el lock de «una cita por titular» no valdría
  entre motores.
- Si se cae el NAS o Tailscale, el motor remoto no puede reservar turno en la base y no
  toca ICP (fallo seguro).

## Motor

### Identidad y latido

- Tabla `motor`: `nombre` (único, el de `CITA_MOTOR`; `nas` por defecto), `sitio`,
  `ip_salida` y `asn` vistos en la última comprobación, `version`, `latido`, `arranque`.
- `vigilar` se registra al arrancar y actualiza el latido en cada ciclo del coordinador.

### Asignación de búsquedas

- `busqueda.motor` (FK a `motor.nombre`), `nas` para todas las existentes.
- Cada motor solo crea trabajadores para las búsquedas activas que tiene asignadas. Una
  reasignación llega por `NOTIFY`: el motor que la pierde la cierra como cuando se pausa;
  el que la gana la abre.
- Los reconocimientos (`reconocimiento`, 2f-3) llevan también motor: por defecto `nas`.

### Límites por motor (por IP)

- `icp_recorrido.motor` y `breaker_evento.motor`. `intervalo.reservar` cuenta el suelo,
  `sesion.nueva_min_s`, el breaker y `motor.concurrencia_max` **solo con las filas de su
  motor**, con un advisory lock por motor en lugar del global.
- `problemas.py`: los avisos de estado que dependen de la IP (WAF, salida) llevan el motor
  en la clave y en el título («ICP bloqueado · pc»).
- Los parámetros siguen siendo comunes. Parámetros por motor: fuera de esta etapa salvo
  que haga falta (pregunta abierta 3).

### Salida

- ASN esperado **por motor** (`motor.asn_esperado`; el de `parametro` como valor por
  defecto).
- Al arrancar y en cada `salida.revalidar_s`: si otro motor con latido reciente tiene la
  misma `ip_salida`, este **no toca ICP** y avisa («Dos motores con la misma IP»). Sustituye
  a la regla «un solo motor a la vez».

### Reserva

- El lock de «una cita por titular» ya es de la base: vale entre motores sin cambios.
- El aviso del CAPTCHA lleva el `NOVNC_URL` del motor que reserva (ya sale de su `.env`).

### Rol de base para los motores remotos

Hoy el motor del NAS se conecta como `cita`, el dueño de la base (es también el que
migra). Un motor remoto **no** debe tener ese rol: rol `cita_motor` (migración del motor)
con permisos justos sobre las tablas que usa, sin DDL. Los remotos no migran nunca; lo
hace el NAS.

## Justificantes centralizados

Hoy: `icp/reserva.py` guarda el justificante (HTML y PNG, sin ofuscar) en `citas/`
(0700/0600) y el CMS lo lee de `CITA_CITAS_DIR` montado en solo lectura
(`vistas_citas._justificante`).

Decisión (usuario, 19/12/2026): **el justificante viaja por la base, sin cifrar.**

- Tabla `justificante` (`consulta_id`, `png` y `html` en `bytea`, `motor`, `guardado`). El
  motor que reserva lo inserta al terminar.
- Permisos (lo que lo protege, al no ir cifrado): `cita_motor` solo `INSERT` (nunca lee
  justificantes); `cita_cms` solo `SELECT`; **`cita_ro` sin acceso**. Test de permisos.
- El CMS lo sirve como hoy (PNG y PDF, `no-store`, nunca a disco ni a logs). Para los
  antiguos, sigue leyendo `citas/`.
- El motor del NAS sigue escribiendo también en `citas/` (no cambia nada para él).
- El motor remoto guarda la copia local en su `citas/` hasta que la inserción en la base
  se confirma; después la borra. Si la base no responde, la conserva y reintenta en el
  siguiente ciclo, con aviso.

Consecuencias aceptadas por el usuario: los justificantes quedan **en claro** en la base y
en las copias de `copias/` (`pg_dump` de `./actualizar`), que no salen del NAS. En la 4d se
cambia la regla de CLAUDE.md («NIE y nombre solo en `titular`, cifrados»): excepción para
la tabla `justificante`, como hoy lo es `citas/`.

Alternativa descartada: copiar los ficheros al NAS (rsync por SSH o un endpoint de subida
en el CMS). Abre un canal nuevo con datos personales; la conexión a la base (TLS) ya es el canal que
hay entre los sitios.

## Logs de los motores en el CMS

Hoy: cada motor escribe JSON por líneas en `CITA_LOGS_DIR`, y el CMS lee esos ficheros
(lista, filtros, directo por SSE con posición en bytes, descarga).

Propuesta: **todos los motores escriben también en la base**, y el CMS lee solo de ahí.

- Tabla `log_motor` (`id`, `motor`, `instante`, `nivel`, `componente`, `busqueda`,
  `mensaje`, `traza`), las mismas claves del JSON de hoy. Retención con
  `logs.retencion_dias`, purgada por el motor del NAS.
- Handler nuevo en `logs.py`: cola en memoria y un hilo que inserta por lotes con su
  propia conexión. Si la base no responde, descarta (con un contador en stderr) y nunca
  bloquea al motor. El fichero local se mantiene como respaldo.
- CMS: la pestaña Logs lee de `log_motor`, con filtro por motor. El directo por SSE pasa de
  posición en bytes a `id`. La descarga, igual.
- Los logs ya no llevan datos personales (test de datos personales); el control
  `parece_personal` del CMS se mantiene.

## CMS

- **Motores** (pantalla nueva): nombre, sitio, IP y ASN de salida, versión, último latido
  (aviso si pasa de un umbral), búsquedas asignadas, breaker y consultas de la última hora.
- **Búsquedas:** columna «Motor», selector en el alta y acción «Cambiar de motor».
- **Actividad:** los avisos llevan el motor cuando dependen de la IP.
- **Logs:** filtro por motor.
- **Citas:** justificante desde la base (o desde `citas/` para los antiguos).

## Despliegue

- **NAS:** `./actualizar vX.Y.Z` como hoy; además publica Postgres en la IP del tailnet y
  monta el certificado de Tailscale para el TLS de Postgres.
- **Remoto:** `deploy/podman/`: quadlet (`cita-motor.container`), `.env.example`, y un
  `actualizar` para Podman (descargar imagen, reiniciar el servicio, ver la versión).
  Perfil de Firefox en tmpfs, volúmenes con `:U` para el UID 10001, healthcheck.
- **Una sola versión para todos:** la base es común. Orden: parar los remotos, actualizar
  el NAS (migra), actualizar los remotos. El motor comprueba al arrancar que la base está
  en sus migraciones exactas (ya lo hace) y, si no, no arranca.

## Procedimiento de despliegue del motor remoto (Podman, fase 4e)

Todo en `deploy/podman/`, con la misma imagen `watcher` de Harbor y versión fija.

1. **Ordenador remoto (una vez):** Podman ≥ 4.4 con quadlets (el primero: Podman 5.4.2);
   **usuario propio** sin root (`cita`, no el de otras aplicaciones) con
   `loginctl enable-linger`; Tailscale en el tailnet con nombre fijo; `podman login` a
   Harbor; certificado de Tailscale para noVNC renovado con un timer de systemd.
2. **Alta desde el NAS (una vez por motor):** `python -m cita_watcher motor alta <nombre>
   --sitio <sitio>` registra el motor (el nombre que muestra el CMS) y crea el rol
   `cita_motor_<nombre>` sin DDL; la contraseña se muestra una sola vez. `motor baja`
   quita el acceso. Una vez en el NAS: Postgres publicado en la IP del tailnet con TLS
   (certificado de Tailscale) y `pg_hba` solo `hostssl` desde el tailnet para
   `cita_motor_*`.
3. **Instalación en el remoto:** `deploy/podman/`:
   - `cita-motor.container` (quadlet): imagen, `EnvironmentFile`, volúmenes `citas`,
     `capturas`, `logs` y `certs:ro`, `UserNS=keep-id:uid=10001,gid=10001`, tmpfs en
     `/tmp` y `/home/app`, `ShmSize=1g`, noVNC publicado solo en la IP de Tailscale,
     healthcheck `cita_watcher salud`, `TimeoutStopSec` mayor que la parada ordenada
     (20 s), espera a que exista la IP de Tailscale antes de arrancar. Sin
     `podman auto-update`.
   - `.env.example`: `CITA_MOTOR`, `PGHOST` (NAS en el tailnet), `PGSSLMODE=verify-full`,
     `PGUSER`/`PGPASSWORD` del rol, `CITA_CLAVE_DATOS`, `NOVNC_URL` y `VNC_PASSWORD`
     propios, `NTFY_URL` del NAS, `ASN_ESPERADO` de su conexión.
   - `instalar` (directorios, quadlet en `~/.config/containers/systemd/`, `daemon-reload`,
     arranque), `actualizar` y `README.md`.
4. **Actualizar (cada versión):** en el remoto `./actualizar parar` (espera a que no haya
   una reserva esperando el CAPTCHA); en el NAS `./actualizar vX.Y.Z` (copia, migra, avisa
   si ve remotos con otra versión); en el remoto `./actualizar vX.Y.Z` (descarga, arranca,
   espera al healthcheck, «corriendo: motor X.Y.Z (<nombre>)»). Un remoto sin actualizar
   no arranca: el motor exige las migraciones exactas de la base.
5. **Comprobación del primer despliegue (la hace el usuario):** el motor aparece en
   «Motores» con latido, versión e IP/ASN distintos de los del NAS; un reconocimiento con
   ese motor; después, una búsqueda asignada (Actividad y Logs con su filtro).

### Primer motor remoto (datos del 19/12/2026)

- Ordenador del local del usuario (otro sitio, otra conexión), compartido con un Odoo de
  preproducción en Podman. Debian 13 (trixie), Podman 5.4.2, 2 CPU, 7,8 GB de RAM (6 GB
  disponibles).
- Salida: Telefónica, **AS3352**, IP dinámica; el NAS sale por AS3352 con IP fija y
  distinta (comprobado el 19/12/2026).
  `ASN_ESPERADO=3352`.
- Límites en el quadlet para no quitar recursos a Odoo: `Memory=3g` (Firefox, Xvfb y
  tmpfs) y, si hace falta, `CPUQuota`. Con 2 CPU, **una o dos búsquedas** como mucho: un
  Firefox lento resolvía mal el challenge de F5 en el NAS (02/12/2026, disco), y con poca
  CPU puede pasar lo mismo (sin verificar).
- Un bloqueo de F5 a esa IP afecta a todo el local (cualquiera que use ICP desde allí):
  empezar con franjas lentas y una búsqueda.

## Fases

- **4a. Identidad y límites por motor.** Tabla `motor`, latido, `busqueda.motor`,
  `motor` en `icp_recorrido` y `breaker_evento`, comprobación de IP duplicada. Con un
  solo motor (`NAS`), comportamiento idéntico al de hoy. Plan aprobado el 19/12/2026:
  - Migración 0032: tabla `motor` (sembrada con `NAS`); `motor` en `busqueda`,
    `reconocimiento`, `icp_recorrido` y `breaker_evento` (por defecto `NAS`); en
    `aviso_problema` solo para `salida` y `waf` (la clave no cambia: el CMS la
    descompone); evento `motor` en `busqueda_evento`, con el motor de destino. `cita_ro`
    lee `motor`; `cita_cms`, en la 4b.
  - `CITA_MOTOR` obligatorio en todos los motores, también en el NAS (`config.motor`, en
    mayúsculas). El alta, a mano desde el NAS (`motor alta`); `vigilar` no arranca si su
    nombre no está dado de alta.
  - El lock de `intervalo.reservar` sigue siendo uno (dura milisegundos); dentro, todo se
    cuenta con las filas del motor. `breaker.abierto_hasta` sin motor mira todos (el CMS,
    hasta la 4b).
  - IP duplicada: otro motor con latido de menos de 3 min y la misma IP → PreviaFallida
    («Salida no verificada»). Afecta a los dos motores hasta que se corrija.
  - Con más de un motor dado de alta, los avisos de salida y WAF llevan su nombre.
  - CLI: `motor alta|listar|ver`, `busqueda motor`, `--motor` en `busqueda alta` y
    `perfil reconocer`. CMS: solo el texto del evento «cambio de motor».
  - Tests: `tests/integration/test_motores.py`.
  - Al desplegar: `CITA_MOTOR=NAS` en el `.env` del NAS antes de `./actualizar`.
- **4b. CMS de motores.** Pantalla Motores, asignación y reasignación de búsquedas, motor
  en avisos. Plan aprobado el 19/12/2026 e implementado:
  - **Motor parado** (respuesta 5: solo aviso). Motor 0033: clave `parado` en
    `aviso_problema` (con motor) y parámetro `motor.parado_aviso_s` (600 s, de 180 a
    3600; más que el reinicio de un `./actualizar`). Cada `vigilar`, en su vuelta, mira los
    otros motores con búsquedas activas: sin latido en ese tiempo, «Motor parado · X»; al
    volver, «Motor de vuelta · X». Deduplicado por la base (avisa uno solo). Un motor
    solo no se vigila a sí mismo (como hoy).
  - **CMS 0012:** `SELECT` en `motor`; `UPDATE (motor)` en `busqueda`; `INSERT (motor)` en
    `reconocimiento`. El alta ya tiene `INSERT` en toda `busqueda`.
  - **Pantalla Motores** (`/motores`, nueva sección; solo lectura: el alta sigue en la CLI):
    por motor, sitio, estado (vivo, sin latido desde…, nunca arrancado), versión (aviso si
    no es la del CMS), IP, ASN y cuándo se vio, arranque, breaker (abierto hasta o
    cerrado; aperturas en 24 h), consultas de la última hora y en curso, búsquedas
    asignadas (activas/total, con enlace) y reconocimientos en cola.
  - **Búsquedas:** con más de un motor, columna «Motor», selector en «Nueva búsqueda» (por
    defecto `NAS`) y «Cambiar de motor» en el detalle (`datos.busquedas.cambiar_motor`).
    Si el destino no late, se hace igual y se avisa de que no se vigilará hasta que vuelva.
  - **Reconocer:** con más de un motor, desplegable de motor en el perfil y en «Reconocer
    la provincia»; el mensaje dice qué motor lo hará.
  - **Cabecera:** breaker y salida por motor (el chip dice cuál; con uno, igual que hoy);
    el «próximo no antes de», el más temprano de los motores.
  - **Actividad:** el motor en las aperturas del breaker y en los problemas de salida, WAF
    y parado; «cambio de motor» en los eventos de búsquedas (ya en la 4a).
  - Sin cambios en la CLI salvo `breaker` por motor si hace falta para la cabecera.
  - **Cualquier ASN** (añadido el 19/12/2026, decisión del usuario por un cambio de ISP):
    `asn.esperado = 0` admite cualquier ASN; si el de un motor cambia, aviso «Salida
    cambiada · X» y sigue. Cambia la regla de la comprobación previa de CLAUDE.md.
  - **Al desplegar:** pasos en deploy/README.md, «Desplegar la etapa 4» y «Cambio de
    proveedor (ISP)».
  - **Tests:** motor (detección de motor parado, aviso y vuelta, deduplicado entre dos
    motores); CMS (pantalla, permisos de `cita_cms`, columna y selector solo con dos
    motores, cambio de motor con evento, reconocer con motor, chips y actividad con motor).
- **4c. Logs en la base.** Handler, `log_motor`, purga, pestaña Logs desde la base.
  **Plan aprobado el 20/12/2026 e implementado** (motor 0034, CMS 0013):
  - Activación con `CITA_LOGS_BASE=1` (en `deploy/compose.yaml`); sin ella, como antes
    (los tests de la CLI no abren hilos ni conexiones). `migrar` no escribe en la base.
  - `logs.BaseDatos`: cola de 10 000, lotes de 200 o cada segundo con `COPY`, conexión
    propia; base caída: descarta y no reconecta hasta 30 s; descartes por stderr (uno
    cada 30 s como mucho); ignora su propio hilo; al cerrar, 2 s para vaciar la cola.
  - Purga: el vigía, cada hora, por trozos de 10 000 (`logs.purgar_base`). Decisión del
    usuario (20/12/2026): en la 4e la purga la hace **siempre el motor del NAS**, sea o no
    el vigía; `cita_motor` no tiene DELETE en `log_motor`.
  - CMS: filtros y paginación en SQL; motor (filtro y columna) solo con más de un motor;
    directo por `id` con 2 s de margen (`recibido`); descarga con `motor` en el JSON.
  - Sin importar los ficheros antiguos (decisión del usuario, 20/12/2026).
  - `herramientas/cms.sh ejemplos|linea` escriben en `log_motor` de la base local.
- **4d. Justificantes en la base.** Tabla sin cifrar con permisos justos, inserción con copia local hasta
  confirmar, CMS desde la base. Implementada el 20/12/2026 (plan aprobado con las tres
  decisiones: los antiguos no se suben; `CITA_JUSTIFICANTE_LOCAL` = `conservar` por
  defecto o `borrar`; cada motor solo reintenta lo suyo):
  - 0035: tabla `justificante` (`consulta_id` → `sesion_reserva`, `motor`, `png` y `html`
    en `bytea` de hasta 32 MB, al menos uno; `guardado`), sin GRANT a `cita_ro`.
    `sesion_reserva.motor` (quién reservó: solo él tiene la carpeta) y
    `sesion_reserva.justificante` (`pendiente` / `en_base` / NULL en las antiguas). Clave
    de aviso `justificante`, por motor. CMS 0014: `SELECT` para `cita_cms`.
  - `datos/justificantes.py`: `subir` lee la carpeta solo por su nombre dentro de
    `citas/`, inserta con `ON CONFLICT DO NOTHING` (no necesita leer la tabla) y marca
    `en_base` en la misma transacción; con `borrar`, borra la copia después.
  - `recorrido.py` sube al cerrar la sesión (RESERVADA y SIN_CONFIRMACION); si falla,
    queda `pendiente` y la reserva no se toca. `vigilar` reintenta cada minuto los de
    su motor y avisa «Justificante sin subir · MOTOR» (deduplicado); al subirlos,
    «Justificantes en la base». Sin carpeta: aviso y sin reintentos hasta reiniciar.
  - CMS: `en_base` → PNG de la tabla (en memoria, `no-store`); si no, de `citas/`.
  - En la 4e, `cita_motor` necesita `INSERT` en `justificante`, `SELECT` y `UPDATE
    (justificante)` en `sesion_reserva`.
- **4e. Motor remoto.** Rol `cita_motor`, Postgres con TLS en el tailnet, `pg_hba`,
  `deploy/podman/`. Primera prueba real (la hace el usuario). Implementada el 20/12/2026
  (plan aprobado con las tres decisiones: parámetros comunes a todos los motores por
  ahora; `actualizar` del NAS para si hay un remoto encendido, `FORZAR=1` para seguir;
  el ordenador remoto lleva `CITA_CLAVE_DATOS`):
  - 0036: grupo `cita_motor` (NOLOGIN). `SELECT` en todo `public` salvo `justificante`;
    escritura solo de `vigilar` (tablas y columnas en la migración); sin DDL, sin leer
    justificantes, sin borrar en `log_motor`. Cada migración nueva le concede el `SELECT`
    de sus tablas (test).
  - `motores.dar_acceso` / `quitar_acceso` y la CLI `motor alta --remoto`, `motor clave`,
    `motor baja` (quita el login y corta conexiones; el motor se queda). Usuario
    `cita_motor_<nombre en minúsculas con _>`; la contraseña se enseña una vez.
  - `motores.comprobar_rol` en `arrancar`: un usuario `cita_motor_*` solo arranca como su
    motor. Purga de `log_motor`: solo quien puede borrar (`motores.puede_purgar`), el NAS,
    sea o no el vigía (decisión del usuario, 20/12/2026).
  - NAS: `deploy/postgres/ssl.sh` (entrypoint de `db`: copia el certificado de Tailscale
    con dueño `postgres` y 0600, `ssl=on`; `recargar` para la renovación) y
    `pg_hba.conf` (`+cita_motor` solo `hostssl`; los demás usuarios, no desde el rango del
    tailnet). Puerto en `${NOVNC_BIND}:5432`; contenedor `cita-db`.
  - `deploy/actualizar`: para si otro motor ha latido hace menos de 2 min (`FORZAR=1`) y
    al final lista los motores con su versión.
  - `deploy/podman/`: quadlet `cita-motor.container.in` (keep-id 10001, tmpfs, `--memory`,
    noVNC y nombre del NAS fijados a las IPs del tailnet, healthcheck,
    `PGSSLMODE=verify-full` con las CA del sistema), `.env.example` (sin comillas),
    `instalar`, `actualizar parar|vX.Y.Z` (no para con una reserva abierta), `certificado`
    con su timer de usuario, y README.
  - Sin verificar: que libpq de la imagen valide el certificado con
    `/etc/ssl/certs/ca-certificates.crt`; Podman rootless con Xvfb y Firefox en el
    ordenador del local; `tailscale ip` desde el `ExecStartPre` del usuario.

## Tests

- 4a: dos motores en la misma base de pruebas: el suelo, la sesión nueva, el breaker y la
  concurrencia de uno no frenan al otro; cada uno solo arranca sus búsquedas; la
  reasignación cierra en uno y abre en el otro; IP duplicada no toca ICP.
- 4c: el handler no bloquea con la base caída; el CMS filtra por motor; el SSE por `id`.
- 4d: `cita_ro` no lo lee y `cita_motor` solo lo inserta; el CMS lo sirve; la
  copia local se borra solo tras confirmar; test de datos personales ampliado.
- 4e: permisos de `cita_motor` (lo que puede y no puede hacer), como
  `test_migraciones*.py`.

## Sin verificar contra ICP real

- Cómo trata F5 dos IPs de la misma persona consultando a la vez la misma provincia.
- Podman rootless con Xvfb y Firefox en el otro ordenador (la PoC del HP lo usó, sin
  noVNC por Tailscale con TLS).

## Respuestas (19/12/2026)

- **2. Justificantes:** en la base **sin cifrar**, confirmado por el usuario sabiendo que
  choca con la regla de CLAUDE.md, que se cambia en la 4d (ver «Justificantes
  centralizados»).
- **3.** Todos los motores comparten frecuencia y concurrencia: sin parámetros por motor.
- **4.** Al pedir un reconocimiento se elige el motor (CMS y `perfil reconocer`).
- **5.** Motor caído: solo aviso; sus búsquedas no se mueven.
- **6.** El nombre del motor se da al desplegarlo (`CITA_MOTOR` en su `.env`) y es el que
  muestra el CMS. Nombres elegidos (19/12/2026): **`NAS`** (el motor del NAS) y
  **`TPV-BAR-RESTAURANTE`** (el del local). `CITA_MOTOR` obligatorio en todos, también en
  el NAS.

## Preguntas abiertas

1. ~~Prerrequisito del ritmo~~: resuelto (franjas cambiadas por el usuario).
2. ~~Justificantes~~: sin cifrar (respuesta del 19/12/2026).
3. **Parámetros por motor:** ¿hace falta, por ejemplo, otra frecuencia o concurrencia en
   el remoto, o todos comparten los mismos?
4. **Reconocimientos:** ¿siempre en el NAS, o se elige motor al pedirlos?
5. **Motor caído:** si un motor deja de latir, ¿solo aviso (propuesta), o reasignar sus
   búsquedas a otro? La reasignación automática choca con la salvaguarda de no mover
   búsquedas solas.
6. **Nombre y sitio del motor remoto** (`pc`, en casa) y si es siempre el mismo ordenador.
