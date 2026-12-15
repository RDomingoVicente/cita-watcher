# Etapa 2: CMS (gestión desde el navegador)

**Estado: plan aprobado (01/12/2026), con las maquetas revisadas ese día
(`docs/cms-maquetas.md`). Fases 2a y 2b hechas (en `main`); 2c escrita (03/12/2026);
despliegue con la v0.4.0.**

## Objetivo

Sustituir la CLI como forma habitual de gestionar el sistema por un CMS en el navegador:
crear, editar, borrar y lanzar búsquedas; dar de alta clientes; gestionar el catálogo de
trámites y los perfiles; ver lo que hace el motor (actividad y logs); seguir las citas
reservadas y anularlas; y atender el relevo del CAPTCHA. La CLI se mantiene como
herramienta de apoyo.

Decisiones ya tomadas:

- **Usuario:** solo el dueño del proyecto. Un único usuario, sin roles (29/11/2026).
- **Despliegue:** motor y CMS en el NAS, en contenedores Docker (29/11/2026).
- **Django** (29/11/2026, tras la prueba de `prueba-cms`; comparativa en
  `prueba-cms/COMPARATIVA.md` de esa rama): vistas propias para todo lo que escribe y el
  admin solo como visor; servido con ASGI (uvicorn).
- **Datos de la PoC:** no se migran (29/11/2026). Sí se aprovechan el catálogo de
  trámites y los perfiles.
- **Presentación** (01/12/2026): la de `docs/cms-maquetas.md`, con el sistema visual de
  energia-monitor (se copia su `estilo.css`). Filtros, periodo y paginación por GET.
- **Nombres** (01/12/2026): en la interfaz, «Clientes» (en la base sigue `titular`) y
  «Actividad del sistema». Resultados de reserva: RESERVADA, REVISAR, PERDIDA, PARADA;
  después, ANULADA. No se usa «atendida».
- **Un cliente puede tener varias búsquedas** (el modelo de la etapa 1 ya lo permite).
- **Al aprobar la 2a** (01/12/2026): suelo duro de 20 s en `intervalo.minimo_s`
  (pregunta 4); perfiles TOML como trámites hasta la 2e; solo alias de cliente, sin NIE
  enmascarado, hasta la 2c; «SIN HORARIO» con el botón de horario deshabilitado y una
  nota que remite a la CLI hasta la 2b; desarrollo en local contra `cita-prueba-pg` y
  despliegue en el NAS después del 08/12, junto con la v0.4.0 del motor; puerto 8424 y
  TLS con el certificado de Tailscale (preguntas 1–3).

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
4. **Datos personales:** el CMS nunca muestra el NIE, el nombre, el móvil ni el correo
   completos (solo enmascarados), no los escribe en logs ni en mensajes de error, y el
   informe de errores de Django queda desactivado. Test que lo comprueba en cada
   pantalla, como el del motor. **Única excepción** (01/12/2026): las capturas PNG de
   los justificantes en la pantalla de la cita, y el PDF que se genera de ellas. Esa
   pantalla lo indica y queda fuera del test; el CMS monta `citas/` en solo lectura.
5. **Rol propio en la base, `cita_cms`,** con los permisos justos (no el superusuario).
6. **Solo por Tailscale:** el CMS escucha únicamente en la IP del tailnet del NAS, como
   ntfy y noVNC.

## Estructura

- **`cms/` en este repo** (no un repo aparte): comparte `src/cita_watcher` y las
  migraciones. Imagen propia `cita/cms` con Django, uvicorn y psycopg (y la librería
  para generar PDF desde PNG); **la imagen del motor no cambia** y sigue con sus dos
  dependencias. La regla de «dependencias mínimas» de CLAUDE.md pasa a decir que es del
  motor.
- **compose:** servicio `cms` junto a `db` y `watcher`, con
  `${CMS_BIND}:${CMS_PUERTO}:8000`; volúmenes `citas` y `logs` en solo lectura.
- **CI:** los tests del CMS en el job `integration` (ya tiene PostgreSQL efímero); la
  imagen `cita/cms` se publica con los mismos tags `v*`.

## Fases

Cada fase se presenta como plan, se aprueba, se implementa y la revisas antes de la
siguiente. Cada pantalla se implementa según su maqueta (`docs/cms-maquetas.md` §6).

### 2a. Base del CMS y búsquedas

- Proyecto Django en `cms/` a partir de la variante de la prueba (sin el admin de altas).
- Plantilla base: barra lateral, cabecera con ruta y chips, versión móvil, `estilo.css`
  de energía + `cita.css`. Componentes comunes (§5 de las maquetas): periodo, filtros
  con recuento, paginación, maestro-detalle.
- Migración `0013_cms.sql` (la 0009 ya era `aviso_problema`): rol `cita_cms` y sus
  permisos (lectura de lo que se muestra; de `titular`, solo `id`, `alias`,
  `nacionalidad` y `creado`; escritura solo en `busqueda` (alta y `activa`) y
  `busqueda_evento`); esquema `cms` suyo para las tablas de Django; vista
  `v_consulta_dia`. Contraseña por `CITA_CMS_PASSWORD`, como `cita_ro`. Cada fase
  siguiente concede sus permisos en su propia migración.
- Pantalla de búsquedas (6.1): listado con trámite, ventana y franja vigente, consultas
  por día, filtros, detalle de consultas de la búsqueda seleccionada; nueva búsqueda
  (6.2); activar y pausar.
- Vistas de agregación (consultas por búsqueda y día local, recuentos por estado).
- Imagen, servicio en compose, healthcheck y CI.

**Hecho en la 2a** (01/12/2026; verificado: compilación y carga de plantillas; tests
escritos, pendientes de lanzar por el usuario):

- `cms/`: Django 5.2 LTS con uvicorn (ASGI), `manage.py preparar` (esquema, tablas de
  Django en `cms`, único usuario de `CMS_USUARIO`/`CMS_PASSWORD`) y `manage.py salud`.
  Cookies `Secure`, `HttpOnly` y `SameSite=Strict`; sesión de 12 h renovada en cada
  petición y que caduca al cerrar el navegador (`CMS_SESION_HORAS`); CSP
  `default-src 'self'`; `LoginRequiredMiddleware`; páginas de error sin detalles.
- Pantallas: búsquedas (§6.1, con el detalle de consultas en `/?busqueda=…` y, en el
  móvil, en `/busquedas/<nombre>/consultas`), nueva búsqueda (§6.2) y activar/pausar
  (varias activas a la vez: el motor limita las sesiones nuevas entre todas,
  `sesion.nueva_min_s`, 0015; hasta esa migración el CMS lo impedía).
  Sin JavaScript. Las secciones de fases posteriores salen atenuadas en la barra lateral.
