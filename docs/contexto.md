# Contexto

## Objetivo

Saber cuándo hay citas libres en ICP para una búsqueda concreta (provincia, oficina,
trámite y titular), **reservarla al instante** (primer hueco ofrecido) y avisar; si la
reserva no puede completarse sola, dejar la sesión para que una persona la termine.
Registrar cada consulta para aprender en qué franjas aparecen citas y focalizar el
esfuerzo en ellas.

Primera búsqueda: provincia **Burgos**, oficina **Cualquier oficina**, trámite
**POLICÍA-TOMA DE HUELLAS (EXPEDICIÓN DE TARJETA) INICIAL, RENOVACIÓN, DUPLICADO Y LEY
14/2013** (desplegable «TRÁMITES POLICÍA NACIONAL»).

## Decisiones tomadas

| Decisión | Motivo |
|---|---|
| ~~La reserva la hace siempre una persona (noVNC)~~ **Sustituida el 25/11/2026** | — |
| **Reserva automática ante `HAY_CITA`** (decisión del usuario, 25/11/2026): primer hueco, una cita por titular, justificante en `citas/` | Las citas duran minutos y salen de madrugada (24–25/11: 5 de 142 consultas, todas entre 23:59 y 00:30): una persona no llega. El usuario asume el riesgo (WAF, cita no deseada). Interruptor `reserva.automatica` en `parametro`. Si una página no cuadra, se para y la sesión queda para la persona. |
| Solo la vía anónima (NIE + nombre + nacionalidad) | Sin Cl@ve ni certificado: la clave del certificado no se deja en un contenedor desatendido. |
| ~~Navegador real (Firefox headful sobre Xvfb), sin ocultar la automatización~~ **Sustituida el 24/11/2026** | — |
| **Firefox parcheado (`invisible_playwright`) headful sobre Xvfb** (decisión del usuario, paso 1b, 24/11/2026) | El motor de Firefox va parcheado para que la automatización no se note (p. ej. `navigator.webdriver`); el challenge JS de F5 se ejecuta como en un navegador normal. Perfil nuevo por sesión con el intermedio de RapidSSL; sin opciones de lanzamiento ni scripts de inicio propios (las reglas estáticas de `tests/test_reglas_icp.py` siguen vigentes para nuestro código). Si aun así aparecen rechazos del WAF, se baja el ritmo (parámetros `frecuencia.*`, breaker). La imagen lo descarga en el build (`python -m invisible_playwright fetch`). |
| Frecuencia baja con jitter y ventana horaria | Por debajo de cualquier umbral razonable del WAF. |
| Salida por la línea de casa (Movistar, AS3352) | IP residencial y estable; se verifica antes de cada ciclo. |
| **Relevo humano en el CAPTCHA del paso 3** (decisión del usuario, 27/11/2026) | La prueba real del 25/11 mostró un CAPTCHA de imagen en `acOfertarCita`. El watcher no lo resuelve nunca: marca el primer hueco, avisa por ntfy (prioridad 5, botón a la página del móvil `captcha.html`) y espera `reserva.espera_persona_s` (5 min desde la migración 0007) sin tocar el CAPTCHA; la persona lo escribe y el watcher pulsa «Siguiente» y «Sí»; el watcher sigue con los pasos 4 y 5. |
| PoC: ntfy.sh y noVNC en el HP por Tailscale (27/11/2026) | Para probar el relevo antes del NAS. Tema secreto y aleatorio (`NTFY_TEMA`); los avisos no llevan datos personales. noVNC publicado solo en la IP de Tailscale del HP, con contraseña. En el NAS, ntfy propio (fila siguiente). |
| ntfy autoalojado en el NAS, por el tailnet | Gratuito, sin terceros; en Android, prioridad 5 insistente salta el «No molestar». |
| **Un solo motor a la vez** (30/11/2026) | El suelo entre consultas se cuenta en la base de cada motor y el HP y el NAS salen por la misma IP: con los dos activos, ICP recibe el doble de peticiones. Antes de vigilar en el NAS se para el HP (`herramientas/vigilar.sh parar`); el crawler del catálogo, igual. Desde la 0032 (etapa 4), varios motores en la misma base, uno por IP: lo comprueba el motor (ver «Motores»). |
| **Avisos de estado deduplicados** (30/11/2026, migración 0009) | Un aviso al aparecer un problema (salida, WAF, página inesperada, racha de errores), otro al resolverse y un recordatorio al día si sigue (`aviso_problema`, `problemas.py`). Sin ruido en el móvil cuando el breaker escala. |
| **Registro de avisos ntfy** (05/12/2026, migración 0021) | Cada intento de aviso de `vigilar` y `probar` queda en la tabla `aviso` (canal, prioridad, título, entregado y tipo de error; nunca el cuerpo; si el título lleva datos personales, «(retenido)»). Se escribe en un savepoint y un fallo no para nada. El CMS lo enseña en Actividad y un aviso no entregado en 24 h pide atención. |
| **Logs del motor en JSON** (07/12/2026, migración 0022) | Además de stderr, un fichero por día de Madrid en `logs/` (`CITA_LOGS_DIR`), sin datos personales. Retención `logs.retencion_dias` = 30 (decisión del usuario, 04/12/2026); la aplica `vigilar`. Los logs del CMS no se guardan ahí. Desde la 4c (20/12/2026, 0034) el fichero es el respaldo local: el CMS lee la tabla `log_motor`. |
| **Breaker con memoria y ritmo ≥ 5 min** (01/12/2026, migración 0011) | F5 limita las **sesiones nuevas** por IP: a una cada ~3 min aguantó ~20 min y bloqueó; tras la pausa de 15 min, dos sesiones bastaron para otro rechazo. Grados vistos: frenar la conexión (`ERROR_RED`), challenge que no se resuelve y rechazo con support ID. Una consulta buena reabre el paso pero no borra la escalada durante `breaker.memoria_s` (6 h): 15 → 30 → 60 → 120 min. Franjas rápidas subidas a 5–8 min (templada 5–10) por el usuario. |
| **Reutilizar el navegador antes que abrir otro** (01/12/2026, v0.3.5, migración 0012) | En el NAS, el challenge de F5 se resolvió en 1,4 s en las consultas repetidas dentro de una sesión (15:07 y 15:18) y quedó SIN resolver en la primera de un navegador nuevo (15:31, al llegar a `sesion.max_s`). F5 castiga los navegadores nuevos por IP, no las consultas de uno abierto. `sesion.max_s` subido a 7200 por el usuario; en la variante de `acCitar` sin «Aceptar», `sesion.repetir_sin_aceptar` vuelve a `index.html` en la misma pestaña (nace en `false`; **verificado el 02/12/2026** en el NAS: 6 consultas seguidas en una sesión volviendo por `index`). |
| **El CMS gestiona clientes con la clave de datos** (03/12/2026, fase 2c) | Alta, listado enmascarado y baja desde el navegador con las mismas funciones que la CLI (`datos.titulares`). El CMS tiene `CITA_CLAVE_DATOS` y lee las columnas cifradas, inserta y borra (nunca UPDATE); descifra y enmascara dentro de PostgreSQL. Alta en dos pasos sin guardar nada en la sesión (los datos vuelven al navegador con `no-store`). Fecha del consentimiento obligatoria en cada alta (`titular.consentimiento`, 0017). Alias propuesto como número de expediente (`c-0001`); al cliente se le busca por nombre o NIE (POST, comparado dentro de la base). Edición (UPDATE de columnas, CMS 0002): con búsquedas o cita, solo móvil, correo y consentimiento; nada con una reserva en marcha; el alias nunca; registro sin valores en `titular_evento` (0018). |
| **Cita anulada: su búsqueda nunca vuelve sola a buscar** (03/12/2026, fase 2d-1) | La anulación se hace en ICP a mano y se registra en el CMS (motivo de lista cerrada). La cita deja de contar en `tiene_cita`; la búsqueda queda ANULADA (no se puede activar): «pasar a pausada» y activarla a mano, o «borrar», que la archiva conservando su historial. Una reserva PARADA se puede cerrar a mano en la base (0019). |
| **Parámetros desde el CMS: solo las franjas** (03/12/2026, fase 2d-2) | El CMS cambia `frecuencia.franjas` y `frecuencia.por_defecto` (borrador, validar, aplicar con `parametros.fijar_varios`); el resto, incluido `intervalo.minimo_s`, solo se muestra con su historial y se cambia con la CLI. Cada versión guarda su origen (`cli`/`cms`, 0020). |
| **Dos listas de migraciones: motor y CMS** (02/12/2026) | Cada migración del CMS obligaba a publicar un motor nuevo, que reinicia `vigilar` (corta una reserva y abre navegador frente a F5), y el CMS cambiará más a menudo que el motor. `db/migrations-cms` (tabla `schema_migrations_cms`) solo lleva permisos de `cita_cms` y el esquema `cms`, nunca cambios en `public` (test); el motor no la mira y el CMS exige las dos. `./actualizar cms` despliega solo el CMS; el motor va siempre con versión fija (sin `latest`). |
| **Límite global de sesiones nuevas** (02/12/2026, migración 0015) | F5 limita los navegadores nuevos por IP, no las consultas de uno abierto. Con varias búsquedas, cada una abre los suyos: entre dos sesiones nuevas de cualquier búsqueda (o de `probar`) pasa al menos `sesion.nueva_min_s` (600 s), contado en `icp_recorrido.sesion_nueva` bajo el mismo lock que el suelo de 20 s. El planificador no deja que la búsqueda que espera para abrir navegador tape a otra con su sesión abierta. Desde aquí, varias búsquedas activas a la vez. |
| **Perfil de Firefox en memoria (tmpfs)** (02/12/2026, `deploy/compose.yaml`) | En el NAS, con `/tmp` en el disco (btrfs RAID1), abrir el navegador tardaba 2–22 s, `index.html` 8–24 s y el challenge de F5 a menudo no se resolvía (`WAF_RECHAZO`), mientras el HP y un Windows con la misma IP pasaban. Con `/tmp` y `/home/app` en tmpfs: navegador ~1,2 s, `index.html` ~2 s, challenge 1,3–3 s y ningún WAF en 26 consultas con 3 sesiones nuevas. Descartados la IP, la huella (persona aleatoria por sesión) y la red (MTU y PMTU correctos). |
| **Vigilar durante la reserva** (17/12/2026, fase 3a, migración 0028) | Una reserva esperando el CAPTCHA paraba la vigilancia de todas las demás búsquedas hasta 5 min. Ahora corre en su propio hilo (`reserva.vigilar_durante`, en `true`); mientras dura, sin navegadores nuevos ni reconocimientos, y un segundo `HAY_CITA` solo avisa. Etapa 3: docs/tareas/etapa-3-motor-concurrente.md. |
| **Coordinador y trabajadores** (17/12/2026, fase 3b-1) | `vigilar` decide en el hilo principal y cada búsqueda consulta en su propio hilo (su conexión, su estado, su navegador); otro hilo para los reconocimientos. Concurrencia 1: nunca dos consultas a la vez, como antes. Un fallo no previsto en una búsqueda la deja en pausa hasta el próximo aviso, sin reintentos, y las demás siguen (antes tumbaba `vigilar`). SIGTERM: parada ordenada (20 s, menos que `stopwaitsecs`). Desde la 3b-2 (migración 0030): aviso «Fallo interno» deduplicado, hilo muerto, consulta colgada (`motor.consulta_max_s`) y `motor.navegadores_max`. Desde la 3c (0031): hasta `motor.concurrencia_max` consultas a la vez (1 por defecto; sin verificar en real con más). |
| **Modo «solo avisar»** (17/12/2026, fase 3d, migración 0029) | Cada búsqueda elige qué hace ante un `HAY_CITA`: `reservar` (por defecto) o `detectar` (avisa con los huecos, cierra el navegador y sigue vigilando; nunca queda para la persona). Se elige en el alta (CMS o `busqueda alta --accion`) y se cambia desde el listado del CMS o con `busqueda accion`. |
| **Reserva automática apagada en el NAS al principio** (29/11/2026) | Hasta probar desde allí el relevo completo con una cita real (`reserva.automatica = false`). |
| Todo en el NAS (x86_64), stack hermano de energia-monitor | Siempre encendido, por cable; mismas convenciones y mismo CI. |
| PostgreSQL como fuente de verdad; logs solo para operar | Permite analizar franjas y estimar; Grafana después. |
| Búsquedas y perfiles parametrizados | Reutilizable para otras provincias y trámites. |

