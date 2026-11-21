# Etapa 1: monitor funcional

Objetivo: el sistema funciona de extremo a extremo en el NAS. Consulta ICP en su ventana,
registra cada consulta, avisa por ntfy cuando hay cita, deja la sesión lista en noVNC y
guarda lo que pasa durante la reserva. Sin dashboard ni métricas: solo lo necesario para
que funcione y para no perder datos.

Se hace en cinco pasos (1a–1e). Cada uno se presenta como plan, se aprueba, se implementa
y se revisa antes de pasar al siguiente.

## E1.1 Titulares y búsquedas (datos dinámicos)

Los datos de la persona para la que se pide la cita se gestionan desde la CLI, sin
reconstruir ni reiniciar. La CLI y `vigilar` son procesos independientes que comparten
PostgreSQL: la CLI escribe y termina; `vigilar` relee las búsquedas al empezar cada ciclo.

### Modelo: tres niveles

1. **Titular**: NIE, nombre y nacionalidad (cifrados), identificados por un **alias**. El
   alias es lo único que aparece en logs, avisos, ficheros y listados.
2. **Búsqueda**: une un alias con un perfil de trámite (p. ej. `burgos-huella-tie`). Un
   alias puede tener varias búsquedas.
3. **Horario**: días, franja, intervalo y jitter de cada búsqueda, **con vigencia**. Cada
   cambio cierra el horario vigente y abre uno nuevo; el anterior queda en el histórico
   para saber qué horario regía en cada consulta.

### Órdenes

```
# Titulares
cita titular alta                                  # pide alias, NIE, nombre y nacionalidad por consola
cita titular listar                                # alias, NIE enmascarado (Z12*****X), nacionalidad, nº de búsquedas
cita titular baja <alias>                          # borra sus datos (DELETE real) y desactiva sus búsquedas

# Búsquedas
cita busqueda alta --nombre <n> --perfil <perfil> --titular <alias>   # nace inactiva hasta tener horario
cita busqueda listar [--titular <alias>]
cita busqueda activar <n>
cita busqueda desactivar <n>                       # pausa una búsqueda; conserva titular y horario
cita busqueda desactivar --titular <alias>         # pausa todas las búsquedas de un alias
cita busqueda activar --titular <alias>            # reanuda todas las que tengan horario

# Horarios
cita busqueda horario <n> --dias 1-5 --desde 08:00 --hasta 14:30 --intervalo 12 --jitter 4
                                                   # efectivo desde ahora; --efectivo "AAAA-MM-DD HH:MM" para programarlo
cita busqueda horarios <n>                         # histórico de horarios con su vigencia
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
  historial ni en `ps`). Antes de guardar se muestran enmascarados y se pide confirmación.
- `titular baja` pide confirmación escribiendo el alias. Las consultas históricas se
  conservan con `titular_id` a NULL.
- Una búsqueda sin horario vigente no se puede activar.
- `--dias` admite rangos y listas ISO (`1-5`, `1,3,5`, `6-7`). `--desde < --hasta` dentro
  del mismo día (no se admiten franjas que crucen la medianoche en la etapa 1).
- `--intervalo` mínimo 5 (el mínimo global de ICP) y `--jitter` < `--intervalo`.
- Toda orden que cambie titulares, búsquedas u horarios termina con
  `NOTIFY cita_busquedas` (ver E1.4).
- Validación al dar de alta:
  - NIE: formato `[XYZ]\d{7}[A-Z]` y letra de control (módulo 23).
  - Nacionalidad: debe existir en el catálogo `pais_icp`, cargado desde el HTML del
    desplegable de `acEntrada` (fixture). Hasta tenerlo: **no verificado**, texto libre.
  - Nombre: tal como figura en el documento; se guarda sin normalizar. ICP exige que NIE,
    nombre y nacionalidad coincidan exactamente.
- Cifrado: `pgp_sym_encrypt` de pgcrypto con la clave `CITA_CLAVE_DATOS` (`.env`). El
  descifrado se hace solo en el momento de rellenar `acEntrada`.
- En logs, notificaciones y ficheros, la búsqueda se identifica por su nombre o por el
  alias del titular, nunca por sus datos.

## E1.2 Perfiles de trámite

`perfiles/<id>.toml`, uno por combinación de provincia y trámite:

```toml
id = "burgos-huella-tie"
provincia = "Burgos"
oficina = "Cualquier oficina"
grupo_tramite = "policia"          # policia | extranjeria (desplegable de citar)
tramite = "POLICÍA-TOMA DE HUELLAS (EXPEDICIÓN DE TARJETA) INICIAL, RENOVACIÓN, DUPLICADO Y LEY 14/2013"
documento = "nie"
campos = ["nie", "nombre", "nacionalidad"]
```

Las opciones de los desplegables se eligen por su texto visible, no por posición. Un
trámite nuevo es un perfil más sus fixtures; solo se toca código si aparece una página de
un tipo nuevo.

## E1.3 Modelo de datos (migración 0001)

```sql
CREATE EXTENSION IF NOT EXISTS pgcrypto;

