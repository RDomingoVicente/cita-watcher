-- 0001: modelo inicial de la etapa 1 (docs/tareas/etapa-1-monitor.md, E1.3).
--
-- Marcas temporales en UTC (timestamptz); Europe/Madrid solo en las vistas.
-- schema_migrations la crea el propio `migrar` antes de aplicar esta migración.

CREATE EXTENSION IF NOT EXISTS pgcrypto;
-- Necesaria para el EXCLUDE de busqueda_horario (igualdad sobre integer en GiST).
CREATE EXTENSION IF NOT EXISTS btree_gist;

-- Rol de solo lectura (Grafana y consultas a mano). Se crea sin LOGIN ni contraseña:
-- `migrar` le asigna la de CITA_RO_PASSWORD (los secretos no van en git). Los roles
-- son globales del clúster: si ya existe, se reutiliza.
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'cita_ro') THEN
        CREATE ROLE cita_ro NOLOGIN;
    END IF;
END;
$$;

DO $$
BEGIN
    EXECUTE format('GRANT CONNECT ON DATABASE %I TO cita_ro', current_database());
END;
$$;

GRANT USAGE ON SCHEMA public TO cita_ro;

-- Titulares: datos personales cifrados con pgp_sym_encrypt (clave CITA_CLAVE_DATOS).
-- El alias es lo único que aparece en logs, avisos, ficheros y listados.
-- NO legible por cita_ro.
CREATE TABLE titular (
    id           integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    alias        text NOT NULL UNIQUE CHECK (alias ~ '^[a-z0-9][a-z0-9-]{0,39}$'),
    nie_cif      bytea NOT NULL,
    nombre_cif   bytea NOT NULL,
    -- En claro: no identifica a nadie y se compara con pais_icp.
    nacionalidad text NOT NULL CHECK (nacionalidad <> ''),
    creado       timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE busqueda (
    id              integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    nombre          text NOT NULL UNIQUE CHECK (nombre ~ '^[a-z0-9][a-z0-9-]{0,39}$'),
    perfil          text NOT NULL,
    -- NULL tras `titular baja`: la búsqueda y sus consultas se conservan.
    titular_id      integer REFERENCES titular ON DELETE SET NULL,
    activa          boolean NOT NULL DEFAULT false,
    creada          timestamptz NOT NULL DEFAULT now(),
    ultima_consulta timestamptz,
    CONSTRAINT busqueda_activa_con_titular CHECK (NOT activa OR titular_id IS NOT NULL)
);

-- Histórico de altas, activaciones y pausas.
CREATE TABLE busqueda_evento (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    busqueda_id integer NOT NULL REFERENCES busqueda,
    instante    timestamptz NOT NULL DEFAULT now(),
    evento      text NOT NULL CHECK (evento IN ('alta', 'activada', 'desactivada', 'titular_baja')),
    origen      text NOT NULL            -- cli | vigilar
);
CREATE INDEX ON busqueda_evento (busqueda_id, instante);

-- Horarios con vigencia [desde, hasta). Cambiar un horario cierra el vigente en el
-- instante efectivo y abre el nuevo desde ese instante; el EXCLUDE impide solapes.
CREATE TABLE busqueda_horario (
    id            integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    busqueda_id   integer NOT NULL REFERENCES busqueda,
    vigencia      tstzrange NOT NULL CHECK (
                      NOT isempty(vigencia) AND NOT lower_inf(vigencia)
                      AND lower_inc(vigencia) AND NOT upper_inc(vigencia)),
    dias          smallint[] NOT NULL CHECK (
                      dias <@ '{1,2,3,4,5,6,7}'::smallint[] AND cardinality(dias) > 0),
    desde         time NOT NULL,         -- hora local (Europe/Madrid)
    hasta         time NOT NULL,
    intervalo_min integer NOT NULL CHECK (intervalo_min >= 5),
    jitter_min    integer NOT NULL CHECK (jitter_min >= 0 AND jitter_min < intervalo_min),
    creado        timestamptz NOT NULL DEFAULT now(),
    -- Etapa 1: sin franjas que crucen la medianoche.
    CHECK (desde < hasta),
    EXCLUDE USING gist (busqueda_id WITH =, vigencia WITH &&)
);

-- Una fila por ciclo, sea cual sea el estado (incluido PREVIA_FALLIDA).
CREATE TABLE consulta (
    id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    busqueda_id    integer NOT NULL REFERENCES busqueda,
    -- Horario que regía (NULL en una prueba de una búsqueda sin horario).
    horario_id     integer REFERENCES busqueda_horario,
    inicio         timestamptz NOT NULL,
    fin            timestamptz,
    estado         text NOT NULL CHECK (estado IN (
                       'SIN_CITA', 'HAY_CITA', 'WAF_RECHAZO', 'CAPTCHA', 'SESION_CADUCADA',
                       'ERROR_RED', 'PREVIA_FALLIDA', 'DESCONOCIDO')),
    paso_alcanzado text,
    ip_salida      inet,
    asn            integer,
    support_id     text,
    mensaje        text,                 -- texto final normalizado
    html_ref       text,                 -- ruta del HTML ofuscado, si se guardó
    detalle        jsonb NOT NULL DEFAULT '{}',
    CHECK (fin IS NULL OR fin >= inicio)
);
CREATE INDEX ON consulta (busqueda_id, inicio);
CREATE INDEX ON consulta (inicio);

-- Lo visible en acCitar al detectar HAY_CITA, sin avanzar.
CREATE TABLE cita_ofertada (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    consulta_id bigint NOT NULL REFERENCES consulta,
    oficina     text,
    fecha       date,
    hora        time,
    texto       text NOT NULL
);
CREATE INDEX ON cita_ofertada (consulta_id);

CREATE TABLE sesion_reserva (
    consulta_id  bigint PRIMARY KEY REFERENCES consulta,
    abierta      timestamptz NOT NULL,
    cerrada      timestamptz,
    resultado    text CHECK (resultado IN ('confirmada', 'sin_confirmacion', 'cancelada')),
    dir_capturas text,
    CHECK (cerrada IS NULL OR cerrada >= abierta)
);

CREATE TABLE cita_reservada (
    id          integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    consulta_id bigint NOT NULL REFERENCES consulta,
    localizador text,
    fecha_cita  date NOT NULL,
    hora_cita   time,
    oficina     text,
    reservada   timestamptz NOT NULL DEFAULT now(),
    origen      text NOT NULL CHECK (origen IN ('detector', 'manual'))
);

CREATE TABLE breaker_evento (
    id      integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    abierto timestamptz NOT NULL,
    cerrado timestamptz,
    causa   text NOT NULL,
    espera  interval NOT NULL,
    CHECK (cerrado IS NULL OR cerrado >= abierto)
);

-- Catálogo de nacionalidades del desplegable de acEntrada (paso 1b, desde la
-- fixture). Mientras esté vacío, la nacionalidad se acepta como texto libre.
CREATE TABLE pais_icp (
    nombre text PRIMARY KEY
);

-- Vistas. Se ejecutan con los permisos de su dueño: exponen el alias del titular
-- pero ningún campo cifrado, y cita_ro las lee sin acceso a `titular`.

CREATE VIEW v_consulta AS
SELECT c.id,
       b.nombre                                  AS busqueda,
       b.perfil,
       t.alias                                   AS titular,
       c.horario_id,
       c.inicio,
       c.fin,
       c.inicio AT TIME ZONE 'Europe/Madrid'     AS inicio_local,
       extract(epoch FROM c.fin - c.inicio)      AS duracion_s,
       c.estado,
       c.paso_alcanzado,
       c.ip_salida,
       c.asn,
       c.support_id,
       c.mensaje,
       c.html_ref
FROM consulta c
JOIN busqueda b ON b.id = c.busqueda_id
LEFT JOIN titular t ON t.id = b.titular_id;

-- Disponibilidad por día de la semana (ISO) y tramo de 15 min en hora local. Solo
-- cuentan las consultas concluyentes (SIN_CITA o HAY_CITA): un fallo de red o un
-- rechazo no dice nada de la disponibilidad.
CREATE VIEW v_disponibilidad_franja AS
WITH l AS (
    SELECT b.nombre AS busqueda,
           c.estado,
           c.inicio AT TIME ZONE 'Europe/Madrid' AS local
    FROM consulta c
    JOIN busqueda b ON b.id = c.busqueda_id
    WHERE c.estado IN ('SIN_CITA', 'HAY_CITA')
)
SELECT busqueda,
       extract(isodow FROM local)::smallint AS dia_semana,
       (date_trunc('hour', local)
        + floor(extract(minute FROM local) / 15) * interval '15 minutes')::time AS tramo,
       count(*)                                     AS n,
       count(*) FILTER (WHERE estado = 'HAY_CITA')  AS n_hay_cita,
       round(100.0 * count(*) FILTER (WHERE estado = 'HAY_CITA') / count(*), 1) AS pct_hay_cita
FROM l
GROUP BY 1, 2, 3;

CREATE VIEW v_cita_reservada AS
SELECT r.id,
       r.consulta_id,
       b.nombre    AS busqueda,
       b.perfil,
       t.alias     AS titular,
       r.localizador,
       r.fecha_cita,
       r.hora_cita,
       r.oficina,
       r.reservada,
       r.reservada AT TIME ZONE 'Europe/Madrid' AS reservada_local,
       r.origen
FROM cita_reservada r
JOIN consulta c ON c.id = r.consulta_id
JOIN busqueda b ON b.id = c.busqueda_id
LEFT JOIN titular t ON t.id = b.titular_id;

-- Permisos de cita_ro: explícitos, tabla a tabla y sin ALTER DEFAULT PRIVILEGES, para
-- que `titular` (y cualquier tabla futura con datos personales) no quede legible por
-- accidente. Cada migración nueva concede los suyos; un test lo comprueba.
GRANT SELECT ON schema_migrations, busqueda, busqueda_evento, busqueda_horario, consulta,
                cita_ofertada, sesion_reserva, cita_reservada, breaker_evento, pais_icp,
                v_consulta, v_disponibilidad_franja, v_cita_reservada
      TO cita_ro;
