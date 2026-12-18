# Etapa 3: motor concurrente (un hilo por búsqueda, una sola IP)

**Estado: diseño escrito el 16/12/2026; preguntas abiertas respondidas el 17/12/2026 (ver
«Decisiones»). 3a implementada el 17/12/2026 (tests en verde el 17/12, sin verificar en real);
3d implementada el 17/12/2026 (tests en verde el 17/12); 3b-1 implementada el 17/12/2026
(tests en verde el 18/12, sin verificar en real); 3b-2 implementada el 18/12/2026 (tests
en verde el 18/12, sin verificar en real); 3c implementada el 18/12/2026 (tests
en verde el 18/12, sin verificar en real).**

## Objetivo

Que `vigilar` atienda varias búsquedas en paralelo, de forma robusta: que una reserva
esperando el CAPTCHA, una consulta lenta o el fallo de una búsqueda no dejen sin vigilar al
resto. Todo dentro de las reglas de ICP de CLAUDE.md.

## Fuera de esta etapa (decisión del 16/12/2026)

- **Sin proxies ni rotación de IPs**, tampoco por búsqueda ni por hilo, y tampoco en un
  modo que solo detecte. Repartir las peticiones entre varias IPs para no llegar al límite
  por IP del F5 es saltarse su protección, se reserve o no. `docs/motor_multihilo_proxy.md`
  queda descartado (fuera del repositorio).
- Sin reintentos ante 403/429/WAF_RECHAZO: el breaker sigue siendo la única reacción.
- Todo sale por la IP de casa y pasa la comprobación de salida (ASN) de siempre.

## Situación de partida (código de la v0.4.10)

- `vigilar.py` es **un bucle de un solo hilo**: `_ciclo` elige con el planificador la
  búsqueda a la que le toca y llama a `recorrido.ejecutar`, que **bloquea** hasta que
  termina la consulta (unos 25–40 s hasta acCitar).
- **La reserva bloquea el bucle:** tras HAY_CITA, `recorrido._reservar` espera a la
  persona hasta `reserva.espera_persona_s` (5 min). Mientras tanto ninguna otra búsqueda se
  consulta, ni se leen los avisos de `LISTEN cita_busquedas`.
- **Los reconocimientos también bloquean** (unos 25 s hasta acEntrada). El aviso de
  activar una búsqueda se leyó al terminar el reconocimiento de `madrid-recogida-tie`
  (16/12/2026, 20:18:49).
- **Cada navegador ya tiene su hilo** (`icp/sesion.py`, `_HiloNavegador`): Playwright no
  se comparte entre hilos y cada sesión vive aislada. No hace falta tocar `icp/sesion.py`,
  `icp/navegador.py` ni `icp/flujo.py`.
- **Una conexión a la base** para todo, que además hace de `LISTEN`.
- **Puerta única hacia ICP:** `intervalo.reservar` (bloqueo de la base `LOCK_RECORRIDO`)
  registra cada recorrido en `icp_recorrido` y exige el suelo global
  (`intervalo.minimo_s`, ≥ 20 s, entre **inicios**) y, si abre navegador,
  `sesion.nueva_min_s` (600 s) desde el último navegador nuevo.
- **Sesión reutilizada por búsqueda:** cada búsqueda guarda su navegador en
  `EstadoBusqueda.sesion` y lo reutiliza hasta `sesion.max_consultas` o `sesion.max_s`, o
  hasta que caduca o falla. Las búsquedas no comparten navegador (cada una lleva su perfil
  y su titular).
- **Mientras espera, `vigilar` no dice nada:** no hay ninguna línea que explique a qué
  espera (franja, suelo, navegador nuevo, breaker). Pasó el 16/12/2026: una búsqueda recién
  activada esperó 10 min por `sesion.nueva_min_s` sin rastro en el log.

## Qué se gana (siendo realistas)

- **Con concurrencia 1:** ICP recibe las mismas consultas por minuto que hoy (el límite lo
  ponen el suelo y `sesion.nueva_min_s`, no el motor). La ganancia es que **ninguna
  búsqueda espera a otra**: ni a una reserva, ni a un reconocimiento, ni a una consulta
  colgada.