titular        (id, alias UNIQUE, nie_cif bytea, nombre_cif bytea, nacionalidad, creado)
busqueda       (id, nombre UNIQUE, perfil, titular_id → titular ON DELETE SET NULL,
                activa, creada, ultima_consulta timestamptz)
busqueda_evento (id, busqueda_id, instante, evento CHECK ('alta','activada','desactivada',
                'titular_baja'), origen)          -- histórico de activaciones y pausas
busqueda_horario (id, busqueda_id, vigencia tstzrange '[)', dias smallint[] (ISO 1–7),
                desde time, hasta time, intervalo_min CHECK >= 5, jitter_min CHECK < intervalo_min;
                EXCLUDE USING gist (busqueda_id WITH =, vigencia WITH &&))
consulta.horario_id → busqueda_horario           -- qué horario regía en cada consulta
consulta       (id bigserial, busqueda_id, inicio, fin timestamptz, estado text CHECK,
                paso_alcanzado, ip_salida inet, asn int, support_id, mensaje, html_ref,
                detalle jsonb)
cita_ofertada  (consulta_id, oficina, fecha date NULL, hora time NULL, texto)
sesion_reserva (consulta_id PK, abierta, cerrada timestamptz,
                resultado CHECK ('confirmada','sin_confirmacion','cancelada'), dir_capturas)
cita_reservada (id, consulta_id, localizador, fecha_cita, hora_cita, oficina, reservada,
                origen CHECK ('detector','manual'))
breaker_evento (id, abierto, cerrado timestamptz, causa, espera interval)
pais_icp       (nombre PK)
schema_migrations (version, aplicada, hash)

