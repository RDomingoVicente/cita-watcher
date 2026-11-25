-- 0005: reserva automática ante HAY_CITA (decisión del usuario, 25/11/2026).
--
-- Ante HAY_CITA el watcher completa la reserva solo (primer hueco ofrecido) y guarda el
-- justificante en citas/. Si una página no cuadra con lo esperado, para y deja la sesión
-- (sesion_reserva.resultado = 'sin_confirmacion'). Los pasos 2 a 5 de ICP (desde
-- acVerFormulario) NO están verificados contra ICP real: ver docs/contexto.md.

-- Origen de la cita: la reserva automática.
ALTER TABLE cita_reservada DROP CONSTRAINT cita_reservada_origen_check;
ALTER TABLE cita_reservada ADD CONSTRAINT cita_reservada_origen_check
    CHECK (origen IN ('detector', 'manual', 'automatica'));

-- Quién llevó la sesión de reserva, hasta qué página llegó y por qué paró (sin datos
-- personales: el detalle se ofusca antes de guardarlo).
ALTER TABLE sesion_reserva
    ADD COLUMN modo    text NOT NULL DEFAULT 'persona' CHECK (modo IN ('persona', 'automatica')),
    ADD COLUMN paso    text,
    ADD COLUMN detalle jsonb;

-- Parámetros (tabla parametro, 0004):
--   reserva.automatica: interruptor general (false = como antes: HAY_CITA y la sesión
--                       queda para la persona).
--   reserva.max_s:      tiempo máximo de toda la reserva, de acCitar a la página final.
INSERT INTO parametro (nombre, vigencia, valor)
SELECT v.nombre, tstzrange(now(), NULL, '[)'), v.valor::jsonb
FROM (VALUES
    ('reserva.automatica', 'true'),
    ('reserva.max_s',      '300')
) AS v(nombre, valor);

-- cita_ro ya lee sesion_reserva y cita_reservada (0001); las columnas nuevas también.