- **Con concurrencia 2:** como una consulta tarda más que el suelo (25–40 s frente a 20 s),
  dos solapadas pueden acercarse a una consulta cada 20 s. El precio: **dos navegadores
  hablando con ICP a la vez desde la misma IP**, algo que el F5 nunca ha visto de este
  motor (en la 0008 ya respondió 429 con 8–20 s entre consultas). Lo sube el usuario a
  mano, mirando los rechazos (regla de frecuencia dinámica de CLAUDE.md).

## Arquitectura: el coordinador decide y los trabajadores ejecutan

```
                 LISTEN cita_busquedas
                          │
               ┌──────────▼───────────┐
               │     Coordinador      │  hilo principal de vigilar
               │  parámetros, breaker,│  (el _ciclo de hoy, sin ejecutar
               │  ventanas, franjas,  │   consultas)
               │  planificador,       │
               │  reconocimientos,    │
               │  supervisión         │
               └───┬──────┬───────┬───┘
         órdenes   │      │       │   (cola por trabajador)
            ┌──────▼─┐ ┌──▼─────┐ ┌▼───────┐
            │ Trab. 1│ │ Trab. 2│ │ Trab. 3│  un hilo por búsqueda activa
            │ conexión│ │ conexión│ │ conexión│  conexión propia a la base
            │ Estado  │ │ Estado  │ │ Estado  │  su EstadoBusqueda
            │ navegador│ │navegador│ │navegador│  su navegador (_HiloNavegador)
            └──────┬─┘ └──┬─────┘ └┬───────┘
                   │      │        │  resultados (cola común)
                   └──────┴────┬───┘
                               ▼
                    intervalo.reservar (base)
              suelo global · navegador nuevo · en curso
                               ▼
                              ICP
```

### Coordinador (hilo principal)

- Hace lo de hoy: `LISTEN`, carga de parámetros, ventanas y franjas, breaker, plazo del
  relevo (`reserva.relevo_max_s`) y reconocimientos.
- **Es el único que decide** qué búsqueda consulta y cuándo (el planificador no cambia).
  Así el reparto es justo y no hay hilos peleándose por el turno.
- En vez de ejecutar, **manda la orden** al trabajador de la búsqueda y sigue con su bucle:
  lee avisos, escribe el log de espera y supervisa.
- **Supervisión:** reconcilia trabajadores con búsquedas activas (arranca, para), detecta
  hilos muertos y consultas que pasan de `motor.consulta_max_s`.
- Los reconocimientos van en un trabajador propio (`reconocer`), con las mismas reglas de
  hoy: nunca con una sesión en manos de la persona, y el próximo navegador nuevo es suyo.

### Trabajador (un hilo por búsqueda activa)

- Su conexión a la base (psycopg no recomienda compartir una conexión entre hilos y la
  principal está en `LISTEN`), abierta al arrancar y reutilizada.
- Su `EstadoBusqueda` y su navegador, reutilizado entre consultas como hoy.
- Órdenes por una cola: `consultar(params)`, `cerrar`, `liberar`, `parar`.
- Ejecuta `recorrido.ejecutar` (con la reserva si hay HAY_CITA) y devuelve el resultado
  por la cola común: estado, si quedó en manos de la persona y la duración.
- Contexto de log `logs.en_busqueda(nombre)` dentro del hilo (los `ContextVar` no se
  heredan) y nombre de hilo en cada línea.

### Regla de propiedad (la clave de la robustez)

**Cada `EstadoBusqueda` y su navegador los toca solo su trabajador.** El coordinador nunca
cierra una sesión directamente: se lo pide al trabajador por la cola. Así no hay carreras
entre hilos sobre la misma sesión. El coordinador solo lee de cada trabajador un resumen
inmutable que este publica al terminar cada orden (tiene sesión reutilizable, está en
manos de la persona, está ocupado).

### La base como última barrera

`intervalo.reservar` sigue siendo la única puerta hacia ICP y gana una comprobación:

- **Consultas en curso < `motor.concurrencia_max`**, contando los recorridos de
  `icp_recorrido` sin `fin` (columna nueva). El trabajador marca `fin` al terminar,
  también si falla. Un recorrido sin `fin` de hace más de `motor.consulta_max_s` (motor
  caído a mitad) no cuenta.

Aunque el coordinador se equivoque, la base no deja pasar más de lo permitido. `probar` y
el crawler del catálogo pasan por la misma puerta y cuentan igual.

