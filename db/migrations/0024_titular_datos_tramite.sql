-- 0024 (fase 2e-2, paso 3a; decisiones del usuario del 08/12/2026): datos del titular que
-- piden algunos trámites de ICP.
--
-- - tipo_documento: con qué documento se identifica ante ICP. 'nie' (todos los anteriores)
--   o 'pasaporte' (asignación de NIE: quien la pide aún no tiene NIE). El número sigue en
--   nie_cif, cifrado, sea del tipo que sea. El tipo no es un dato personal.
-- - anno_nacimiento_cif y caducidad_tarjeta_cif: año de nacimiento (asignación de NIE,
--   regreso) y caducidad de la tarjeta actual (regreso), cifrados con pgcrypto como el
--   resto (texto: «1985» y «2027-03-31»). Opcionales: solo los trámites que los piden.
ALTER TABLE titular
    ADD COLUMN tipo_documento text NOT NULL DEFAULT 'nie'
        CHECK (tipo_documento IN ('nie', 'pasaporte')),
    ADD COLUMN anno_nacimiento_cif bytea,
    ADD COLUMN caducidad_tarjeta_cif bytea;

-- Registro de la edición (0018): admite los campos nuevos (solo nombres, nunca valores).
ALTER TABLE titular_evento DROP CONSTRAINT titular_evento_campos_check;
ALTER TABLE titular_evento ADD CONSTRAINT titular_evento_campos_check CHECK (
    cardinality(campos) > 0
    AND campos <@ ARRAY['tipo_documento', 'nie', 'nombre', 'nacionalidad', 'anno_nacimiento',
                        'caducidad_tarjeta', 'movil', 'email', 'consentimiento']
);
