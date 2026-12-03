-- Edición de clientes desde el CMS (03/12/2026): registro de qué campos se cambiaron y
-- cuándo, nunca los valores. Se borra con el titular (baja).
CREATE TABLE titular_evento (
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    titular_id integer NOT NULL REFERENCES titular ON DELETE CASCADE,
    instante   timestamptz NOT NULL DEFAULT now(),
    evento     text NOT NULL CHECK (evento IN ('editado')),
    campos     text[] NOT NULL CHECK (
        cardinality(campos) > 0
        AND campos <@ ARRAY['nie', 'nombre', 'nacionalidad', 'movil', 'email', 'consentimiento']
    ),
    origen     text NOT NULL            -- cli | cms
);
CREATE INDEX ON titular_evento (titular_id, instante);

COMMENT ON TABLE titular_evento IS
    'Cambios de un titular: solo los nombres de los campos, sin valores (sin datos personales).';

-- Sin datos personales: legible para el rol de solo lectura, como el resto salvo titular.
GRANT SELECT ON titular_evento TO cita_ro;
