-- Fase 2d-1 (decisiones del usuario, 03/12/2026): anulación y asistencia de las citas, y
-- qué pasa con la búsqueda después.
--
-- Una cita se anula en ICP a mano (por noVNC o en otro navegador) y se registra aquí. El
-- motivo es una lista cerrada: nunca texto libre (podría llevar datos personales). La
-- asistencia se marca a mano después de la fecha.
ALTER TABLE cita_reservada
    ADD COLUMN anulada          timestamptz,
    ADD COLUMN motivo_anulacion text CHECK (motivo_anulacion IN ('otra_via', 'cliente_no_cumplio', 'otro')),
    ADD COLUMN origen_anulacion text CHECK (origen_anulacion IN ('cli', 'cms')),
    ADD COLUMN asistencia       text CHECK (asistencia IN ('acudio', 'no_acudio')),
    ADD CONSTRAINT cita_reservada_anulacion_completa CHECK (
        (anulada IS NULL AND motivo_anulacion IS NULL AND origen_anulacion IS NULL)
        OR (anulada IS NOT NULL AND motivo_anulacion IS NOT NULL AND origen_anulacion IS NOT NULL)
    );

-- La búsqueda de una cita anulada queda ANULADA: no se puede activar (nunca vuelve sola a
-- buscar). Desde ahí, «pasar a pausada» (y luego activarla a mano) o archivarla
-- («borrar»: desaparece de los listados y no se reactiva; su historial y el justificante
-- se conservan).
ALTER TABLE busqueda
    ADD COLUMN anulada   timestamptz,
    ADD COLUMN archivada timestamptz,
    ADD CONSTRAINT busqueda_activa_ni_anulada_ni_archivada
        CHECK (NOT activa OR (anulada IS NULL AND archivada IS NULL));

ALTER TABLE busqueda_evento DROP CONSTRAINT busqueda_evento_evento_check;
ALTER TABLE busqueda_evento ADD CONSTRAINT busqueda_evento_evento_check
    CHECK (evento IN ('alta', 'activada', 'desactivada', 'titular_baja', 'cita_anulada', 'reabierta', 'archivada'));

-- cita_ro ya lee cita_reservada y busqueda (0001); las columnas nuevas también.
