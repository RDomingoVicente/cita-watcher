# Etapa 1: monitor funcional

Objetivo: el sistema funciona de extremo a extremo en el NAS. Consulta ICP en su ventana,
registra cada consulta, **reserva sola** cuando hay cita (decisión del 25/11/2026), avisa
por ntfy y, si la reserva para, deja la sesión lista en noVNC. Sin dashboard ni métricas: solo lo necesario para
que funcione y para no perder datos.

Se hace en cinco pasos (1a–1e). Cada uno se presenta como plan, se aprueba, se implementa
y se revisa antes de pasar al siguiente.

## E1.1 Titulares y búsquedas (datos dinámicos)

Los datos de la persona para la que se pide la cita se gestionan desde la CLI, sin
reconstruir ni reiniciar. La CLI y `vigilar` son procesos independientes que comparten
PostgreSQL: la CLI escribe y termina; `vigilar` relee las búsquedas al empezar cada ciclo.

### Modelo: tres niveles

1. **Titular**: NIE y nombre (cifrados) y nacionalidad (en claro: no identifica a nadie y
   se compara con el catálogo `pais_icp`), identificados por un **alias**. El alias es lo
   único que aparece en logs, avisos, ficheros y listados.
2. **Búsqueda**: une un alias con un perfil de trámite (p. ej. `burgos-huella-tie`). Un
   alias puede tener varias búsquedas.
3. **Horario**: días, franja, intervalo y jitter de cada búsqueda, **con vigencia**. Cada
   cambio cierra el horario vigente y abre uno nuevo; el anterior queda en el histórico
   para saber qué horario regía en cada consulta. Puede haber como mucho un horario
   **programado** (con inicio futuro) a la vez.

### Órdenes

```
# Titulares
cita titular alta                                  # pide alias, NIE, nombre y nacionalidad por consola
cita titular listar                                # alias, NIE (Z12*****X) y nombre (M*** G***) enmascarados,
                                                   # nacionalidad, nº de búsquedas
cita titular baja <alias>                          # borra sus datos (DELETE real) y desactiva sus búsquedas;
                                                   # confirmación escribiendo el alias

# Búsquedas
cita busqueda alta --nombre <n> --perfil <perfil> --titular <alias>   # nace inactiva hasta tener horario
cita busqueda listar [--titular <alias>]
cita busqueda activar <n>
cita busqueda desactivar <n>                       # pausa una búsqueda; conserva titular y horario
cita busqueda desactivar --titular <alias>         # pausa todas las búsquedas de un alias
cita busqueda activar --titular <alias>            # reanuda todas las que tengan horario (vigente o programado);
                                                   # las demás se saltan con su motivo

# Horarios
cita busqueda horario <n> --dias 1-5 --desde 08:00 --hasta 14:30 [--intervalo 12 --jitter 4]
                                                   # efectivo desde ahora; --efectivo "AAAA-MM-DD HH:MM" (hora de
                                                   # Madrid, futuro) para programarlo
cita busqueda horario <n> --cancelar-programado    # borra el horario programado que no llegó a regir
                                                   # y reabre el anterior
cita busqueda horarios <n>                         # histórico de horarios con su vigencia y estado
                                                   # (histórico, vigente, programado)
```

`cita` es el script `deploy/cita` del repo, que se copia junto al compose en el NAS:

```sh
#!/bin/sh
# Atajo: ./cita <orden> ...  →  docker compose exec watcher python -m cita_watcher <orden> ...
cd "$(dirname "$0")" && exec docker compose exec watcher python -m cita_watcher "$@"
```

Ejemplo completo en el NAS (como root, en /volume1/docker/cita-watcher):

```sh
./cita titular alta                                # alias: db-huella
./cita busqueda alta --nombre huella-burgos-db --perfil burgos-huella-tie --titular db-huella
./cita busqueda horario huella-burgos-db --dias 1-7 --desde 07:00 --hasta 23:00 --intervalo 20 --jitter 5
./cita busqueda activar huella-burgos-db
```

### Reglas

- Los datos personales se piden con `input()`, nunca como argumentos (no quedan en el
  historial ni en `ps`). Antes de guardar se muestran y se pide confirmación escribiendo
  «si»: el NIE enmascarado y el nombre **en claro** (ICP exige que coincida exactamente y
  lo comprueba quien lo acaba de escribir). Es la única salida con el nombre en claro;
  nunca en logs ni listados.
