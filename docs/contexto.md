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
| Navegador real (Firefox headful sobre Xvfb), sin ocultar la automatización | Ejecuta el challenge JS de F5 como un usuario. Si F5 detecta la automatización, se baja el ritmo; no se escala en ocultación. |
| Frecuencia baja con jitter y ventana horaria | Por debajo de cualquier umbral razonable del WAF. |
| Salida por la línea de casa (Movistar, AS3352) | IP residencial y estable; se verifica antes de cada ciclo. |
| ntfy autoalojado en el NAS, por el tailnet | Gratuito, sin terceros; en Android, prioridad 5 insistente salta el «No molestar». |
| Todo en el NAS (x86_64), stack hermano de energia-monitor | Siempre encendido, por cable; mismas convenciones y mismo CI. |
| PostgreSQL como fuente de verdad; logs solo para operar | Permite analizar franjas y estimar; Grafana después. |
| Búsquedas y perfiles parametrizados | Reutilizable para otras provincias y trámites. |

## Arquitectura

```
NAS Synology (casa, LAN → router Movistar)
├─ stack ntfy (/volume1/docker/ntfy)
│   └─ ntfy :8422 (TLS con el certificado de Tailscale, solo IP del tailnet)
└─ stack cita-watcher (/volume1/docker/cita-watcher)
    ├─ db: PostgreSQL 17 (127.0.0.1:5435)
    └─ watcher (supervisord)
        ├─ Xvfb :99
        ├─ x11vnc (localhost:5900)
        ├─ websockify + noVNC :8423 (TLS, solo IP del tailnet)
        └─ python -m cita_watcher vigilar
              ├─ comprobación previa (ipify + RIPEstat → AS3352)
              ├─ Playwright → Firefox → ICP
              ├─ PostgreSQL: consulta, cita_ofertada, sesion_reserva...
              └─ ntfy: topics cita (alertas), cita-status (estado), cita-test (pruebas)

Pixel 10 (Tailscale siempre activo)
├─ app ntfy suscrita a cita y cita-status
└─ navegador → noVNC al tocar «Abrir sesión»
```

Puertos ya usados en el NAS: Gitea 8418, Miniflux 8420, formulario de energía 8421,
Harbor 9443, PostgreSQL de energía 5434. 8422, 8423 y 5435 confirmados libres
(21/11/2026).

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

### Reserva (tras `HAY_CITA`)

Paso 1, **verificado** (capturas reales del 24–25/11/2026, fixtures 06c Burgos y 06d
Badajoz): `acCitar` muestra «Paso 1 de 5», la identidad del titular, `select#idSede` con
una sola oficina (Burgos `5`, Badajoz `2`), `#btnSiguiente` y `#btnSalir`. `enviar()`
cambia la acción del formulario `procedimientos` (inicialmente `salirInicio`) a
`acVerFormulario` y lo envía.

Pasos 2 a 5: **NO VISTOS**. `icp/reserva.py` los recorre con lo que se conoce
públicamente del flujo de ICP y con comprobaciones estrictas antes de cada clic:

| Paso | Página (supuesta) | Acción (supuesta) |
|---|---|---|
| 2 | `acVerFormulario` | `#txtTelefonoCitado`, `#emailUNO`, `#emailDOS` → `#btnSiguiente` |
| 3 | `acOfertarCita` | primer radio `#rdbCita1` → `#btnSiguiente` |
| 4 | `acVerificarCita` | `#chkTotal` (+ `#enviarCorreo`) → `#btnConfirmar` |
| 5 | `acGrabarCita` | justificante (localizador) |

Si la página no es la esperada, falta un elemento, aparece un campo de texto desconocido
(código por SMS), un CAPTCHA, un mensaje de error o se agota `reserva.max_s`, la reserva
**para** sin hacer clic y la sesión queda para la persona. Se espera además un SMS y un
correo de ICP al titular con los datos de la cita. Tras la primera reserva real, sus
páginas pasan a ser fixtures y esta tabla se corrige.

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
| `WAF_RECHAZO` | «The requested URL was rejected» + `support ID`; o challenge de F5 que sigue presente tras ~15 s (`detalle.tipo = 'challenge_f5'`) | Challenge: fixture. Rechazo: no |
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
   dentro de ellas (nunca por debajo del mínimo global de 5 min).

## Fuera de alcance (por ahora)

Cl@ve y certificado; dashboard de Grafana (vistas sí); métricas de
citas conseguidas; botones de acción en las notificaciones; frontend propio.
