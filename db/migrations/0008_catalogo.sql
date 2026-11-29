-- 0008: espaciado del crawler del catálogo de trámites (herramientas/catalogo_tramites.py).
--
-- El 29/11/2026, tras 8 provincias seguidas espaciadas solo por el suelo global
-- (intervalo.minimo_s, 8–20 s), ICP respondió «Too Many Requests» (HTTP 429). Desde esta
-- migración el clasificador lo trata como WAF_RECHAZO (tipo limite_peticiones) y el crawler:
--
-- 1. espera al menos catalogo.espera_s entre provincias (además del suelo global);
-- 2. tras un WAF_RECHAZO no vuelve a tocar ICP hasta pasado catalogo.pausa_rechazo_s.
INSERT INTO parametro (nombre, vigencia, valor)
SELECT v.nombre, tstzrange(now(), NULL, '[)'), v.valor::jsonb
FROM (VALUES
    ('catalogo.espera_s',         '180'),
    ('catalogo.pausa_rechazo_s',  '43200')
) AS v(nombre, valor);
