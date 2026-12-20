-- Fase 4c de la etapa 4 (20/12/2026): la pestaña Logs lee de log_motor (motor 0034) en
-- lugar de los ficheros de logs/. Solo lectura.
GRANT SELECT ON log_motor TO cita_cms;
