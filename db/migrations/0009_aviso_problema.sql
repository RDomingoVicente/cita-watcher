-- 0009: deduplicación de los avisos de estado (etapa-1-nas, parte D; E1.7).
--
-- Un problema (salida no verificada, ICP bloqueado, página inesperada, racha de errores)
-- se avisa al aparecer y al resolverse; mientras sigue activo, solo se recuerda cada
-- `avisos.recordatorio_s` (un día). Cada fila es una aparición: queda el histórico.
--
-- clave: 'salida', 'waf', 'pagina:<busqueda_id>' o 'racha:<busqueda_id>'.
-- notificado: primer aviso que ntfy aceptó (NULL si aún no se pudo avisar: se intenta en
--             la siguiente consulta, nunca en bucle).
-- ultimo_aviso: el último aviso aceptado (el primero o un recordatorio).

CREATE TABLE aviso_problema (
    id           integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    clave        text NOT NULL CHECK (clave ~ '^(salida|waf|(pagina|racha):[0-9]+)$'),
    desde        timestamptz NOT NULL DEFAULT clock_timestamp(),
    notificado   timestamptz,
    ultimo_aviso timestamptz,
    avisos       integer NOT NULL DEFAULT 0 CHECK (avisos >= 0),
    resuelto     timestamptz,
    detalle      jsonb NOT NULL DEFAULT '{}',
    CHECK (resuelto IS NULL OR resuelto >= desde),
    CHECK ((notificado IS NULL) = (ultimo_aviso IS NULL))
);

-- Un solo problema abierto por clave.
CREATE UNIQUE INDEX aviso_problema_abierto ON aviso_problema (clave) WHERE resuelto IS NULL;

INSERT INTO parametro (nombre, vigencia, valor)
VALUES ('avisos.recordatorio_s', tstzrange(now(), NULL, '[)'), '86400'::jsonb);

GRANT SELECT ON aviso_problema TO cita_ro;