- Motor: `db.configurar_rol` (y `migrar` da login a `cita_cms`), `perfiles.listar_validos`
  y suelo de 20 s en `datos/parametros` (también al cargar: el NAS tenía 20 el
  01/12/2026).
- Imagen `cita/cms` (`cms/Dockerfile`, `cita_watcher` sin dependencias: sin Playwright),
  servicio `cms` en `deploy/compose.yaml`, tests en el CI y `herramientas/cms.sh` para
  desarrollar en local (base `cita_cms_dev` con datos ficticios).

### 2b. Horarios

- Ventana de cada búsqueda (6.3): ver, establecer, programar e historial
  (`datos/horarios.py`). Intervalo y jitter fuera de la interfaz (ver preguntas).
- Con 2a, el CMS ya sustituye a la CLI para el día a día.

**Hecho en la 2b** (02/12/2026; tests del motor, integración y CMS en verde; pantalla
revisada por el usuario en escritorio y móvil):

- Migración `0016_cms_horarios.sql`: `INSERT`, `DELETE` y `UPDATE (vigencia)` de
  `busqueda_horario` para `cita_cms`. Escritura solo con `datos.horarios` (`establecer`,
  `cancelar_programado`), que ya hace el NOTIFY.
- Pantalla `/busquedas/<nombre>/horario`: ventana vigente, consultas con ella
  (`consulta.horario_id`) y cambio programado (con «Cancelar programado»); la ventana sobre
  las franjas globales: una barra SVG por grupo de días con el mismo reparto, tramos al
  minuto y la hora de cada cambio, más una tabla con días, desde–hasta, franja y cadencia
  (revisada en el móvil el 02/12/2026; sin JavaScript ni estilos en línea);
  formulario de ventana nueva (días, desde, hasta, «Ahora» o «Programar» en hora de
  Madrid); historial. Solo vuelven al formulario los valores válidos.
- Búsquedas: «Definir horario» y «Horario» enlazan a esa pantalla; una búsqueda nueva
  lleva directamente a ella.
- Intervalo y jitter (pregunta 6): legado. Las columnas se quedan; el CMS guarda 5 y 0 y
  en la CLI son opcionales con esos valores.

### 2c. Clientes

- Alta (6.5) con **todos los campos obligatorios y validados**: alias, NIE,
  nacionalidad (de `pais_icp`), nombre, móvil (+34, 6/7, 9 cifras) y correo. Cifrado
  como en la CLI (`CITA_CLAVE_DATOS`, que el CMS también necesitará).
- Listado e histórico de trámites por cliente (6.4).
- Baja con confirmación escribiendo el alias.
- `datos/titulares.py` hoy solo tiene el alta interactiva (por consola): se separa la
  validación y el guardado en una función que puedan usar la CLI y el CMS.
- Lo más delicado de la etapa: formulario sin autocompletado, sin datos en la sesión ni en
  los logs, y el test de datos personales.

**Hecho (03/12/2026; decisiones del usuario ese día):**
- **Acceso a los datos cifrados:** el CMS tiene `CITA_CLAVE_DATOS` y, en `titular`, SELECT de
  las columnas cifradas, INSERT y DELETE (UPDATE llega con la edición, abajo): primera migración de la lista del
  CMS, `db/migrations-cms/0001_clientes.sql`, que da también lectura de `sesion_reserva` y
  `cita_reservada`. Descifra y enmascara dentro de PostgreSQL (`titulares.listar`).
  `preparar` no arranca el CMS sin la clave o si no descifra a los titulares.
- **Fecha del consentimiento** (pregunta 9): columna `titular.consentimiento` (motor,
  `0017`), obligatoria y no futura en cada alta (CLI: vacío = hoy; CMS: hoy por defecto).
  Las altas anteriores quedan sin fecha y el CMS lo indica.
- **Alta en dos pasos sin sesión:** «Revisar» valida (`titulares.validar_alta`, un error por
  campo, el mismo código que la CLI) y enseña el resumen enmascarado; los datos viajan en
  campos ocultos y «Guardar» valida otra vez (`titulares.guardar`). Excepción al test de
  datos personales: solo esas respuestas, con `Cache-Control: no-store`; sus logs sí se
  comprueban.
- **Nacionalidad** con `<datalist>` de `pais_icp` (el desplegable de ICP): autocompleta al
  escribir, sin JavaScript; el servidor valida igual.
- **Listado** (§6.4): alias y NIE enmascarado, nacionalidad, móvil enmascarado, trámites
  («n buscando · m en total»), próxima cita y alta; filtros Todos · Buscando · Con cita ·
  Sin trámites, y por nacionalidad. **Búsqueda por nombre, NIE o alias** (03/12/2026, con
  cientos de clientes el alias no basta): por POST (ni en la URL ni en los logs),
  `titulares.buscar` descifra y compara dentro de PostgreSQL, sin acentos ni mayúsculas, y
  lo buscado no vuelve a la página.
- **Nombre de pila visible** (03/12/2026): listado y ficha enseñan el nombre de pila entero y
  los apellidos en inicial («Zacarías Q*** É***», `SQL_NOMBRE_PARCIAL`); NIE, móvil y correo
  siguen enmascarados. **«Ver datos completos»** en la ficha: POST
  `/clientes/<alias>/datos` con no-store, todo en claro de ese cliente; segunda excepción
  del test de datos personales (con el alta). Los logs siguen sin nombre de pila.
- **Edición de clientes** (03/12/2026, diseño aprobado ese día): `/clientes/<alias>/editar`,
  en dos pasos como el alta, con los campos vacíos (vacío = no cambia) y el valor actual
  enmascarado al lado. Qué se puede cambiar (`titulares.editables`, comprobado otra vez en la
  transacción de `titulares.editar`):
  - con una reserva en marcha (`sesion_reserva` sin cerrar), nada;
  - con búsquedas (activas o en pausa) o cita vigente, el móvil, el correo y la fecha del
    consentimiento;
  - sin nada de eso, también el NIE, el nombre y la nacionalidad (NIE no duplicado; el alias
    no puede revelar el nombre nuevo).

  El alias, nunca. Motor 0018 `titular_evento` (qué campos y cuándo, nunca valores; se
  borra con el titular) y CMS 0002 (UPDATE de esas columnas). La ficha enseña la última
  edición. **Decidido (03/12/2026):** con búsquedas, aunque estén todas en pausa, el NIE, el
  nombre y la nacionalidad no se cambian; para corregirlos, baja y alta del cliente.