## Arquitectura

```
NAS Synology (casa, LAN → router Movistar)
├─ stack ntfy (/volume1/docker/ntfy)
│   └─ ntfy :8422 (TLS con el certificado de Tailscale, solo IP del tailnet)
└─ stack cita-watcher (/volume1/docker/cita-watcher)
    ├─ db: PostgreSQL 17 (sin puerto local; 5432 en el tailnet solo para motores remotos)
    └─ watcher «cita-watcher» (supervisord, UID 10001; docker/arranque.sh)
        ├─ Xvfb :99 (CITA_PANTALLA, 1920x1080)
        ├─ x11vnc (localhost:5900, con VNC_PASSWORD)
        ├─ websockify + noVNC :8423 (TLS, solo IP del tailnet) + captcha.html (móvil)
        └─ python -m cita_watcher vigilar
              ├─ comprobación previa (ipify + RIPEstat → AS3352)
              ├─ Playwright → Firefox → ICP (reserva hasta el CAPTCHA; relevo por noVNC)
              ├─ PostgreSQL: consulta, cita_ofertada, sesion_reserva, aviso_problema...
              ├─ volúmenes: citas/ (justificantes, 0700), capturas/ (HTML ofuscado)
              └─ ntfy: topics cita (citas y reservas), cita-estado (estado,
                 deduplicado), cita-prueba (aviso-prueba)
    └─ cms «cita-cms» (etapa 2, UID 10001): Django + uvicorn :8424 (TLS, solo IP del
        tailnet). Rol cita_cms; lee la base y escribe con cita_watcher.datos (NOTIFY
        cita_busquedas a vigilar). Nunca habla con ICP.

Pixel 10 (Tailscale siempre activo)
├─ app ntfy suscrita a cita y cita-estado (usuario ricardo, solo lectura)
└─ navegador → captcha.html al tocar «Abrir»

HP (Fedora): desarrollo y PoC (herramientas/vigilar.sh). Parado mientras vigile el NAS.
```

