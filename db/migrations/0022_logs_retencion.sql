-- 0022 (fase 2d-3b): logs del motor en JSON por líneas, un fichero por día de Madrid en
-- CITA_LOGS_DIR (`logs.py`), que el CMS lee en solo lectura. `vigilar` borra los de más
-- de `logs.retencion_dias` días (decisión del usuario, 04/12/2026: 30).
INSERT INTO parametro (nombre, vigencia, valor)
VALUES ('logs.retencion_dias', tstzrange(now(), NULL, '[)'), '30'::jsonb);