- Alias y nombre de búsqueda: minúsculas, cifras y guiones, hasta 40 caracteres. El alias
  no puede parecer un número de documento ni contener parte del NIE o del nombre.
- Un NIE ya dado de alta con otro alias se rechaza.
- `titular baja` pide confirmación escribiendo el alias. Las búsquedas del titular quedan
  desactivadas y con `titular_id` a NULL (evento `titular_baja`); las consultas, que
  apuntan a la búsqueda, se conservan. Una búsqueda sin titular no se puede activar.
  Tras el commit se ejecuta `VACUUM titular`, que limpia las tuplas muertas pero **no es
  un borrado seguro** (puede quedar rastro en el WAL, en el disco o en copias): la
  protección de los datos es el cifrado.
- Una búsqueda sin horario vigente ni programado no se puede activar.
- Horarios:
  - `--efectivo` se interpreta en hora de Madrid y debe ser futuro; las horas inexistentes
    o ambiguas por el cambio de hora se rechazan.
  - Si ya hay un horario programado, cualquier nuevo `busqueda horario` se rechaza con un
    mensaje que indica cómo cancelarlo. `--cancelar-programado` borra esa fila (es el
    único caso en que se borra un horario) y reabre el que regía antes. Si era el único
    horario y la búsqueda está activa, se exige desactivarla antes.
- `--dias` admite rangos y listas ISO (`1-5`, `1,3,5`, `6-7`). `--desde < --hasta` dentro
  del mismo día (no se admiten franjas que crucen la medianoche en la etapa 1).
- `--intervalo` y `--jitter` son legado y opcionales desde el 02/12/2026 (por defecto 5 y 0):
  ya no marcan la cadencia (la marcan las franjas). Si se dan:
- `--intervalo` mínimo 5 (lo exige la tabla `busqueda_horario`; ya no es el mínimo global, que
  desde el 24/11/2026 es `intervalo.minimo_s`, ≥ 20 s desde el 01/12) y `--jitter` < `--intervalo`. Si
  `intervalo − jitter` < 5 se avisa (sin bloquear): el cliente de ICP impone el mínimo.
- Toda orden que cambie titulares, búsquedas u horarios termina con
  `NOTIFY cita_busquedas` (ver E1.4), dentro de la misma transacción: solo se entrega si
  hay commit. Una orden que no cambia nada (activar una ya activa) no avisa.
- Todas las órdenes, salvo `migrar`, comprueban antes que el esquema es el que espera la
  imagen y, si no, terminan con error.
- Validación al dar de alta:
  - NIE: formato `[XYZ]\d{7}[A-Z]` y letra de control (módulo 23).
  - Nacionalidad: debe existir en el catálogo `pais_icp`, cargado desde el HTML del
    desplegable de `acEntrada` (fixture), sin distinguir mayúsculas; se guarda con la
    grafía del catálogo. Mientras el catálogo esté vacío: **no verificado**, texto libre
    con aviso.
  - Nombre: tal como figura en el documento; se guarda sin normalizar (solo se quitan los
    espacios de los extremos). ICP exige que NIE, nombre y nacionalidad coincidan
    exactamente.
- Cifrado: `pgp_sym_encrypt` de pgcrypto (AES-256) con la clave `CITA_CLAVE_DATOS`
  (`.env`, mínimo 16 caracteres). La clave y los datos viajan como parámetros, nunca en el
  texto del SQL. El descifrado en claro hacia Python se hace solo para rellenar
  `acEntrada`. `titular listar` descifra y enmascara **dentro de PostgreSQL**: a Python
  solo llega la máscara. El alta y el listado fallan si la clave no descifra los
  titulares ya existentes (evita mezclar claves).
- En logs, notificaciones y ficheros, la búsqueda se identifica por su nombre o por el
  alias del titular, nunca por sus datos.

## E1.2 Perfiles de trámite

`perfiles/<id>.toml`, uno por combinación de provincia y trámite (desde la 2f-1, 14/12/2026, en
la base: tablas `perfil` y `perfil_version`; los TOML quedan como semilla):