Instalación, certificado, renovación y arranque tras `tailscale0`: `deploy/README.md`.

Puertos ya usados en el NAS: Gitea 8418, Miniflux 8420, formulario de energía 8421,
Harbor 9443, PostgreSQL de energía 5434. 8422, 8423 y 5435 confirmados libres
(21/11/2026); 8424, para el CMS, el 29/11/2026.

## Flujo de ICP

Verificado con el HTML real de cada página (tests/fixtures/icp/, ofuscado) y con un HAR
del recorrido manual del 21/11/2026 (docs/icp-peticiones.md; el HAR queda fuera del
repo). Burgos, toma de huellas.

| # | Página | Acción | Destino real |
|---|---|---|---|
| 1 | `index.html` | `select#form` (las opciones son URLs; Burgos `/icpplus/citar?p=9&locale=es`) → `#btnAceptar` | `GET citar` |
| 2 | `citar` | `#sede` 99 «Cualquier oficina» (ya seleccionada) y trámite 4010 en el desplegable con etiqueta «TRÁMITES POLICÍA NACIONAL» → `#btnAceptar` | `POST acInfo` |
| 3 | `acInfo` | `#btnEntrar` («Presentación sin Cl@ve»). `#btnAccesoClave` nunca | `POST acEntrada` |
| 4 | `acEntrada` | `#rdbTipoDocNie`, `#txtIdCitado`, `#txtDesCitado` (en mayúsculas), `#txtPaisNac` por código → `#btnEnviar` | `POST acValidarEntrada` |
| 5 | `acValidarEntrada` | `#btnEnviar` «Solicitar Cita» | `POST acCitar` (directo) |
| 6 | `acCitar` | Resultado («Paso 1 de 5») | — |

Además:

- Al elegir trámite en `citar`, `cargaMensajesTramite()` hace `POST muestraMensajesTramite`
  (parámetro `tramite`; devuelve un `div#divMensajesTramite`). Es la única petición en
  segundo plano de ICP fuera de `/TSPD/`; la lista cerrada la admite solo así.
- `cargaTramites()` (cambio de oficina) **no** es AJAX: envía el formulario a un destino
  que el HAR no muestra. El flujo no toca el desplegable de oficina (ya viene «Cualquier
  oficina») y un perfil con otra oficina se rechaza al validarlo («perfil no soportado»).
- **La primera carga de `index.html` en una sesión nueva es siempre el challenge de F5**
  (página de ~5,6 KB con «Please enable JavaScript…» y un support ID). Lo ejecuta el
  propio Firefox: carga `/TSPD/` en un iframe (la lista cerrada lo admite solo en iframe)
  y la página se recarga sola con el `index.html` real. Es normal y **no es un estado**:
  el flujo espera hasta ~15 s y solo si sigue presente lo clasifica como `WAF_RECHAZO`
  (`detalle.tipo = 'challenge_f5'`, con el support ID).
- **Segunda variante, el cargador de F5** (vista en ICP real el 22/11/2026, fase 1 de
  `herramientas/prueba_icp_real.py`; `tests/fixtures/icp/f5-challenge-loader.html`): a
  los ~3 s del challenge clásico, `index.html` devuelve una página con el título de ICP
  y solo scripts: `window["loaderConfig"] = "/TSPD/?type=21"`, `/TSPD/?type=18`,
  `/TSPD/…?type=17` y Dynatrace (`/icpplus/ruxitagentjs_…js`). Sin `bobcmn` ni
  `<noscript>`. Se reconoce por `loaderConfig` hacia `/TSPD/` **sin texto visible ni
  elementos con id** (acCitar también define `loaderConfig`, pero tiene contenido) y se
  trata igual que el challenge clásico: espera hasta ~15 s y, si sigue,
  `WAF_RECHAZO`/`challenge_f5`. **Verificado el 22/11/2026** (fase 1 repetida): con el
  Firefox de Playwright sin disimular, las dos fases se resuelven solas y el recorrido
  llega a `acInfo` en ~15 s; las páginas reales de index, citar y acInfo se identifican
  igual que las fixtures (en el index real falta `#f5_cspm`, que inyecta F5).