## Situaciones y comportamiento

| Situación | Comportamiento |
|---|---|
| WAF_RECHAZO en cualquier hilo | El trabajador abre el breaker en la base (como hoy) y activa una señal común (`threading.Event`). El coordinador no manda más órdenes y pide `cerrar` a todos, salvo a la sesión en manos de la persona. Los trabajadores miran la señal antes de cada consulta. |
| Excepción no prevista en un trabajador | Log con traza, sesión cerrada, búsqueda en pausa hasta el próximo aviso de `cita_busquedas` (igual que hoy con `ErrorUsuario`) y aviso ntfy deduplicado (`problemas.py`, clave por búsqueda). **Sin reintentos.** El resto sigue. |
| Hilo muerto | El coordinador lo ve (`is_alive`) y hace lo mismo que con una excepción. No lo relanza hasta el próximo aviso. |
| Consulta colgada (> `motor.consulta_max_s`) | Aviso y cierre del navegador desde el coordinador, que es la única excepción a la regla de propiedad, para desbloquear el hilo. Si el hilo no vuelve, queda marcado como muerto. |
| HAY_CITA con reserva automática | La reserva corre en el trabajador de esa búsqueda y las demás siguen (`reserva.vigilar_durante`). |
| Dos HAY_CITA a la vez | **Una sola sesión en manos de la persona** (una pantalla de Xvfb y un `zona.json`). La segunda no reserva: aviso «HAY CITA · X: otra reserva espera a la persona» y su sesión queda para la persona, con su plazo de relevo. |
| Reserva esperando el CAPTCHA | **No se abren navegadores nuevos**: solo consultan las búsquedas con navegador ya abierto, para que ninguna ventana nueva tape el CAPTCHA en Xvfb. Tampoco reconocimientos (como hoy). |
| Búsqueda desactivada mientras reserva | No se cierra su sesión hasta que el trabajador termine la reserva (`busquedas.desactivar` al reservar dispara un aviso y no debe cortarla). |
| Demasiados navegadores (memoria del NAS) | `motor.navegadores_max`: al pasarlo, el coordinador pide `cerrar` a la sesión que lleve más tiempo sin usar (nunca a una en manos de la persona). Esa búsqueda abrirá otro cuando le toque, con la espera de `sesion.nueva_min_s`. |
| Cambio de parámetros | El coordinador recarga y manda la instantánea nueva (inmutable) con la siguiente orden. |
| Parada (SIGTERM / supervisord) | El coordinador manda `parar`. Cada trabajador cierra su sesión y se le espera con un plazo (menor que el `stopwaitsecs` de supervisord). La sesión que esté reservando no se corta: muere con el proceso. |
| Base caída | Cada trabajador falla al usar su conexión: excepción, pausa y aviso (si ntfy responde). El coordinador reintenta conectar al ritmo del latido, nunca en bucle cerrado. |

## Log de espera

El coordinador escribe una línea INFO **solo cuando cambia** el motivo de la espera, no en
cada vuelta: «próxima consulta de X a las HH:MM (Madrid): mínimo entre navegadores nuevos
/ suelo global / franja / breaker hasta HH:MM / reconocimiento delante / reserva en
curso». Sin datos personales (solo nombres de búsqueda).

## Parámetros nuevos (tabla `parametro`, con vigencia)

| Nombre | Por defecto | Qué hace |
|---|---|---|
| `reserva.vigilar_durante` | `true` | Seguir vigilando las demás búsquedas mientras una reserva espera a la persona. Con `false`, como hoy. |
| `motor.concurrencia_max` | `1` | Recorridos a ICP en curso a la vez, sumando todas las búsquedas, `probar`, reconocimientos y catálogo. |
| `motor.navegadores_max` | `5` (decisión del 17/12/2026; vigilar la memoria del NAS) | Navegadores abiertos a la vez. |
| `motor.consulta_max_s` | `180` | Duración máxima de una consulta antes de darla por colgada (no aplica a la espera del CAPTCHA, que tiene sus propios plazos). |

Se ven y se editan en «Parámetros» del CMS (`cms/panel/lecturas_parametros.py`, grupos
«Reserva» y uno nuevo «Motor»), con su validación: `motor.concurrencia_max` entre 1 y 5,
`motor.navegadores_max` ≥ 1, `motor.consulta_max_s` ≥ 60.

