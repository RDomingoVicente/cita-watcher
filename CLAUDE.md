# cita-watcher

Monitor de disponibilidad de citas en el portal ICP de extranjería
(https://icp.administracionelectronica.gob.es/icpplus/index.html). Detecta huecos,
avisa por ntfy y deja la sesión abierta para que **una persona** termine la reserva
por noVNC. Nunca reserva solo.

Antes de cualquier cambio, leer:

- docs/contexto.md: objetivo, arquitectura, flujo de ICP (qué está verificado y qué no),
  estados y decisiones tomadas.
- docs/tareas/: la tarea en curso.

## Estado

- Etapa actual: **1, monitor funcional** (docs/tareas/etapa-1-monitor.md), pasos 1a a 1e
  que se revisan uno a uno. **1a hecho, revisado y desplegado en el NAS (v0.1.0)**; 1b–1e sin empezar.
- `vigilar` es provisional hasta el 1c: no contacta con ICP, solo escucha
  `cita_busquedas` y registra el plan.

## Estructura

- src/cita_watcher/      código (icp/: cliente, flujo y clasificador; datos/: titulares y búsquedas)
- perfiles/              perfiles de formulario por trámite (TOML)
- tests/                 pytest; tests/fixtures/icp/: HTML real de cada página, ofuscado
- db/migrations/         migraciones SQL versionadas (NNNN_descripcion.sql)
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

## Convenciones

- Python 3.12, dependencias mínimas: `psycopg[binary]` y `playwright`. Configuración y
  perfiles en TOML (`tomllib`, sin dependencias). HTML con `html.parser` de la stdlib.
- Marcas temporales en UTC (`timestamptz`); Europe/Madrid solo para ventanas horarias y
  presentación.
- Horarios y parámetros en tabla con vigencia, nunca constantes en el código.
- **Las migraciones publicadas son inmutables**: cualquier cambio va en una migración nueva.
- Rol `cita_ro` de solo lectura; las vistas nuevas deben quedar legibles para él.
- Secretos solo por variables de entorno; `.env` fuera de git.
- El contenedor se ejecuta con usuario sin privilegios (UID/GID 10001).
- El CI no llama a servicios externos ni a ICP.

## Reglas para ICP (obligatorias)

ICP es un sistema de la Administración protegido por un WAF (F5). Un uso descuidado
bloquea la IP de casa durante horas o días.

- Todo acceso pasa por el cliente de ICP (`icp/cliente.py`), que comprueba la URL contra
  una lista cerrada: `index.html`, `citar`, `acInfo`, `acEntrada`, `acValidarEntrada`,
  `acCitar` y, solo durante una sesión de reserva humana, las páginas siguientes.
- El cliente impone un **intervalo mínimo global de 5 minutos** entre recorridos, sumando
  todas las búsquedas. No se configura ni se salta en ningún modo.
- Un recorrido por ciclo. **Nunca reintentar en bucle** ni buscar un camino alternativo:
  si algo no cuadra, se clasifica, se registra y se para.
- **Prohibido** ocultar la automatización: nada de parchear `navigator.webdriver`, plugins
  de stealth, rotación de IP, proxies ni resolución de captchas.
- **Prohibido** automatizar Cl@ve o el certificado digital.
- Antes de cada ciclo, comprobación previa de salida (AS3352). Si falla o no se puede
  verificar, el ciclo no toca ICP.
- Los tests nunca contactan con ICP: se sirven las fixtures con `page.route`.
- **Las pruebas contra ICP real las hace el usuario**: proponer el comando exacto y esperar
  el resultado. Nunca ejecutarlo por iniciativa propia.

## Datos personales (obligatorias)

- NIE y nombre de los titulares solo en la tabla `titular`, cifrados con pgcrypto
  (`CITA_CLAVE_DATOS`). Nunca en logs, notificaciones, nombres de fichero, fixtures ni
  mensajes de error.
- Todo HTML que se guarde fuera de una sesión de reserva se ofusca antes de escribirlo.
- Los justificantes de reserva (directorio `citas/`) son los únicos ficheros con datos
  personales: dueño 10001, permisos 0700/0600, fuera de cualquier copia que salga del NAS.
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

- Un tag vX.Y.Z publica la imagen en Harbor (proyecto `cita`).
- En el NAS: deploy/compose.yaml + .env en /volume1/docker/cita-watcher; ntfy en
  /volume1/docker/ntfy (deploy/ntfy/).
- Cambiar el `.env` exige `docker compose up -d`; un `restart` no relee las variables.