- En ese recorrido, la lista cerrada bloqueó: los sondeos de F5 a `127.0.0.1:8888`
  (6 rutas), `ga.js`, el CSS de jsdelivr y `POST /icpplus/rb_<uuid>` (6 veces), que es la
  baliza de Dynatrace RUM (la carga `ruxitagentjs`). Es telemetría: se deja bloqueada.
- El script del challenge sondea `127.0.0.1:8888`. Toda petición a localhost o a la red
  privada se aborta con `connectionrefused` (lo que vería un navegador normal sin nada
  escuchando); ningún código depende de ello. Las páginas cargan google-analytics y
  jsdelivr, que se bloquean como cualquier otro tercero.
- `acValidarEntrada` y `acCitar` muestran la línea «Identidad del usuario de cita» con el
  nombre y el NIE del titular: el clasificador la excluye y la ofuscación la sustituye.
- Las páginas hacen `history.forward(1)`: nunca se navega hacia atrás.
- **Dos variantes de `acCitar` sin cita** (01/12/2026, NAS): «En este momento no hay
  citas disponibles» (fixture 06b) trae «Aceptar» (`#btnSubmit`, `POST salirInicio` →
  `index.html`), que permite repetir en la misma sesión; la de «…para la reserva sin
  cl@ve… SÍ TIENEN… MEDIANTE CL@VE» (fixture 06) solo trae
  «Salir» (`goAc_opc_direct()`, a una página fuera de la lista cerrada). En esta no se
  repite: la consulta queda `SIN_CITA` con `detalle.repetible = false` y la sesión se
  cierra; la siguiente abre otra con el recorrido completo (v0.3.3). Burgos **alterna**
  las dos (01/12, v0.3.4 en el NAS: 14:44 y 14:50 sin «Aceptar», 14:56 con él y 15:07
  repetida en la misma sesión, con un challenge de F5 de 1,4 s también en la repetición).
  Por eso `sesion.max_consultas` sigue en 50. Desde la v0.3.5, con
  `sesion.repetir_sin_aceptar = true`, la variante sin «Aceptar» tampoco cierra la
  sesión: la siguiente consulta hace `GET index.html` en la misma pestaña
  (`detalle.vuelta = "index"`; con «Aceptar», `"aceptar"`). **No verificado** contra ICP
  real.

### Reserva (tras `HAY_CITA`)

Paso 1, **verificado** (capturas reales del 24–25/11/2026, fixtures 06c Burgos y 06d
Badajoz): `acCitar` muestra «Paso 1 de 5», la identidad del titular, `select#idSede` con
una sola oficina (Burgos `5`, Badajoz `2`), `#btnSiguiente` y `#btnSalir`. `enviar()`
cambia la acción del formulario `procedimientos` (inicialmente `salirInicio`) a
`acVerFormulario` y lo envía.

Pasos 2 y 3: **vistos** en la prueba real del 25/11/2026 (HAY_CITA en Badajoz; fixtures
07 y 08). Pasos 4 y 5: **verificados** en la primera reserva completa (27/11/2026, Badajoz;
fixture 09; el justificante real solo está en `citas/`, con datos personales).
`icp/reserva.py` comprueba cada página antes de actuar:

| Paso | Página | Acción | Estado |
|---|---|---|---|
| 2 | `acVerFormulario` | `#txtTelefonoCitado`, `#emailUNO` (name `txtMailCitado`), `#emailDOS` → `#btnSiguiente` (`enviar()` cambia la acción a `acOfertarCita`) | Verificado |
| 3 | `acOfertarCita` | radios `#cita1..3` (name `rdbCita`), «CITA N Día : dd/mm/aaaa Hora : HH:MM», `#fechaSeleccionada`/`#txtHora` (buscar otras horas), **CAPTCHA de imagen** `#captcha` (name `txtCaptcha`, con audio) y «DISPONES DE 5 MINUTOS PARA COMPLETAR LA CONFIRMACIÓN». `#btnSiguiente` → `envia()` → diálogo jquery-confirm «VAS A RESERVAR LA CITA SELECCIONADA / ¿Estás seguro?» (`.jconfirm-buttons button` Sí/No) → «Sí» envía a `acVerificarCita` | Página y diálogo vistos (25 y 27/11/2026); **relevo humano** |
| 4 | `acVerificarCita` | `#chkTotal` (value 1) y `#enviarCorreo` (sin value: `on`) → `#btnConfirmar` → `envia()` → `acGrabarCita`, sin diálogo (solo `alert()` si falta la conformidad); el código por SMS existe en su JS, desactivado | Verificado (27/11/2026) |
| 5 | `acGrabarCita` | justificante; el localizador se reconoce con `PATRON_LOCALIZADOR` | Verificado (27/11/2026) |