## Fases

Cada fase se revisa, se prueba y se despliega por separado. Plan detallado de ficheros
antes de empezar cada una. **Orden (17/12/2026): 3a, 3d, 3b, 3c.**

### 3a. La reserva en su propio hilo y el log de espera

**Hecha el 17/12/2026** (plan aprobado el mismo día). Decisiones del plan: «pantalla
ocupada» es solo una reserva en curso (incluida la espera del CAPTCHA); se acepta que una
consulta de otra búsqueda coincida con los clics de la reserva. Lo hecho:

- `recorrido.py`: `_tras_hay_cita` y el gancho `en_segundo_plano` (`EnSegundoPlano`,
  `TareaReserva`); `Consulta.reserva_en_curso`. La tarea incluye los avisos de «resuelto»,
  que antes iban después de la reserva.
- `vigilar.py`: `Reservas` (un hilo `reserva-<búsqueda>`, conexión y avisos propios,
  respaldo sin base si falla), `gancho_reserva`, `Motivo` y el log «en espera: …».
  `_ciclo` devuelve `(espera, consultó, motivo)`.
- `planificador.motivo`. Migración 0028. `datos/parametros.py`, CMS (grupo «Reserva»).
- Tests: `tests/integration/test_reserva_segundo_plano.py` (nuevo), `test_vigilar.py`,
  `test_reconocimientos.py`, `test_sin_datos_personales.py`, `test_parametros.py`,
  `tests/test_planificador.py`, `tests/test_reserva_reglas.py`.

Plan original:

El cambio más pequeño con ganancia inmediata, sin reorganizar el bucle.

- `recorrido.py`: la reacción tras HAY_CITA pasa a `_tras_hay_cita` (reservar o avisar si
  no se reserva). `ejecutar` recibe un gancho opcional `en_segundo_plano`: sin él, igual
  que hoy (`probar` no cambia). Si el gancho responde «pantalla ocupada», no se reserva y
  se avisa.
- `vigilar.py`: clase `Reservas` (un hilo por reserva, conexión y registro de avisos
  propios, como mucho una a la vez). En `_ciclo`, con una reserva en curso: no se cierra
  ni se libera esa sesión, solo consultan las búsquedas con navegador abierto y los
  reconocimientos esperan. Log de espera.
- Migración `0028`: `reserva.vigilar_durante`.
- `datos/parametros.py` y `cms/panel/lecturas_parametros.py`.
- Tests (`tests/integration/test_vigilar.py`, `test_recorrido.py`, `test_parametros.py`):
  con una reserva en curso se vigilan las búsquedas con sesión abierta; no se abren
  navegadores nuevos; no se libera ni se cierra la sesión que reserva; la segunda HAY_CITA
  no reserva y avisa; con `reserva.vigilar_durante = false`, todo como hoy; el log de
  espera solo cambia cuando cambia el motivo.

### 3b. Coordinador y trabajadores (concurrencia 1)

La estructura nueva con el comportamiento de hoy visto desde fuera.

**Plan aprobado el 17/12/2026, en dos partes.** Decisiones: (1) consulta colgada: sin tocar
`icp/sesion.py`, se avisa una vez y se abandona el trabajador (deja de contar como consulta
en curso; su resultado, si vuelve, se descarta); (2) si cae la conexión del coordinador,
como hoy: termina y supervisord lo reinicia; (3) plazo de parada: constante
`vigilar.PARADA_S` = 20 s, con un test que la compara con `stopwaitsecs`; (4) dos commits.

- **3b-1, hecha el 17/12/2026:** `trabajador.py` (`Trabajador`, `Resumen`, `Hecho`,
  `Pantalla`), `vigilar.Coordinador`, reconocimientos en su trabajador, fallos aislados
  (pausa hasta el próximo aviso, sin aviso ntfy todavía), SIGTERM y parada ordenada,
  `stopasgroup`/`killasgroup` en supervisord. `Reservas` desaparece. Tests:
  `test_trabajadores.py` y los de vigilar, reserva, reconocimientos y datos personales
  pasados al coordinador (`tests/integration/coordinacion.py`).
