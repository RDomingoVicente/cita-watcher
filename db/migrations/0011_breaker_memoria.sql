-- 0011: memoria del breaker ante WAF_RECHAZO.
--
-- Hasta ahora, una consulta con éxito ponía a cero la escalada: tras cada rechazo la
-- pausa volvía a ser breaker.espera_s. El 01/12/2026, en el NAS, F5 rechazó a las 13:21,
-- una consulta pasó a las 13:36 y la siguiente (13:39) volvió a caer: F5 recuerda la IP
-- más allá de la pausa. Desde esta versión, si hubo otro WAF_RECHAZO en las últimas
-- breaker.memoria_s, la espera es la de aquel por breaker.factor (hasta breaker.max_s),
-- aunque entre medias hubiera éxitos. 0 = sin memoria (como antes).
INSERT INTO parametro (nombre, vigencia, valor)
VALUES ('breaker.memoria_s', tstzrange(now(), NULL, '[)'), '21600'::jsonb);