noVNC en el móvil (1.3.0): tocar la pantalla no abre el teclado (es una imagen); hay que
abrirlo con el icono de teclado del panel izquierdo. Por eso el aviso abre una página
propia para el móvil, `captcha.html` (`herramientas/novnc-captcha.html`, servida por
websockify junto a noVNC, 27/11/2026): arriba la pantalla en vivo (dos dedos amplían, uno
mueve, un toque corto es un clic); abajo una caja de texto normal (sale el teclado del
móvil, sin autocorrección) cuyas letras se mandan a Firefox como pulsaciones. «Ampliar» va
a la zona del CAPTCHA: en el paso 3 el watcher la centra en la página, mide su posición en
la pantalla (solo números: `reserva.JS_ZONA_CAPTCHA`) y `recorrido.py` la deja en
`zona.json` (`CITA_NOVNC_WEB`), que se borra al acabar la reserva. La página no lee ni
rellena el CAPTCHA. La zona se calcula con la posición real del área de la página
(`mozInnerScreenX/Y`, en px CSS) × `devicePixelRatio`: la huella de invisible_playwright
sortea la escala (1, 1,25 o 1,5) y falsea `screenX/Y` y el marco de la ventana. El primer
cálculo, sin escala, falló en real el 27/11/2026 (22:15 hora peninsular): «Ampliar» enseñaba
«Buscar nuevas citas» y no la imagen. Medido sin red con `herramientas/medir_ventana.py`
en las tres escalas: recorte correcto. Probado sin red (fixture 08 en Xvfb, otro navegador por noVNC):
zona correcta y lo escrito, corregido y borrado en la caja llega igual a `#captcha`. Verificado
en el móvil con una cita real el 28/11/2026 (ver abajo): «Ampliar» enseñó la imagen del CAPTCHA.

En el paso 3 el watcher marca `#cita1`, pone el cursor en el CAPTCHA, avisa y **espera**
leyendo la página mientras siga siendo el «Paso 3 de 5». **La persona solo escribe el
CAPTCHA**: cuando `#captcha` tiene al menos `reserva.captcha_min_caracteres` (4) y no
cambia en `reserva.captcha_quieto_s` (3 s), el watcher pulsa «Siguiente» y «Sí» (una vez
por valor). Si el CAPTCHA era erróneo, ICP vuelve a pintar el paso 3 con el campo vacío
y un CAPTCHA nuevo (visto en real el 27/11/2026). El watcher lo detecta porque cambia
`performance.timeOrigin`, el documento es otro. Entonces pone el foco en el campo, mide
otra vez la zona, reescribe `zona.json` y avisa «CAPTCHA INCORRECTO» con botón
(`captchas_rechazados`). Después espera otro CAPTCHA dentro del mismo plazo. ICP da **5 minutos** (`reserva.espera_persona_s` = 300).

Si nadie escribe el CAPTCHA en ese tiempo (`reserva.MOTIVO_SIN_CAPTCHA`), ICP ya ha
soltado el hueco y no hay nada que terminar a mano: la reserva queda `cancelada` en
`sesion_reserva`, se cierra la sesión (su Firefox ya no tapa a las demás búsquedas en
noVNC), la búsqueda vuelve a vigilarse y el aviso es «CITA PERDIDA» (prioridad 4, sin
botón). Las demás paradas siguen dejando la sesión abierta para la persona (27/11/2026:
tras una parada por tiempo, el Firefox de Burgos con «no hay citas» quedó encima del de
Badajoz y Badajoz dejó de vigilarse hasta reiniciar).

Esa sesión abierta para la persona tiene un plazo (`reserva.relevo_max_s`, 30 min; 0014,
02/12/2026): antes, tras un `HAY_CITA` sin reserva automática, o con la reserva parada o
fallida, la búsqueda dejaba de vigilarse hasta reiniciar `vigilar`. Agotado el plazo,
`vigilar` cierra el navegador y avisa «PLAZO AGOTADO» (prioridad 4). Si no se llegó a
reservar, la búsqueda vuelve a vigilarse. Si la reserva había empezado y seguía abierta,
la persona pudo terminarla a mano: `sesion_reserva` se cierra sin resultado
(`detalle.cierre`) y se pausan las búsquedas del titular para no reservar dos veces. El
aviso de HAY CITA dice el plazo. No verificado contra ICP real cuánto aguanta una sesión
parada.

**La reserva en su propio hilo** (fase 3a de la etapa 3, 17/12/2026, migración 0028,
`reserva.vigilar_durante`, nace en `true`; desde la 3b, en el trabajador de su búsqueda
con la `Pantalla`, ver más abajo): hasta aquí, la reserva paraba el bucle de
`vigilar` mientras esperaba el CAPTCHA (hasta 5 min), sin consultar ninguna otra búsqueda
ni leer los avisos. Ahora, tras un `HAY_CITA`, lo que sigue (la reserva o el aviso, y los
avisos de «resuelto») corre en un hilo (en la 3a, `vigilar.Reservas`; desde la 3b, el
trabajador de la búsqueda con `trabajador.Pantalla`, una a la vez) con su propia
conexión a la base y su registro de avisos, y el bucle sigue:

- Desde que arranca el hilo, el `EstadoBusqueda` de esa búsqueda es suyo: `vigilar` no
  cierra, libera ni borra esa sesión (ni con el breaker, ni al desactivarse la búsqueda,
  que es lo que hace la reserva al confirmar). Solo `en_manos_desde`, que el hilo no toca:
  el plazo de la persona cuenta desde el `HAY_CITA`, como antes.
- Mientras dura, solo consultan las búsquedas con su navegador abierto (ninguna ventana
  nueva tapa el CAPTCHA en Xvfb) y no se atienden reconocimientos.
- Un segundo `HAY_CITA` durante la reserva no reserva: aviso «HAY CITA · X» («otra reserva
  espera a la persona») y su sesión queda para la persona con su plazo de relevo. Si la
  primera ya terminó y solo queda su sesión en manos de la persona, el segundo reserva
  (decisión del 17/12/2026).
- Si el hilo falla sin controlar (p. ej., no conecta con la base), la sesión queda para la
  persona y se avisa sin pasar por la base. En el log, solo el tipo de error.
- Al parar `vigilar`, la sesión que reserva no se cierra: muere con el proceso.
- Con `reserva.vigilar_durante = false`, como antes. `probar` no cambia (reserva en línea).

Sin verificar contra ICP real: que una consulta de otra búsqueda coincida con los clics
de la reserva («Siguiente», «Sí»), dos navegadores hablando a la vez con ICP desde la misma
IP durante unos segundos (aceptado por el usuario el 17/12/2026), y que un Firefox ya
abierto no se ponga delante del CAPTCHA al navegar.

