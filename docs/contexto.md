# Contexto

## Objetivo

Saber cuándo hay citas libres en ICP para una búsqueda concreta (provincia, oficina,
trámite y titular), avisar al instante y facilitar que una persona complete la reserva.
Registrar cada consulta para aprender en qué franjas aparecen citas y focalizar el
esfuerzo en ellas.

Primera búsqueda: provincia **Burgos**, oficina **Cualquier oficina**, trámite
**POLICÍA-TOMA DE HUELLAS (EXPEDICIÓN DE TARJETA) INICIAL, RENOVACIÓN, DUPLICADO Y LEY
14/2013** (desplegable «TRÁMITES POLICÍA NACIONAL»).

## Decisiones tomadas

| Decisión | Motivo |
|---|---|
| La reserva la hace siempre una persona (noVNC) | Las citas duran minutos; la persona llega a tiempo con el aviso. Evita el patrón de bot que reserva en masa. |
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
  que el HAR no muestra. El flujo no toca la oficina si ya está seleccionada.
- El challenge de F5 aparece en la primera carga de `index.html`, carga `/TSPD/` en un
  iframe y sondea `127.0.0.1:8888` (lo bloquea la lista cerrada). Las páginas cargan
  google-analytics y jsdelivr, que también se bloquean.
- `acValidarEntrada` y `acCitar` muestran la línea «Identidad del usuario de cita» con el
  nombre y el NIE del titular: el clasificador la excluye y la ofuscación la sustituye.
- Las páginas hacen `history.forward(1)`: nunca se navega hacia atrás.

Pasos 2 a 5 de la reserva (tras `HAY_CITA`): **no vistos**. El script de `acCitar` sugiere
un `select#idSede` y el destino `acVerFormulario`. Es probable que pidan teléfono y correo
y, en algunas provincias, un código por SMS. Los recorre la persona.

## Estados del clasificador

| Estado | Señal | Verificado |
|---|---|---|
| `SIN_CITA` | Texto «En este momento no hay citas disponibles» en el bloque «Información» (variantes: «…para la reserva sin cl@ve», con o sin la línea de Cl@ve) | Fixture |
| `HAY_CITA` | `acCitar` con `select#idSede` con opciones | No |
| `WAF_RECHAZO` | «The requested URL was rejected» + `support ID`; o challenge de F5 que sigue presente tras ~15 s (`detalle.tipo = 'challenge_f5'`) | Challenge: fixture. Rechazo: no |
| `CAPTCHA` | Widget visible (imagen, campo o `g-recaptcha`); el campo oculto `alert_captcha` de todas las páginas no cuenta | No |
| `SESION_CADUCADA` | Aviso explícito de sesión caducada o vuelta a `index` (nunca «caducad» suelto: está en `acInfo`) | No |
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

Cl@ve y certificado; reserva automática; dashboard de Grafana (vistas sí); métricas de
citas conseguidas; botones de acción en las notificaciones; frontend propio.
