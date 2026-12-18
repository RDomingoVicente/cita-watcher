-- 0030: supervisión de los trabajadores de vigilar (fase 3b-2 de la etapa 3, plan aprobado
-- el 17/12/2026).
--
--   motor.navegadores_max (5): navegadores abiertos a la vez. Antes de abrir uno más, el
--       coordinador cierra la sesión que lleve más tiempo sin usarse (nunca una en manos
--       de la persona ni la que reserva). 5 sin medir la memoria del NAS.
--   motor.consulta_max_s (180): una consulta (o un reconocimiento) que pasa de esto se da
--       por colgada: se avisa una vez y se abandona su trabajador; la búsqueda queda en
--       pausa hasta el próximo aviso de cita_busquedas. No aplica a la reserva, que tiene
--       sus propios plazos (reserva.max_s, reserva.espera_persona_s).
--
-- Clave nueva de aviso_problema: trabajador:<busqueda_id> (0 = reconocimientos), para el
-- aviso deduplicado «Fallo interno» (fallo no previsto, hilo muerto o consulta colgada).
INSERT INTO parametro (nombre, vigencia, valor)
VALUES ('motor.navegadores_max', tstzrange(now(), NULL, '[)'), '5'::jsonb),
       ('motor.consulta_max_s', tstzrange(now(), NULL, '[)'), '180'::jsonb);

ALTER TABLE aviso_problema DROP CONSTRAINT aviso_problema_clave_check;
ALTER TABLE aviso_problema ADD CONSTRAINT aviso_problema_clave_check
    CHECK (clave ~ '^(salida|waf|(pagina|racha|trabajador):[0-9]+)$');