`vigilar` escribe además una línea «en espera: …» cuando cambia el motivo por el que no
consulta: franja, suelo global, mínimo entre navegadores nuevos, breaker, reconocimiento
delante, reserva en curso o ninguna búsqueda disponible (el 16/12/2026, una búsqueda recién
activada esperó 10 min por `sesion.nueva_min_s` sin rastro en el log).

**Modo `detectar` por búsqueda** (fase 3d, 17/12/2026, migración 0029 y CMS 0011):
`busqueda.accion` vale `reservar` (por defecto, todo como antes) o `detectar`. En
`detectar`, ante un `HAY_CITA` (`recorrido._detectado`):

- Los huecos quedan en `cita_ofertada`, como en cualquier `HAY_CITA`.
- Aviso «HAY CITA · X (solo aviso)» en el tema de citas, con los huecos y sin botón de
  noVNC; se envía antes de cerrar, con el ofuscador del titular. Uno por cada `HAY_CITA`.
- Se cierra el navegador; la sesión nunca pasa a la persona, así que no ocupa la pantalla
  de Xvfb ni choca con una reserva en curso (no usa el hilo de la 3a).
- La búsqueda sigue con su cadencia. Coste conocido (aceptado el 17/12/2026): la consulta
  siguiente abre un navegador nuevo y gasta el turno global de `sesion.nueva_min_s`, que
  comparten todas las búsquedas. Seguir con la sesión de un `HAY_CITA` no está verificado.
- `reserva.automatica` sigue mandando sobre `reservar`; `detectar` nunca reserva. `probar`
  también lo respeta.
- Cada cambio queda en `busqueda_evento` (`modo_reservar`, `modo_detectar`) y lanza el
  NOTIFY: `vigilar` lo aplica en la consulta siguiente; una reserva en curso sigue.
- CLI: `busqueda alta … --accion detectar`, `busqueda accion NOMBRE reservar|detectar` y
  columna «acción» en `busqueda listar`. CMS: «Ante una cita» en el alta, columna y botón
  «Pasar a solo avisar / reservar» en el listado.

Sin verificar contra ICP real (nada nuevo en ICP: misma consulta, solo cambia la reacción).

**Coordinador y trabajadores** (fase 3b-1, 17/12/2026; sin migraciones): `vigilar.py` es
el coordinador y `trabajador.py` los trabajadores.

- El coordinador (hilo principal) hace lo de antes (LISTEN, parámetros, breaker,
  ventanas, planificador, plazo del relevo, log «en espera»), pero no ejecuta nada: manda
  órdenes (`consultar`, `cerrar`, `liberar`, `parar`) y lee resultados de una cola común.
- Cada búsqueda activa tiene su trabajador (hilo `busqueda-<nombre>`, contexto de log
  propio), con su conexión a la base, su registro de avisos, su `EstadoBusqueda` y su
  navegador. Regla de propiedad: solo él toca su estado; el coordinador lee el resumen que
  publica al terminar cada orden. Los reconocimientos van en otro trabajador (`reconocer`).
- Concurrencia 1: el coordinador no manda nada mientras haya una orden en curso, salvo la
  reserva que tiene la `Pantalla` (con `reserva.vigilar_durante` apagado, la reserva ocupa
  el turno, como antes de la 0028). La reserva corre en el trabajador: `Pantalla` sustituye
  a `Reservas` de la 3a.
- Un `ErrorUsuario` o un fallo no previsto en un trabajador: sesión cerrada, búsqueda en
  pausa hasta el próximo aviso, sin reintentos; en el log solo el tipo de error. Las demás
  siguen (antes, un fallo no previsto tumbaba `vigilar` y supervisord lo reiniciaba).
- Parada: SIGTERM pide `parar` a todos; cada trabajador cierra su sesión y se le espera
  hasta `vigilar.PARADA_S` (20 s, menos que `stopwaitsecs=30`; supervisord con
  `stopasgroup` y `killasgroup` para no dejar Firefox sueltos). La sesión que reserva no
  se corta. Antes no había manejador: SIGTERM mataba el proceso sin cerrar nada.
- Si se cae la conexión del coordinador, como antes: `vigilar` termina y supervisord lo
  reinicia (decisión del 17/12/2026).

**Supervisión de los trabajadores** (fase 3b-2, 18/12/2026, migración 0030):

- Un fallo no previsto (no `ErrorUsuario` ni `ErrorConfiguracion`), un hilo muerto o una
  consulta que pasa de `motor.consulta_max_s` (180 s) avisan «Fallo interno · X» (canal de
  estado, prioridad 4) deduplicado con `problemas.py` (clave `trabajador:<id>`, 0 para los
  reconocimientos; la 0030 amplía el CHECK de `aviso_problema`). Al volver a consultar
  bien: «Búsqueda de nuevo en marcha · X». Texto: nombre de la búsqueda y tipo de error.
- Hilo muerto o consulta colgada: la búsqueda se queda sin trabajador hasta el próximo
  aviso de `cita_busquedas` (entonces se crea otro). Al colgado se le pide parar y lo que
  devuelva se descarta; deja de contar como consulta en curso (no se toca `icp/sesion.py`:
  si de verdad sigue vivo, su navegador queda abierto hasta que vuelva). La reserva no
  cuenta: tras un HAY_CITA registrado mandan sus propios plazos.
- `motor.navegadores_max` (5, sin medir la memoria del NAS): antes de abrir uno más, el
  coordinador cierra el navegador que más lleva sin usarse (nunca el de la persona ni el
  que reserva); si se baja el parámetro, cierra uno por vuelta hasta cumplirlo. Si ninguno
  se puede cerrar, solo consultan las búsquedas con navegador abierto. El trabajador de
  reconocimientos no cuenta.
- Los dos parámetros, en el grupo «Motor» de Parámetros del CMS (solo lectura, como el
  resto salvo las franjas): `motor.navegadores_max` ≥ 1 y `motor.consulta_max_s` ≥ 60.

Visto desde ICP no cambia nada: las mismas consultas, una a una.

**Consultas solapadas** (fase 3c, 18/12/2026, migración 0031): `motor.concurrencia_max`
(1 por defecto, de 1 a 5; se cambia con `parametro fijar`, en el CMS solo se ve).

