# CMS: maquetas aprobadas

Estado a 01/12/2026. Revisadas pantalla a pantalla con el usuario. Correcciones del
01/12/2026 al aprobar la fase 2a: `ERROR_ICP`, EN CURSO, barra lateral sin «Horarios» y
chips de la cabecera (§3 y §4). La especificación
de la etapa (`docs/tareas/etapa-2-cms.md`) manda en datos, permisos y fases; este
documento manda en presentación, textos, filtros y validaciones de la página.

## 1. Referencias

- `docs/maquetas/cms/*.dc.html`: una maqueta por pantalla, exportada del lienzo de
  diseño. **No son HTML final**: dependen de un runtime del lienzo (`support.js`,
  `<x-dc>`, `<sc-for>`, `<sc-if>`, `{{…}}`). Se leen como referencia de estructura,
  textos, estilos (en línea) y comportamiento (la lógica de cada maqueta está en su
  bloque `<script type="text/x-dc">`). Los datos son de ejemplo: no son casos de test.
- `docs/maquetas/cms/canvas.json`: índice del lienzo (título y tamaño de cada maqueta).
- Sistema visual: el de energia-monitor (`docs/formulario-maquetas.md` §3 y
  `src/energia_monitor/formulario/estatico/estilo.css` de ese repo). **Se copia
  `estilo.css`** al CMS y se reutilizan sus clases (`.pn`, `.ph`, `.pt`, `.tag`,
  `.chip`, `.btn`, `.mod`, `.del`, `.fl`, `.seg`, `.sw`, `.opcion`, `.banner`…). Lo
  propio de cita-watcher va en una hoja aparte (`cita.css`).

| Maqueta | Pantalla | Ruta propuesta |
|---|---|---|
| `Main.dc.html` | Búsquedas (escritorio) | `/` |
| `BusquedasMovil.dc.html` | Búsquedas (móvil) | `/` |
| `BusquedaNueva.dc.html` | Nueva búsqueda | `/busquedas/nueva` |
| `BusquedaHorario.dc.html` | Horario (ventana) de una búsqueda | `/busquedas/<nombre>/horario` |
| `Clientes.dc.html` | Clientes e histórico de trámites | `/clientes` |
| `TitularAlta.dc.html` | Alta de cliente | `/clientes/nuevo` |
| `Tramites.dc.html` | Catálogo de trámites y alias | `/tramites` |
| `CitasReservadas.dc.html` | Citas e intentos de reserva | `/citas` |
| `CitaDetalle.dc.html` | Confirmación de cita y anulación | `/citas/<id>` |
| `Parametros.dc.html` | Parámetros · franjas de frecuencia | `/parametros/frecuencia` |
| `Actividad.dc.html` | Actividad del sistema (resumen y logs) | `/actividad`, `/actividad/logs` |
| `RelevoMovil.dc.html` | Relevo del CAPTCHA (móvil) | `/relevo` |
| `Fundamentos.dc.html` | Lámina del sistema visual | — |

## 2. Principios

- Los de energia-monitor (§2 de su `formulario-maquetas.md`): HTML generado en el
  servidor, formularios con POST + 303 (PRG), errores de validación con 422 y el
  formulario relleno, una sola página responsive, es-ES, Europe/Madrid, 24 h, coma
  decimal, fechas cortas «mar 01/12 16:02».
- JavaScript solo donde no hay alternativa: SSE del relevo y del visor de logs. El
  resto (filtros, pestañas, maestro-detalle) funciona con enlaces y GET.
- **Filtros, periodo, selección y paginación van en la URL** (GET): cada vista se
  puede enlazar y recargar. Ej.: `/?desde=2026-11-25&hasta=2026-12-01&estado=activa&busqueda=huella-burgos-db&c_estado=inc&c_tam=25`.