```toml
id = "burgos-huella-tie"
provincia = "Burgos"               # texto de la opción en index.html
grupo_tramite = "policia"          # policia | extranjeria (desplegable de citar)
documento = "nie"
campos = ["nie", "nombre", "nacionalidad"]

[oficina]
codigo = "99"
texto = "Cualquier oficina"

[tramite]
codigo = "4010"
texto = "POLICÍA-TOMA DE HUELLAS (EXPEDICIÓN DE TARJETA) INICIAL, RENOVACIÓN, DUPLICADO Y LEY 14/2013"
```

Cada desplegable se selecciona por código (el `value` de la opción) y se verifica su texto
visible; si no coinciden, `DESCONOCIDO` antes de enviar nada. El grupo del trámite se
localiza por la etiqueta visible de su desplegable («TRÁMITES POLICÍA NACIONAL»), no por su
índice. La nacionalidad se selecciona por el código de `pais_icp`. Un trámite nuevo es un
perfil más sus fixtures; solo se toca código si aparece una página de un tipo nuevo. Solo
se admite el prefijo `/icpplus/` hasta tener fixtures de otras provincias.

## E1.3 Modelo de datos (migración 0001)

Implementado en `db/migrations/0001_inicial.sql` (paso 1a). Resumen:

```sql
CREATE EXTENSION IF NOT EXISTS pgcrypto;
CREATE EXTENSION IF NOT EXISTS btree_gist;       -- para el EXCLUDE de busqueda_horario

titular        (id, alias UNIQUE, nie_cif bytea, nombre_cif bytea, nacionalidad (en claro), creado)
busqueda       (id, nombre UNIQUE, perfil, titular_id → titular ON DELETE SET NULL,
                activa, creada, ultima_consulta timestamptz;
                CHECK (NOT activa OR titular_id IS NOT NULL))
busqueda_evento (id, busqueda_id, instante, evento CHECK ('alta','activada','desactivada',
                'titular_baja'), origen)          -- histórico de activaciones y pausas
busqueda_horario (id, busqueda_id, vigencia tstzrange '[)' con inicio finito,
                dias smallint[] CHECK (dias <@ '{1,2,3,4,5,6,7}'::smallint[] AND cardinality(dias) > 0),
                desde time, hasta time CHECK (desde < hasta), intervalo_min CHECK >= 5,
                jitter_min CHECK (>= 0 AND < intervalo_min), creado;
                EXCLUDE USING gist (busqueda_id WITH =, vigencia WITH &&))
consulta       (id bigint identity, busqueda_id, horario_id → busqueda_horario (qué horario
                regía; NULL en una prueba sin horario), inicio, fin timestamptz,
                estado text CHECK (los 8 estados), paso_alcanzado, ip_salida inet, asn int,
                support_id, mensaje, html_ref, detalle jsonb)
cita_ofertada  (id, consulta_id, oficina, fecha date NULL, hora time NULL, texto)
sesion_reserva (consulta_id PK, abierta, cerrada timestamptz,
                resultado CHECK ('confirmada','sin_confirmacion','cancelada'), dir_capturas)
cita_reservada (id, consulta_id, localizador, fecha_cita, hora_cita, oficina, reservada,
                origen CHECK ('detector','manual'))
breaker_evento (id, abierto, cerrado timestamptz, causa, espera interval)
pais_icp       (codigo PK, nombre UNIQUE)            -- 0002: 205 países de acEntrada
icp_recorrido  (id, inicio, origen CHECK ('vigilar','probar'), busqueda_id)  -- 0002
schema_migrations (version, nombre, hash, aplicada)  -- la crea `migrar`

-- Vistas (legibles por cita_ro; base para Grafana en la etapa 2). Exponen el alias del
-- titular, nunca un campo cifrado:
v_consulta              -- consulta + búsqueda + perfil + alias, hora local, duración
v_disponibilidad_franja -- búsqueda × día de la semana × tramo de 15 min (Europe/Madrid):
                        -- n, n_hay_cita, pct_hay_cita; solo consultas concluyentes
                        -- (SIN_CITA o HAY_CITA)
v_cita_reservada        -- cita_reservada + búsqueda + alias
```