- **Alias propuesto: número de expediente** (`c-0001`, `c-0002`…; `titulares.siguiente_alias`),
  editable; en la CLI, alias vacío = el propuesto. El alias sigue sin poder llevar nada del
  cliente (sale en logs y avisos): al cliente se le encuentra por su nombre o su NIE. **Ficha** con «Trámites solicitados» (estado de la búsqueda o de su última
  reserva: RESERVADA, REVISAR, PERDIDA, PARADA) y filtro por estado; «Confirmación» y
  «Anular», en la 2d. **Baja** escribiendo el alias (`titulares.borrar`, sin
  `SELECT … FOR UPDATE`).

### 2d. Citas, actividad y parámetros

**Dividida en tres** (03/12/2026, aprobado por el usuario, que quiere verla en marcha antes
de dar cada parte por buena): 2d-1 citas → 2d-2 parámetros → 2d-3 actividad.

**2d-1 hecha (03/12/2026), tests en verde; pendiente de verla en el NAS con la v0.4.0.** Decisiones del usuario ese día:
- **Anular** («Ya la anulé en ICP: registrarlo», motivo de una lista cerrada y el alias):
  la cita queda ANULADA y `citas.tiene_cita` la ignora; **su búsqueda queda ANULADA, nunca
  activa**: no se puede activar hasta «Pasar a pausada» (luego, activarla a mano) o
  «Borrar». Motivo sin texto libre (podría llevar datos personales).
- **Borrar una búsqueda = archivarla**: desaparece de Búsquedas y de la ficha del cliente,
  no se reactiva, el nombre queda ocupado; consultas, reservas, cita y justificante se
  conservan y se ven en Citas.
- **Reserva PARADA**: botón «Cerrar la reserva» (solo en la base: no toca ICP ni el
  navegador del motor). Una reserva sin cerrar pasado `reserva.max_s` +
  `reserva.espera_persona_s` + `reserva.relevo_max_s` se ve como PARADA «sin cerrar».
- Motor 0019 (anulación y asistencia en `cita_reservada`; `anulada` y `archivada` en
  `busqueda`; eventos `cita_anulada`, `reabierta`, `archivada`); CMS 0003 (UPDATE de esas
  columnas y de `sesion_reserva.cerrada`/`detalle`). Pantallas `/citas` y `/citas/<consulta>`
  con el justificante (PNG de `citas/`, PDF con Pillow en la imagen del CMS; `citas/` en
  solo lectura en el compose). Pendiente tras verlo: agrupar por fecha, trámite o
  provincia (§6.7) y el admin de Django en solo lectura.
- **Listado de Citas por periodo** (sin archivar nada a mano ni migración): «Próximas» (de
  hoy en adelante, más las EN CURSO y las PARADAS sin cerrar), «Últimos 30 días»,
  «Histórico» (más de 30 días y todo lo de búsquedas archivadas) y «Rango» desde–hasta por
  fecha de la cita o del hueco visto, en todo. Los 30 días, constante del CMS
  (`lecturas.RECIENTES_DIAS`). En el HP: `cms.sh ejemplos` (una cita por estado) y
  `CMS_CITAS=<dir> cms.sh arrancar` para ver un justificante.
- **Parámetros (2d-2):** los que no son franjas solo se muestran, con su historial.

**2d-2 hecha (04/12/2026), tests en verde; pendiente de verla en marcha.** Decisiones del usuario ese día:
- `/parametros`: `frecuencia.franjas` y `frecuencia.por_defecto` en un borrador que viaja
  entero en cada envío (sin JavaScript): subir, bajar, quitar y añadir filas no guardan
  nada; «Validar» enseña qué cambia (filas nuevas, quitadas, solo el orden) y la semana
  resultante; «Aplicar» guarda las dos con `parametros.fijar_varios` (una transacción, un
  aviso a `vigilar`, `solo=EDITABLES_CMS` y la vigencia de partida: si la CLI las cambió
  entre medias, 409 y nada se guarda). Esperas en segundos, con los minutos al lado.
- **`intervalo.minimo_s`, solo lectura** (es el freno de 20 s), como el resto: por grupos,
  con valor, desde cuándo y enlace al historial (`/parametros/<nombre>`).
- «Consultas a ICP por hora» por franja (corregido el 04/12/2026 a petición del usuario): cada
  ciclo es duración de la consulta + espera (la espera cuenta desde el `fin` de la anterior),
  con la mediana de `fin − inicio` de los últimos 7 días (sin PREVIA_FALLIDA). Por búsqueda
  y, si hay más de una, con las búsquedas activas de verdad (sin selector), recortado por el
  turno único de `vigilar`: una consulta cada max(`intervalo.minimo_s`, duración). Es un
  máximo: navegadores nuevos (`sesion.nueva_min_s`), errores y breaker lo bajan.
- Motor 0020: `parametro.origen` (`cli`/`cms`; NULL en lo anterior), que enseña el
  historial. CMS 0004: INSERT de una versión y UPDATE de `vigencia`; nunca del valor ni
  DELETE.

**2d-3 (actividad del sistema), plan aprobado el 04/12/2026**, en dos entregas que el
usuario ve en marcha antes de seguir. Decisiones del usuario: los logs del CMS no
interesan por ahora (el visor solo enseña los del motor); retención de logs, 30 días.

- **2d-3a, Resumen (hecha el 07/12/2026, tests en verde).** Motor 0021: tabla
  `aviso` con cada intento de aviso por ntfy (canal, prioridad, título, entregado y tipo de
  error; nunca el cuerpo; con datos personales, título «(retenido)»). `avisos.enviar` con
  `registrar` opcional; `vigilar` y `probar` registran (`avisos.con_registro`), en un
  savepoint y sin parar nada si falla. `aviso-prueba` no toca la base: no registra. CMS
  0005: SELECT de `aviso`. Pantalla `/actividad`: indicadores (breaker, aperturas y minutos
  bloqueados en 7 días, pide atención, salida), breaker de 7 días en barras de 24 h y
  eventos unificados (breaker, búsquedas, parámetros, salida, problemas, avisos ntfy) con
  filtro por tipo y por origen (motor, CLI, CMS), periodo y paginación. «Pide atención»
  (también el contador de la barra lateral) suma los avisos no entregados en 24 h. Los
  eventos de clientes no salen aquí (ya están en su ficha).
