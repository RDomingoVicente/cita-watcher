-- 0006: relevo humano en el paso 3 de la reserva (decisión del usuario, 27/11/2026).
--
-- La prueba real del 25/11/2026 mostró que el paso 3 de ICP (acOfertarCita, elegir hueco)
-- lleva un CAPTCHA de imagen. El watcher no lo resuelve nunca (CLAUDE.md): marca el
-- primer hueco, avisa por ntfy con el enlace a noVNC y espera a que la persona escriba
-- el CAPTCHA y pulse «Siguiente» y «Sí»; después sigue solo con los pasos 4 y 5.
--
--   reserva.espera_persona_s: cuánto espera a la persona en el paso 3 (no cuenta para
--                             reserva.max_s). 15 min; NO VERIFICADO cuánto aguanta ICP
--                             la página: ajustar tras la primera prueba real.
INSERT INTO parametro (nombre, vigencia, valor)
VALUES ('reserva.espera_persona_s', tstzrange(now(), NULL, '[)'), '900'::jsonb);

-- cita_ro ya lee parametro (0004).