`consulta` tiene una fila por ciclo, sea cual sea el estado, incluido `PREVIA_FALLIDA`.
`titular` no es legible por `cita_ro`. Los permisos de `cita_ro` se conceden tabla a tabla,
sin `ALTER DEFAULT PRIVILEGES`, para que ninguna tabla con datos personales quede legible
por accidente: cada migración nueva concede los suyos, y un test comprueba que `cita_ro`
lee todas las tablas y vistas salvo `titular` y no puede escribir en ninguna.

Migraciones: `migrar` guarda el sha256 de cada fichero (con finales de línea normalizados)
y se niega a migrar si una migración aplicada ha cambiado o si la base tiene migraciones
que la imagen no conoce. No se migra al arrancar (ver `deploy/README.md`).

La vigencia de los horarios es `tstzrange` y no `daterange` (a diferencia de los
parámetros de energia-monitor) porque en la fase de focalización se cambia el horario
dentro del mismo día. Cambiar un horario es una transacción: cerrar el vigente en el
instante efectivo y abrir el nuevo desde ese instante. El EXCLUDE garantiza que nunca hay
dos vigentes a la vez. Como un horario solo se cierra al abrir el siguiente (o se reabre al
cancelar el programado), el último horario de una búsqueda siempre queda abierto.

## E1.4 Ciclo de vigilancia (`vigilar`)

1. Leer de PostgreSQL las búsquedas activas con su horario vigente (nunca se guardan en
   memoria entre ciclos). Elegir, entre las que están dentro de su ventana y han cumplido
   su intervalo, la de `ultima_consulta` más antigua. Si ninguna, dormir hasta la próxima
   ventana. Las búsquedas se atienden en serie: nunca dos recorridos a la vez.
   Mientras duerme, `vigilar` escucha `LISTEN cita_busquedas`; al recibir un aviso,
   recalcula el plan. Una desactivación surte efecto al momento (si hay una sesión de
   reserva de esa búsqueda abierta, no se cierra: la persona puede estar reservando). Un
   alta se atiende en la primera ocasión que permitan su ventana y el mínimo global.
2. Respetar el intervalo mínimo global (`intervalo.minimo_s`; eran 5 min fijos hasta el 24/11/2026) y el breaker.
3. Comprobación previa: IP de salida (ipify) → ASN (RIPEstat, cacheado por IP) = 3352.
   Si falla o no se puede verificar: `PREVIA_FALLIDA`, aviso deduplicado a `cita-estado`.
4. Recorrido con Playwright (contexto persistente, pestaña nueva, pausas de 2–6 s entre
   pasos). Cada paso valida el texto esperado antes de continuar.
5. Clasificar, guardar la fila en `consulta` y, si procede, `cita_ofertada` (lo visible
   en la página, sin avanzar).
6. Actuar:

| Estado | Acción | Aviso |
|---|---|---|
| `SIN_CITA` | Cerrar pestaña | — |
| `HAY_CITA` | Reserva automática (E1.5); si para, `sesion_reserva` abierta para la persona; ciclos de la búsqueda en pausa | `cita`, prioridad 5: «CITA RESERVADA» o «reserva parada» + enlace a noVNC |
| `WAF_RECHAZO` | Breaker: 60 min, ×2 hasta 480 | `cita-estado`, prioridad 4, al abrir y al cerrar |
| `CAPTCHA`, `SESION_CADUCADA`, `DESCONOCIDO` | Guardar HTML ofuscado; breaker 60 min | `cita-estado`, prioridad 4 |
| `ERROR_RED` | Siguiente ciclo normal; 3 seguidos → aviso | `cita-estado`, prioridad 3 |

7. Calcular el siguiente ciclo: intervalo ± jitter del horario vigente.

Además, un resumen diario a las 21:00 en `cita-estado`: ciclos, desglose por estado,
breaker e IP de salida.

## E1.5 Reserva automática y sesión de reserva

**Cambio de diseño (25/11/2026, decisión del usuario):** ante `HAY_CITA` el watcher
completa la reserva solo (`icp/reserva.py`, migración 0005). Antes el watcher solo
observaba y reservaba la persona; eso queda como alternativa cuando la reserva para.

- Requisitos: `reserva.automatica` = true (tabla `parametro`), titular con móvil y correo,
  el titular no tiene ya una cita de hoy en adelante y ninguna otra búsqueda suya está
  reservando (advisory lock por titular).
