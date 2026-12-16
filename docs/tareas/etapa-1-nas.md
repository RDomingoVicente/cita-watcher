# Etapa 1, pasos 1d (parte del NAS) y 1e: el motor completo en el NAS

**Estado: plan aprobado (29/11/2026). A–D hechas (30/11/2026; tests en verde). E escrita
(30/11/2026). Sigue 1e.**

## Objetivo

Que el motor funcione en el NAS igual que hoy en el HP: `vigilar` con su pantalla virtual,
el relevo del CAPTCHA por noVNC desde el móvil, los avisos por un ntfy propio (no
ntfy.sh) y la aceptación de la etapa 1 (`etapa-1-monitor.md`, «Criterios de aceptación»).
Es requisito para desplegar el CMS (`etapa-2-cms.md`, pregunta 1).

## Situación de partida (comprobada el 29/11/2026)

- **Imagen v0.2.1:** trae Xvfb, x11vnc, noVNC, websockify y supervisor instalados, pero
  `docker/supervisord.conf` sigue siendo el del paso 1a y **solo arranca `vigilar`**.
- **`vigilar` necesita pantalla:** sin `CITA_HEADLESS` abre Firefox con ventana. En el NAS,
  sin Xvfb, **fallaría al abrir el navegador**. La v0.2.1 no se puede desplegar tal cual.
- **Lo de la PoC no está en la imagen:** en el HP, Xvfb, VNC y noVNC los arranca
  `herramientas/arranque-poc.sh`, montado desde el disco junto con `captcha.html`. La etapa
  `runtime` de la imagen no copia `herramientas/`.
- **compose:** sin el puerto de noVNC, sin volúmenes de `citas/` y `capturas/`, sin las
  variables de ntfy y VNC.
- **ntfy:** `deploy/ntfy/` no existe. Los avisos van a ntfy.sh.
- **Documentación:** `deploy/README.md` sigue en el paso 1a.
- **NAS:** v0.1.0 desplegada, base en 127.0.0.1:5435. Puertos 8422, 8423 y 8424 libres.

## Regla nueva: un solo motor a la vez

El suelo entre consultas (`intervalo.minimo_s`) se cuenta **en la base de datos**. El HP y
el NAS tienen bases distintas y salen por la misma IP de casa: si `vigilar` corre en los
dos, ICP recibe el doble de peticiones sin que ninguno lo sepa. **Antes de arrancar
`vigilar` en el NAS se para en el HP** (`herramientas/vigilar.sh parar`), y no se vuelve a
lanzar en el HP mientras el NAS vigile. El crawler del catálogo, igual. Se apunta en
CLAUDE.md.

## A. Imagen (paso 1d en el NAS)

1. **supervisord** con los programas de `arranque-poc.sh`:
   - `xvfb`: `Xvfb :99` con el tamaño de `CITA_PANTALLA` (1920x1080 por defecto, el de la
     huella del navegador).
   - `x11vnc`: solo en localhost del contenedor, con contraseña (`VNC_PASSWORD`).
   - `websockify`: noVNC en el puerto 6080, **con TLS** (certificado de Tailscale) y la
     página del móvil `captcha.html`.
   - `vigilar`: con `DISPLAY=:99`, después de Xvfb.
2. **`arranque.sh`** prepara lo que hoy hace la PoC antes de lanzar supervisord: la
   contraseña de VNC, la carpeta web de noVNC con `captcha.html` (`CITA_NOVNC_WEB`, donde el
   watcher escribe `zona.json`) y la comprobación del certificado. **Sin `VNC_PASSWORD`
   no arranca ni x11vnc ni websockify** (nunca un VNC sin contraseña); `vigilar` sí, y lo
   dice en el log.
3. La imagen copia `herramientas/novnc-captcha.html`. `arranque-poc.sh` queda solo para
   el HP.
4. `shm_size` de 1 GB en compose: Firefox en Docker falla con los 64 MB por defecto de
   `/dev/shm`.

## B. compose del motor

- `watcher`:
  - puerto `${NOVNC_BIND:?}:8423:6080` (la IP de Tailscale del NAS, nunca 0.0.0.0);
  - volúmenes `./citas` (dueño 10001, 0700: los justificantes llevan datos personales),
    `./capturas` y `./certs:ro`;
  - variables `NTFY_URL`, `NTFY_TEMA`, `NTFY_TOKEN`, `NOVNC_URL`, `VNC_PASSWORD`,
    `CITA_PANTALLA`, `CITA_CITAS_DIR` y `CITA_CAPTURAS_DIR`.
