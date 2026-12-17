-- Fase 3d (plan aprobado el 17/12/2026): el CMS elige qué hace cada búsqueda ante una cita
-- (motor 0029: `reservar` o `detectar`), en el alta y desde el listado, con
-- `datos.busquedas.cambiar_accion` (que registra el evento en busqueda_evento, cuyo INSERT
-- ya tiene desde la 0013 del motor). El alta no necesita nada: INSERT en busqueda, 0013.
GRANT UPDATE (accion) ON busqueda TO cita_cms;
