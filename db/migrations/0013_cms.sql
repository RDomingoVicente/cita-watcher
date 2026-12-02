-- 0013: rol y esquema del CMS (etapa 2, fase 2a; docs/tareas/etapa-2-cms.md).
--
-- El CMS (Django, cms/) nunca habla con ICP: lee la base y escribe solo a través de
-- cita_watcher.datos, con un rol propio y los permisos justos de la fase 2a (búsquedas:
-- listado, alta, activar y pausar). Cada fase siguiente concede los suyos en su propia
-- migración. Sus tablas (usuarios, sesiones) las crea Django en el esquema `cms`.
--
-- cita_cms nace sin LOGIN ni contraseña: `migrar` le da la de CITA_CMS_PASSWORD (los
-- secretos no van en git), como a cita_ro. Los roles son globales del clúster: si ya
-- existe, se reutiliza.
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'cita_cms') THEN
        CREATE ROLE cita_cms NOLOGIN;
    END IF;
END;
$$;

DO $$
BEGIN
    EXECUTE format('GRANT CONNECT ON DATABASE %I TO cita_cms', current_database());
END;
$$;

-- Esquema propio, de cita_cms: Django crea y migra aquí sus tablas. cita_ro no lo ve.
CREATE SCHEMA cms AUTHORIZATION cita_cms;
-- Por base de datos (no global): las tablas de Django primero, después las del motor.
DO $$
BEGIN
    EXECUTE format('ALTER ROLE cita_cms IN DATABASE %I SET search_path = cms, public', current_database());
END;
$$;

GRANT USAGE ON SCHEMA public TO cita_cms;

-- Consultas por búsqueda, día (Europe/Madrid) y estado. Con ella salen las barras por
-- día, los recuentos de los filtros y los indicadores del CMS (los periodos son días
-- enteros). Se ejecuta con los permisos de su dueño: sin datos de `titular`.
CREATE VIEW v_consulta_dia AS
SELECT c.busqueda_id,
       b.nombre                                         AS busqueda,
       (c.inicio AT TIME ZONE 'Europe/Madrid')::date    AS dia,
       c.estado,
       count(*)                                         AS n,
       max(c.inicio)                                    AS ultima
FROM consulta c
JOIN busqueda b ON b.id = c.busqueda_id
GROUP BY 1, 2, 3, 4;

GRANT SELECT ON v_consulta_dia TO cita_ro;

-- Lectura de lo que muestra la fase 2a (búsquedas, sus consultas y la cabecera).
GRANT SELECT ON schema_migrations, busqueda, busqueda_evento, busqueda_horario, consulta,
                cita_ofertada, breaker_evento, parametro, aviso_problema, icp_recorrido,
                pais_icp, v_consulta, v_consulta_dia
      TO cita_cms;

-- De `titular`, solo lo que no es dato personal. Nunca las columnas *_cif.
GRANT SELECT (id, alias, nacionalidad, creado) ON titular TO cita_cms;

-- Escritura: lo que tocan datos.busquedas.alta, activar y desactivar.
GRANT INSERT ON busqueda, busqueda_evento TO cita_cms;
GRANT UPDATE (activa) ON busqueda TO cita_cms;