- **Sin volumen de perfil de Firefox:** E1.6 lo preveía, pero cada recorrido crea un perfil
  nuevo desde la plantilla de la imagen (`icp/navegador.py`); no hay nada que conservar.
- `.env.example` con todas las variables nuevas y su explicación.

## C. Stack de ntfy (`deploy/ntfy/`, en `/volume1/docker/ntfy`)

- `compose.yaml`: imagen oficial de ntfy con versión y digest fijados;
  `${NTFY_BIND}:8422`, TLS con el mismo certificado de Tailscale.
- `server.yml`: `base-url` del NAS en el tailnet, `auth-default-access: deny-all`, caché de
  mensajes, sin registro público.
- Usuarios: `ricardo` (lectura de `cita*`, para la app del Pixel) y `watcher` (escritura en
  `cita*`, por token, que va en `NTFY_TOKEN`).
- Temas: con `NTFY_TEMA=cita`, los que ya usa `avisos.py`: `cita` (citas y reservas),
  `cita-estado` (breaker y rachas) y `cita-prueba` (`aviso-prueba`). E1.7 los llamaba
  `cita-status` y `cita-test`: corregido en E1.7 y en docs/contexto.md (30/11/2026).

## D. Avisos pendientes del 1d

- **Deduplicación:** un aviso al aparecer un problema y otro al resolverse; si sigue
  activo, un recordatorio al día (E1.7). Hoy solo hay umbral en las rachas.
- **Resumen diario** a las 21:00 en `cita-estado` (ver pregunta 3).

**Hecho (30/11/2026), deduplicación.** Plan aprobado el 30/11/2026. Tests escritos; los
lanza el usuario. Sin probar con ntfy real (se ve en 1e).

- Migración `0009_aviso_problema.sql`: tabla `aviso_problema`, con una fila por
  aparición de un problema y un único problema abierto por clave. Parámetro nuevo
  `avisos.recordatorio_s = 86400`. `cita_ro` puede leer la tabla.
- `problemas.py` lleva la cuenta en la base. `recorrido.py` decide el texto y avisa en
  el tema de estado:

| Clave | Aparece | Se resuelve | Avisos |
|---|---|---|---|
| `salida` | `PREVIA_FALLIDA` | la comprobación de salida vuelve a ir bien | «Salida no verificada» (4) / «Salida verificada» (2) |
| `waf` | `WAF_RECHAZO` | `SIN_CITA` o `HAY_CITA` | «ICP bloqueado» (4) / «ICP de nuevo accesible» (2) |
| `pagina:<id>` | `CAPTCHA` o `DESCONOCIDO`, también un error inesperado | consulta buena de esa búsqueda | «Página inesperada · b» (4) / «Página esperada de nuevo · b» (2) |
| `racha:<id>` | `ERROR_ICP`/`ERROR_RED` ≥ `error_icp.umbral` | consulta buena de esa búsqueda | «Sin respuesta de ICP» (3) / «ICP responde de nuevo · b» (2) |

- Si el breaker se vuelve a abrir con una espera mayor, no se manda otro aviso.
- El recordatorio («… (sigue)») sale cuando el problema se repite en una consulta y ha
  pasado el plazo desde el último aviso. No hay ningún temporizador aparte.
- Si ntfy no acepta un aviso, queda `aviso_no_enviado` en `consulta.detalle` y el aviso se
  intenta de nuevo en la siguiente consulta que repita el problema, nunca en bucle. Si un
  problema nunca se llegó a avisar, tampoco se avisa cuando se resuelve.
- `salud` lista los problemas abiertos como aviso; no hacen fallar el healthcheck.
- Fuera por ahora: `SESION_CADUCADA` (es normal con la sesión reutilizada) y el resumen
  diario.

## E. Documentación

- `deploy/README.md` rehecho:
  - primera instalación y actualización;
  - certificado de Tailscale y su renovación;
  - stack de ntfy y cómo suscribir el Pixel;
  - tarea de arranque de DSM que espera a `tailscale0`;
  - migraciones con copia previa;
  - cómo parar el motor del HP.
