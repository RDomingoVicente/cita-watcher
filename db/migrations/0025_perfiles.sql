-- 0025 (fase 2f-1, plan aprobado por el usuario el 14/12/2026): perfiles de trámite en la
-- base. Hasta ahora eran ficheros TOML de perfiles/ dentro de las imágenes; desde esta
-- migración el motor y el CMS los leen de aquí y los TOML quedan como semilla y para los
-- tests. Sin vuelta a los TOML si falta la base (decisión del usuario).
--
-- - perfil: el identificador (el mismo slug de siempre, busqueda.perfil lo referencia).
-- - perfil_version: lo que se usa en ICP, con vigencia [desde, hasta) como los horarios.
--   Cambiar un perfil cierra la versión vigente y abre otra; una búsqueda activa toma la
--   nueva al abrir su siguiente sesión (decisión del usuario). Nunca se borran.
-- - verificacion: hasta dónde se ha visto contra ICP real con esa versión. Una búsqueda
--   no se activa con un perfil «sin_reconocer» (decisión del usuario): `catalogo.sh
--   reconocer` lo pasa a «acentrada» si el formulario coincide, y una consulta que llega
--   a acCitar (SIN_CITA o HAY_CITA), a «accitar». Es lo único que cambia de una versión.
-- - consulta.perfil_version_id: con qué versión del perfil se hizo cada consulta.
--
-- Datos públicos de ICP (provincia, códigos y textos de los desplegables): sin datos
-- personales.

