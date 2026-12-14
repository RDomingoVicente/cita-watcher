-- Fase 2f-1 (14/12/2026): perfiles en la base (motor 0025). El CMS los lee para «Nueva
-- búsqueda» y la coherencia del catálogo, y busquedas.alta los comprueba. Solo lectura:
-- darlos de alta y editarlos llega con la 2f-2.
GRANT SELECT ON perfil, perfil_version TO cita_cms;