- `docs/contexto.md`: arquitectura al día. CLAUDE.md: estado y la regla de un solo motor.

**Hecho (30/11/2026).** README nuevo con: los dos stacks, la regla de un solo motor, el
certificado, la renovación en el script único `renew-ts-cert.sh` (`deploy_ct` con orden
opcional: el watcher solo reinicia websockify), ntfy y el Pixel, la primera instalación desde cero con
copia previa, `reserva.automatica false`, las actualizaciones, el arranque tras
`tailscale0` (la tarea de energia-monitor, ampliada) y la ACL del tailnet.
- Sin verificar: todo el README se comprueba en 1e.
- La sección del Pixel, en concreto, sale de la documentación de ntfy y no de una prueba.

## 1e. Despliegue y aceptación

1. **Primero en el HP**, con `compose.local.yaml` (sin ICP: `CITA_HEADLESS` sin definir y
   ninguna búsqueda activa): arranca Xvfb, noVNC responde con contraseña, `captcha.html`
   carga y `aviso-prueba` llega al ntfy.
   **Hecho el 30/11/2026** (lo lanzó Claude, sin ICP: base nueva sin búsquedas):
   - La imagen se construye y las 9 migraciones se aplican.
   - El contenedor corre como 10001 y queda `healthy`; `salud` da «sano».
   - supervisord tiene `xvfb` (1920x1080x24), `x11vnc`, `websockify` y `vigilar` en
     `RUNNING`; `vigilar` informa de «ninguna búsqueda activa».
   - noVNC solo responde en la IP del tailnet: `captcha.html` y `vnc.html` dan 200 y
     127.0.0.1 no responde. VNC exige contraseña (RFB 3.8, tipo de seguridad 2).
   - Sin `VNC_PASSWORD` no se genera ningún programa VNC, y se avisa.
   - `aviso-prueba` se envía.
   - x11vnc falla una vez al arrancar, antes que Xvfb, y supervisord lo relanza: sin
     efecto.

   Ajustes que salieron de la prueba:
   - SELinux impedía escribir en los volúmenes: `label=disable` en `compose.local.yaml`.
   - Con Docker rootless hay que hacer `chown` desde dentro.

   El usuario comprobó en el Pixel que llega `aviso-prueba` y que `captcha.html` se abre
   con la contraseña (30/11/2026).