- CSP `default-src 'self'`: ninguna fuente ni recurso externo.
- Accesibilidad: controles reales, `aria-current`, `aria-pressed` en filtros,
  `role="tab"` en pestañas, iconos SVG con `aria-hidden`, nada de emoji, el estado
  nunca solo por color, contraste ≥ 4,5:1.
- Datos personales: solo alias en claro. NIE, nombre, móvil y correo enmascarados
  (`Z12•••••R`, `+34 6•• ••• •78`, `j•••@g•••.com`). **Única excepción: las capturas
  PNG de la confirmación de cita** (§6.8).

## 3. Sistema visual

Tokens, tipografía y componentes: los de energía, sin cambios. Correspondencia de los
estados de cita-watcher con su paleta:

| Estado | Estilo | Notas |
|---|---|---|
| `HAY_CITA` | ok en relleno sólido (`#3FB950`, texto `#0D1117`) | lo único que destaca así |
| `SIN_CITA` | neutro (`texto-3` sobre `borde-suave`) | |
| `WAF_RECHAZO`, breaker abierto | error (`#F85149` / `#3D1418`) | |
| `CAPTCHA`, `SESION_CADUCADA`, `DESCONOCIDO`, `ERROR_RED`, `PREVIA_FALLIDA`, `ERROR_ICP` | aviso (`#D29922` / `#2B2111`) | filtro agrupado «Incidencias» (`ERROR_ICP` incluido, 01/12/2026) |
| ACTIVA | info (`#58A6FF` / `#132339`) | |
| PAUSADA | como «sin salida» | |
| SIN HORARIO | aviso | no se puede activar |
| Franja caliente / templada / valle / por defecto | `#D29922` / `#2F81F7` / `#6E7681` / rayado | barras de semana |

Resultado de la reserva (`sesion_reserva.resultado`) y situación posterior:

| Base | CMS | Estilo |
|---|---|---|
| `confirmada` | RESERVADA | ok sólido |
| `sin_confirmacion` | REVISAR | aviso |
| `cancelada` | PERDIDA | neutro |
| `NULL`, `cerrada IS NULL` y `detalle IS NULL` | EN CURSO | info: la reserva sigue (p. ej. esperando el CAPTCHA) |
| `NULL` con `detalle` | PARADA | aviso |
| anulada después de reservar | ANULADA | error |

No se usa «atendida» (en ICP significa que la persona fue a la cita). La asistencia es
un campo aparte que se marca a mano (§7).

EN CURSO y PARADA (01/12/2026): las dos tienen `resultado` NULL y `cerrada` NULL, porque
una reserva parada deja la sesión abierta para la persona (`citas.cerrar_sesion(…,
cerrar=False)` en `recorrido.py`). Las distingue `detalle`: el motor lo escribe al parar
(con el motivo) y no existe mientras la reserva sigue (solo `abrir_sesion`). Si el motor
se cae a media reserva, la fila se queda «en curso» para siempre: pasados
`reserva.max_s` + `reserva.espera_persona_s` desde `abierta`, el CMS la muestra como
PARADA «sin cerrar» (a decidir en la 2d).

## 4. Navegación y cabecera

- Barra lateral (≥ 900 px): Búsquedas, Clientes, Trámites, Citas reservadas, Relevo,
  Consultas (todas), Actividad del sistema, Parámetros, Catálogo y perfiles; abajo
  Grafana (enlace, sin más funcionalidad por ahora) y `/salud`. **Sin «Horarios»**
  (01/12/2026): las maquetas lo traen, pero el horario es de cada búsqueda (§6.3) y se
  llega a él desde su fila. Las secciones de fases aún no hechas se ven atenuadas, sin
  enlace y con su fase.
- Cabecera: ruta en mono (`cms / búsquedas`) y chips: «último recorrido HH:MM», salida
  `AS3352 · hora`, breaker, franja vigente y «próximo no antes de HH:MM» (01/12/2026: en
  lugar del estado de `vigilar` y de «próximo HH:MM»). El CMS no ve el proceso `vigilar`:
  el último recorrido sale de `icp_recorrido` y el próximo se calcula desde la base con
  `planificador.siguiente` y el jitter a cero, porque el instante exacto lo sortea
  `vigilar`. El chip del último recorrido pasa a aviso si lleva más de 30 min sin
  recorridos con alguna búsqueda en su ventana.