- La base es la última barrera (`icp/intervalo.reservar`, bajo el mismo lock que el suelo):
  con el breaker abierto no da turno (`BreakerAbierto`), y no deja más recorridos en curso
  (`icp_recorrido.fin` NULL, más recientes que `motor.consulta_max_s`) que
  `motor.concurrencia_max` (`ConcurrenciaNoCumplida`). Cuentan vigilar, probar,
  reconocimientos y catálogo; el fin se marca al acabar la consulta, antes de la reserva
  (que no ocupa plaza). Al arrancar, `vigilar` da por terminados los suyos que quedaron.
- Un éxito solo cierra el breaker y los problemas abiertos antes de que empezara: con dos
  consultas a la vez, la que acaba bien no borra el breaker que acaba de abrir la otra.
- El coordinador manda órdenes mientras haya plaza, una por vuelta; el suelo de
  `intervalo.minimo_s` y `sesion.nueva_min_s` siguen separando los inicios.

**Motores** (etapa 4, fase 4a, 19/12/2026, migración 0032): cada motor es un sitio con su IP
de salida, con su nombre en `CITA_MOTOR` (obligatorio) y dado de alta en la tabla `motor`
(`motor alta`; el del NAS es `NAS`).

- Cada búsqueda y cada reconocimiento son de un motor (`NAS` por defecto); solo los
  atiende su `vigilar`. Una búsqueda cambia de motor a mano (`busqueda motor`), nunca sola.
- El suelo, la sesión nueva, la concurrencia, el breaker (y su escalada) y los problemas
  de salida y WAF se cuentan por motor: un rechazo de F5 en un sitio no para a los demás.
- Dos motores con la misma IP y latido reciente (3 min): no se toca ICP («Salida no
  verificada»). Con más de un motor, los avisos de salida y WAF llevan su nombre.
- `vigilar` registra arranque y versión y late en cada vuelta del coordinador
  (`motor listar`).
- Salida con cualquier ASN (decisión del usuario, 19/12/2026, por un cambio de ISP):
  `asn.esperado = 0` admite el ASN que tenga la línea; la salida tiene que poder
  verificarse igual (IP y ASN). Si el ASN de un motor cambia respecto a su comprobación
  anterior, aviso «Salida cambiada · X» y sigue consultando (un cambio de IP con el mismo
  ASN solo se registra). El ASN propio de un motor (`motor alta --asn`) manda sobre el
  parámetro.
- Motor parado (4b, 0033): el primer motor que late (por nombre) revisa a los demás cada
  minuto; uno con búsquedas activas sin latir desde `motor.parado_aviso_s` (600 s) da
  «Motor parado · X», y al volver, «Motor de vuelta · X». Sus búsquedas no se mueven.
- CMS (4b, CMS 0012): pantalla Motores (solo lectura), y con más de un motor, columna
  «Motor», «Cambiar de motor», motor en el alta y al reconocer, y chips de salida,
  breaker y parado por motor. El alta de motores sigue en la CLI.
- Logs en la base (4c, 0034 y CMS 0013): con `CITA_LOGS_BASE=1` cada motor escribe
  también en `log_motor`, por lotes desde un hilo propio; si la base no responde o la
  cola (10 000 líneas) se llena, descarta y lo cuenta por stderr, sin bloquear nunca
  (`migrar` no escribe). El vigía purga cada hora con `logs.retencion_dias`. La pestaña
  Logs del CMS lee solo de ahí (filtro y columna de motor con más de uno; directo por
  `id`, con 2 s de margen porque dos motores confirman fuera de orden). Lo anterior al
  despliegue queda solo en los ficheros (decisión del usuario, 20/12/2026).
- Justificantes en la base (4d, 0035 y CMS 0014): el motor que reserva sube el PNG y el
  HTML a la tabla `justificante`, **en claro** (decisión del usuario, 19/12/2026), y marca
  `sesion_reserva.justificante = 'en_base'`. Si la base falla queda `pendiente`: `vigilar`
  lo reintenta cada minuto con aviso «Justificante sin subir». `cita_ro` no lee la tabla;
  el CMS sí (solo `SELECT`) y la usa antes que `citas/`. El NAS conserva su copia en
  `citas/`; el remoto la borra tras confirmar (`CITA_JUSTIFICANTE_LOCAL=borrar`). Los
  anteriores a la 4d siguen solo en `citas/`.
- Motor remoto (4e, 0036): entra en la base del NAS por Tailscale con TLS
  (`PGSSLMODE=verify-full`) y su propio usuario `cita_motor_<nombre>` (grupo `cita_motor`:
  lee todo menos `justificante`, escribe solo lo de `vigilar`, sin DDL ni purgas). Lo crea
  `motor alta --remoto` en el NAS. PostgreSQL escucha también en la IP del NAS en el
  tailnet y `pg_hba` solo admite a esos usuarios con TLS. Corre con Podman rootless
  (`deploy/podman/`). Los logs los purga solo el NAS. **Sin verificar en real.**
- **Sin verificar contra ICP real** con más de 1: cómo responde F5 a dos navegadores a la
  vez desde la misma IP. Con 1, nada cambia.

Primera cita real con relevo (27/11/2026, Badajoz): aviso, noVNC y CAPTCHA bien; **el
diálogo «¿Estás seguro?» quedó fuera de la pantalla** (Xvfb 1280×1024 y una ventana de
Firefox más ancha: el diálogo se centra en la ventana) y la persona no pudo pulsar «Sí»;
se perdió la cita. Causa: invisible_playwright sortea un tamaño de pantalla por sesión y
abre la ventana a ese tamaño (medido sin red con `herramientas/medir_ventana.py`: pantalla
sorteada → ventana de 1550 px en un Xvfb de 1280). Corregido: `CITA_PANTALLA` (por defecto
1920x1080) fija la pantalla de la huella (`pin`) y el tamaño de Xvfb; medido: ventana
maximizada en 1920×1080, página de 1920×947 entera dentro. Además, el watcher pulsa
«Siguiente» y «Sí» tras el CAPTCHA, y pulsa «Acepto» en la barra de cookies de ICP (fija
abajo; en la medición tapaba el radio del primer hueco).