2. **En el NAS:** stack de ntfy, certificado, base (pregunta 1), imagen nueva, `migrar`,
   `aviso-prueba` y noVNC desde el Pixel por Tailscale.
   **ntfy en el NAS, hecho el 30/11/2026:** `cita-ntfy` sale healthy, `/v1/health`
   responde por el tailnet, el Pixel está suscrito a `cita`, `cita-estado`, `cita-prueba` y
   `nas` en el servidor propio y le llegan los mensajes de `watcher` y de `nas`.
   Problemas que salieron, ya recogidos en el README:
   - ACL de DSM en `cache/` y `lib/` (`synoacltool -del`).
   - Primera copia del certificado por un directorio temporal.
   - Un token repetido: `NTFY_TOKEN_WATCHER` y `NTFY_TOKEN_NAS` deben ser distintos.
   Después, la fase 2 de `renew-ts-cert.sh` (repo `homelab/nas-scripts`): `deploy_ct` de
   `cita-ntfy` y de `cita-watcher` (este con `supervisorctl … restart websockify`), sus
   certificados en la comprobación de caducidad y `ct:cita-ntfy:8443` y
   `ct:cita-watcher:6080` en la final.
   **Alertas del script por ntfy** (decisión del 30/11/2026): `logger -t ts-cert` no deja
   nada en ningún log de DSM. El script publicará sus alertas en un tema `nas` del ntfy de
   cita, con un usuario `nas` (solo escritura en `nas`, por token), y `ricardo` también
   podrá leer `nas`. Hay que ampliar `NTFY_AUTH_ACCESS` y `NTFY_AUTH_TOKENS` en
   `deploy/ntfy/` y suscribir el Pixel al tema.
   **Motor en el NAS, hecho el 30/11/2026** (v0.3.0):
   - El contenedor sale healthy, los 4 programas en RUNNING y noVNC con TLS.
   - `reserva.automatica = false`.
   - `aviso-prueba` llega por el ntfy del NAS y «Abrir» lleva a `captcha.html` (8423)
     desde el Pixel.
   - Problemas: valores de ejemplo en el `.env`, ahora con los reales en `.env.example`;
     `extra_hosts` por precaución; claves rotadas tras quedar a la vista en la sesión.
   - Pendiente para la v0.3.1: icono propio en `captcha.html` (Chrome enseña un instante
     el de energía).

   **Fase 2 de `renew-ts-cert.sh`, aplicada el 30/11/2026** (`nas-scripts` ff6b203):
   ntfy y cita-watcher dentro; avisos al tema `nas`; `--prueba-aviso` llega y la ejecución
   normal sale con 0.
   **Challenge de F5 en el NAS (30/11/2026).** `probar --hasta acInfo` con
   `docker compose exec`, dentro del contenedor en marcha, dio dos veces `WAF_RECHAZO`
   (challenge sin resolver, `capturas/probar-acinfo`).
   - Desde la misma IP (95.123.36.176) pasaron: el HP con la imagen antigua; el HP con la
     v0.3.0 del NAS, como root y como 10001 con la hora de Madrid; y el NAS con un
     `docker run` limpio. Queda descartado que fueran la IP, la versión de
     invisible-playwright (0.61.0 en v0.3.0), el kernel o la red del NAS.
   - Tiempos desde la sesión nueva hasta `index.html`: HP 8 s; NAS con `docker run` 17 s.
   - Hipótesis: el challenge tarda cerca de los 15 s fijos y en el contenedor en marcha se
     pasa.
   - v0.3.1: parámetro `icp.espera_challenge_s = 30` (0010) y `challenge_f5_s` en
     `consulta.detalle` y en el log, para confirmarlo.
   - Lección: invisible-playwright queda fijada en la 0.61.0 en el Dockerfile; cada build
     cogía la última.
   **v0.3.1 en el NAS (19:05):** el challenge siguió SIN resolver con 30 s de espera
   (`challenge_f5_s: 30.1`), así que la espera no era el problema.
   - En el intento fallido, antes de empezar a esperar el challenge ya habían pasado 14 s
     (pestaña nueva más carga de `index.html`). El que pasó a las 18:56 tardó 16 s en
     total.
   - Hipótesis del usuario, más precisa: el NAS va lento en esos momentos y el challenge
     de F5 (TSPD), que mide su propio tiempo, ya no se resuelve por mucho que se espere.
   - v0.3.2: `detalle.tiempos` con `navegador_s`, `carga_1m`, `index_s`, `challenge_s` y
     `challenge_paginas`, para ver dónde se va el tiempo (¿CPU, x11vnc con un visor,
     red?).
   **01/12, v0.3.2 con `vigilar` en el NAS:** primera consulta completa en `SIN_CITA`
   (12:42; navegador 18,2 s, `index.html` 10,4 s, challenge 2,4 s; carga 2,26). Se
   resolvió solo el problema `waf` con aviso: criterios 0 y 1 cumplidos y la parte D
   comprobada en real.
   - La segunda consulta (12:47, misma sesión) dio `DESCONOCIDO` «acCitar sin botón
     Aceptar»: Burgos sirve la variante de `acCitar` sin «Aceptar» (contexto.md). Apaño:
     `sesion.max_consultas = 1`.
   - v0.3.3: esa variante deja la sesión agotada y se cierra; sin `DESCONOCIDO`, breaker
     ni aviso. Además, `paso_alcanzado` ya no queda vacío en ese caso y el plan de
     `vigilar` ya no muestra el intervalo del horario, que no se usa (el ritmo lo marcan
     las franjas). Tras desplegarla, `sesion.max_consultas` puede volver a 50.
   - Con la sesión de una consulta: 12:57 y 12:59, `SIN_CITA`, challenge en 2,4–2,5 s;
     el navegador baja a 3,5–5,8 s (los 18 s solo con la caché fría tras arrancar).
     Sin nada más saliendo por la IP de casa, el challenge pasa con margen: refuerza que
     los fallos del 30/11 venían del crawler del catálogo en paralelo.
   **01/12 tarde, WAF por ritmo de sesiones nuevas.** Con una sesión por consulta y la
   franja templada (120–300 s): seis `SIN_CITA` de 12:57 a 13:14 (una sesión nueva cada
   ~3 min), `ERROR_RED` a las 13:17 (F5 frenando), `WAF_RECHAZO` a las 13:21 (rechazo),
   pausa de 15 min, `SIN_CITA` a las 13:36 y `WAF_RECHAZO` a las 13:39 (challenge que no se
   resuelve en 30 s, support ID). Lo mismo que el crawler del 30/11 (una cada ~3,5 min,
   rechazo a los ~50 min). Conclusión: F5 limita las sesiones nuevas por IP, y el
   «challenge SIN resolver» del 30/11 era la IP marcada, no la lentitud del NAS.
   - El usuario desactivó la búsqueda y subió las franjas: caliente y medianoche 300–480 s,
     templada y por defecto 300–600 s, valle igual (600–900 s).
   - v0.3.4: breaker con memoria (`breaker.memoria_s = 21600`, 0011: un éxito ya no borra
     la escalada) y log con el tipo de rechazo. La búsqueda se reactiva con ella.
   - **v0.3.4 en el NAS (14:44)**, con `sesion.max_consultas` de nuevo en 50: 14:44, 14:50,
     14:56 y 15:07 en `SIN_CITA`, sin WAF, al ritmo de las franjas (6 min en la templada,
     11 en la valle). `repetible`: `false` en las dos primeras (sesión cerrada) y `true` en
     las otras dos; la de las 15:07 se hizo en la misma sesión (sin navegador ni
     `index_s`, challenge de 1,4 s). Burgos alterna las dos variantes de `acCitar`.
   - 15:31, `WAF_RECHAZO` (challenge sin resolver, breaker de 30 min por la memoria): la
     sesión de las 14:56 llegó a `sesion.max_s` (1800) tras 3 consultas buenas (las dos
     repeticiones, con challenge de 1,4 s) y el navegador nuevo cayó. F5 castiga los
     navegadores nuevos, no las consultas de uno abierto. El usuario subió
     `sesion.max_s` a 7200.
   - v0.3.5: `sesion.repetir_sin_aceptar` (0012, nace en `false`): en la variante «sin
     cl@ve», `GET index.html` en la misma pestaña en vez de un navegador nuevo
     (`detalle.vuelta`); `paso_alcanzado = index.html` si F5 para en la primera página
     (antes «en None»); `tini` como PID 1 (fuera los «reaped unknown pid» del log).
     Prueba: con el breaker cerrado, `./cita parametro fijar sesion.repetir_sin_aceptar
     true` y mirar que tras una variante «sin cl@ve» la siguiente consulta no diga «sesión
     nueva en ICP» y termine en `SIN_CITA`.
   **Criterios cumplidos el 01/12:** 0 y 1 (arriba); 3 (aviso de prioridad 5 suena con
   «No molestar»: en el Pixel, Ajustes → Modos → No molestar → Apps → ntfy, solo el canal
   de prioridad máxima); 4 (8422/8423 publicados solo en la IP del tailnet; sin respuesta
   desde la LAN ni desde internet); 5 (NIE y nombre: ningún fichero en `cita-watcher/`
   sin `citas/` ni en `ntfy/`, `pgdata` y copias incluidas, y 0 en los logs).
   Quedaban: 2 (7 días de `vigilar`, desde el 01/12 a las 14:44, ≈ 08/12), 6 (reinicio del
   NAS, aplazado) y el relevo del CAPTCHA desde el NAS antes de `reserva.automatica =
   true`. Limpieza del NAS (`pgdata-v0.1.0`, `compose.yaml.v0.1.0` y `.env.v0.1.0`)
   hecha el 01/12; las suscripciones a ntfy.sh del Pixel se quedan hasta pasar a otros
   procedimientos. 17:14 `ERROR_RED` (por «aceptar», F5 frenando) y 17:26 `WAF_RECHAZO`
   con breaker de 60 min: búsqueda desactivada hasta el 02/12 a las 07:30 para que la IP
   descanse; se reactiva con `sesion.repetir_sin_aceptar = true`.
   **Cerrado el 15/12/2026:** relevo desde el NAS verificado el 03/12; los criterios 2 (7
   días de `vigilar`) y 6 (reinicio del NAS), dados por probados por el usuario.
