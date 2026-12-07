-- Fase 2d-3 (decisión del usuario, 04/12/2026): cada intento de aviso por ntfy, para la
-- pantalla «Actividad del sistema» del CMS (avisos no entregados = «pide atención»).
--
-- Sin datos personales: el título pasa antes por el ofuscador; si lo retiene (lleva el
-- NIE o el nombre), se guarda '(retenido)'. Del cuerpo, nada. Del error, solo el tipo
-- (URLError, HTTP 502, datos personales, sin NTFY_TEMA), nunca el texto de la excepción.
CREATE TABLE aviso (
    id        bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    instante  timestamptz NOT NULL DEFAULT clock_timestamp(),
    canal     text NOT NULL CHECK (canal IN ('cita', 'estado', 'prueba')),
    prioridad smallint NOT NULL CHECK (prioridad BETWEEN 1 AND 5),
    titulo    text NOT NULL CHECK (length(titulo) <= 200),
    entregado boolean NOT NULL,
    error     text CHECK (length(error) <= 100),
    CHECK (entregado = (error IS NULL))
);
CREATE INDEX ON aviso (instante);

COMMENT ON TABLE aviso IS 'Intentos de aviso por ntfy (sin cuerpo ni datos personales).';

GRANT SELECT ON aviso TO cita_ro;
