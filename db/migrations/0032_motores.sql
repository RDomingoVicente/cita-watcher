-- 0032: motores distribuidos, identidad y límites por motor (fase 4a de la etapa 4, plan
-- aprobado el 19/12/2026; docs/tareas/etapa-4-motores-distribuidos.md).
--
--   motor: cada motor (un sitio con su IP de salida) se da de alta a mano (`motor alta`);
--       vigilar no arranca si su CITA_MOTOR no está aquí. El del NAS nace con la
--       migración: `NAS`. Nombre en mayúsculas, cifras y guiones (el que muestra el CMS).
--       ip_salida, asn y salida_vista: la última comprobación de salida; latido: el
--       coordinador de vigilar en cada vuelta (como mucho cada 60 s). Dos motores con
--       latido reciente y la misma IP: el segundo no toca ICP.
--   busqueda.motor y reconocimiento.motor: qué motor la vigila o la reconoce. Por defecto
--       NAS (todas las de antes y las del CMS hasta la 4b). Reasignar deja el evento
--       `motor` en busqueda_evento.
--   icp_recorrido.motor y breaker_evento.motor: el suelo, la sesión nueva, la concurrencia
--       y el breaker se cuentan por motor (por IP). El motor siempre escribe su nombre; el
--       valor por defecto es para las filas de antes.
--   aviso_problema.motor: solo en `salida` y `waf`, los problemas que dependen de la IP.
--       La clave no cambia (el CMS la descompone); el problema abierto es único por
--       (clave, motor).
--
-- cita_ro lee la tabla nueva (lee todo menos titular). El permiso de cita_cms sobre motor
-- va en la lista del CMS con la pantalla Motores (4b).
CREATE TABLE motor (
    nombre        text PRIMARY KEY CHECK (nombre ~ '^[A-Z][A-Z0-9-]{0,39}$'),
    sitio         text,
    asn_esperado  integer CHECK (asn_esperado > 0),  -- NULL: el de `asn.esperado`
    alta          timestamptz NOT NULL DEFAULT clock_timestamp(),
    arranque      timestamptz,
    latido        timestamptz,
    version       text,
    ip_salida     inet,
    asn           integer,
    salida_vista  timestamptz
);
INSERT INTO motor (nombre, sitio) VALUES ('NAS', 'NAS');

ALTER TABLE busqueda ADD COLUMN motor text NOT NULL DEFAULT 'NAS' REFERENCES motor;
ALTER TABLE reconocimiento ADD COLUMN motor text NOT NULL DEFAULT 'NAS' REFERENCES motor;
ALTER TABLE icp_recorrido ADD COLUMN motor text NOT NULL DEFAULT 'NAS' REFERENCES motor;
ALTER TABLE breaker_evento ADD COLUMN motor text NOT NULL DEFAULT 'NAS' REFERENCES motor;
CREATE INDEX ON icp_recorrido (motor, inicio);
CREATE INDEX ON breaker_evento (motor, abierto) WHERE cerrado IS NULL;

ALTER TABLE aviso_problema ADD COLUMN motor text REFERENCES motor;
UPDATE aviso_problema SET motor = 'NAS' WHERE clave IN ('salida', 'waf');
ALTER TABLE aviso_problema ADD CONSTRAINT aviso_problema_motor_check
    CHECK ((clave IN ('salida', 'waf')) = (motor IS NOT NULL));
DROP INDEX aviso_problema_abierto;
CREATE UNIQUE INDEX aviso_problema_abierto ON aviso_problema (clave, (coalesce(motor, ''))) WHERE resuelto IS NULL;

-- El evento `motor` guarda a qué motor pasó la búsqueda.
ALTER TABLE busqueda_evento ADD COLUMN motor text REFERENCES motor;
ALTER TABLE busqueda_evento DROP CONSTRAINT busqueda_evento_evento_check;
ALTER TABLE busqueda_evento ADD CONSTRAINT busqueda_evento_evento_check
    CHECK (evento IN ('alta', 'activada', 'desactivada', 'titular_baja', 'cita_anulada', 'reabierta', 'archivada',
                      'modo_reservar', 'modo_detectar', 'motor'));
ALTER TABLE busqueda_evento ADD CONSTRAINT busqueda_evento_motor_check CHECK ((evento = 'motor') = (motor IS NOT NULL));

GRANT SELECT ON motor TO cita_ro;
