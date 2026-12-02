-- 0015: límite global de sesiones nuevas frente a F5.
--
-- F5 limita los navegadores nuevos por IP, no las consultas de uno abierto (01/12/2026:
-- con una sesión nueva cada ~3 min bloqueó a los ~20 min; el 02/12, con ≥ 14 min entre
-- sesiones nuevas, ningún rechazo). Con varias búsquedas activas, cada una abre sus
-- propios navegadores: el mínimo entre sesiones nuevas se cuenta aquí, para todas las
-- búsquedas y para `probar`, bajo el mismo advisory lock que el suelo entre consultas
-- (icp/intervalo.py).
ALTER TABLE icp_recorrido ADD COLUMN sesion_nueva boolean NOT NULL DEFAULT false;
CREATE INDEX ON icp_recorrido (inicio) WHERE sesion_nueva;

INSERT INTO parametro (nombre, vigencia, valor)
VALUES ('sesion.nueva_min_s', tstzrange(now(), NULL, '[)'), '600'::jsonb);
