-- 0007: relevo en el CAPTCHA, tras la primera cita real con relevo (27/11/2026).
--
-- 1. ICP da 5 minutos para completar el paso 3 («DISPONES DE 5 MINUTOS PARA COMPLETAR LA
--    CONFIRMACIÓN», visto el 27/11/2026): reserva.espera_persona_s pasa de 900 a 300.
-- 2. La persona solo escribe el CAPTCHA; el watcher pulsa «Siguiente» y el «Sí» del
--    diálogo jQuery cuando el campo tiene al menos reserva.captcha_min_caracteres y no
--    cambia durante reserva.captcha_quieto_s segundos. El CAPTCHA nunca lo escribe el
--    watcher (CLAUDE.md).
--
-- El valor anterior se cierra como haría `parametro fijar`. Si 0006 y 0007 se aplican en la
-- misma transacción (base nueva), now() coincide y el rango quedaría vacío: se borra.
DELETE FROM parametro
WHERE nombre = 'reserva.espera_persona_s' AND upper_inf(vigencia) AND lower(vigencia) >= now();

UPDATE parametro SET vigencia = tstzrange(lower(vigencia), now(), '[)')
WHERE nombre = 'reserva.espera_persona_s' AND upper_inf(vigencia);

INSERT INTO parametro (nombre, vigencia, valor)
SELECT v.nombre, tstzrange(now(), NULL, '[)'), v.valor::jsonb
FROM (VALUES
    ('reserva.espera_persona_s',       '300'),
    ('reserva.captcha_quieto_s',       '3'),
    ('reserva.captcha_min_caracteres', '4')
) AS v(nombre, valor);