- **2d-3b, Logs (hecha el 08/12/2026, tests en verde).** Motor (`logs.py`): con
  `CITA_LOGS_DIR`, además de stderr, JSON por líneas en un fichero por día de Madrid
  (`AAAA-MM-DD.jsonl`; `t` en UTC, `nivel`, `componente` = logger sin `cita_watcher.`,
  `orden`, `busqueda` por contextvar en `vigilar` y `probar`, `mensaje` y `traza`), un
  único `write` con O_APPEND por línea; un fallo al escribir no para nada. Motor 0022:
  `logs.retencion_dias` = 30; `vigilar` borra lo más viejo al arrancar, al releer
  parámetros y al cambiar de día. Compose: `./logs:/logs` (CMS en solo lectura). CMS:
  `/actividad/logs` con el día, nivel mínimo, componente, búsqueda y texto (GET, sin
  JavaScript; un texto que parece NIE, DNI, móvil o correo no se busca ni vuelve a la
  página), lo más reciente arriba y paginado; en directo por SSE (`logs.js`, pausa con
  «N nuevas»; id = posición en el fichero, `Last-Event-ID` al reconectar; conexiones de
  5 min); descarga de lo filtrado (última hora, el día o 7 días) en `.log` o `.jsonl.gz`.
  Sin rango libre en la descarga (los 7 días cubren el caso). En local:
  `herramientas/cms.sh ejemplos` y `cms.sh linea`.

- Citas e intentos de reserva (6.7) y pantalla de la cita (6.8): justificantes en PNG,
  PDF bajo demanda, anulación registrada a mano, asistencia marcada a mano.
  Migración: campos de anulación y asistencia en `cita_reservada`.
  **Requisito del motor** (01/12/2026): `citas.tiene_cita` debe ignorar las citas
  anuladas; si no, un cliente que anula no vuelve a tener reserva automática.
- Estados de reserva: EN CURSO y PARADA comparten `resultado` NULL y `cerrada` NULL (la
  parada deja la sesión para la persona); las distingue `detalle` (ver
  `docs/cms-maquetas.md` §3). Decidir cómo se ve una fila que se queda «en curso» porque
  el motor se cayó.
- `parametros.fijar` cambia un parámetro cada vez: «Validar y aplicar» necesita una
  función que fije varios en una sola transacción, validando el conjunto.
- Actividad del sistema (6.10): resumen (breaker y eventos) y visor de logs en directo
  (SSE) con descarga. Cambios en el motor: logs JSON por líneas en el volumen `logs/`
  con rotación y retención por parámetro; tabla `aviso` para los avisos de ntfy.
- Parámetros (6.9): franjas de frecuencia, por defecto e intervalo mínimo; cambios en
  borrador aplicados con `datos/parametros.fijar` (que valida el conjunto y avisa a
  `vigilar`); historial de versiones.
- Admin de Django en solo lectura para lo que no tenga pantalla propia.

### 2e. Catálogo de trámites en la base

Decisiones del usuario (08/12/2026):

- **Alias por trámite, para todas las provincias**; el texto se toma de cada provincia (el
  mismo código cambia de texto: 13 de 74 en el catálogo del 24–29/11). Un alias agrupa
  uno o varios códigos por orden de preferencia: en cada provincia se usa el primero que
  tenga.
- **Primera fase: cinco trámites** (grupo de policía): huellas (4010; también las de la
  regularización, que es el mismo trámite), recogida de TIE (4036), asignación de NIE
  (4031, 4096, 4079, 4130) y certificado UE (4038, 22, 4096), separados, y autorización
  de regreso (20). Renovaciones y el resto de oficinas de extranjería, para otra fase.
- Formato de importación: el de `tramites.json`. El crawler escribe **solo en la base**.
- Madrid (`/icpplustiem`) y Barcelona (`/icpplustieb`) entran en la lista cerrada, sin
  vigilarse hasta un reconocimiento y un `probar` del usuario.
- Hay que capturar el HTML ofuscado de los trámites nuevos hasta `acEntrada` (sin datos
  personales): el formulario cambia según el trámite.

Entregas:

- **2e-1, base e importación (hecha el 08/12/2026, tests en verde).** Motor 0023:
  `provincia` (aplicación, `objetivo`, captura y último fallo del crawler),
  `provincia_tramite` (código, grupo y texto en esa provincia; nunca se borra: `ausente`),
  `tramite` y `tramite_codigo` (los cinco de arriba, sembrados) y `catalogo_rechazo`.
  `datos/catalogo.py`: importar con vista previa (nuevo, cambiado, sin cambios, ausente;
  una captura más antigua que la de la base se salta), exportar, `resolver(alias,
  provincia)`, alta y códigos de un trámite (validados contra el catálogo y su grupo).
  CLI: `catalogo importar|exportar|provincias|objetivo` y `tramite listar|ver|alta|codigos`.
  El crawler y `herramientas/catalogo.sh` leen y escriben en la base (la primera vez,
  `arrancar` importa la semilla de git; `exportar` la refresca para llevarla al NAS).
  `provincias.toml`, `fallidas.json` y `rechazo.json` dejan de usarse.
