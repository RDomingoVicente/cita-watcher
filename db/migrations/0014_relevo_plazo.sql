-- 0014: plazo de la sesión que queda «en manos de la persona» tras HAY_CITA.
--
-- Hasta ahora, tras un HAY_CITA sin reserva automática (o con la reserva parada, fallida o
-- imposible) vigilar dejaba de consultar esa búsqueda hasta reiniciarse: con una sola
-- búsqueda activa, se dejaba de vigilar sin aviso (revisión del 02/12/2026). Pasado este
-- plazo, vigilar cierra el navegador y avisa: si no se llegó a reservar, la búsqueda
-- vuelve a vigilarse; si la reserva empezó y se paró, se pausan las búsquedas del titular
-- (la persona pudo terminarla a mano). 30 min: no se sabe cuánto aguanta ICP una sesión
-- parada (sin verificar).
INSERT INTO parametro (nombre, vigencia, valor)
VALUES ('reserva.relevo_max_s', tstzrange(now(), NULL, '[)'), '1800'::jsonb);