- Contador en «Actividad del sistema» con lo que pide atención (breaker abierto,
  salida no verificada, aviso de ntfy no entregado), color del más grave.
- < 900 px: cabecera con ruta y campana; barra inferior Búsquedas, Consultas, Relevo,
  Ajustes; tablas convertidas en tarjetas; zonas táctiles ≥ 44 px.

## 5. Componentes comunes

- **Selector de periodo**: Hoy · 7 días · 30 días · Rango (dos `date`). Etiqueta con
  el rango resuelto a la derecha («25/11 – 01/12 · 7 días»).
- **Filtros por estado** con recuento en cada botón; el recuento respeta el resto de
  filtros. Un filtro sin resultados muestra un texto, no una tabla vacía.
- **Paginación** al pie de cada listado: «Mostrar» con valores fijos 10/25/50/100
  (no editable a mano), «1–25 de 444» y anterior/siguiente.
- **Maestro-detalle**: pulsar una fila (botón en la primera celda, `aria-pressed`) la
  marca con la barra azul lateral y carga el panel inferior, cuyo título nombra el
  elemento («Consultas de huella-burgos-db · 25/11–01/12»).
- **Cambios en borrador** (Parámetros): banner ámbar «N cambios sin aplicar» con
  Descartar y «Validar y aplicar».
- **Acciones destructivas**: confirmación escribiendo el alias.

## 6. Pantallas

### 6.1 Búsquedas

- Periodo; indicadores: consultas de todas las búsquedas, `HAY_CITA`, incidencias,
  aperturas del breaker.
- Tabla: búsqueda (nombre + cliente), **trámite** (alias · código, debajo provincia y
  oficina), estado, ventana vigente (debajo la franja que rige ahora), consultas del
  periodo (+ última), consultas por día (barras; ámbar si hubo incidencia), acciones
  (Pausar/Activar, Horario, o «Definir horario» si no tiene).
- Filtros: Todas · Activas · Pausadas · Sin horario.
- Detalle: consultas de la búsqueda seleccionada, filtros Todos · `SIN_CITA` ·
  `HAY_CITA` · Incidencias · `WAF_RECHAZO`; columnas inicio, estado, paso alcanzado,
  duración, mensaje, enlace al detalle. El filtro vuelve a «Todos» al cambiar de
  búsqueda.
- Móvil: mismo periodo y paginación; el detalle de consultas es una pantalla aparte.

### 6.2 Nueva búsqueda

- 1 · Cliente: primero los que no tienen búsqueda (alias + NIE enmascarado); los que ya
  tienen, en un `<details>` «Mostrar también clientes que ya tienen búsqueda». Un
  cliente puede tener varias búsquedas. Enlace a alta de cliente.
- 2 · Trámite y provincia: solo trámites con alias; los perfiles no verificados,
  marcados.
- 3 · Nombre: sugerido a partir de alias del trámite, provincia y cliente; editable;
  único.
- Botón «Crear y definir horario»: nace inactiva y lleva al horario.

### 6.3 Horario de una búsqueda

- Solo la **ventana** (días + desde–hasta). Intervalo y jitter de `busqueda_horario`
  no se muestran ni se piden (legado; ver preguntas).
- Indicadores: ventana vigente y desde cuándo, consultas con esa ventana, cambio
  programado.
- «La ventana sobre las franjas globales»: barra por día, franja que rige en cada
  tramo; fuera de la ventana, «no se consulta».
- Nueva ventana: días (selector de 7), desde, hasta, efectiva «Ahora» o «Programar»
  (`datetime-local`); texto que explica el cierre de la vigente.
