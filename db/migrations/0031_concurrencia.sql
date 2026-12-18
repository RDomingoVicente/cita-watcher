-- 0031: consultas solapadas (fase 3c de la etapa 3, plan aprobado el 18/12/2026).
--
--   icp_recorrido.fin: cuándo terminó la consulta contra ICP. Solo intervalo.reservar crea
--       recorridos en curso (fin NULL) y su dueño lo marca al terminar la consulta, antes de
--       la reserva (que no ocupa plaza). Cualquier otra fila nace terminada (por defecto, la
--       hora de inserción); las anteriores a esta migración, con fin = inicio. Un recorrido
--       sin fin de hace más de motor.consulta_max_s (motor caído, trabajador colgado) no
--       cuenta.
--   motor.concurrencia_max (1): recorridos en curso a la vez, sumando vigilar, probar,
--       reconocimientos y catálogo. Entre 1 y 5 (validación en datos/parametros.py). Con 1,
--       como hasta la 0030. Sin verificar contra ICP real con más de 1 (cómo responde F5 a
--       dos navegadores a la vez desde la misma IP).
--
-- cita_ro y cita_cms ya leen icp_recorrido entera (0002 y 0013).
ALTER TABLE icp_recorrido ADD COLUMN fin timestamptz;
UPDATE icp_recorrido SET fin = inicio;
ALTER TABLE icp_recorrido ALTER COLUMN fin SET DEFAULT clock_timestamp();
CREATE INDEX ON icp_recorrido (inicio) WHERE fin IS NULL;

INSERT INTO parametro (nombre, vigencia, valor)
VALUES ('motor.concurrencia_max', tstzrange(now(), NULL, '[)'), '1'::jsonb);
