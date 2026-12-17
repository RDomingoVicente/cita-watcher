-- 0028: seguir vigilando las demás búsquedas mientras una reserva espera a la persona
-- (fase 3a de la etapa 3, plan aprobado el 17/12/2026).
--
-- Con true, tras un HAY_CITA la reserva corre en su propio hilo y vigilar sigue con las
-- demás búsquedas que tengan su navegador abierto (no abre navegadores nuevos ni atiende
-- reconocimientos hasta que termine, para no tapar el CAPTCHA en Xvfb). Un segundo
-- HAY_CITA durante la reserva no reserva: avisa y su sesión queda para la persona. Con
-- false, como hasta la 0027: la reserva para el bucle hasta que termina.
-- Sin verificar contra ICP real: que una consulta de otra búsqueda coincida con los clics
-- de la reserva («Siguiente», «Sí») sin afectarla.
INSERT INTO parametro (nombre, vigencia, valor)
VALUES ('reserva.vigilar_durante', tstzrange(now(), NULL, '[)'), 'true'::jsonb);
