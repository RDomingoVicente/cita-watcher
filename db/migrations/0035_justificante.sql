-- Fase 4d de la etapa 4 (plan aprobado el 20/12/2026): los justificantes de reserva en la
-- base, para que el CMS del NAS vea también los de los motores remotos.
--
-- DATOS PERSONALES EN CLARO (decisión del usuario, 19/12/2026): el justificante lleva el
-- NIE y el nombre del titular y no se cifra, como hoy los ficheros de citas/. Lo protegen
-- los permisos: cita_ro sin acceso; cita_cms solo SELECT (CMS 0014); en la 4e, el rol del
-- motor remoto solo INSERT. También van en las copias de copias/ (pg_dump), que no salen
-- del NAS.
--
-- `sesion_reserva.justificante` (sin datos personales, legible por cita_ro): 'pendiente'
-- mientras el motor no lo ha subido (la carpeta sigue en su citas/), 'en_base' cuando ya
-- está en la tabla. NULL: sesión anterior a la 4d o sin justificante; sus ficheros siguen
-- solo en citas/ y no se suben (decisión del usuario, 20/12/2026).
-- `sesion_reserva.motor`: el motor que reservó, el único que tiene la carpeta y el que
-- reintenta subirla (la búsqueda puede cambiar de motor después). NULL en las antiguas.
CREATE TABLE justificante (
    consulta_id bigint PRIMARY KEY REFERENCES sesion_reserva,
    motor       text NOT NULL CHECK (motor ~ '^[A-Z][A-Z0-9-]{0,39}$'),
    png         bytea CHECK (octet_length(png) <= 33554432),
    html        bytea CHECK (octet_length(html) <= 33554432),
    guardado    timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK (png IS NOT NULL OR html IS NOT NULL)
);

COMMENT ON TABLE justificante IS
    'Justificantes de reserva con datos personales EN CLARO (decisión del usuario, 19/12/2026). cita_ro sin acceso.';

ALTER TABLE sesion_reserva ADD COLUMN motor text REFERENCES motor;
ALTER TABLE sesion_reserva ADD COLUMN justificante text
    CHECK (justificante IN ('pendiente', 'en_base'));
ALTER TABLE sesion_reserva ADD CONSTRAINT sesion_reserva_justificante_motor_check
    CHECK (justificante IS NULL OR motor IS NOT NULL);
CREATE INDEX ON sesion_reserva (motor) WHERE justificante = 'pendiente';

-- Aviso «Justificante sin subir», por motor (el que tiene la carpeta).
ALTER TABLE aviso_problema DROP CONSTRAINT aviso_problema_clave_check;
ALTER TABLE aviso_problema ADD CONSTRAINT aviso_problema_clave_check
    CHECK (clave ~ '^(salida|waf|parado|justificante|(pagina|racha|trabajador):[0-9]+)$');
ALTER TABLE aviso_problema DROP CONSTRAINT aviso_problema_motor_check;
ALTER TABLE aviso_problema ADD CONSTRAINT aviso_problema_motor_check
    CHECK ((clave IN ('salida', 'waf', 'parado', 'justificante')) = (motor IS NOT NULL));

-- Sin GRANT a cita_ro: a propósito (test_cita_ro_lee_todo_menos_titular_y_no_escribe).