- Misma pestaña y misma sesión que la consulta; el cliente pasa a **modo reserva**, que
  admite además `urls.PAGINAS_RESERVA` (acVerFormulario verificada; el resto NO).
- Paso a paso según docs/contexto.md, «Reserva»: oficina de la consulta, móvil y correo
  del titular, **primer hueco**, conformidad y «Confirmar». Se aceptan los `confirm()` de
  la página (se registran ofuscados).
- Comprobaciones antes de cada clic; si algo no cuadra, **para** (sin reintentos ni
  caminos alternativos): `sesion_reserva` (modo `automatica`) queda abierta con `paso` y
  `detalle` y la sesión se deja a la persona.
- Páginas 1–4: HTML ofuscado (también móvil y correo) en `capturas/…-RESERVA-<estado>/`.
  Desde «Confirmar»: justificante **sin ofuscar**, HTML y PNG, en
  `citas/<AAAAMMDD-HHMMSS>-<búsqueda>/` con 0700/0600.
- Resultado: `RESERVADA` (página final reconocida) → `cita_reservada` (origen
  `automatica`), `sesion_reserva.resultado = 'confirmada'`, se desactivan **todas** las
  búsquedas del titular y se cierra la sesión. `SIN_CONFIRMACION` (se pulsó «Confirmar»
  pero la página final no se reconoce) → búsquedas del titular desactivadas, sesión
  abierta y aviso «REVISAR». `PARADA` → sesión abierta para la persona.
- `probar` hace lo mismo (es una consulta como las de `vigilar`).

### Sesión de reserva humana (si la reserva automática para)

- El watcher deja de interactuar y **solo observa** el contexto del
  navegador: navegaciones, pestañas nuevas y descargas.
- Cada página que se carga durante la sesión se guarda en
  `citas/AAAA/MM/<consulta_id>/NN-<pagina>.html` y `.png` (página completa), **sin
  ofuscar**: es el justificante. Las descargas (PDF) van al mismo directorio.
- Detector de confirmación (heurístico, **no verificado**): «Paso 5 de 5» o presencia de
  localizador o justificante. Si se detecta: `cita_reservada` (origen `detector`) y
  `sesion_reserva.resultado = 'confirmada'`.
- A los 15 min, o al detectar la confirmación más 2 min: cerrar la pestaña, cerrar la
  sesión y reanudar los ciclos (salvo que la búsqueda se desactive).
- Si el detector no reconoce la confirmación, se registra a mano:
  `python -m cita_watcher cita registrar --consulta <id> --localizador ... --fecha ... --hora ... --oficina ...`
- Tras la primera reserva real, sus páginas pasan a ser fixtures (ofuscadas) y el detector
  se fija con tests.

## E1.6 Contenedor y despliegue

- **Imagen:** base `mcr.microsoft.com/playwright/python` (Ubuntu noble, Firefox incluido),
  versión y digest fijados. Se añaden `xvfb`, `x11vnc`, `novnc`, `websockify` y
  `supervisor`. Etapas `base`, `test` y `runtime`; usuario `app` 10001.
- **supervisord:** Xvfb, x11vnc (`-localhost -rfbauth`), websockify con `--cert/--key`
  (certificado de Tailscale en `certs/`, patrón de energia-monitor) y `vigilar`.
- **compose** (`/volume1/docker/cita-watcher`):
  - `db` (postgres:17-trixie con el mismo digest que energia-monitor; 127.0.0.1:5435);
  - `watcher` (puerto `${NOVNC_BIND}:8423:6080`);
  - volúmenes `pgdata`, `perfil-firefox`, `citas`, `capturas` y `certs:ro`.
- **Stack ntfy aparte** (`deploy/ntfy/`): `compose.yaml` y `server.yml` con
  `listen-https` en `${NTFY_BIND}:8422`, `auth-default-access: deny-all`, usuarios
  `ricardo` (lectura `cita*`) y `watcher` (escritura `cita*`, por token).
- **`.env`:** `HARBOR_REGISTRY`, `HARBOR_PROJECT=cita`, `WATCHER_TAG`, `POSTGRES_PASSWORD`,
  `CITA_RO_PASSWORD`, `CITA_CLAVE_DATOS`, `NTFY_URL`, `NTFY_TOKEN`, `NOVNC_BIND`,
  `NOVNC_URL`, `VNC_PASSWORD`, `ASN_ESPERADO=3352`.
