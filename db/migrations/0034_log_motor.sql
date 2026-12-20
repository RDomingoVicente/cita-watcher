-- Fase 4c de la etapa 4 (plan aprobado el 20/12/2026): los logs de todos los motores en
-- la base, para que el CMS vea también los de los motores remotos. Las mismas claves que
-- el JSON por líneas de logs/ (que sigue como respaldo local de cada motor).
--
-- Sin datos personales: los logs del motor nunca llevan el NIE ni el nombre (regla del
-- motor y test de datos personales). Sin clave ajena a `motor`: una línea puede llegar
-- antes del alta del motor (la propia orden `motor alta`). `recibido` lo pone la base:
-- el directo del CMS solo lee filas recibidas hace unos segundos, porque dos motores
-- insertan a la vez y sus id no se confirman siempre en orden.
--
-- Retención: `logs.retencion_dias` (0022), la misma que la de los ficheros; purga el vigía.
-- Sin datos antiguos: lo de antes del despliegue sigue solo en los ficheros (decisión del
-- usuario, 20/12/2026).
CREATE TABLE log_motor (
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    motor      text NOT NULL CHECK (motor ~ '^[A-Z][A-Z0-9-]{0,39}$'),
    instante   timestamptz NOT NULL,
    recibido   timestamptz NOT NULL DEFAULT clock_timestamp(),
    nivel      text NOT NULL CHECK (nivel IN ('DEBUG', 'INFO', 'WARNING', 'ERROR', 'CRITICAL')),
    componente text NOT NULL CHECK (length(componente) <= 100),
    orden      text CHECK (length(orden) <= 40),
    busqueda   text CHECK (length(busqueda) <= 100),
    mensaje    text NOT NULL CHECK (length(mensaje) <= 4000),
    traza      text CHECK (length(traza) <= 8000)
);
CREATE INDEX ON log_motor (instante);
CREATE INDEX ON log_motor (motor, instante);

COMMENT ON TABLE log_motor IS 'Logs de los motores (sin datos personales), con la retención de logs.retencion_dias.';

GRANT SELECT ON log_motor TO cita_ro;
