-- 0033: aviso de motor parado (fase 4b de la etapa 4, plan aprobado el 19/12/2026;
-- docs/tareas/etapa-4-motores-distribuidos.md; respuesta 5: solo aviso, sus búsquedas no se
-- mueven).
--
--   aviso_problema `parado`: un motor con búsquedas activas lleva sin latir más de
--       motor.parado_aviso_s. Lo abre otro motor vivo (el primero por nombre, para que avise
--       uno solo) y lleva el motor parado; se resuelve cuando vuelve a latir.
--   motor.parado_aviso_s (600): más que el reinicio de un ./actualizar, para no avisar en
--       cada actualización. Entre 180 (el latido reciente) y 3600 (validación en
--       datos/parametros.py).
ALTER TABLE aviso_problema DROP CONSTRAINT aviso_problema_clave_check;
ALTER TABLE aviso_problema ADD CONSTRAINT aviso_problema_clave_check
    CHECK (clave ~ '^(salida|waf|parado|(pagina|racha|trabajador):[0-9]+)$');
ALTER TABLE aviso_problema DROP CONSTRAINT aviso_problema_motor_check;
ALTER TABLE aviso_problema ADD CONSTRAINT aviso_problema_motor_check
    CHECK ((clave IN ('salida', 'waf', 'parado')) = (motor IS NOT NULL));

INSERT INTO parametro (nombre, vigencia, valor)
VALUES ('motor.parado_aviso_s', tstzrange(now(), NULL, '[)'), '600'::jsonb);
