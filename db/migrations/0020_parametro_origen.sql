-- Fase 2d-2 (decisión del usuario, 03/12/2026): el historial de parámetros dice desde
-- dónde se cambió cada versión. NULL en las filas anteriores (siembra de las migraciones
-- y cambios con la CLI antes de la 0020).
ALTER TABLE parametro
    ADD COLUMN origen text CHECK (origen IN ('cli', 'cms'));

-- cita_ro ya lee parametro (0004); la columna nueva también.
