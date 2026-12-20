-- Fase 4d de la etapa 4 (20/12/2026): el CMS sirve el justificante desde la tabla
-- `justificante` (motor 0035), que lleva datos personales en claro. Solo lectura.
GRANT SELECT ON justificante TO cita_cms;
