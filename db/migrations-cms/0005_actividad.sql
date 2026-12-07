-- Fase 2d-3a (04/12/2026): «Actividad del sistema», pestaña Resumen. Solo lectura de los
-- avisos de ntfy (motor 0021); el resto (breaker_evento, aviso_problema, busqueda_evento,
-- parametro, consulta) ya lo lee desde la 0013.
GRANT SELECT ON aviso TO cita_cms;
