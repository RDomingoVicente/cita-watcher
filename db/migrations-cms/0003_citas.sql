-- Fase 2d-1 (03/12/2026): lo que el CMS registra a mano sobre las citas y sus búsquedas,
-- con cita_watcher.datos.citas y datos.busquedas (motor 0019).
--   - anulación (fecha, motivo de una lista cerrada y origen) y asistencia de la cita;
--   - cerrar en la base una reserva PARADA que se quedó abierta;
--   - búsqueda ANULADA tras anular su cita, «pasar a pausada» y archivar («borrar»).
GRANT UPDATE (anulada, motivo_anulacion, origen_anulacion, asistencia) ON cita_reservada TO cita_cms;
GRANT UPDATE (cerrada, detalle) ON sesion_reserva TO cita_cms;
GRANT UPDATE (anulada, archivada) ON busqueda TO cita_cms;