3. **Con ICP, lo lanzas tú**, con la PoC del HP parada: `probar --hasta acInfo` desde el
   NAS; después `probar` completo; después `vigilar` con una búsqueda real.
4. **Criterios de aceptación de la etapa 1**, del 0 al 6: entre otros, 7 días de `vigilar`
   sin huecos inexplicados, un aviso que salta el «No molestar», los puertos cerrados
   desde fuera del tailnet, `grep` del NIE sin resultados y vuelta sola tras reiniciar el
   NAS.

## Tests

- `arranque.sh`: sin `VNC_PASSWORD` no prepara VNC; con ella, la carpeta web lleva
  `captcha.html`. Se prueba sin red ni ICP.
- `supervisord.conf`: los cuatro programas, en orden, con `DISPLAY=:99` en `vigilar`.
- Deduplicación y resumen diario (si entra): unitarios y de integración.
- Los escribe Claude y los lanzas tú. El CI sigue sin llamar a servicios externos.

## Decisiones (29/11/2026, respuestas del usuario)

1. **Base del NAS: se borra y se empieza de cero** (la de la v0.1.0 solo tenía datos de
   prueba del paso 1a). Antes, una copia con `pg_dump` por si acaso.
2. **Certificado: el patrón de energia-monitor.** `certs/server.crt` y `certs/server.key`
   del nombre del NAS en el tailnet (`tailscale cert`), dueño 10001, `certs` 0750, el
   certificado 0444 y la clave 0400, montados en solo lectura en `/certs`. Renovación con
   `/volume1/scripts/renew-ts-cert.sh` y `deploy_ct <carpeta> <contenedor>`; por eso los
   contenedores llevan nombre fijo (`cita-watcher` y `cita-ntfy`). Arranque del NAS tras
   `tailscale0`, con el remedio que ya usa energia-monitor.
   - **Resuelto con un solo script** (30/11/2026): `deploy_ct` admite una orden opcional que
     se ejecuta con `docker exec` en lugar del `docker restart`. Se añaden al script
     energia-monitor (no estaba), ntfy y cita-watcher, y las comprobaciones de 8421–8423.
   - **`deploy_ct` hace `docker restart`** (30/11/2026). Vale para `cita-ntfy`; en el
     watcher cortaría una reserva en curso. Para `cita-watcher`, una variante que instala
     el certificado igual y después solo lanza
     `docker exec cita-watcher supervisorctl -c /etc/supervisor/cita-watcher.conf restart websockify`
     (websockify no recarga el certificado solo; `vigilar` no se toca). Va en el README.
   - **DNS sin confirmar** (30/11/2026). Dentro del contenedor, `getent hosts` del nombre
     del tailnet da direcciones IPv6 que no son las del NAS. Se fija con `extra_hosts`
     (`rdv-nas.tail1aac93.ts.net:${NOVNC_BIND}`) por precaución.
     - El `URLError` de `aviso-prueba` no venía de ahí: `NTFY_URL` se había quedado con el
       valor de ejemplo de `.env.example`.
     - Desde entonces `.env.example` trae los valores reales del NAS.
