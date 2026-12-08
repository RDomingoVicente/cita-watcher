-- 0023 (fase 2e-1): catálogo de trámites de ICP en la base (decisiones del usuario,
-- 08/12/2026).
--
-- - provincia: las de ICP con su aplicación (base_path). Que el cliente pueda visitarla
--   lo decide la lista cerrada del código (icp/urls.py), nunca esta tabla: el CHECK solo
--   admite las cinco aplicaciones que enseña el index de ICP. Sustituye a
--   herramientas/catalogo/provincias.toml y fallidas.json.
-- - provincia_tramite: lo que hay en el desplegable de cada provincia (código, grupo y el
--   texto exacto de esa provincia: el mismo código cambia de texto según la provincia).
--   Nunca se borra: lo que deja de verse queda `ausente`.
-- - tramite y tramite_codigo: los trámites con los que se trabaja, por alias. Un alias
--   vale para todas las provincias y agrupa uno o varios códigos por orden de
--   preferencia; en cada provincia se usa el primero que tenga, con su texto.
-- - catalogo_rechazo: WAF_RECHAZO del crawler (sustituye a rechazo.json).
--
-- Datos públicos (nombres y códigos de los desplegables de ICP): sin datos personales.

CREATE TABLE provincia (
    id int GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    nombre text NOT NULL UNIQUE CHECK (length(nombre) BETWEEN 1 AND 60),
    p int NOT NULL UNIQUE CHECK (p > 0),
    base_path text NOT NULL
        CHECK (base_path IN ('/icpplus', '/icpplustie', '/icpplustieb', '/icpplustiem', '/icpco')),
    objetivo boolean NOT NULL DEFAULT false,  -- el crawler la recorre
    capturada timestamptz,                    -- última captura buena de su `citar`
    fuente text CHECK (fuente IN ('icp', 'fixture', 'importacion')),
    -- Último estado inesperado del crawler (NULL si la última fue bien). Las tandas se la
    -- saltan; se reintenta a mano con --provincia.
    fallo_estado text CHECK (length(fallo_estado) <= 40),
    fallo_paso text CHECK (length(fallo_paso) <= 40),
    fallo_mensaje text CHECK (length(fallo_mensaje) <= 300),
    fallo_instante timestamptz,
    fallo_intentos int NOT NULL DEFAULT 0 CHECK (fallo_intentos >= 0),
    CHECK ((fallo_estado IS NULL) = (fallo_instante IS NULL))
);

CREATE TABLE provincia_tramite (
    provincia_id int NOT NULL REFERENCES provincia ON DELETE CASCADE,
    codigo text NOT NULL CHECK (codigo ~ '^[0-9]{1,6}$'),
    grupo text NOT NULL CHECK (grupo IN ('policia', 'extranjeria')),
    texto text NOT NULL CHECK (length(texto) BETWEEN 1 AND 300),
    visto timestamptz NOT NULL,                -- captura más reciente en que apareció
    ausente boolean NOT NULL DEFAULT false,    -- no estaba en la última captura de su provincia
    PRIMARY KEY (provincia_id, codigo)
);
CREATE INDEX ON provincia_tramite (codigo);

CREATE TABLE tramite (
    alias text PRIMARY KEY CHECK (alias ~ '^[a-z0-9][a-z0-9-]{0,39}$'),
    nombre text NOT NULL CHECK (length(nombre) BETWEEN 1 AND 100),
    grupo text NOT NULL CHECK (grupo IN ('policia', 'extranjeria'))
);

CREATE TABLE tramite_codigo (
    alias text NOT NULL REFERENCES tramite ON UPDATE CASCADE ON DELETE CASCADE,
    codigo text NOT NULL CHECK (codigo ~ '^[0-9]{1,6}$'),
    prioridad smallint NOT NULL CHECK (prioridad >= 1),
    PRIMARY KEY (alias, codigo),
    UNIQUE (alias, prioridad)
);

CREATE TABLE catalogo_rechazo (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    instante timestamptz NOT NULL DEFAULT clock_timestamp(),
    provincia text NOT NULL CHECK (length(provincia) <= 60),
    tipo text CHECK (length(tipo) <= 40),
    mensaje text CHECK (length(mensaje) <= 300)
);

-- Los cinco trámites de la primera fase (decisión del usuario, 08/12/2026). Códigos del
-- catálogo capturado del 24 al 29/11/2026 (herramientas/catalogo/tramites.json), solo del
-- grupo de policía: los de oficinas de extranjería (4058 regreso, 4121 NIE comunitarios,
-- renovaciones) quedan para otra fase. Asignación de NIE y certificado UE, separados; el
-- combinado 4096 («CERTIFICADOS Y ASIGNACION NIE») sirve a los dos donde no hay otro.
-- Verificado contra ICP real solo el 4010 (Burgos y Badajoz); el resto, sin recorrer.
INSERT INTO tramite (alias, nombre, grupo) VALUES
    ('huellas',         'Huellas (toma de huellas para la TIE; también la regularización)', 'policia'),
    ('recogida-tie',    'Recogida de tarjeta TIE',                                           'policia'),
    ('asignacion-nie',  'Asignación de NIE',                                                 'policia'),
    ('certificado-ue',  'Certificado de registro de ciudadano de la UE',                     'policia'),
    ('regreso',         'Autorización de regreso',                                           'policia');

INSERT INTO tramite_codigo (alias, codigo, prioridad) VALUES
    ('huellas',        '4010', 1),
    ('recogida-tie',   '4036', 1),
    ('asignacion-nie', '4031', 1),
    ('asignacion-nie', '4096', 2),
    ('asignacion-nie', '4079', 3),
    ('asignacion-nie', '4130', 4),
    ('certificado-ue', '4038', 1),
    ('certificado-ue', '22',   2),
    ('certificado-ue', '4096', 3),
    ('regreso',        '20',   1);

GRANT SELECT ON provincia, provincia_tramite, tramite, tramite_codigo, catalogo_rechazo TO cita_ro;