Tercera cita real con relevo (28/11/2026, 14:02 UTC, Badajoz), ya con `CITA_PANTALLA` y la
zona con escala: **reservada de punta a punta desde el móvil**. Aviso ntfy, `captcha.html`
con «Ampliar» (enseñó la imagen), la persona solo escribió el CAPTCHA y el watcher pulsó
«Siguiente» y «Sí» solo (envío 1, 66 s tras el aviso); pasos 4 y 5 automáticos, justificante
guardado. Verificados así el clic automático y el diálogo a 1920×1080. El mismo día, a las
13:39 UTC, un hueco sin atender: a los 5 min «CITA PERDIDA», sesión cerrada y la búsqueda
siguió vigilándose (volvió a dar HAY_CITA en la consulta siguiente). Sin ver todavía en real:
el aviso «CAPTCHA INCORRECTO».

Si la página no es la esperada, falta un elemento, aparece un campo de texto desconocido
(código por SMS), un CAPTCHA fuera del paso 3, un mensaje de error, se agota
`reserva.max_s` (sin contar la espera a la persona), la reserva **para** y la sesión queda
para la persona, con aviso. Si nadie pasa el CAPTCHA en `reserva.espera_persona_s`, la
sesión se cierra (ver arriba, «CITA PERDIDA»). Se espera además un SMS y un correo de ICP al titular con los datos de la cita.

## Certificado de ICP

Comprobado el 22/11/2026 con `openssl s_client` (un saludo TLS, sin petición HTTP): el
servidor envía **solo su certificado** (`CN=*.administracionelectronica.gob.es`), sin el
intermedio que lo firma.

- Cadena: `*.administracionelectronica.gob.es` → **RapidSSL TLS RSA CA G1** (DigiCert, no
  enviado) → DigiCert Global Root G2 (incluida en Firefox).
- Un Firefox normal completa la cadena con la precarga de intermedios de Mozilla. El de
  Playwright la tiene desactivada (`playwright.cfg`: `services.settings.server` ficticio)
  y no descarga intermedios: `Page.goto: SEC_ERROR_UNKNOWN_ISSUER` en `index.html`
  (fase 1 de `herramientas/prueba_icp_real.py`, 22/11/2026).
- Solución: `docker/certs/RapidSSL_TLS_RSA_CA_G1.pem` (de `cacerts.digicert.com`; firma
  verificada contra la raíz del sistema; SHA-256 del DER
  `4422e963…bcadc69b`, fijada en el Dockerfile, que falla si no coincide). La imagen crea
  una plantilla de perfil (`CITA_PERFIL_FIREFOX`) con el intermedio importado con
  confianza `,,` (solo para completar la cadena; la verificación TLS sigue hasta la raíz).
  `icp/navegador.py` copia la plantilla en un perfil nuevo por recorrido y lo borra al
  cerrar.
- Descartado: `ignore_https_errors` (quita la verificación TLS) y reactivar los remote
  settings (el navegador hablaría con Mozilla). El test de reglas prohíbe en `src/`
  `ignore_https_errors`, `firefox_user_prefs`, `bypass_csp` y `args=`/`ignore_default_args=`.
- **El intermedio caduca el 2/11/2027.** Si ICP cambia de certificado o de CA, revisar.
  Pendiente (1c): aviso de `salud` 60 días antes de la caducidad.
- **Verificado contra ICP real el 22/11/2026**: la fase 1 llega a `acInfo` con este perfil.

## Estados del clasificador

| Estado | Señal | Verificado |
|---|---|---|
| `SIN_CITA` | Texto «En este momento no hay citas disponibles» en el bloque «Información» (variantes: «…para la reserva sin cl@ve», con o sin la línea de Cl@ve) | Fixture |
| `HAY_CITA` | `acCitar` «Paso 1 de 5» con `select#idSede` (una oficina) y `#btnSiguiente` | Real (24–25/11/2026, fixtures 06c y 06d) |
| `WAF_RECHAZO` | «The requested URL was rejected» + `support ID` (`detalle.tipo = 'rechazo'`); o challenge de F5 que sigue presente tras `icp.espera_challenge_s` (`'challenge_f5'`) | Real (30/11 y 01/12/2026, NAS): los dos |
| `CAPTCHA` | Widget visible (imagen, campo o `g-recaptcha`); el campo oculto `alert_captcha` de todas las páginas no cuenta | No |
| `SESION_CADUCADA` | Aviso explícito de sesión caducada o vuelta a `index` (nunca «caducad» suelto: está en `acInfo`) | No |
| `ERROR_ICP` | Error del propio ICP: «Se ha producido un error en el sistema» (`mf-msg__error`) o «Internal Server Error» (500). Transitorio; en `vigilar` no abre el breaker | Real (24/11/2026) |
| `ERROR_RED` | Timeout, DNS, TLS | — |
| `PREVIA_FALLIDA` | Comprobación de salida no superada (no se toca ICP) | — |
| `DESCONOCIDO` | Cualquier otra cosa | — |

El texto final se guarda normalizado en `consulta.mensaje` para análisis posteriores
(p. ej., si la línea «sí hay con Cl@ve» se correlaciona con algo).

## Análisis de franjas

Solo se ve la disponibilidad en los instantes consultados. Dos fases, sin tocar código
(tabla `busqueda_horario`):

1. **Exploración** (2–3 semanas): todos los días, 07:00–23:00, cada 20 min ± 5.
2. **Focalización**: ventana estrecha en las franjas con `HAY_CITA`, intervalo menor
   dentro de ellas. Desde el 24/11/2026 la cadencia la marcan las franjas de `parametro`
   (≥ 5 min por búsqueda desde el 01/12) y el suelo global entre consultas es
   `intervalo.minimo_s`, que no baja de 20 s (01/12/2026); ya no hay un mínimo fijo de
   5 min.

## Fuera de alcance (por ahora)

Cl@ve y certificado; dashboard de Grafana (vistas sí); métricas de
citas conseguidas; botones de acción en las notificaciones; frontend propio.
