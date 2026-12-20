-- Fase 4e de la etapa 4 (plan aprobado el 20/12/2026): rol de los motores remotos.
--
-- El motor del NAS sigue entrando como `cita` (dueño de la base, el que migra). Un motor
-- remoto (otro sitio, Podman) entra con su propio usuario `cita_motor_<nombre>`, que crea
-- `motor alta --remoto` en el NAS y que es miembro de este grupo `cita_motor` (NOLOGIN),
-- con los permisos justos para `vigilar` (consultas, reserva, reconocimientos, avisos,
-- latido y logs):
--
--   Lectura: todas las tablas y vistas de public salvo `justificante` (datos personales en
--     claro, 0035). `titular` incluida: va cifrada y el motor la descifra con
--     CITA_CLAVE_DATOS para rellenar acEntrada y reservar. Las migraciones siguientes
--     conceden el SELECT de sus tablas nuevas (como con cita_ro; hay un test).
--   Escritura: solo lo que escribe `vigilar` (abajo, tabla a tabla y columna a columna).
--   Nunca: DDL ni migrar, leer `justificante`, borrar en `log_motor` (la purga la hace solo
--     el motor del NAS: decisión del usuario, 20/12/2026), dar de alta o de baja titulares
--     o búsquedas, ni tocar parámetros, perfiles (salvo su verificación) o el catálogo.
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'cita_motor') THEN
        CREATE ROLE cita_motor NOLOGIN;
    END IF;
END;
$$;

DO $$
DECLARE
    r record;
BEGIN
    EXECUTE format('GRANT CONNECT ON DATABASE %I TO cita_motor', current_database());
    FOR r IN
        SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'public' AND c.relkind IN ('r', 'v', 'm', 'p') AND c.relname <> 'justificante'
    LOOP
        EXECUTE format('GRANT SELECT ON %I TO cita_motor', r.relname);
    END LOOP;
END;
$$;

-- Consultas y su recorrido (recorrido.py, datos/consultas.py, icp/intervalo.py).
GRANT INSERT, UPDATE (detalle) ON consulta TO cita_motor;
GRANT INSERT ON cita_ofertada TO cita_motor;
GRANT INSERT, UPDATE (fin) ON icp_recorrido TO cita_motor;
GRANT UPDATE (activa, ultima_consulta) ON busqueda TO cita_motor;  -- desactivar tras reservar
GRANT INSERT ON busqueda_evento TO cita_motor;
-- Breaker: UPDATE de tabla, porque `LOCK TABLE … SHARE ROW EXCLUSIVE` lo exige (breaker.py).
GRANT INSERT, UPDATE ON breaker_evento TO cita_motor;
-- Avisos (avisos.py, problemas.py: ON CONFLICT DO UPDATE y FOR UPDATE).
GRANT INSERT ON aviso TO cita_motor;
GRANT INSERT, UPDATE ON aviso_problema TO cita_motor;
-- Reserva (datos/citas.py, datos/justificantes.py). Justificante: solo INSERT, nunca SELECT.
GRANT INSERT, UPDATE (resultado, paso, detalle, dir_capturas, cerrada, justificante, motor)
    ON sesion_reserva TO cita_motor;
GRANT INSERT ON cita_reservada TO cita_motor;
GRANT INSERT ON justificante TO cita_motor;
-- Reconocimientos (datos/reconocimientos.py) y verificación del perfil (datos/perfiles.py).
GRANT UPDATE (estado, empezado, terminado, paso, estado_icp, diferencias, mensaje, html_ref)
    ON reconocimiento TO cita_motor;
GRANT UPDATE (verificacion, verificado) ON perfil_version TO cita_motor;
-- Su arranque, su latido y su salida (motores.py).
GRANT UPDATE (arranque, latido, version, ip_salida, asn, salida_vista) ON motor TO cita_motor;
-- Logs (logs.BaseDatos, COPY): solo insertar.
GRANT INSERT ON log_motor TO cita_motor;
