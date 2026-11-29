# Etapa 2 (previa): prueba Django frente a FastAPI para el CMS

**Estado: plan, pendiente de aprobación (29/11/2026).**

## Por qué

El producto necesita un CMS para gestionar búsquedas, titulares, perfiles y catálogo sin
la CLI. Decisiones ya tomadas (29/11/2026):

- **Usuario:** solo el dueño del proyecto. Un único usuario, sin roles.
- **Despliegue:** el motor corre en el NAS, en un contenedor Docker.
- **Tecnología:** sin decidir entre Django y FastAPI. Se quiere comparar con código real,
  no con opiniones.

Esta tarea es una **prueba desechable**: la misma pantalla hecha dos veces, una con cada
tecnología, para ver el código, el esfuerzo y el resultado. Al terminar se elige una y la
otra se borra. No es el CMS. El CMS se planifica después, en su propio documento.

## Qué hace la pantalla (igual en las dos)

1. **Entrar con usuario y contraseña.** Un único usuario creado al arrancar la prueba.
2. **Listado de búsquedas** con: nombre, perfil, alias del titular, activa o pausada,
   última consulta y su estado (de `v_consulta`), y si el breaker está abierto y hasta
   cuándo. Nunca NIE, nombre, móvil ni correo: solo el alias.
3. **Alta de búsqueda:** nombre, perfil (desplegable con los perfiles de `perfiles/`) y
   titular (desplegable de alias). Los errores de validación se muestran en el formulario.
4. **Activar y pausar** una búsqueda con un botón.

La pantalla **nunca escribe SQL propio**. Llama a las funciones que ya usa la CLI
(`cita_watcher.datos.busquedas.alta`, `activar` y `desactivar`). Así sigue habiendo un solo
sitio con las reglas: validaciones, `busqueda_evento` y el `NOTIFY cita_busquedas` que
`vigilar` ya escucha. Esto se cumple igual en el producto: el CMS escribe en la base y el
motor reacciona; **el CMS nunca habla con ICP**.

### Fuera de la prueba

- Alta de titulares: lleva datos personales y cifrado. Se ve en el CMS de verdad.
- Horarios, parámetros, catálogo y editor de perfiles.
- El relevo del CAPTCHA (ver «Qué se compara», punto 6).
- Estilo visual cuidado: basta con que se pueda usar.

## Dónde y con qué datos

- **Rama `prueba-cms`**, sin fusionar con `main`. Carpetas `prueba-cms/django/` y
  `prueba-cms/fastapi/`, cada una con su `Dockerfile` y sus dependencias. **No se tocan
  `pyproject.toml` ni la imagen del motor**: Django o FastAPI no entran en el motor.
- **Base propia, `cita_cms_prueba`**, en el contenedor `cita-prueba-pg`, creada con
  nuestras migraciones (0001–0008). Contiene **solo datos ficticios**: el titular ficticio de
  los tests y dos búsquedas. Nada de la PoC.
- **Sin motor conectado.** Contra esta base no corre `vigilar`, así que activar una
  búsqueda en la prueba nunca llega a ICP. El cambio se ve en `busqueda_evento`, y el
  `NOTIFY` se comprueba con un `LISTEN` desde `psql`.
- Cada variante se arranca con un comando y escucha solo en `127.0.0.1`: Django en el
  puerto 8001, FastAPI en el 8002. Se abre en el navegador del HP.

## Variante A: Django

- Django con modelos `managed = False` sobre `busqueda`, `titular` (solo `id` y `alias`) y
  `v_consulta`. **Django no crea ni migra nuestras tablas**: el esquema lo mandan nuestras
  migraciones SQL, que son inmutables. Las tablas propias de Django (usuarios y sesiones)
  van en un esquema aparte, `cms`, para no mezclarse con el motor.
- Listado y formulario con el **admin de Django**, con acciones «activar» y «pausar» que
  llaman a `cita_watcher.datos.busquedas`.
- Una vista propia (no admin) con el mismo listado, para ver cuánto cuesta salirse del
  admin.
- Login y sesiones: los de Django.

## Variante B: FastAPI

- FastAPI, plantillas Jinja2 y formularios HTML normales, sin frontend aparte (sin
  React). Acceso a datos con `psycopg`, como el motor, y las mismas funciones de
  `cita_watcher.datos`.
- Validación con Pydantic.
- Login: hay que escribirlo (contraseña con hash, cookie de sesión firmada y protección
  CSRF en los formularios). Ver cuánto cuesta es parte de la prueba.

## Qué se compara

Al terminar, una tabla con datos medidos, no estimados:

1. **Código propio:** líneas escritas por nosotros en cada variante, sin contar lo
   generado.
2. **Dependencias:** paquetes nuevos y tamaño de la imagen.
3. **Encaje con el proyecto:** cómo convive cada una con nuestras migraciones SQL, con
   `cita_watcher.datos` y con la regla de no escribir SQL fuera de ahí.
4. **Seguridad de serie:** login, CSRF y sesiones: qué viene hecho y qué hay que escribir.
5. **Cambiar algo:** añadir una columna (p. ej. el número de consultas de hoy) en las dos,
   para medir cuánto cuesta un cambio típico.
6. **Lo que vendrá:** cómo se haría en cada una el **relevo del CAPTCHA en el CMS**, que
   necesita actualizar la página en vivo (WebSocket o SSE) cuando el motor marca un hueco.
   No se implementa: se describe con un esqueleto de 20–30 líneas en cada una. Aquí
   FastAPI parte con ventaja (es asíncrono) y Django necesita Channels o SSE aparte.
7. **Impresión de uso:** la tuya, al usar las dos pantallas.

## Tests

- Por variante: alta válida, alta con nombre no válido (mensaje en el formulario),
  activar sin titular (error), pausar, y que el listado no muestre nunca el NIE ni el
  nombre del titular ficticio (como el test de datos personales del motor).
- Contra la base `cita_cms_prueba`. Los escribe Claude y los lanzas tú.

## Entregables

1. Rama `prueba-cms` con las dos variantes, cada una arrancable con un comando.
2. `prueba-cms/COMPARATIVA.md`: la tabla de «Qué se compara», con una recomendación.
3. Tu decisión. Con ella se borra la variante descartada y se escribe
   `docs/tareas/etapa-2-cms.md`, el plan del CMS de verdad.

## Orden de trabajo

1. Base `cita_cms_prueba` y script de datos ficticios (común).
2. Variante Django.
3. Variante FastAPI.
4. Cambio de columna en las dos (punto 5) y esqueleto del relevo (punto 6).
5. `COMPARATIVA.md`.

Cada variante se revisa contigo al acabarla, antes de empezar la siguiente.