- **3b-2, hecha el 18/12/2026:** migración 0030 (`motor.navegadores_max` = 5,
  `motor.consulta_max_s` = 180 y clave `trabajador:<id>` en `aviso_problema`); aviso
  «Fallo interno · X» deduplicado y «Búsqueda de nuevo en marcha · X»; hilo muerto y
  consulta colgada: sin trabajador hasta el próximo aviso (el colgado se abandona y su
  resultado se descarta; la reserva tras un HAY_CITA registrado no cuenta);
  `motor.navegadores_max`: se cierra el navegador que más lleva sin usarse antes de abrir
  otro. CMS: grupo «Motor» en Parámetros. Tests: `tests/integration/test_supervision.py`.

Diseño original:

- `vigilar.py` se divide: coordinador (`vigilar.py`) y trabajador (`trabajador.py`, nuevo,
  con la cola de órdenes y el resumen publicado). La `Reservas` de la 3a desaparece: la
  reserva ya corre en el trabajador.
- Reconocimientos en un trabajador propio.
- Supervisión: hilos muertos y `motor.consulta_max_s`. `motor.navegadores_max`.
- Parada ordenada (revisar `docker/supervisord.conf`, `stopwaitsecs`).
- Migración: `motor.navegadores_max` y `motor.consulta_max_s`.

### 3c. Consultas solapadas (`motor.concurrencia_max`)

- Migración: columna `fin` en `icp_recorrido` (más índice parcial de los que no tienen
  `fin`) y `motor.concurrencia_max = 1`. `cita_ro` y `cita_cms` siguen leyendo la tabla.
- `icp/intervalo.py`: `reservar` exige consultas en curso < `motor.concurrencia_max`
  (nueva excepción `ConcurrenciaNoCumplida`, hija de `IntervaloNoCumplido`) y una función
  para marcar `fin`. `probar`, reconocimientos y catálogo la usan también.
- Coordinador: manda órdenes mientras haya hueco en curso.
- **Prueba real (la hace el usuario):** subir a 2 con la CLI (`parametro fijar
  motor.concurrencia_max 2`; en el CMS solo se ve) y vigilar WAF_RECHAZO, 429 y ERROR_ICP
  durante unos días. Si aparecen, volver a 1.

**Plan aprobado el 18/12/2026** e implementado el mismo día. Decisiones: (1) un éxito solo
cierra el breaker (y los problemas) abiertos antes de empezar esa consulta: con dos a la
vez, la que acaba bien no borra el breaker que acaba de abrir la otra; (2) `reservar`
también rechaza con el breaker abierto (`BreakerAbierto`); (3) `fin` se marca al acabar la
consulta, antes de la reserva, que no ocupa plaza (si no, con 1 se rompería la 3a); (4) un
reconocimiento ocupa plaza como una consulta; (5) en el CMS, solo lectura. Hecho:

- Migración 0031: `icp_recorrido.fin` (por defecto la hora de inserción: solo `reservar`
  crea recorridos en curso; las filas anteriores, con `fin = inicio`), índice parcial y
  `motor.concurrencia_max = 1` (1 a 5).
- `icp/intervalo.py`: `BreakerAbierto`, `ConcurrenciaNoCumplida` (espera: el suelo),
  `terminar` y `abandonar` (al arrancar vigilar). Marcan el fin `recorrido.ejecutar`,
  `reconocer.atender`, `herramientas/catalogo_tramites.py` y `herramientas/prueba_icp_real.py`.
- `breaker.cerrar(antes_de=…)` y `problemas.resolver(antes_de=…)`.
- Coordinador: hasta `motor.concurrencia_max` órdenes en curso (la reserva no cuenta), una
  por vuelta; con plaza libre vuelve a planificar en 1 s; mientras haya algo en curso, el
  suelo global y `sesion.nueva_min_s` cuentan también desde lo ya mandado.
- Ganancia esperada, pequeña: el suelo de 20 s entre inicios sigue mandando (de ~25 s por
  consulta a 20 s); se nota sobre todo con consultas lentas, que dejan de retrasar a las
  demás. Tests: `tests/integration/test_concurrencia.py`.

### 3d. Modo `detectar` por búsqueda