- **Arranque del NAS:** añadir `cita-watcher` y `ntfy` a la tarea de DSM que espera a
  `tailscale0`.
- **CI:** calcado del de energia-monitor (`wsl-win11`): `test`, `integration` (PostgreSQL
  efímero) e `image` en tags `v*` → `$REGISTRY/cita/watcher`.
- **Healthcheck:** `python -m cita_watcher salud` (base de datos accesible, migración
  esperada y último ciclo dentro de lo previsto si hay ventana activa).

## E1.7 Contenido de los avisos (ntfy)

Sin datos personales; la búsqueda se identifica por su nombre.

| Topic | Cuándo | Prioridad | Título | Cuerpo y acciones |
|---|---|---|---|---|
| `cita` | `HAY_CITA` | 5 | `HAY CITA · <búsqueda>` | Oficinas o fechas visibles, «Sesión abierta hasta HH:MM»; captura adjunta (recortada a la zona de resultados); acción `view` «Abrir sesión» → `NOVNC_URL` |
| `cita` | Plazo de la persona agotado tras `HAY_CITA` (`reserva.relevo_max_s`, 0014) | 4 | `PLAZO AGOTADO · <búsqueda>` (`· revisa` si la reserva había empezado) | Sesión cerrada; vuelve a vigilar, o búsquedas del titular en pausa |
| `cita` | Confirmación detectada | 3 | `Cita confirmada · <búsqueda>` | Fecha, hora, oficina y localizador |
| `cita-estado` | Breaker abierto o cerrado | 4 / 2 | `ICP bloqueado` / `ICP de nuevo accesible` | Causa, `support_id`, próxima consulta |
| `cita-estado` | `PREVIA_FALLIDA` (nuevo/resuelto) | 4 / 2 | `Salida no verificada` / `Salida verificada` | IP y ASN obtenidos |
| `cita-estado` | `CAPTCHA`, `SESION_CADUCADA`, `DESCONOCIDO` | 4 | `Página inesperada · <búsqueda>` | Estado, paso y ruta del HTML ofuscado |
| `cita-estado` | 3 `ERROR_RED` seguidos | 3 | `Sin conexión con ICP` | Último error |
| `cita-estado` | Diario 21:00 | 2 | `Resumen del día` | Ciclos por búsqueda y estado, breaker, IP de salida |
| `cita-prueba` | `probar --una-vez` | 3 | `PRUEBA · <estado>` | Igual que el aviso real equivalente |

Deduplicación igual que la vigilancia de energia-monitor: un aviso al aparecer y otro al
resolverse; un problema que sigue activo se recuerda una vez al día. Si ntfy no responde, el
fallo se registra en el log y en `consulta.detalle`, y el ciclo sigue: no se reintenta
en bucle.

## E1.8 CLI de pruebas (para el usuario)

```
python -m cita_watcher previa                                  # solo comprobación de salida
python -m cita_watcher probar --busqueda <n> --hasta acInfo    # sin enviar datos personales
python -m cita_watcher probar --busqueda <n> --una-vez         # recorrido completo, aviso a cita-prueba
python -m cita_watcher probar ... --guardar-html               # HTML ofuscado de cada paso → capturas/
```

`probar` respeta el intervalo mínimo global igual que `vigilar`.

## Pasos

- **1a. Esqueleto y datos:** repo, Dockerfile, CI, compose, `deploy/cita`, migración
  0001, `migrar`, CLI completa de titulares, búsquedas (incluido `--titular`) y horarios
  con vigencia, cifrado y `NOTIFY cita_busquedas`; `vigilar` provisional (solo escucha
  los avisos y registra el plan) y `salud` (base y esquema). Tests: letra de control del
  NIE, cifrado de ida y vuelta, enmascarado, cambio de horario (cierre y apertura sin
  solape, efectivo futuro, cancelación del programado), activar sin horario rechazado,
  `titular baja` borra los datos y deja sus búsquedas con `titular_id` NULL conservando
  sus consultas, y que ningún listado ni log contiene el NIE o el nombre en claro.
  **Hecho y revisado. v0.1.0 desplegada en el NAS el 21/11/2026**: prueba de humo con un
  titular ficticio (arranque sin esquema, `migrar`, alta con terminal real, búsqueda,
  horario, activar y desactivar con aviso a `vigilar`, `salud`, permisos de `cita_ro`, 0
  coincidencias del NIE y del nombre en logs y `pg_dumpall`, baja) y base reiniciada.
  Sin probar: el login de `cita_ro` con contraseña (la prueba fue por el socket local).