- **2e-2, reconocimiento (hecha el 08/12/2026, tests en verde; sin verificar contra ICP real).** Sin migración.
  - Lista cerrada (`icp/urls.py`): `PREFIJOS_ADMITIDOS` = `/icpplus/`, `/icpplustiem/`
    (Madrid) y `/icpplustieb/` (Barcelona); `/icpco/` y `/icpplustie/` siguen fuera.
    `PREFIJOS_VIGILANCIA` = solo `/icpplus/`: es lo que usa el flujo por defecto (vigilar,
    probar), así que una provincia de otra aplicación para en index.html
    («provincia de una aplicación sin verificar») sin cargar su citar. El crawler pasa
    `prefijos=PREFIJOS_ADMITIDOS`. Cambio sobre el plan aprobado: la marca de verificada
    va en el código y no en una columna `provincia.verificada` (0024), para que la base
    no decida nunca qué se visita; tras verificar Madrid con `probar`, se añade
    `/icpplustiem/` a `PREFIJOS_VIGILANCIA` en un commit.
  - Tandas (`--todas` y crawl sin `--provincia`): solo provincias de aplicaciones
    verificadas (`catalogo.pendientes`); Madrid y Barcelona, a mano con `--provincia`.
    `catalogo provincias` muestra el acceso: vigilancia, reconocimiento o no.
  - Reconocimiento: `herramientas/catalogo_tramites.py --reconocer PROVINCIA --tramite
    ALIAS`. Resuelve el alias con el catálogo de la base, recorre hasta acEntrada
    (`flujo`, `hasta="acEntrada"` sin datos: carga el formulario y no escribe ni envía
    nada), guarda el HTML ofuscado en `capturas-prueba/reconocimiento/` (fuera de git
    hasta revisarlo) e imprime los campos de acEntrada. En local:
    `herramientas/catalogo.sh provincia NOMBRE` (captura de un citar) y
    `herramientas/catalogo.sh reconocer PROVINCIA ALIAS`.
  - Orden de las pruebas reales (el usuario, una sesión cada vez, con el NAS parado):
    los cinco trámites en Burgos; `--provincia Madrid` (captura de su citar) y huellas en
    Madrid; el resto en Madrid; Barcelona.
  - **Reconocimiento en Burgos (08/12/2026, ICP real): los cinco llegan a acEntrada.**
    acInfo tiene dos variantes:
    - con Cl@ve: huellas, certificado UE y regreso;
    - sin Cl@ve: recogida de TIE y asignación de NIE, solo input#btnEntrar «Entrar».

    El clasificador las acepta por el título (fixture 03b-acInfo-sin-clave.html).
    Formulario de acEntrada por trámite:

    | Trámite | Documento | Nacionalidad | Otros campos |
    |---|---|---|---|
    | huellas | NIE | sí | — |
    | recogida-tie | NIE | no | — |
    | asignacion-nie | NIE, DNI o pasaporte | sí | año de nacimiento |
    | certificado-ue | NIE, DNI o pasaporte | no | — |
    | regreso | NIE o pasaporte | no | año de nacimiento, fecha de caducidad de la tarjeta |

    El flujo de hoy solo rellena el de huellas (NIE, nombre y nacionalidad obligatoria): en
    los otros cuatro para en acEntrada sin escribir nada. Campos por trámite y datos
    nuevos del titular (año de nacimiento, caducidad de la tarjeta).
  - **Madrid (10/12/2026, plan aprobado por el usuario).** Captura del citar de Madrid
    (16 trámites) y Barcelona (23) con `catalogo.sh provincia`; los cinco trámites están
    en las dos con los mismos códigos y textos que en Burgos. Reconocimiento de huellas en
    Madrid (ICP real): index, citar, acInfo y acEntrada con las mismas páginas,
    formularios, campos y scripts que en Burgos; cambian el texto de la provincia, las
    oficinas (47, «Cualquier oficina» por defecto) y el `;jsessionid` en las rutas (el
    cliente ya lo quita). `/icpplustiem/` pasa a `PREFIJOS_VIGILANCIA`; fixture
    `02b-citar-madrid.html` (sin `;jsessionid`) y perfil `madrid-huella-tie`. **`probar`
    del usuario en el HP (11/12/2026, búsqueda pausada `madrid-huella`, consulta 135):**
    SIN_CITA en acCitar; acValidarEntrada con la estructura de la 05 de Burgos y acCitar,
    la variante «Información» (06b); solo cambian el prefijo y los tokens. **Sin
    verificar:** HAY_CITA y las páginas de la reserva en `/icpplustiem/`. Después, versión
    para el NAS (reinicia `vigilar`).
  - **Barcelona (10/12/2026, mismo día y mismo cambio, decisión del usuario).**
    Reconocimiento de huellas: las cuatro páginas iguales que las de Madrid (títulos,
    formularios, campos y scripts); 29 oficinas. `/icpplustieb/` también en
    `PREFIJOS_VIGILANCIA` (que queda igual a `PREFIJOS_ADMITIDOS`); fixture
    `02c-citar-barcelona.html` y perfil `barcelona-huella-tie`. `probar` del usuario
    (11/12/2026, `barcelona-huella`, consulta 136): SIN_CITA en acCitar, mismas páginas
    que Madrid (05 y 06b). Sin verificar, como Madrid, HAY_CITA y la reserva. Una sola
    versión para las dos.
  - **Los otros cuatro trámites en Madrid y Barcelona (14/12/2026, v0.4.6).** Ocho perfiles
    TOML (`madrid-` y `barcelona-` × `recogida-tie`, `asignacion-nie`, `certificado-ue`,
    `regreso`), con los códigos de Burgos y el texto del citar real de cada provincia (02b,
    02c): en Madrid «POLICIA-ASIGNACIÓN DE N.I.E.», y en las dos el regreso sin «POLICIA-».
    `catalogo.sh reconocer` del usuario (ICP real) en los ocho, hasta acEntrada: los mismos
    formularios que en Burgos salvo dos diferencias. La asignación de NIE no ofrece N.I.E.
    (D.N.I. marcado o pasaporte; sin efecto, se pide con pasaporte), y el **regreso de
    Barcelona** no pide año de nacimiento ni caducidad (documento y nombre, la forma de la
    04c): `campos = ["nie", "nombre"]`. Un `challenge_f5` del crawler en Madrid (12:40 UTC)
    por lanzar los reconocimientos seguidos: entre uno y otro, al menos `sesion.nueva_min_s`.
    Sin migraciones: los perfiles van en las dos imágenes. **Sin verificar** de acEntrada en
    adelante (acValidarEntrada, acCitar, HAY_CITA y reserva) en los ocho.
  - Orden decidido por el usuario (08/12/2026): recogida de TIE, certificado UE solo con
    NIE, y después asignación de NIE y regreso con los datos nuevos. Imagen y NAS, al final
    (v0.4.0).
  - **Paso 1, recogida de TIE (hecho el 08/12/2026, tests en verde; contra ICP real, verificado solo hasta acEntrada).** El flujo
    rellena la nacionalidad solo si el perfil la lleva en `campos`; si perfil y página no
    coinciden, para en acEntrada sin escribir nada. Perfil `burgos-recogida-tie` (4036, NIE
    y nombre). Fixture 04b-acEntrada-sin-nacionalidad.html. De acEntrada en adelante NO
    VERIFICADO contra ICP real (hace falta un titular que recoja su TIE, con `probar`).
  - **Paso 2, certificado UE solo con NIE (hecho el 08/12/2026, tests en verde; contra ICP real, verificado solo hasta acEntrada).**
    acEntrada ofrece N.I.E. (marcado por defecto), D.N.I. o pasaporte, sin nacionalidad; el
    flujo ya marca N.I.E. Las dos filas de más bajan «Enviar» bajo la barra de cookies (fallo
    en los tests): el flujo pulsa «Acepto» antes de «Enviar» en acEntrada, con la función de
    la reserva pasada a `icp/cookies.py` (verificada en la reserva; NO VERIFICADO en
    vigilancia). Perfil `burgos-certificado-ue` (4038,
    NIE y nombre). Fixture 04c-acEntrada-nie-dni-pasaporte.html. DNI y pasaporte no se
    usan. De acEntrada en adelante NO VERIFICADO contra ICP real.
  - **Paso 3, asignación de NIE y regreso** (plan aprobado el 08/12/2026), en dos partes.
    acEntrada real en Burgos: asignación de NIE pide documento (NIE, D.N.I. marcado por
    defecto, o pasaporte), nombre, nacionalidad y año de nacimiento; regreso, documento
    (N.I.E. marcado o pasaporte), nombre, año de nacimiento y caducidad de la tarjeta
    (`dd/mm/aaaa`; ICP no la marca obligatoria, se pide siempre). Decisiones del usuario:
    asignación de NIE con **pasaporte** (quien la pide aún no tiene NIE; DNI no); año y
    caducidad **cifrados**, opcionales en el titular y pedidos solo por el trámite.
    - **3a, datos del titular (hecho el 08/12/2026, tests en verde; no toca ICP).**
      Motor 0024: `titular.tipo_documento` (`nie` por defecto | `pasaporte`; el número
      sigue en `nie_cif`), `anno_nacimiento_cif` y `caducidad_tarjeta_cif`; `titular_evento`
      admite los campos nuevos. CMS 0006: permisos de `cita_cms` sobre esas columnas.
      `datos/titulares.py`: pasaporte de 5 a 9 letras o cifras, año 1900–actual, caducidad
      `dd/mm/aaaa` o `AAAA-MM-DD`; duplicados por tipo y número; año y caducidad editables
      siempre (un cliente con búsquedas puede necesitarlos para otro trámite), el tipo de
      documento solo sin búsquedas y con su número. `titulares.faltan_para`: al dar de alta
      una búsqueda (CLI y CMS) y antes de abrir sesión (`recorrido.datos_entrada`), el
      titular tiene que tener el tipo de documento del perfil y los datos que pida; si no,
      error sin tocar ICP. CLI (`titular alta`) y CMS (alta, ficha, edición) con los campos
      nuevos; el año y la caducidad no se enseñan enmascarados (solo «guardado»), sí en
      «Ver datos completos».
    - **3b, flujo y perfiles (hecho el 08/12/2026, tests en verde).** `perfiles.py`:
      `documento` nie|pasaporte; `campos` admite `anno_nacimiento` y `caducidad_tarjeta`
      («nie» sigue siendo el número del documento). Flujo, en acEntrada: marca la opción
      del documento del perfil (N.I.E. o PASAPORTE; comprueba que quedó marcada), escribe
      el año (txtAnnoCitado) y la caducidad (txtFecha, dd/mm/aaaa) si el perfil los pide;
      si perfil y página no coinciden o el titular no tiene el dato, para sin escribir.
      Ofuscador: vacía txtAnnoCitado y txtFecha y sustituye el año suelto (no dentro de una
      fecha) y la caducidad. Perfiles `burgos-asignacion-nie` (4031, pasaporte, nombre,
      nacionalidad y año) y `burgos-regreso` (20, NIE, nombre, año y caducidad); fixtures
      04d y 04e. NO VERIFICADO contra ICP real: de acEntrada en adelante y lo que hace el
      JS externo de ICP al marcar «Pasaporte» (`invisibleNieYDniYColegiado`).