- Historial con vigencia y nº de consultas.

### 6.4 Clientes

- Listado: alias + NIE enmascarado, nacionalidad, móvil enmascarado, trámites
  («1 buscando · 3 en total»), próxima cita, alta. Filtros Todos · Buscando · Con cita
  · Sin trámites; búsqueda por alias.
- Detalle «Trámites solicitados por <alias>»: filtro por trámite (desplegable) y por
  estado (Todos · En curso · Reservadas · Revisar o perdidas · Anuladas). Columnas:
  trámite · búsqueda · provincia, solicitado, estado, cita (fecha, oficina,
  localizador o motivo), acciones (Confirmación, Anular, Ver búsqueda).

### 6.5 Alta de cliente

- «Titulares» se llama **Clientes** en toda la interfaz (en la base sigue `titular`).
- **Todos los campos obligatorios**: alias, NIE, nacionalidad, nombre y apellidos,
  móvil, correo.
- Validación (en `datos/`, compartida con la CLI; el navegador solo adelanta):

| Campo | Regla |
|---|---|
| Alias | minúsculas, cifras y guiones; único |
| NIE | `[XYZ]\d{7}[A-Z]` + letra de control (mód. 23) |
| Nacionalidad | existe en `pais_icp` |
| Nombre y apellidos | no vacío; sin normalizar |
| Móvil | +34 y 9 cifras que empiezan por 6 o 7 |
| Correo | `usuario@dominio.tld` |

- Errores: banner rojo arriba con enlaces a los campos y mensaje por campo
  (`aria-invalid`, `aria-describedby`). Formulario `autocomplete="off"`, sin datos en
  la sesión ni en logs. Resumen enmascarado antes de guardar.
- NIE, nombre, móvil y correo cifrados con pgcrypto.

### 6.6 Trámites

Adaptada al modelo de la 2e el 09/12/2026 (decisión del usuario al aprobar la 2e-3): el
alias es del trámite, vale para todas las provincias y agrupa códigos por orden de
preferencia; el texto lo pone cada provincia. Lo de antes (un alias por código, importar
`[{codigo, grupo, texto}]`, alta con el texto) queda sustituido por esto:

- Trámites: alias y nombre, grupo, códigos por preferencia («4031 › 4096»), provincias con
  captura que lo tienen («2 de 3») y búsquedas. Debajo, los perfiles frente al catálogo
  (coincide / texto distinto / ya no aparece / no está / provincia sin captura).
- Un trámite: ficha, cambio de códigos (separados por comas, validados contra el
  catálogo y el grupo) y cobertura por provincia (acceso, código usado y su texto;
  primero las que no lo tienen).
- Alta: alias, nombre, grupo y códigos. El texto no se escribe: sale de cada provincia.
- Importar `tramites.json` con vista previa: provincias nuevas, trámites NUEVOS,
  CAMBIADOS (antes y ahora) y que ya no aparecen; provincias saltadas por tener una captura
  más reciente; «Aplicar» guarda lo revisado. Nunca borra: lo ausente queda marcado.
- Provincias: filtros Capturadas · Pendientes · Con fallo · No admitidas; por provincia, su
  desplegable (filtro por grupo) y si el crawler la recorre.

### 6.7 Citas e intentos de reserva

- Indicadores: citas en los próximos 7 días (RESERVADA, fecha hoy..hoy+7), citas
  pendientes · total (RESERVADA, fecha ≥ hoy, sin anular), por revisar (REVISAR +
  PARADA), perdidas.
- **Agrupar por** Fecha · Trámite · Provincia; las columnas omiten el dato del grupo.
  Los grupos no se parten entre páginas.
- Filtros: periodo (Próximas · Pasadas · Todas), estado (§3), provincia, trámite.
- La fecha de PERDIDA/REVISAR/PARADA es la del hueco visto (`sesion_reserva.detalle`).
- Acción por fila: Confirmación, Revisar, Ver intento, Marcar asistencia (pasadas
  sin marcar).