CREATE TABLE perfil (
    id     text PRIMARY KEY CHECK (id ~ '^[a-z0-9][a-z0-9-]{0,63}$'),
    creado timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE perfil_version (
    id             integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    perfil_id      text NOT NULL REFERENCES perfil,
    vigencia       tstzrange NOT NULL CHECK (
                       NOT isempty(vigencia) AND NOT lower_inf(vigencia)
                       AND lower_inc(vigencia) AND NOT upper_inc(vigencia)),
    provincia      text NOT NULL CHECK (length(provincia) BETWEEN 1 AND 60),  -- texto de index
    grupo          text NOT NULL CHECK (grupo IN ('policia', 'extranjeria')),
    -- Solo la oficina que citar trae seleccionada (perfiles.OFICINA_PRESELECCIONADA):
    -- cambiarla envía el formulario a un destino no verificado.
    oficina_codigo text NOT NULL DEFAULT '99' CHECK (oficina_codigo = '99'),
    oficina_texto  text NOT NULL DEFAULT 'Cualquier oficina' CHECK (oficina_texto = 'Cualquier oficina'),
    tramite_codigo text NOT NULL CHECK (tramite_codigo ~ '^[0-9]{1,6}$'),
    tramite_texto  text NOT NULL CHECK (length(tramite_texto) BETWEEN 1 AND 300),
    documento      text NOT NULL CHECK (documento IN ('nie', 'pasaporte')),
    campos         text[] NOT NULL CHECK (
                       campos <@ ARRAY['nie', 'nombre', 'nacionalidad', 'anno_nacimiento', 'caducidad_tarjeta']
                       AND campos @> ARRAY['nie', 'nombre']),
    verificacion   text NOT NULL DEFAULT 'sin_reconocer'
                       CHECK (verificacion IN ('sin_reconocer', 'acentrada', 'accitar')),
    verificado     timestamptz,           -- cuándo se alcanzó el nivel actual
    origen         text NOT NULL CHECK (origen IN ('semilla', 'cli', 'cms')),
    creado         timestamptz NOT NULL DEFAULT now(),
    CHECK ((verificacion = 'sin_reconocer') = (verificado IS NULL)),
    EXCLUDE USING gist (perfil_id WITH =, vigencia WITH &&)
);

-- Los 16 perfiles de perfiles/*.toml (v0.4.6). Verificación: las cuatro huellas, hasta
-- acCitar (SIN_CITA con `probar`; Burgos y Badajoz, con reservas); el resto, hasta acEntrada
-- (`catalogo.sh reconocer` del 08/12/2026 en Burgos y del 14/12/2026 en Madrid y Barcelona).
-- Un test de integración comprueba que coinciden campo a campo con los TOML.
CREATE TEMPORARY TABLE semilla (id text, provincia text, grupo text, codigo text, texto text,
                                documento text, campos text[], verificacion text) ON COMMIT DROP;
INSERT INTO semilla VALUES
    ('badajoz-huella-tie', 'Badajoz', 'policia', '4010',
     'POLICÍA-TOMA DE HUELLAS (EXPEDICIÓN DE TARJETA) INICIAL, RENOVACIÓN, DUPLICADO Y LEY 14/2013',
     'nie', ARRAY['nie', 'nombre', 'nacionalidad'], 'accitar'),
    ('barcelona-asignacion-nie', 'Barcelona', 'policia', '4031',
     'POLICIA-ASIGNACIÓN DE NIE',
     'pasaporte', ARRAY['nie', 'nombre', 'nacionalidad', 'anno_nacimiento'], 'acentrada'),
    ('barcelona-certificado-ue', 'Barcelona', 'policia', '4038',
     'POLICIA-CERTIFICADO DE REGISTRO DE CIUDADANO DE LA U.E.',
     'nie', ARRAY['nie', 'nombre'], 'acentrada'),
    ('barcelona-huella-tie', 'Barcelona', 'policia', '4010',
     'POLICÍA-TOMA DE HUELLAS (EXPEDICIÓN DE TARJETA) INICIAL, RENOVACIÓN, DUPLICADO Y LEY 14/2013',
     'nie', ARRAY['nie', 'nombre', 'nacionalidad'], 'accitar'),
    ('barcelona-recogida-tie', 'Barcelona', 'policia', '4036',
     'POLICIA - RECOGIDA DE TARJETA DE IDENTIDAD DE EXTRANJERO (TIE)',
     'nie', ARRAY['nie', 'nombre'], 'acentrada'),
    ('barcelona-regreso', 'Barcelona', 'policia', '20',
     'AUTORIZACIÓN DE REGRESO',
     'nie', ARRAY['nie', 'nombre'], 'acentrada'),
    ('burgos-asignacion-nie', 'Burgos', 'policia', '4031',
     'POLICIA-ASIGNACIÓN DE NIE',
     'pasaporte', ARRAY['nie', 'nombre', 'nacionalidad', 'anno_nacimiento'], 'acentrada'),
    ('burgos-certificado-ue', 'Burgos', 'policia', '4038',
     'POLICIA-CERTIFICADO DE REGISTRO DE CIUDADANO DE LA U.E.',
     'nie', ARRAY['nie', 'nombre'], 'acentrada'),
    ('burgos-huella-tie', 'Burgos', 'policia', '4010',
     'POLICÍA-TOMA DE HUELLAS (EXPEDICIÓN DE TARJETA) INICIAL, RENOVACIÓN, DUPLICADO Y LEY 14/2013',
     'nie', ARRAY['nie', 'nombre', 'nacionalidad'], 'accitar'),
    ('burgos-recogida-tie', 'Burgos', 'policia', '4036',
     'POLICIA - RECOGIDA DE TARJETA DE IDENTIDAD DE EXTRANJERO (TIE)',
     'nie', ARRAY['nie', 'nombre'], 'acentrada'),
    ('burgos-regreso', 'Burgos', 'policia', '20',
     'POLICIA-AUTORIZACIÓN DE REGRESO',
     'nie', ARRAY['nie', 'nombre', 'anno_nacimiento', 'caducidad_tarjeta'], 'acentrada'),
    ('madrid-asignacion-nie', 'Madrid', 'policia', '4031',
     'POLICIA-ASIGNACIÓN DE N.I.E.',
     'pasaporte', ARRAY['nie', 'nombre', 'nacionalidad', 'anno_nacimiento'], 'acentrada'),
    ('madrid-certificado-ue', 'Madrid', 'policia', '4038',
     'POLICIA-CERTIFICADO DE REGISTRO DE CIUDADANO DE LA U.E.',
     'nie', ARRAY['nie', 'nombre'], 'acentrada'),
    ('madrid-huella-tie', 'Madrid', 'policia', '4010',
     'POLICÍA-TOMA DE HUELLAS (EXPEDICIÓN DE TARJETA) INICIAL, RENOVACIÓN, DUPLICADO Y LEY 14/2013',
     'nie', ARRAY['nie', 'nombre', 'nacionalidad'], 'accitar'),
    ('madrid-recogida-tie', 'Madrid', 'policia', '4036',
     'POLICIA - RECOGIDA DE TARJETA DE IDENTIDAD DE EXTRANJERO (TIE)',
     'nie', ARRAY['nie', 'nombre'], 'acentrada'),
    ('madrid-regreso', 'Madrid', 'policia', '20',
     'AUTORIZACIÓN DE REGRESO',
     'nie', ARRAY['nie', 'nombre', 'anno_nacimiento', 'caducidad_tarjeta'], 'acentrada');

INSERT INTO perfil (id) SELECT id FROM semilla;
INSERT INTO perfil_version (perfil_id, vigencia, provincia, grupo, tramite_codigo, tramite_texto,
                            documento, campos, verificacion, verificado, origen)
SELECT id, tstzrange(now(), NULL), provincia, grupo, codigo, texto, documento, campos,
       verificacion, now(), 'semilla'
FROM semilla;

-- Búsquedas con un perfil que ya no está en perfiles/ (no debería haber): el perfil queda
-- sin versión, así que la búsqueda no se activa ni se vigila hasta darle una.
INSERT INTO perfil (id) SELECT DISTINCT perfil FROM busqueda WHERE perfil NOT IN (SELECT id FROM perfil);

ALTER TABLE busqueda ADD CONSTRAINT busqueda_perfil_fkey FOREIGN KEY (perfil) REFERENCES perfil;
CREATE INDEX ON busqueda (perfil);

ALTER TABLE consulta ADD COLUMN perfil_version_id integer REFERENCES perfil_version;

GRANT SELECT ON perfil, perfil_version TO cita_ro;