-- Vistas (legibles por cita_ro; base para Grafana en la etapa 2):
v_consulta              -- consulta + búsqueda + perfil, hora local
v_disponibilidad_franja -- día de la semana × tramo de 15 min (Europe/Madrid): n, n_hay_cita, %
v_cita_reservada
```

`consulta` tiene una fila por ciclo, sea cual sea el estado, incluido `PREVIA_FALLIDA`.
`titular` no es legible por `cita_ro`.

La vigencia de los horarios es `tstzrange` y no `daterange` (a diferencia de los
parámetros de energia-monitor) porque en la fase de focalización se cambia el horario
dentro del mismo día. Cambiar un horario es una transacción: cerrar el vigente en el
instante efectivo y abrir el nuevo desde ese instante. El EXCLUDE garantiza que nunca hay
dos vigentes a la vez.

## E1.4 Ciclo de vigilancia (`vigilar`)

1. Leer de PostgreSQL las búsquedas activas con su horario vigente (nunca se guardan en
   memoria entre ciclos). Elegir, entre las que están dentro de su ventana y han cumplido
   su intervalo, la de `ultima_consulta` más antigua. Si ninguna, dormir hasta la próxima
   ventana. Las búsquedas se atienden en serie: nunca dos recorridos a la vez.
   Mientras duerme, `vigilar` escucha `LISTEN cita_busquedas`; al recibir un aviso,
   recalcula el plan. Una desactivación surte efecto al momento (si hay una sesión de
   reserva de esa búsqueda abierta, no se cierra: la persona puede estar reservando). Un
   alta se atiende en la primera ocasión que permitan su ventana y el mínimo global.
2. Respetar el intervalo mínimo global (5 min) y el breaker.
3. Comprobación previa: IP de salida (ipify) → ASN (RIPEstat, cacheado por IP) = 3352.
   Si falla o no se puede verificar: `PREVIA_FALLIDA`, aviso deduplicado a `cita-status`.
4. Recorrido con Playwright (contexto persistente, pestaña nueva, pausas de 2–6 s entre
   pasos). Cada paso valida el texto esperado antes de continuar.
5. Clasificar, guardar la fila en `consulta` y, si procede, `cita_ofertada` (lo visible
   en la página, sin avanzar).
6. Actuar:

| Estado | Acción | Aviso |
|---|---|---|
| `SIN_CITA` | Cerrar pestaña | — |
| `HAY_CITA` | Abrir `sesion_reserva`; pestaña abierta 15 min; ciclos en pausa | `cita`, prioridad 5, captura + enlace a noVNC |
| `WAF_RECHAZO` | Breaker: 60 min, ×2 hasta 480 | `cita-status`, prioridad 4, al abrir y al cerrar |
| `CAPTCHA`, `SESION_CADUCADA`, `DESCONOCIDO` | Guardar HTML ofuscado; breaker 60 min | `cita-status`, prioridad 4 |
| `ERROR_RED` | Siguiente ciclo normal; 3 seguidos → aviso | `cita-status`, prioridad 3 |

7. Calcular el siguiente ciclo: intervalo ± jitter del horario vigente.

Además, un resumen diario a las 21:00 en `cita-status`: ciclos, desglose por estado,
breaker e IP de salida.

## E1.5 Sesión de reserva

- Al detectar `HAY_CITA`, el watcher deja de interactuar y **solo observa** el contexto del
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
| `cita` | Confirmación detectada | 3 | `Cita confirmada · <búsqueda>` | Fecha, hora, oficina y localizador |
| `cita-status` | Breaker abierto o cerrado | 4 / 2 | `ICP bloqueado` / `ICP de nuevo accesible` | Causa, `support_id`, próxima consulta |
| `cita-status` | `PREVIA_FALLIDA` (nuevo/resuelto) | 4 / 2 | `Salida no verificada` / `Salida verificada` | IP y ASN obtenidos |
| `cita-status` | `CAPTCHA`, `SESION_CADUCADA`, `DESCONOCIDO` | 4 | `Página inesperada · <búsqueda>` | Estado, paso y ruta del HTML ofuscado |
| `cita-status` | 3 `ERROR_RED` seguidos | 3 | `Sin conexión con ICP` | Último error |
| `cita-status` | Diario 21:00 | 2 | `Resumen del día` | Ciclos por búsqueda y estado, breaker, IP de salida |
| `cita-test` | `probar --una-vez` | 3 | `PRUEBA · <estado>` | Igual que el aviso real equivalente |

Deduplicación igual que la vigilancia de energia-monitor: un aviso al aparecer y otro al
resolverse; un problema que sigue activo se recuerda una vez al día. Si ntfy no responde, el
fallo se registra en el log y en `consulta.detalle`, y el ciclo sigue: no se reintenta
en bucle.

## E1.8 CLI de pruebas (para el usuario)

```
python -m cita_watcher previa                                  # solo comprobación de salida
python -m cita_watcher probar --busqueda <n> --hasta acInfo    # sin enviar datos personales
python -m cita_watcher probar --busqueda <n> --una-vez         # recorrido completo, aviso a cita-test
python -m cita_watcher probar ... --guardar-html               # HTML ofuscado de cada paso → capturas/
```

`probar` respeta el intervalo mínimo global igual que `vigilar`.

## Pasos

- **1a. Esqueleto y datos:** repo, Dockerfile, CI, compose, `deploy/cita`, migración
  0001, `migrar`, CLI completa de titulares, búsquedas (incluido `--titular`) y horarios
  con vigencia, cifrado y `NOTIFY cita_busquedas`. Tests: letra de control del NIE,
  cifrado de ida y vuelta, enmascarado, cambio de horario (cierre y apertura sin solape,
  efectivo futuro), activar sin horario rechazado, `titular baja` borra los datos y
  conserva las consultas con `titular_id` NULL, y que ningún listado ni log contiene el
  NIE o el nombre en claro.
- **1b. ICP sin red:** cliente con lista cerrada, perfiles, flujo con Playwright contra
  fixtures (`page.route`), clasificador con `html.parser`, ofuscación y test de «sin datos
  personales en logs».
  - **Requisito del usuario:** guardar el HTML de cada página (Ctrl+S, «solo HTML») de un
    recorrido real: `index`, `citar`, `acInfo`, `acEntrada`, `acValidarEntrada` y
    `acCitar` sin citas.
- **1c. Vigilancia:** comprobación previa, planificador, breaker, registro en `consulta`,
  `vigilar`, `probar` y `salud`.
- **1d. Avisos y sesión:** stack ntfy, notificador, resumen diario, noVNC con TLS, sesión de
  reserva con captura de páginas y `cita registrar`.
- **1e. Despliegue y aceptación en el NAS.**

## Criterios de aceptación

0. Con el contenedor arrancado: `./cita titular alta`, `busqueda alta`, `busqueda horario`
   y `busqueda activar` hacen que `vigilar` atienda la búsqueda sin reiniciar nada;
   `busqueda desactivar --titular <alias>` la para al momento (visible en el log).
1. `probar --una-vez` lanzado por el usuario termina en `SIN_CITA` (o `HAY_CITA`) y deja
   una fila en `consulta`.
2. Con `vigilar` en marcha 7 días en fase de exploración: una fila por ciclo, sin huecos
   inexplicados en la ventana, ningún `WAF_RECHAZO` o, si lo hay, breaker y aviso
   correctos.
3. Prueba de aviso: un mensaje forzado a `cita-test` suena en el Pixel con «No molestar»
   activo y el botón abre noVNC por el tailnet.
4. Desde un dispositivo fuera del tailnet, 8422 y 8423 no conectan.
5. `grep` del NIE y el nombre del titular en logs, `capturas/` y la base de datos (sin
   descifrar) no encuentra nada.
6. Tras reiniciar el NAS, el stack vuelve solo y el resumen diario llega.

## Pendiente del usuario

- HTML de las seis páginas (paso 1b) y del desplegable de nacionalidades.
- Confirmar que 8422, 8423 y 5435 están libres en el NAS.
- Crear el proyecto `cita` en Harbor y las variables y secretos del repo en Gitea.
- Consentimiento de la titular para el tratamiento de su NIE y su nombre.