3. **Deduplicación de avisos ahora; resumen diario más adelante.**
4. **`reserva.automatica = false` en el NAS** hasta probar desde allí el relevo completo
   con una cita real. **Encendida el 03/12/2026**: el HAY_CITA de las 00:00 (badajoz-huella)
   se perdió porque desde el móvil no se pudo elegir la sede por noVNC; la próxima cita
   será la prueba del relevo desde el NAS. Con la v0.3.5 (sin 0014), esa sesión dejó la
   búsqueda sin consultar 7 h 36 min, hasta reiniciar `vigilar`.
   **Relevo verificado el 03/12/2026** con dos HAY_CITA seguidos de badajoz-huella:
   - 07:37: el watcher llegó solo al CAPTCHA; ICP rechazó los tres CAPTCHA escritos desde
     el móvil y se perdió la cita a los 5 min. Causa probable: la caja de `captcha.html`
     conservaba el texto anterior y lo que llegaba a ICP no era lo que se veía. Arreglado
     en `captcha.html`: la caja se vacía sola con cada CAPTCHA nuevo (cambia `zona.json`)
     y «Borrar» vacía el campo de ICP entero. Además, `reserva.captcha_quieto_s` y
     `reserva.captcha_min_caracteres` a 5.
   - 07:47: **cita RESERVADA**. La persona tocó «Siguiente» por noVNC; el watcher, con el
     diálogo ya abierto, se rendía, y la persona pulsó «Sí». Corregido: si el diálogo ya
     está abierto, el watcher pulsa el «Sí».
