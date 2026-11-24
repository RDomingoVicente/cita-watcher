-- 0004: parámetros de funcionamiento con vigencia y estado ERROR_ICP (paso 1c).
--
-- Cadencia por franja horaria, suelo global entre consultas a ICP, breaker, sesión
-- reutilizada y ASN esperado viven aquí, no en el código (CLAUDE.md, «Convenciones»).
-- Cada parámetro tiene vigencia [desde, hasta): cambiarlo cierra el vigente y abre el
-- nuevo (`python -m cita_watcher parametro fijar`). El valor es JSON.
--
-- Sustituye al intervalo fijo de 5 minutos (decisión del 24/11/2026: el usuario asume el
-- riesgo de bloqueo del WAF y ajusta estos valores si aparecen rechazos).

CREATE TABLE parametro (
    id       integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    nombre   text NOT NULL CHECK (nombre ~ '^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$'),
    vigencia tstzrange NOT NULL CHECK (
                 NOT isempty(vigencia) AND NOT lower_inf(vigencia)
                 AND lower_inc(vigencia) AND NOT upper_inc(vigencia)),
    valor    jsonb NOT NULL,
    creado   timestamptz NOT NULL DEFAULT now(),
    EXCLUDE USING gist (nombre WITH =, vigencia WITH &&)
);

-- Franjas (hora de Madrid, días ISO 1 = lunes): la primera que contiene el instante
-- manda; si ninguna, `frecuencia.por_defecto`. «24:00» = fin del día.
-- Entre semana quedan en «por defecto» (templada) 09:30–10:55 y 12:30–15:00.
INSERT INTO parametro (nombre, vigencia, valor)
SELECT v.nombre, tstzrange(now(), NULL, '[)'), v.valor::jsonb
FROM (VALUES
    ('asn.esperado',           '3352'),
    ('intervalo.minimo_s',     '20'),
    ('frecuencia.franjas',     '[
        {"nombre": "caliente", "dias": [1,2,3,4,5], "desde": "07:58", "hasta": "09:30", "min_s": 22,  "max_s": 43},
        {"nombre": "caliente", "dias": [1,2,3,4,5], "desde": "10:55", "hasta": "12:30", "min_s": 22,  "max_s": 43},
        {"nombre": "templada", "dias": [1,2,3,4,5], "desde": "06:30", "hasta": "07:58", "min_s": 120, "max_s": 300},
        {"nombre": "valle",    "dias": [1,2,3,4,5], "desde": "15:00", "hasta": "24:00", "min_s": 600, "max_s": 900},
        {"nombre": "valle",    "dias": [1,2,3,4,5], "desde": "00:00", "hasta": "06:30", "min_s": 600, "max_s": 900},
        {"nombre": "valle",    "dias": [6,7],       "desde": "00:00", "hasta": "24:00", "min_s": 600, "max_s": 900}
     ]'),
    ('frecuencia.por_defecto', '{"nombre": "templada", "min_s": 120, "max_s": 300}'),
    ('sesion.max_consultas',   '50'),
    ('sesion.max_s',           '1800'),
    ('salida.revalidar_s',     '900'),
    ('breaker.espera_s',       '900'),
    ('breaker.factor',         '2'),
    ('breaker.max_s',          '7200'),
    ('breaker.desconocido_s',  '600'),
    ('error_icp.umbral',       '3')
) AS v(nombre, valor);

-- ERROR_ICP: error del propio ICP (página de error del sistema o 500), transitorio.
ALTER TABLE consulta DROP CONSTRAINT consulta_estado_check;
ALTER TABLE consulta ADD CONSTRAINT consulta_estado_check CHECK (estado IN (
    'SIN_CITA', 'HAY_CITA', 'WAF_RECHAZO', 'CAPTCHA', 'SESION_CADUCADA', 'ERROR_ICP',
    'ERROR_RED', 'PREVIA_FALLIDA', 'DESCONOCIDO'));

GRANT SELECT ON parametro TO cita_ro;
