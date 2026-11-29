# Etapa 2: CMS (gestión desde el navegador)

**Estado: plan, pendiente de aprobación (29/11/2026).**

## Objetivo

Sustituir la CLI como forma habitual de gestionar el sistema por un CMS en el navegador:
crear, editar, borrar y lanzar búsquedas; dar de alta titulares; gestionar el catálogo de
trámites y los perfiles; ver lo que hace el motor; y atender el relevo del CAPTCHA. La CLI
se mantiene como herramienta de apoyo.

Decisiones ya tomadas:

- **Usuario:** solo el dueño del proyecto. Un único usuario, sin roles (29/11/2026).
- **Despliegue:** motor y CMS en el NAS, en contenedores Docker (29/11/2026).
- **Django** (29/11/2026, tras la prueba de `prueba-cms`; comparativa en
  `prueba-cms/COMPARATIVA.md` de esa rama): vistas propias para todo lo que escribe y el
  admin solo como visor; servido con ASGI (uvicorn).
- **Datos de la PoC:** no se migran (29/11/2026). Sí se aprovechan el catálogo de
  trámites y los perfiles.

## Principios (obligatorios, como las reglas del motor)

1. **El CMS nunca habla con ICP.** Escribe en la base; el motor reacciona (`NOTIFY
   cita_busquedas`, que `vigilar` ya escucha). Todas las reglas de ICP siguen solo en el
   motor.
2. **Toda escritura pasa por `cita_watcher.datos`**, las mismas funciones que la CLI. El
   CMS no escribe SQL propio. Si algo no existe en `datos/`, se añade ahí (con sus tests) y
   la CLI y el CMS lo comparten.
3. **El esquema lo mandan las migraciones SQL del motor** (`db/migrations`, inmutables).
   Los modelos de Django son `managed = False`. Las tablas propias de Django (usuarios,
   sesiones) van en el esquema `cms`.
4. **Datos personales:** el CMS nunca muestra el NIE ni el nombre completos (solo
   enmascarados, como `titular listar`), no los escribe en logs ni en mensajes de error, y
   el informe de errores de Django queda desactivado. Test que lo comprueba en cada
   pantalla, como el del motor.
5. **Rol propio en la base, `cita_cms`,** con los permisos justos (no el superusuario).
6. **Solo por Tailscale:** el CMS escucha únicamente en la IP del tailnet del NAS, como
   ntfy y noVNC.

## Estructura

- **`cms/` en este repo** (no un repo aparte): comparte `src/cita_watcher` y las
  migraciones. Imagen propia `cita/cms` con Django, uvicorn y psycopg; **la imagen del
  motor no cambia** y sigue con sus dos dependencias. La regla de «dependencias mínimas»
  de CLAUDE.md pasa a decir que es del motor.
- **compose:** servicio `cms` junto a `db` y `watcher`, con
  `${CMS_BIND}:${CMS_PUERTO}:8000`.
- **CI:** los tests del CMS en el job `integration` (ya tiene PostgreSQL efímero); la
  imagen `cita/cms` se publica con los mismos tags `v*`.

## Fases

Cada fase se presenta como plan, se aprueba, se implementa y la revisas antes de la
siguiente.

### 2a. Base del CMS y búsquedas

- Proyecto Django en `cms/` a partir de la variante de la prueba (sin el admin de altas).
- Migración `0009_rol_cms.sql`: rol `cita_cms` y sus permisos (lectura de lo que se
  muestra; escritura solo en las tablas que tocan las funciones de `datos/` que usa el
  CMS; todo en el esquema `cms`). Contraseña por `CITA_CMS_PASSWORD`, como `cita_ro`.
- Pantalla de búsquedas: listado (estado, última consulta, consultas de hoy, breaker),
  alta, activar y pausar.
- Imagen, servicio en compose, healthcheck y CI.

### 2b. Horarios

- Ver, establecer y programar el horario de cada búsqueda, y su historial
  (`datos/horarios.py`). Con 2a, el CMS ya sustituye a la CLI para el día a día.

### 2c. Titulares

- Alta con NIE, nombre, nacionalidad (desplegable de `pais_icp`), móvil y correo; cifrado
  como en la CLI (`CITA_CLAVE_DATOS`, que el CMS también necesitará).
- Listado enmascarado y baja con confirmación escribiendo el alias.
- `datos/titulares.py` hoy solo tiene el alta interactiva (por consola): se separa la
  validación y el guardado en una función que puedan usar la CLI y el CMS.
- Lo más delicado de la etapa: formulario sin autocompletado, sin datos en la sesión ni en
  los logs, y el test de datos personales.

### 2d. Visor y parámetros

- Admin en solo lectura: consultas, citas reservadas, eventos de búsquedas, breaker y
  recorridos, con filtros y búsqueda.
- Parámetros: ver los vigentes y su historial, y cambiarlos con `datos/parametros.fijar`
  (que valida el conjunto y avisa a `vigilar`).

### 2e. Catálogo de trámites en la base

- Migración nueva con provincias, sus trámites y la aplicación de ICP de cada provincia
  (`/icpplus`, `/icpco`…), más un importador desde `herramientas/catalogo/tramites.json`.
- En el CMS: visor del catálogo (fecha de captura de cada provincia, las pendientes y las
  que fallaron).
- El crawler (`herramientas/catalogo_tramites.py`) pasa a escribir en la base. Lo sigues
  lanzando tú.

### 2f. Perfiles en la base

- Migración nueva: perfiles con versión (como los horarios: se cierra el vigente y se abre
  el nuevo).
- **Cambio en el motor:** `cita_watcher.perfiles` lee de la base; los TOML de `perfiles/`
  quedan como semilla y para los tests. Es el único cambio de esta etapa que toca el
  recorrido de ICP: lo **no verificado contra ICP real** se marca como tal y se prueba con
  `probar` antes de activarlo.
- Editor en el CMS: provincia y trámite elegidos del catálogo; oficina y campos, validados
  con las mismas reglas que hoy (`perfiles.validar`).

### 2g. Relevo del CAPTCHA en el CMS

- El motor avisa con `NOTIFY cita_relevo` (sin datos personales) al marcar un hueco y
  esperar a la persona, además del aviso por ntfy.
- Página del CMS que se actualiza sola por SSE, con el hueco, la cuenta atrás de los 5
  minutos y el acceso a noVNC (sustituye a `captcha.html`).
- El watcher sigue sin escribir nunca el CAPTCHA.

## Fuera de esta etapa

- Varios usuarios o roles.
- Acceso desde fuera del tailnet.
- Una app móvil (el CMS se usará también desde el móvil, así que las pantallas deben
  funcionar en pantalla pequeña).

## Preguntas abiertas (para aprobar el plan)

1. **Orden con el paso 1e** (despliegue del motor en el NAS). El CMS necesita la base del
   NAS para desplegarse allí. Propuesta: desarrollar 2a y 2b en local (contra
   `cita-prueba-pg`) mientras se hace 1e, y desplegar el CMS en el NAS al acabar 1e.
2. **Puerto en el NAS:** propuesta 8424 (8422 es ntfy y 8423 noVNC). **Comprobado libre
   el 29/11/2026** (también 8422 y 8423; 5435 es la base de la v0.1.0).
3. **TLS:** propuesta https con el certificado de Tailscale, como ntfy y noVNC, aunque el
   tráfico ya vaya cifrado por el túnel: así las cookies pueden ir marcadas como seguras.
