-- Fecha en que el titular dio su consentimiento al tratamiento de sus datos (etapa 2,
-- fase 2c, decisión del 03/12/2026: pregunta 9 de docs/tareas/etapa-2-cms.md).
--
-- Obligatoria en cada alta nueva (CLI y CMS, validada en datos/titulares.py: no futura).
-- Los titulares dados de alta antes quedan sin fecha (NULL): el CMS lo indica.
ALTER TABLE titular ADD COLUMN consentimiento date;

COMMENT ON COLUMN titular.consentimiento IS
    'Fecha del consentimiento del titular (no es dato personal: sin cifrar). NULL: alta anterior a la 0017.';
