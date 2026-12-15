-- 0027 (fase 2f-3, plan aprobado por el usuario el 15/12/2026): reconocer perfiles desde
-- el NAS. El CMS (o `perfil reconocer`) pide el reconocimiento de un perfil «sin_reconocer»
-- y `vigilar` lo atiende con las mismas protecciones que una consulta: comprobación de
-- salida, suelo global, `sesion.nueva_min_s` y breaker. Recorre hasta acEntrada sin
-- escribir ni enviar nada y compara el formulario con el perfil: si coincide, la versión
-- sube a «acentrada»; si no, se guardan las diferencias.
--
-- - Una petición abierta (pendiente o en curso) como mucho por perfil.
-- - Va pegada a la versión del perfil que se pidió: si el perfil cambia antes del turno,
--   la petición se cancela (una versión nueva vuelve a estar «sin_reconocer»).
-- - Si `vigilar` se reinicia a mitad, la que estaba en curso queda como «fallo».
-- - icp_recorrido admite el origen «reconocer»: cuenta para el suelo global y para las
--   sesiones nuevas como cualquier otra visita a ICP.
--
-- Datos públicos de ICP (formulario de acEntrada sin rellenar): sin datos personales.

CREATE TABLE reconocimiento (
    id                bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    perfil_id         text NOT NULL REFERENCES perfil,
    perfil_version_id integer NOT NULL REFERENCES perfil_version,
    origen            text NOT NULL CHECK (origen IN ('cli', 'cms')),
    pedido            timestamptz NOT NULL DEFAULT clock_timestamp(),
    estado            text NOT NULL DEFAULT 'pendiente' CHECK (estado IN (
                          'pendiente', 'en_curso', 'coincide', 'no_coincide', 'fallo', 'cancelado')),
    empezado          timestamptz,           -- cuando vigilar obtuvo el turno
    terminado         timestamptz,
    paso              text,                  -- hasta dónde llegó en ICP
    estado_icp        text,                  -- clasificación de ICP si no llegó (WAF_RECHAZO…)
    diferencias       text[] NOT NULL DEFAULT '{}',  -- formulario de acEntrada frente al perfil
    mensaje           text CHECK (length(mensaje) <= 1000),
    html_ref          text,                  -- directorio con el HTML ofuscado
    CHECK ((estado IN ('pendiente', 'en_curso')) = (terminado IS NULL)),
    CHECK (estado <> 'en_curso' OR empezado IS NOT NULL),
    CHECK (estado = 'no_coincide' OR cardinality(diferencias) = 0)
);
CREATE UNIQUE INDEX reconocimiento_abierto ON reconocimiento (perfil_id)
    WHERE estado IN ('pendiente', 'en_curso');
CREATE INDEX ON reconocimiento (perfil_id, pedido DESC);
CREATE INDEX ON reconocimiento (pedido) WHERE estado = 'pendiente';

ALTER TABLE icp_recorrido DROP CONSTRAINT icp_recorrido_origen_check;
ALTER TABLE icp_recorrido ADD CONSTRAINT icp_recorrido_origen_check
    CHECK (origen IN ('vigilar', 'probar', 'reconocer'));

GRANT SELECT ON reconocimiento TO cita_ro;