- **2e-3, CMS (hecha el 09/12/2026, tests en verde el 10/12/2026).** Plan
  aprobado el 09/12/2026 con cuatro decisiones del usuario: la maqueta §6.6 se adapta al
  modelo de la 2e (alias por trámite que agrupa códigos; importación con el formato de
  `tramites.json`); el objetivo del crawler se cambia también desde el CMS; el CMS compara
  cada perfil TOML con el catálogo; y «Consultas (todas)» queda «pendiente», sin fase.
  Sin cambios en el motor ni en ICP: se despliega con `./actualizar cms`, sin reiniciar
  `vigilar`.
  - CMS 0007: lectura del catálogo; importar (INSERT y UPDATE por columna en `provincia` y
    `provincia_tramite`, nunca DELETE); alta de trámites e INSERT/DELETE en
    `tramite_codigo` (cambiar los códigos los reescribe); UPDATE de `provincia.objetivo`.
    Nunca renombrar ni borrar trámites ni escribir en `catalogo_rechazo`.
  - Pantallas (sección «Trámites»): `/tramites` (trámites con códigos, provincias con
    captura que lo tienen y búsquedas sin borrar cuyo perfil usa alguno de sus códigos;
    debajo, la **coherencia de los perfiles**: el código y el texto de cada perfil frente a
    la última captura de su provincia: coincide, texto distinto, otro grupo, ya no
    aparece, no está, provincia sin captura o fuera del catálogo); `/tramites/<alias>`
    (cobertura por provincia, primero las que no lo tienen, y cambio de códigos);
    `/tramites/nuevo` (alias, nombre, grupo y códigos; «nuevo» e «importar» reservados);
    `/tramites/importar` (sube `tramites.json`, hasta 2 MB; vista previa con nuevos,
    cambiados, ausentes y provincias saltadas; «Aplicar» guarda el mismo contenido: su
    huella queda en la sesión y, si no coincide, 409 sin escribir); `/provincias`
    (filtros: capturadas, pendientes, con fallo, no admitidas; último rechazo del WAF) y
    `/provincias/<nombre>` (desplegable con filtro por grupo y qué trámite usa cada código;
    botón para que el crawler la recorra o no).
  - Escrituras con `datos.catalogo` (`importar`, `alta_tramite`, `fijar_codigos`,
    `fijar_objetivo`). Los enlaces de filtro solo llevan su propio parámetro (nada
    desconocido de la URL vuelve a la página).

### 2f. Perfiles en la base

Plan aprobado por el usuario el 14/12/2026 con tres decisiones: (1) un perfil nuevo nace
«sin_reconocer» y no se activa hasta pasar `catalogo.sh reconocer`; (2) el motor no vuelve a
los TOML si falta la base; (3) un perfil se puede editar con búsquedas activas: versión
nueva, que la búsqueda toma en su siguiente sesión. Dos pasos: 2f-1 (motor) y 2f-2 (CMS).

**2f-1, hecha el 14/12/2026 (tests en verde el 14/12/2026):**

- Motor 0025: `perfil` (id) y `perfil_version` (vigencia con EXCLUDE, provincia, grupo,
  oficina 99, trámite, documento, campos y `verificacion`: sin_reconocer, acentrada o
  accitar; CHECK con las reglas de `perfiles.validar`). La propia migración siembra los 16
  TOML (las cuatro huellas en accitar, el resto en acentrada): `./actualizar` no necesita
  ninguna orden más (cambio sobre el plan del 11/12, que preveía `perfil sembrar`).
  Clave foránea `busqueda.perfil → perfil` (las búsquedas con un perfil que ya no estuviera
  en `perfiles/` dejarían un perfil sin versión, inutilizable). `consulta.perfil_version_id`.
