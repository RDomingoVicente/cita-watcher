# cita-watcher

Monitor de disponibilidad de citas en el portal ICP de extranjería
(https://icp.administracionelectronica.gob.es/icpplus/index.html). Detecta huecos y
**reserva solo el primer hueco** (decisión del usuario, 25/11/2026: las citas duran
minutos), guarda el justificante y avisa por ntfy. Si la reserva no cuadra con lo
esperado, para y deja la sesión para que una persona la termine por noVNC.

Antes de cualquier cambio, leer:

- docs/contexto.md: objetivo, arquitectura, flujo de ICP (qué está verificado y qué no),
  estados y decisiones tomadas.
- docs/tareas/: la tarea en curso.

## Estado

- Etapa actual: **1, monitor funcional** (docs/tareas/etapa-1-monitor.md), pasos 1a a 1e
  que se revisan uno a uno. 1a, 1b, 1c, 1c-bis y 1d hechos; **1e (motor en el NAS) en
  aceptación** desde el 01/12/2026 (ver abajo). En paralelo, **etapa 2 (CMS)**, al final
  de esta sección.
- `vigilar` ya contacta con ICP (fase B del 1c). `probar` sustituye a
  `herramientas/prueba_icp_real.py`; verificado contra ICP real el 25/11/2026.
- **1c-bis, reserva automática** (25/11/2026): pasos 1–5 verificados con ICP real; la
  primera reserva completa, el 27/11/2026 (fixtures 06c, 06d, 07, 08 y 09; el paso 5 sigue
  sintético en los tests porque el justificante lleva datos personales). Tests: los escribe Claude y los
  lanza el usuario.
- **1d en la PoC, relevo en el CAPTCHA** (27/11/2026): el paso 3 de ICP lleva un CAPTCHA
  de imagen. El watcher marca el primer hueco, avisa por ntfy (ntfy.sh en la PoC,
  `avisos.py`) con botón a noVNC (HP, por Tailscale, `herramientas/vigilar.sh`) y espera
  a que la persona escriba el CAPTCHA; después pulsa él «Siguiente» y «Sí» (migraciones
  0006 y 0007: 5 min, CAPTCHA quieto 3 s y ≥ 4 caracteres). Primera cita real el
  27/11/2026: perdida porque el diálogo «Sí» quedó fuera de la pantalla de Xvfb.
  Corregido con `CITA_PANTALLA` (pantalla de la huella = Xvfb, 1920x1080; medido sin red)
  y «Acepto» en la barra de cookies. Segunda cita real (15:00 UTC) reservada de punta a punta; la persona envió el
  CAPTCHA desde el PC (en el móvil, teclado con el icono del panel de noVNC). Tercera
  (28/11/2026, 14:02 UTC) reservada desde el móvil con `captcha.html`: «Ampliar» bien y
  el watcher pulsó solo «Siguiente» y «Sí» (verificados el clic y el diálogo a 1920x1080).
  Página del móvil `captcha.html` (`herramientas/novnc-captcha.html`): caja de texto para
  el CAPTCHA y «Ampliar» a la zona que mide el watcher (`zona.json`); verificada en el
  móvil el 28/11/2026. Si nadie escribe el CAPTCHA en 5 min: sesión cerrada, reserva
  `cancelada`, aviso «CITA PERDIDA» y la búsqueda sigue vigilándose. Zona calculada con
  la escala de la huella (fallaba con escala 1,25: 27/11/2026); si ICP rechaza el
  CAPTCHA, se mide de nuevo y se avisa «CAPTCHA INCORRECTO» (sin ver en real). Cualquier otra
  sesión que quede para la persona se cierra a los 30 min (`reserva.relevo_max_s`, 0014) con
  aviso «PLAZO AGOTADO». «CITA PERDIDA» verificada en real el
  28/11/2026.
- **Motor en el NAS** (docs/tareas/etapa-1-nas.md, 30/11/2026), con A–D en `main` y los
  tests en verde:
  - A: imagen con Xvfb, x11vnc, noVNC con TLS y `vigilar` bajo supervisord.
  - B: compose del motor.
  - C: ntfy propio (`deploy/ntfy/`).
  - D: avisos de estado deduplicados (0009, `problemas.py`).
  - E (documentación) escrita.
  - **1e:** probado en el HP (`compose.local.yaml`) y desplegado en el NAS (v0.3.0 el
    30/11). Desde el 01/12/2026, `vigilar` corre en el NAS sobre `burgos-huella` (v0.3.4:
    breaker con memoria, sesión que se reutiliza solo en la variante de `acCitar` con
    «Aceptar»; ritmo ≥ 5 min porque F5 limita las sesiones nuevas por IP). Los
    `WAF_RECHAZO` del NAS venían del disco: desde el 02/12/2026, perfil de Firefox en tmpfs
    (compose) y `DISPLAY` en `./cita` (docs/contexto.md).
  - Criterios de aceptación cumplidos: todos (0 a 6). El 2 (7 días de `vigilar`) y el 6
    (reinicio del NAS), dados por probados por el usuario el 15/12/2026: **etapa 1 cerrada**.
  - **Relevo del CAPTCHA desde el NAS verificado** (03/12/2026): `reserva.automatica = true`
    y primera cita reservada desde el NAS (badajoz-huella). `reserva.captcha_quieto_s` y
    `reserva.captcha_min_caracteres` a 5 (el CAPTCHA de ICP tiene 5 caracteres).
- **Etapa 2, CMS** (docs/tareas/etapa-2-cms.md y docs/cms-maquetas.md; plan aprobado el
  01/12/2026). **2a** (base del CMS y búsquedas) hecha y en `main`: `cms/` (Django +
  uvicorn, rol `cita_cms`, migración 0013), desarrollo en local con `herramientas/cms.sh`.
  **2b** (horario de cada búsqueda, migración 0016) hecha y en `main`. **2c** (clientes:
  alta en dos pasos, listado enmascarado, ficha y baja; motor 0017 `consentimiento` y CMS
  `0001_clientes`) y edición de clientes (0018, CMS 0002) en `main` el 03/12/2026. **2d**
  dividida en 2d-1 citas, 2d-2 parámetros y 2d-3 actividad; **2d-1** (0019, CMS 0003)
  en `main` el 03/12/2026 (listado por periodos con histórico, justificante PNG/PDF). **2d-2** (franjas editables y resto de parámetros con historial; 0020, CMS 0004) hecha el 04/12/2026, tests en verde. **2d-3a** (actividad: resumen, eventos y avisos ntfy registrados en la tabla `aviso`; 0021, CMS 0005) hecha el 07/12/2026; **2d-3b** (logs JSON del motor en `logs/`, retención 30 días, 0022; pestaña Logs con directo por SSE y descarga) hecha el 08/12/2026. **2e** (catálogo de trámites en la base): **2e-1** (0023: provincias, desplegables por provincia y 5 trámites por alias; `catalogo` y `tramite` en la CLI; el crawler escribe en la base) hecha el 08/12/2026; **2e-2** (Madrid y Barcelona en la lista cerrada sin vigilar, `PREFIJOS_VIGILANCIA`; reconocimiento hasta acEntrada con `catalogo.sh reconocer`) hecha el 08/12/2026, pendiente de las pruebas reales; **2e-3** (pantallas del catálogo en el CMS: trámites, coherencia de perfiles, provincias e importación con vista previa; CMS 0007, sin cambios en el motor) hecha el 09/12/2026, tests en verde el 10/12. **2f-1** (perfiles en la base: motor 0025 con siembra de los 16 TOML, CMS 0008; `perfil
  listar|ver|importar|verificacion`; verificación por versión: sin_reconocer → acentrada
  con `catalogo.sh reconocer` → accitar al llegar a acCitar) hecha el 14/12/2026, tests
  en verde (14/12), en `main`; `probar` real con el perfil leído de la base verificado (consulta 137, SIN_CITA en acCitar); v0.4.7.
  **2f-2** (perfiles en el CMS: /perfiles por provincia, alta desde el catálogo y en lote,
  edición, «Nueva búsqueda» por provincia; motor 0026 plantilla de `tramite`, CMS 0009)
  hecha el 14/12/2026, tests en verde, v0.4.8. **2f-3** (reconocer desde el NAS: «Reconocer» en el CMS o `perfil reconocer`, cola en la tabla `reconocimiento` del motor 0027 que atiende `vigilar`; CMS 0010) hecha el 15/12/2026, tests en verde, v0.4.9; pendiente de la prueba real en el NAS. **CMS desplegado en el NAS el 09/12/2026 con la v0.4.2**
  (v0.4.0 y v0.4.1 con el CI en rojo, sin desplegar; las migraciones obligan a publicar las dos imágenes juntas). Suelo `intervalo.minimo_s`
  ≥ 20 s. Varias búsquedas activas a la vez desde la v0.4.0: límite global de sesiones
  nuevas frente a F5 (`sesion.nueva_min_s`, 0015).
- **Etapa 3, motor concurrente** (docs/tareas/etapa-3-motor-concurrente.md; diseño
  aprobado el 17/12/2026, sin proxies ni rotación de IPs; orden 3a, 3d, 3b, 3c). **3a**
  (reserva en su propio hilo con `reserva.vigilar_durante`, 0028, y log de espera) hecha
  el 17/12/2026, tests en verde; sin verificar en real. **3d** (modo `detectar` por
  búsqueda: solo avisa ante HAY_CITA; motor 0029, CMS 0011) hecha el 17/12/2026, tests
  en verde. **3b** en dos partes: **3b-1** (coordinador y un trabajador por búsqueda,
  `trabajador.py`; parada ordenada con SIGTERM) hecha el 17/12/2026, tests en verde el
  18/12; sin verificar en real; **3b-2** (supervisión: «Fallo interno», hilo muerto,
  consulta colgada, `motor.navegadores_max`; migración 0030) hecha el 18/12/2026, tests
  en verde; sin verificar en real. **3c** (consultas solapadas, `motor.concurrencia_max`
  = 1; `icp_recorrido.fin`, breaker en `reservar`; migración 0031) hecha el 18/12/2026,
  tests en verde; la prueba real con 2 la hace el usuario.
- **Etapa 4, motores distribuidos** (docs/tareas/etapa-4-motores-distribuidos.md; diseño
  aprobado el 19/12/2026): varios motores (el NAS, `NAS`, y uno en el local,
  `TPV-BAR-RESTAURANTE`, con Podman), una base y un CMS; cada búsqueda la vigila un solo
  motor. **4a** (identidad y límites por motor: tabla `motor`, `CITA_MOTOR` obligatorio,
  `busqueda.motor`, breaker y turnos por motor, IP duplicada; migración 0032) escrita el
  19/12/2026, tests en verde. **4b** (CMS de motores: pantalla Motores, columna y cambio
  de motor, alta y reconocer con motor, cabecera y Actividad por motor; aviso «Motor
  parado», motor 0033 y CMS 0012) escrita el 19/12/2026, tests en verde el 20/12, en `main`; sin desplegar.
  **4c** (logs de los motores en la tabla `log_motor` con `CITA_LOGS_BASE=1`; la pestaña
  Logs lee de la base; motor 0034 y CMS 0013) escrita el 20/12/2026, tests en verde el 20/12, en
  `main`; sin desplegar. **4d** (justificantes en la tabla `justificante`, en claro; subida
  al reservar y reintento con aviso en `vigilar`; el CMS los sirve desde la base o, si no,
  desde `citas/`; motor 0035 y CMS 0014) escrita el 20/12/2026, tests en verde el 20/12, en `main`.
  **4e** (motor remoto: grupo `cita_motor` con permisos justos, motor 0036; `motor alta
  --remoto`, `motor clave`, `motor baja`; purga de logs solo en el NAS; PostgreSQL con TLS
  en la IP del tailnet y `pg_hba`, `deploy/postgres/`; `deploy/podman/`; `actualizar` del
  NAS para si hay remotos encendidos) escrita el 20/12/2026, tests en verde el 20/12, en
  `main`; sin verificar en real. **Etapa 4 completa en código**: falta el tag y el despliegue único.
  **Despliegue único con la etapa 4 completa** (decisión del usuario, 20/12/2026:
  parar `vigilar` una sola vez); hasta entonces, sin tags.

## Estructura

- src/cita_watcher/      código del motor (icp/: cliente, flujo y clasificador; datos/: titulares y búsquedas)
- cms/                   CMS en Django (etapa 2): cms/ (settings), panel/ (vistas, plantillas, estatico/, tests/);
                         imagen propia (cms/Dockerfile)
- perfiles/              perfiles por trámite en TOML: semilla de la 0025 y tests (en la base desde la 2f-1)
- tests/                 pytest; tests/fixtures/icp/: HTML real de cada página, ofuscado
- db/migrations/         migraciones SQL del motor, versionadas (NNNN_descripcion.sql)
- db/migrations-cms/     migraciones del CMS: solo permisos de `cita_cms` y esquema `cms` (README)
- docker/                supervisord.conf y scripts de arranque del contenedor
- deploy/                compose.yaml, .env.example y README.md; deploy/ntfy/: stack de ntfy
- docs/                  contexto y tareas (docs/tareas/)
- .gitea/workflows/      CI (tests en cada push; imagen a Harbor en cada tag v*)

## Comandos

- Tests (igual que en CI):   docker build --target test .
- Tests en local:            pip install -e .[test] && pytest   (integración: con PGHOST/PGPORT/PGUSER/PGPASSWORD)
- Migrar (a mano, tras copia): docker compose run --rm watcher python -m cita_watcher migrar
- Imagen de ejecución:       docker build -t cita-watcher:dev .
- CLI:                       python -m cita_watcher <orden>   (ver docs/tareas/etapa-1-monitor.md)
- CMS en local:              herramientas/cms.sh construir|base|test|arrancar [--tailscale]|parar   (base cita_cms_dev, datos ficticios)
- Tests del CMS (como el CI): docker build -f cms/Dockerfile --target test …; manage.py test panel con PGHOST

## Convenciones

- Python 3.12. El motor, con dependencias mínimas: `psycopg[binary]` y `playwright`. El CMS
  (cms/requirements.txt) añade Django y uvicorn en su propia imagen. Configuración y
  perfiles en TOML (`tomllib`, sin dependencias). HTML con `html.parser` de la stdlib.
- Marcas temporales en UTC (`timestamptz`); Europe/Madrid solo para ventanas horarias y
  presentación.
- Horarios y parámetros en tabla con vigencia, nunca constantes en el código. Única
  excepción (decisión del usuario, 01/12/2026): el suelo de 20 s de `intervalo.minimo_s`
  (`datos/parametros.py` e `icp/intervalo.py`), un freno que ni la CLI ni el CMS pueden bajar.
- **Las migraciones publicadas son inmutables**: cualquier cambio va en una migración nueva.
- **Dos listas de migraciones** (02/12/2026): `db/migrations/` (motor: tablas, vistas,
  parámetros; el motor solo mira esta) y `db/migrations-cms/` (solo permisos de `cita_cms`
  y objetos del esquema `cms`; **nunca** cambian el esquema `public`, hay un test). El CMS
  exige las dos exactas. Lo que necesite un cambio en tablas del motor va en la del motor.
- Rol `cita_ro` de solo lectura; las vistas nuevas deben quedar legibles para él.
- Grupo `cita_motor` (0036, etapa 4e): los usuarios `cita_motor_<nombre>` de los motores
  remotos. Lee todo menos `justificante` y escribe solo lo que escribe `vigilar`, sin DDL.
  Cada migración que cree una tabla o vista le concede `SELECT` (hay un test) y, si
  `vigilar` escribe en ella, el `INSERT`/`UPDATE` justo; `test_rol_motor.py` ejecuta los
  flujos de `vigilar` con ese usuario.
- Rol `cita_cms` del CMS (0013): permisos justos, concedidos fase a fase en migraciones. Desde
  la 2c (03/12/2026) lee las columnas cifradas de `titular`, inserta, borra y edita (UPDATE
  de columnas, nunca el alias; CMS 0002, registro en `titular_evento`, motor 0018), con
  `CITA_CLAVE_DATOS`: descifra y enmascara dentro de PostgreSQL, con `datos.titulares`.
  Tests: lo que lee y escribe (`test_migraciones*.py`) y el de datos personales del CMS.
- Secretos solo por variables de entorno; `.env` fuera de git.
- El contenedor se ejecuta con usuario sin privilegios (UID/GID 10001).
- El CI no llama a servicios externos ni a ICP.

## Reglas para ICP (obligatorias)

ICP es un sistema de la Administración protegido por un WAF (F5). Un uso descuidado
bloquea la IP de casa durante horas o días.

- Todo acceso pasa por el cliente de ICP (`icp/cliente.py`), que comprueba la URL contra
  una lista cerrada: `index.html`, `citar`, `acInfo`, `acEntrada`, `acValidarEntrada`,
  `acCitar` y, solo en **modo reserva** (tras `HAY_CITA`), las páginas de la reserva
  (`urls.PAGINAS_RESERVA`, todas verificadas el 27/11/2026).
  Prefijos admitidos: `/icpplus/` y, desde la 2e-2, `/icpplustiem/` (Madrid) y
  `/icpplustieb/` (Barcelona); vigilar y probar solo usan `urls.PREFIJOS_VIGILANCIA`:
  `/icpplus/` y, desde el 10/12/2026, `/icpplustiem/` (Madrid) y `/icpplustieb/`
  (Barcelona), verificadas hasta acCitar con SIN_CITA (`probar` del 11/12/2026); HAY_CITA
  y la reserva en esas dos, sin verificar. Perfiles de los cinco trámites en las dos (v0.4.6, 14/12/2026):
  huellas hasta acCitar; los otros cuatro, solo hasta acEntrada (`catalogo.sh reconocer`).
- **Reserva automática** (`icp/reserva.py`): comprobar cada página antes de cada clic y,
  si algo no cuadra, **parar** (sin reintentos ni caminos alternativos). Una cita por
  titular (advisory lock y `cita_reservada`); interruptor `reserva.automatica`. Nunca
  resolver un CAPTCHA ni un código por SMS: en el CAPTCHA del paso 3 se avisa y se
  espera a la persona (noVNC); el watcher nunca escribe en el campo del CAPTCHA y solo
  pulsa «Siguiente» y «Sí» cuando la persona lo ha escrito.
- **Avisos** (`avisos.py`, ntfy): sin datos personales (se comprueban con el ofuscador);
  un fallo se registra y no para nada. `icp/` no hace llamadas de red propias: recibe el
  aviso como función.
- **Frecuencia dinámica** (decisión del usuario, 24/11/2026; asume el riesgo de bloqueo
  del WAF y ajusta los parámetros si aparecen rechazos): la cadencia la marcan las franjas
  horarias de la tabla `parametro` (`frecuencia.franjas`, `frecuencia.por_defecto`) y el
  cliente impone un **suelo global** entre consultas (`intervalo.minimo_s`), sumando todas
  las búsquedas y en la base de datos. Nada de esto va en constantes del código.
- **Sesión reutilizada:** una sesión de navegador sirve para varias consultas hasta que
  caduca, falla o llega a `sesion.max_consultas`/`sesion.max_s`. Cada consulta pide su
  propio turno (`intervalo.reservar`). Entre dos **sesiones nuevas** (navegador nuevo, de
  cualquier búsqueda o de `probar`) pasa al menos `sesion.nueva_min_s` (0015, 10 min): F5
  limita los navegadores nuevos por IP. Ante cualquier error la sesión se cierra, se
  clasifica y se registra. **Nunca reintentar en bucle un error** ni buscar un camino
  alternativo; el breaker (parámetros `breaker.*`) frena solo ante `WAF_RECHAZO`.
- **Prohibido** automatizar Cl@ve o el certificado digital.
- **Un motor por IP de salida:** los límites frente a F5 (suelo, sesión nueva, breaker,
  concurrencia) se cuentan en la base, por motor (0032, etapa 4). Dos motores de la misma
  base con la misma IP: el segundo no toca ICP (lo comprueba el motor). El HP tiene otra
  base y sale por la IP de casa, como el NAS: nunca `vigilar`, `probar` ni el crawler del
  catálogo en el HP mientras vigile el NAS (`herramientas/vigilar.sh parar` antes de
  arrancarlo allí), ni al revés. Una búsqueda solo cambia de motor a mano, nunca por un
  rechazo de F5.
- Comprobación previa de salida (ASN del motor o de `parametro`, `.env` como respaldo) al
  abrir cada sesión y cada `salida.revalidar_s`. Si no se puede verificar (sin IP o sin
  ASN) o no es el ASN esperado, no se toca ICP. Con `asn.esperado = 0` (decisión del
  usuario, 19/12/2026, cambio de ISP) vale cualquier ASN, y si el de un motor cambia se
  avisa («Salida cambiada · X») y se sigue.
- Los tests nunca contactan con ICP: se sirven las fixtures con `page.route`.
- **Las pruebas contra ICP real las hace el usuario**: proponer el comando exacto y esperar
  el resultado. Nunca ejecutarlo por iniciativa propia.

## Datos personales (obligatorias)

- NIE y nombre de los titulares solo en la tabla `titular`, cifrados con pgcrypto
  (`CITA_CLAVE_DATOS`). Nunca en logs, notificaciones, nombres de fichero, fixtures ni
  mensajes de error. **Única excepción en la base** (decisión del usuario, 19/12/2026;
  4d, 0035): la tabla `justificante`, **en claro**, como los ficheros de `citas/`; la
  protegen los permisos (`cita_ro` sin acceso, `cita_cms` solo `SELECT`, el rol del motor
  remoto solo `INSERT`). Tests de permisos y de datos personales.
- Todo HTML que se guarde fuera de una sesión de reserva se ofusca antes de escribirlo.
- Los justificantes de reserva (directorio `citas/`) son los únicos ficheros con datos
  personales: dueño 10001, permisos 0700/0600, fuera de cualquier copia que salga del NAS.
  Desde la 4d también van en las copias de la base (`copias/`, `pg_dump`), que tampoco
  salen del NAS. El motor remoto borra su copia local cuando la base confirma la subida
  (`CITA_JUSTIFICANTE_LOCAL=borrar`).
- Hay un test que recorre el flujo con un titular ficticio y comprueba que su NIE y su
  nombre no aparecen en los logs ni en los ficheros ofuscados.

## Forma de trabajo

- Cada tarea parte de un documento de docs/tareas/. Primero se presenta un plan (ficheros,
  migraciones, tests) y se espera la aprobación; después se implementa.
- Si la especificación y la realidad (el HTML de ICP) no coinciden, parar y preguntar.
- Lo no verificado contra ICP real se marca como tal en código y documentación.
- Al terminar una tarea: actualizar la documentación afectada y resumir qué queda
  verificado y qué pendiente.

## Despliegue

- Un tag vX.Y.Z publica las dos imágenes en Harbor (proyecto `cita`: `watcher` y `cms`).
- `./actualizar vX.Y.Z`: completo (motor y CMS; reinicia `vigilar`). `./actualizar cms
  vX.Y.Z|latest`: solo el CMS, sin tocar el motor. El motor siempre con versión fija.
- En el NAS: deploy/compose.yaml + .env en /volume1/docker/cita-watcher; ntfy en
  /volume1/docker/ntfy (deploy/ntfy/).
- Cambiar el `.env` exige `docker compose up -d`; un `restart` no relee las variables.
- Certificado de Tailscale en `certs/` de cada stack, renovado por
  `/volume1/scripts/renew-ts-cert.sh` (`deploy_ct`). `cita-watcher` va con orden:
  `supervisorctl … restart websockify` en lugar de `docker restart`, que cortaría una
  reserva en curso (deploy/README.md). Desde la 4e, `cita-db` recarga el certificado de
  PostgreSQL con `docker exec cita-db sh /cita/ssl.sh recargar`.
- Motores remotos (4e): `deploy/podman/` (quadlet de Podman rootless, `instalar`,
  `actualizar parar|vX.Y.Z`). Cada versión: parar los remotos, `./actualizar vX.Y.Z` en el
  NAS (migra; para si ve un remoto encendido) y después cada remoto.