**Hecha el 17/12/2026** (plan aprobado el mismo día): migraciones 0029 (motor) y 0011
(CMS); `busquedas.cambiar_accion`; `recorrido._detectado`; CLI `busqueda alta --accion` y
`busqueda accion`; CMS: selector en el alta, columna y botón en el listado (no hay ficha
de búsqueda); eventos `modo_reservar` y `modo_detectar`. Decisiones del plan: se cierra el
navegador (coste: gasta el turno de `sesion.nueva_min_s`), un aviso por cada HAY_CITA y
sin botón de noVNC. Tests: `tests/integration/test_detectar.py` y casos en
`test_sin_datos_personales`, `test_migraciones_cms` y los del CMS.

Diseño original:

- Migración: `busqueda.accion` (`reservar` | `detectar`, por defecto `reservar`) y su
  permiso de UPDATE para `cita_cms` (en la lista del CMS, sin tocar el esquema `public`
  desde ella).
- En `detectar`, ante HAY_CITA: se registran los huecos (`cita_ofertada`), se avisa, se
  cierra el navegador y la búsqueda sigue vigilándose con su cadencia. Nunca queda en
  manos de la persona. `reserva.automatica` sigue mandando por encima.
- CMS: selector en el alta y la ficha de la búsqueda, columna en el listado.

## Tests (invariantes, con un ejecutor falso que tarda y corre en hilos)

- Nunca dos inicios de recorrido más cerca que `intervalo.minimo_s`, con N trabajadores.
- Nunca más de `motor.concurrencia_max` recorridos en curso (la base lo impide aunque el
  coordinador mande de más).
- Nunca dos navegadores nuevos más cerca que `sesion.nueva_min_s`.
- Un WAF_RECHAZO para a todos y cierra sus sesiones, salvo la de la persona.
- La excepción de un trabajador no afecta a los demás. La búsqueda queda en pausa hasta el
  siguiente aviso, sin reintento.
- Hilo muerto y consulta colgada: se detectan y se avisa una sola vez.
- Una sola sesión en manos de la persona. Durante el CAPTCHA no se abren navegadores.
- La parada es ordenada y termina dentro del plazo.
- `motor.navegadores_max`: se cierra la sesión que lleve más tiempo sin usar, nunca la de
  la persona.
- Sin datos personales en los logs ni en los avisos de varios hilos (el test del titular
  ficticio, con hilos).
- `vigilar` con un solo trabajador y concurrencia 1 da la misma secuencia de consultas
  que hoy (los tests actuales de `test_vigilar.py` siguen en verde).

Los tests los escribe Claude y los lanza el usuario. Ninguno contacta con ICP.

## Sin verificar contra ICP real

- Cómo responde el F5 a dos sesiones de navegador hablando a la vez desde la misma IP
  (3c).
- Que una consulta de otra búsqueda mientras la reserva pulsa «Siguiente» y «Sí» no afecte
  a la reserva (3a).
- Que un Firefox ya abierto no se ponga delante del CAPTCHA en Xvfb al navegar (3a).
- Memoria real de N Firefox en el NAS (`motor.navegadores_max` = 5 sin medir).

## Decisiones (17/12/2026)

1. `reserva.vigilar_durante` empieza en `true`.
2. `motor.navegadores_max` = 5 por defecto.
3. `motor.concurrencia_max`: 1 por defecto y como mucho 5 (validación del CMS y de la
   CLI); parametrizable, sin tope fijo en el código.
4. La 3d (modo `detectar`) va antes de la 3b y la 3c.
5. Con dos HAY_CITA a la vez, la segunda solo avisa; sin segunda pantalla de Xvfb.

## Preguntas abiertas (texto original del 16/12/2026)

1. ¿Valor por defecto de `reserva.vigilar_durante`: `true` (lo que pide esta etapa) o
   `false` hasta verlo en real?
2. ¿`motor.navegadores_max` por defecto? Hace falta medir la memoria de un Firefox en el
   NAS (`docker stats` con una sesión abierta).
3. ¿Límite superior de `motor.concurrencia_max` en el CMS (propuesto 3)? ¿Va con un suelo
   en el código, como el de 20 s de `intervalo.minimo_s`, o solo con validación del CMS?
4. ¿El modo `detectar` (3d) antes o después de la 3b/3c?
5. Con dos HAY_CITA a la vez, ¿basta con avisar de la segunda o se quiere una segunda
   pantalla de Xvfb y otro noVNC (fuera de esta etapa)?