- CMS 0008: solo lectura de las dos tablas.
- `perfiles.py`: modelo, reglas, `cargar_toml` (directorio obligatorio), `leer_toml` y
  `diferencias_acentrada` (formulario de acEntrada frente al perfil: campos exactos y
  documento ofrecido). `datos/perfiles.py`: `cargar`, `listar`, `sin_version`, `historial`,
  `guardar` (alta o versión nueva, siempre sin_reconocer; mismo contenido: sin cambios),
  `subir_verificacion` (nunca baja) y `fijar_verificacion` (a mano). Cada cambio, NOTIFY.
- `recorrido`: la versión vigente al abrir sesión; `vigilar` no usa una sin_reconocer
  (`probar` sí, para verificarla); la versión va en cada consulta; SIN_CITA o HAY_CITA la
  suben a accitar. `busquedas.activar`: no sin versión vigente ni sin_reconocer.
- CLI: `perfil listar [--provincia]`, `perfil ver ID`, `perfil importar FICHERO.toml` y
  `perfil verificacion ID NIVEL`.
- `catalogo.sh reconocer`: compara acEntrada con los perfiles de esa provincia y ese código
  y sube a acentrada los que coinciden (los que no, se enseñan y no cambian). Exige además
  `sesion.nueva_min_s` entre navegadores nuevos, como `probar` (el challenge del 14/12).
- CMS: «Nueva búsqueda» y la coherencia del catálogo leen la base; la imagen del CMS ya
  no lleva los TOML. **Verificado contra ICP real el 14/12/2026:** `probar` de
  burgos-huella-2 con el perfil leído de la base (consulta 137, SIN_CITA en acCitar, versión 9
  de burgos-huella-tie en `consulta.perfil_version_id`). Publicada en la v0.4.7.

**2f-2 (CMS), hecha el 14/12/2026, tests en verde (integración 244, CMS 182) y revisada en local; v0.4.8.** Plan aprobado el
14/12/2026 con tres decisiones: plantilla en `tramite`, ids `<provincia>-<alias>` y el
reconocimiento desde el NAS aparte (2f-3).

- Motor 0026: `tramite.documento` y `tramite.campos`, la **plantilla** de cada trámite (lo
  que el catálogo no sabe: documento y campos de acEntrada), sembrada con lo de Burgos; un
  trámite nuevo empieza con NIE, nie y nombre. Mismos CHECK que `perfil_version`.
- `datos/catalogo.py`: `plantilla`, `fijar_plantilla` y `validar_documento_campos` (campos
  en el orden de siempre, `ORDEN_CAMPOS`). `datos/perfiles.py`: `id_para` («Ávila» +
  huellas → `avila-huellas`; los 16 de antes conservan su id), `candidatos` y `candidato`
  (por provincia con captura: se puede crear, ya tiene perfil, no tiene el trámite, no se
  puede vigilar o el id ya es de otro perfil), `desde_catalogo`, `alta_lote` (todo o
  nada), `editar` (documento, campos y, si se pide, el texto de hoy en el catálogo) y
  `busquedas_de`. `guardar` admite `solo_alta` y bloquea con un advisory lock en lugar de
  `FOR UPDATE` (el CMS no tiene UPDATE en `perfil`).
- CMS 0009: INSERT en `perfil` (id) y `perfil_version` (sin `verificacion` ni
  `verificado`), UPDATE solo de `perfil_version.vigencia` y de la plantilla de `tramite`.
- Pantallas: «Catálogo y perfiles» (`/perfiles`) deja de estar atenuada. Sin provincia,
  resumen por provincia (perfiles por nivel de verificación y búsquedas); con el
  desplegable, sus perfiles (trámite, código y texto, documento y campos, verificación,
  coherencia con el catálogo y búsquedas) y los trámites que aún no tienen perfil allí.
  `/perfiles/nuevo` enseña lo que saldría y «Crear» lo guarda; `/perfiles/<id>`: ficha,
  versiones y edición (aviso si hay búsquedas activas: dejarán de consultar hasta
  reconocer la versión nueva) y el comando para reconocerlo (en la 2f-3, el botón). En `/tramites/<alias>`, la
  plantilla y «Perfiles por provincia» con casillas, vista previa y alta en lote.
  «Nueva búsqueda»: provincia en un desplegable y sus trámites (sin JS: «Ver sus
  trámites» es un POST con `paso=provincia` que no crea nada); los sin reconocer, marcados.
- Sin cambios en el recorrido de ICP.

**2f-3 (reconocer desde el NAS), hecha el 15/12/2026, tests en verde (unitarios, integración y CMS 191), v0.4.9; pendiente de la prueba
real.** Plan aprobado el 15/12/2026 con tres decisiones: el reconocimiento pasa por delante
de la siguiente consulta (como mucho uno cada 10 minutos y nunca con un relevo del CAPTCHA
en curso), solo se piden perfiles «sin_reconocer» y por ntfy solo se avisa de «no coincide»
y de los fallos.

- Motor 0027: tabla `reconocimiento` (petición pegada a la versión del perfil: pendiente →
  en curso → coincide, no coincide o fallo; o cancelado), como mucho una abierta por perfil
  (índice único parcial); `icp_recorrido.origen` admite `reconocer` (cuenta para el suelo y
  para las sesiones nuevas). Legible para `cita_ro`.
- `datos/reconocimientos.py`: `pedir` (perfil sin reconocer de una provincia vigilable, con
  NOTIFY), `pedir_provincia` y `por_pedir`, `cancelar` (solo la pendiente), y para el motor
  `siguiente`, `empezar`, `terminar` y `abandonar`. `datos.perfiles.guardar`: una versión
  nueva cancela la petición pendiente de la anterior.
- `reconocer.py` (motor): comprueba la versión y el nivel (si no cuadran, cancelada), la
  salida (si falla, fallo sin tocar ICP), pide turno con `sesion_nueva=True` (si no toca,
  sigue pendiente), abre un navegador con el perfil de verdad y sin titular, recorre hasta
  acEntrada sin escribir ni enviar nada, lo cierra, guarda el HTML ofuscado en
  `capturas/reconocimiento/AAAA/MM/DD/HHMMSS-<perfil>/` y compara el formulario
  (`diferencias_acentrada`): si coincide, «acentrada»; si no, guarda las diferencias y
  avisa. WAF_RECHAZO abre el breaker y el problema `waf` de siempre (un aviso, deduplicado);
  CAPTCHA, DESCONOCIDO o un error del navegador, la pausa corta. Sin reintentos.
- `vigilar`: al arrancar, la petición que quedó en curso pasa a fallo («se reinició»). En
  cada vuelta, con el breaker cerrado y ninguna sesión en manos de la persona, atiende la
  pendiente más antigua en cuanto lo permiten el suelo y `sesion.nueva_min_s`; mientras
  espera, solo consultan las búsquedas con su sesión abierta (el siguiente navegador nuevo
  es del reconocimiento).