- **1b. ICP sin red:** cliente con lista cerrada, perfiles, flujo con Playwright contra
  fixtures (`page.route`), clasificador con `html.parser`, ofuscación y test de «sin datos
  personales en logs».
  - ~~**Requisito del usuario:** HTML de cada página y HAR del recorrido manual.~~ Hecho
    (fixtures en tests/fixtures/icp/, .js extraídos con `herramientas/extraer_har.py`,
    secuencia en docs/icp-peticiones.md).
  - **Hecho (sin commit):** migración 0002 (`pais_icp` con código y nombre,
    `icp_recorrido` para el intervalo mínimo global en PostgreSQL), perfil con código y
    texto, lista cerrada (`icp/urls.py`), cliente (`icp/cliente.py`), análisis de páginas,
    clasificador, ofuscación y sus tests; reglas estáticas (sin `go_back`, `reload`,
    scripts de inicio, stealth ni proxies).
  - **Hecho (sin commit):** flujo con los botones reales (`icp/flujo.py`) contra las
    fixtures y los .js, espera del challenge de F5 (~15 s), navegador con perfil nuevo
    por recorrido y el intermedio de RapidSSL que ICP no envía (`icp/navegador.py`,
    docs/contexto.md, «Certificado de ICP») y `herramientas/prueba_icp_real.py` (prueba
    manual del usuario, provisional hasta `probar`).
  - **Pendiente:** en las fixtures, «Solicitar Cita» navega a `acCitarB` (fuera de la
    lista cerrada) y el test del recorrido completo falla. Se decide con la fase 2 de
    `prueba_icp_real.py` contra ICP real. Fase 1 (22/11/2026): primero `ERROR_RED`
    `SEC_ERROR_UNKNOWN_ISSUER` (resuelto con el perfil); después `DESCONOCIDO` por una
    variante del challenge (el cargador de F5), ya reconocida. **Repetida: llega a
    `acInfo`** (challenge en dos fases resuelto solo, ~15 s). Falta la fase 2 (hasta
    `acCitar`, con NIE y nombre), que espera al consentimiento de la titular.
  - **Pendiente:** `test_cliente.py::test_navegacion_fuera_de_la_lista_se_aborta_y_detiene`
    falla a veces: peticiones permitidas antes de la parada llegan al servidor de
    fixtures después de medir `antes` (carrera del test, no del filtro).
  - **Pendiente:** `test_red_local_se_aborta_como_conexion_rechazada` (192.168.1.10).
- **1c. Vigilancia:** comprobación previa, planificador, breaker, registro en `consulta`,
  `vigilar`, `probar` y `salud`.
  - **Cambio de diseño (24/11/2026, decisión del usuario):** fuera el intervalo fijo de
    5 min. Cadencia por franjas en la tabla `parametro` (migración 0004): caliente L–V
    07:58–09:30 y 10:55–12:30 cada 22–43 s; templada 06:30–07:58 cada 120–300 s; valle
    15:00–06:30 y fines de semana cada 600–900 s; el resto, `frecuencia.por_defecto`
    (templada). Suelo global `intervalo.minimo_s` = 20 s. Breaker 15 min ×2 hasta 2 h;
    `ERROR_ICP` sin breaker (aviso a los 3 seguidos). `busqueda_horario` pasa a ser solo
    la ventana de actividad. CLI: `parametro listar` / `parametro fijar`.
  - **Sesión reutilizada:** en acCitar «sin cita», «Aceptar» hace `POST index.html` (su JS
    cambia la acción `salirInicio` del formulario) y el recorrido se repite en la misma
    pestaña. **Verificado a mano contra ICP real el 24/11/2026** (3 repeticiones sin
    sesión caducada). `flujo.repetir()` e `icp/sesion.py`.
  - **Fase A hecha y probada** (248 unitarios, 80 de integración). **Fase B escrita**:
    `icp/sesion.py`, `recorrido.py`, `vigilar` real, `probar`, `salud` ampliado; pendiente
    de tests y de la primera prueba real (`probar`, luego `vigilar`).
  - **`probar` verificado contra ICP real (25/11/2026):** hasta `acInfo` y completo
    (`SIN_CITA` en `acCitar`, consulta registrada, HTML ofuscado sin NIE real).
  - **`HAY_CITA` verificado (24–25/11/2026):** 5 de 142 consultas nocturnas, todas entre
    23:59 y 00:30; fixtures 06c (Burgos) y 06d (Badajoz).
  - **Sin verificar:** cuánto aguanta una sesión de ICP y el comportamiento de la sesión
    reutilizada con Playwright.
