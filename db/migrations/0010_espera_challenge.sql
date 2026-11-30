-- 0010: espera del challenge de F5 en la tabla parametro (antes, constante de 15 s en
-- icp/flujo.py).
--
-- El 30/11/2026, en el NAS, `probar` dentro del contenedor en marcha dio dos veces
-- WAF_RECHAZO con el challenge sin resolver; desde la misma IP, el HP y un `docker run`
-- limpio en el NAS lo pasaban. Hipótesis: en el NAS el challenge tarda cerca de 15 s y,
-- con vigilar, x11vnc y supervisord al lado, se pasa. Se sube a 30 s y desde esta versión
-- se registra cuánto tarda (consulta.detalle.challenge_f5_s) para ajustarlo con datos.
INSERT INTO parametro (nombre, vigencia, valor)
VALUES ('icp.espera_challenge_s', tstzrange(now(), NULL, '[)'), '30'::jsonb);