- CLI: `perfil reconocer ID`, `perfil reconocer --provincia X`, `perfil cancelar ID` y
  `perfil reconocimientos [ID]`.
- CMS 0010: SELECT de `reconocimiento`, INSERT (perfil, versión, origen) y UPDATE de
  `estado`, `terminado` y `mensaje` (cancelar). Ficha del perfil: sección «Reconocimiento»
  con «Reconocer», «Cancelar el reconocimiento en cola» y las últimas peticiones con su
  resultado y diferencias (el comando del HP ya no sale). `/perfiles?provincia=X`: etiqueta
  «en cola» o «en curso» y «Reconocer los N sin reconocer».
- `catalogo.sh reconocer` sigue en el HP para pruebas locales (con el NAS parado).
- **Sin verificar contra ICP real:** la primera prueba la hace el usuario en el NAS (un
  perfil sin reconocer, «Reconocer» y los logs de `vigilar` hasta «coincide»).

Plan original (01/12/2026):

- Migración nueva: perfiles con versión (como los horarios: se cierra el vigente y se abre
  el nuevo).
- **Cambio en el motor:** `cita_watcher.perfiles` lee de la base; los TOML de `perfiles/`
  quedan como semilla y para los tests. Es el único cambio de esta etapa que toca el
  recorrido de ICP: lo **no verificado contra ICP real** se marca como tal y se prueba con
  `probar` antes de activarlo.
- Editor en el CMS: provincia y trámite (por alias) elegidos del catálogo; oficina y
  campos, validados con las mismas reglas que hoy (`perfiles.validar`).

### 2g. Relevo del CAPTCHA en el CMS

- El motor avisa con `NOTIFY cita_relevo` (sin datos personales) al marcar un hueco y
  esperar a la persona, además del aviso por ntfy.
- Página del CMS que se actualiza sola por SSE (6.11), con el hueco, la cuenta atrás de
  los 5 minutos y el acceso a noVNC (sustituye a `captcha.html`).
- El watcher sigue sin escribir nunca el CAPTCHA.

## Fuera de esta etapa

- Varios usuarios o roles.
- Acceso desde fuera del tailnet.
- Una app móvil (el CMS se usará también desde el móvil, así que las pantallas deben
  funcionar en pantalla pequeña).
- Funcionalidad de Grafana más allá del enlace.
- Anulación de citas por noVNC (requiere tocar la lista cerrada del motor; se registra
  a mano mientras tanto).

## Decisiones pendientes

- **Acoplamiento esquema–imagen del motor** (01/12/2026). `vigilar`, `salud` y el CMS
  exigen que el esquema sea exactamente el de su imagen (`comprobar_migraciones`). Cada
  migración del CMS (0013 y las de cada fase) obliga, por tanto, a publicar y desplegar
  una versión nueva del motor, que reinicia `vigilar`. Opciones: aceptarlo y desplegar
  juntos (lo que se hace en la 2a, v0.4.0); que el motor admita migraciones posteriores
  marcadas como «solo CMS»; o separar el esquema del CMS. **Decidido el 02/12/2026:** dos
  listas de migraciones (`db/migrations` del motor, `db/migrations-cms` del CMS, con su
  tabla `schema_migrations_cms`); el motor solo mira la suya y el CMS exige las dos.
  `./actualizar cms` despliega el CMS sin reiniciar `vigilar`; el motor, siempre con
  versión fija. Las 0013–0016 se quedan en la del motor; desde la 2c, las del CMS van a
  la suya. Todo en la v0.4.0.
- **Límite global de sesiones nuevas frente a F5** (pregunta 5): hecho el 02/12/2026
  (migración 0015, `sesion.nueva_min_s` = 600 s entre navegadores nuevos de cualquier
  búsqueda o de `probar`). El CMS ya deja activar varias búsquedas.

## Preguntas abiertas (para aprobar el plan)

1. **Orden con el paso 1e** (despliegue del motor en el NAS). **Decidido (01/12/2026):**
   desarrollo en local contra `cita-prueba-pg`; despliegue en el NAS después del 08/12
   (criterio 2 del 1e), junto con la v0.4.0 del motor.
2. **Puerto en el NAS:** 8424 (decidido el 01/12/2026; 8422 es ntfy y 8423 noVNC). **Comprobado libre
   el 29/11/2026** (también 8422 y 8423; 5435 es la base de la v0.1.0).
3. **TLS:** https con el certificado de Tailscale, como ntfy y noVNC (decidido el
   01/12/2026): cookies marcadas como seguras. Sin certificado, el CMS no arranca.
4. **Intervalo mínimo global.** Resuelta el 01/12/2026. Los «5 minutos fijos» de
   `docs/contexto.md` y `etapa-1-monitor.md` estaban desfasados desde el 24/11 (CLAUDE.md
   ya hablaba de `intervalo.minimo_s`). El suelo se aplica a cada consulta, incluidas
   las repeticiones dentro de una sesión, que F5 tolera; lo que F5 limita son las
   sesiones nuevas por IP. Decisión: `intervalo.minimo_s` sigue como freno contra
   ráfagas, con un mínimo duro de 20 s validado en `datos/parametros` (CLI y CMS); el
   ritmo frente a F5 va en la pregunta 5.
5. **Ritmo con varias búsquedas.** La frecuencia de cada franja se mide por búsqueda;
   ICP recibe la suma (con 3 búsquedas en caliente, 22–36 sesiones/h). Decidir si el
   ritmo se reparte entre búsquedas, si hay un límite global de sesiones nuevas por hora
   o una frecuencia por búsqueda. La pantalla de Parámetros ya muestra el cálculo.
   **Decidido el 02/12/2026:** mínimo global entre sesiones nuevas (`sesion.nueva_min_s`,
   0015); las consultas dentro de una sesión abierta solo tienen el suelo de 20 s.
6. **`intervalo_min` y `jitter_min` de `busqueda_horario`** ya no se usan: quitarlos en
   una migración o dejarlos como legado (y que la CLI deje de pedirlos). **Decidido el
   02/12/2026:** legado; las columnas se quedan, el CMS no los pide y en la CLI son
   opcionales (5 y 0).
7. **Código de trámite:** ¿único en todo ICP o depende de provincia/aplicación? Decide
   si el alias va por código y el texto por provincia + código.
8. **Verificación real de móvil y correo** (código por SMS o correo): hoy solo se valida
   el formato; verificar exige un servicio externo.
9. **Consentimiento del cliente:** con clientes terceros, registrar en el alta la fecha
   del consentimiento para el tratamiento de sus datos. **Decidido el 03/12/2026:** sí,
   obligatoria en cada alta (`titular.consentimiento`, 0017).