### 6.8 Confirmación de cita

- Cita (fecha, hora, oficina), localizador y origen, trámite y cliente.
- «Cómo se consiguió»: `HAY_CITA` → sesión abierta → confirmada (→ anulada).
- **Justificantes: las PNG de `citas/…` se muestran** (selector de página, ver a
  tamaño completo) y **el PDF se genera a partir de ellas al pedirlo**. Es la única
  pantalla con datos personales en claro: se indica en la propia pantalla y queda
  fuera del test de datos personales.
- Anular (zona roja): vía «Ya la anulé en ICP: registrarlo» o «Abrir sesión de
  anulación en noVNC» (requiere cambio en el motor, no verificado); motivo; escribir
  el alias. Tras anular: ANULADA y la búsqueda queda pausada.

### 6.9 Parámetros · franjas de frecuencia

- `frecuencia.franjas` como lista ordenada (gana la primera que contiene el momento):
  orden, franja (caliente/templada/valle), días, inicio–fin, `min_s`–`max_s` (y en
  minutos). Subir, bajar, modificar, quitar, añadir. Varias filas pueden tener el
  mismo nombre.
- Fila fija `frecuencia.por_defecto`.
- «Semana resultante»: 7 barras 0–24 h con el orden ya resuelto.
- `intervalo.minimo_s`.
- «Sesiones nuevas en ICP por hora»: por franja, espera, sesiones/h con una búsqueda y
  con N (selector 1–5). Rango = 60 ÷ espera máx – 60 ÷ espera mín; total × N.
- Cambios en borrador; «Validar y aplicar» llama a `parametros.fijar` con el conjunto.

### 6.10 Actividad del sistema

- Pestaña Resumen: indicadores (breaker, aperturas 7 días, pide atención, salida);
  breaker de 7 días como franjas sobre 24 h; eventos unificados con filtros Breaker ·
  Búsquedas · Parámetros · Salida · Avisos ntfy, y origen (motor/cms).
- Pestaña Logs: «En directo / En pausa · N nuevas» (SSE), nivel mínimo, componente,
  búsqueda, texto; mono, nivel en color, fondo tenue en WARNING/ERROR; las más
  recientes arriba. Descarga: lo filtrado, última hora, hoy, 7 días o rango, en `.log`
  o `.jsonl.gz`.

### 6.11 Relevo del CAPTCHA (móvil)

- Banner ok con `HAY_CITA`, búsqueda, consulta y hora; cuenta atrás del CAPTCHA (5
  min) y «sesión hasta HH:MM»; botón principal «Abrir sesión (noVNC)»; lo visible en
  `acCitar`; «Registrar a mano» y «Cerrar sesión». Se actualiza por SSE.

## 7. Cambios de modelo y del motor que salen de las maquetas

Migraciones nuevas (las publicadas son inmutables):

- `tramite` (código, grupo, texto, **alias** único nullable, visto en la última
  importación). Relación con provincia y aplicación de ICP según 2e.
- `titular`: móvil y correo cifrados, obligatorios (si no lo están ya).
- `cita_reservada`: `asistencia` (NULL | `acudio` | `no_acudio`), `anulada`
  timestamptz, `motivo_anulacion`, `origen_anulacion`.
- `aviso` (instante, topic, prioridad, título, entregado, error): avisos de ntfy.
- Vistas para el CMS: consultas por búsqueda y día local; recuentos por estado;
  citas e intentos (`sesion_reserva` LEFT JOIN `cita_reservada`).

Motor:

- Logs además en JSON por líneas en un volumen `logs/` con rotación; el CMS lo monta
  en solo lectura (nunca el socket de Docker). Parámetro de retención.
- Registrar los avisos de ntfy en `aviso`.
- (Opcional, no verificado) sesión de anulación por noVNC: rama «Anular Cita» de
  `acValidarEntrada` en la lista cerrada.