- **1c-bis. Reserva automática (25/11/2026, decisión del usuario):** migración 0005
  (`cita_reservada.origen` `automatica`, `sesion_reserva.modo/paso/detalle`, parámetros
  `reserva.automatica` y `reserva.max_s`), `icp/reserva.py`, modo reserva en el cliente y
  la lista cerrada, `Sesion.reservar`, `datos/citas.py` (bloqueo por titular, sesión y
  cita) y reacción a `HAY_CITA` en `recorrido.py`. Paso 1 verificado; pasos 2–5 **no
  verificados** (ver E1.5). Tests: los escribe y lanza el usuario.
- **1d en la PoC (27/11/2026, adelantado):** relevo humano en el CAPTCHA del paso 3
  (`icp/reserva.py`: marca el primer hueco, avisa y espera; no pulsa «Siguiente» ni
  «Sí»), `avisos.py` (ntfy.sh, temas `<NTFY_TEMA>`, `-estado`, `-prueba`; orden
  `aviso-prueba`), avisos de HAY_CITA/reserva/WAF/rachas en `recorrido.py`, migración
  0006 (`reserva.espera_persona_s` = 900), noVNC en el HP por Tailscale
  (`herramientas/vigilar.sh` y `arranque-poc.sh`), fixtures reales 07 y 08. Sin
  deduplicación ni resumen diario (quedan para el NAS).
- **1d. Avisos y sesión:** stack ntfy, notificador, resumen diario, noVNC con TLS, sesión de
  reserva con captura de páginas y `cita registrar`.
- **1e. Despliegue y aceptación en el NAS.**

## Criterios de aceptación

0. Con el contenedor arrancado: `./cita titular alta`, `busqueda alta`, `busqueda horario`
   y `busqueda activar` hacen que `vigilar` atienda la búsqueda sin reiniciar nada;
   `busqueda desactivar --titular <alias>` la para al momento (visible en el log).
1. `probar --una-vez` lanzado por el usuario termina en `SIN_CITA` (o `HAY_CITA` con su
   reserva) y deja una fila en `consulta`.
1b. La primera reserva automática real termina en `RESERVADA` con justificante en
   `citas/` (0600), fila en `cita_reservada` y las búsquedas del titular desactivadas; o,
   si para, deja la página que no cuadró guardada para corregir `icp/reserva.py`.
2. Con `vigilar` en marcha 7 días en fase de exploración: una fila por ciclo, sin huecos
   inexplicados en la ventana, ningún `WAF_RECHAZO` o, si lo hay, breaker y aviso
   correctos.
3. Prueba de aviso: un mensaje forzado a `cita-prueba` suena en el Pixel con «No molestar»
   activo y el botón abre noVNC por el tailnet.
4. Desde un dispositivo fuera del tailnet, 8422 y 8423 no conectan.
5. `grep` del NIE y el nombre del titular en logs, `capturas/` y la base de datos (sin
   descifrar) no encuentra nada.
6. Tras reiniciar el NAS, el stack vuelve solo y el resumen diario llega.

## Pendiente del usuario

- ~~HTML de las seis páginas (paso 1b) y del desplegable de nacionalidades.~~ Hecho.
- ~~Confirmar que 8422, 8423 y 5435 están libres en el NAS.~~ Confirmado (21/11/2026).
- ~~Crear el proyecto `cita` en Harbor y las variables y secretos del repo en Gitea.~~ Hecho
  (robot `robot$cita+ci`).
- ~~Consentimiento de la titular para el tratamiento de su NIE y su nombre.~~ Hecho (01/12/2026).
