-- Fase 2f-2 (plan aprobado el 14/12/2026): el CMS da de alta perfiles y les abre versiones
-- nuevas con `datos.perfiles.guardar`, como la CLI. Insertar el perfil y su versión, y
-- cerrar la vigente (UPDATE solo de `vigencia`): nunca cambia el contenido de una versión
-- guardada, ni su verificación (la suben `catalogo.sh reconocer` y el motor), ni borra.
-- La plantilla de cada trámite (motor 0026), editable desde /tramites/<alias>.
GRANT INSERT (id) ON perfil TO cita_cms;
GRANT INSERT (perfil_id, vigencia, provincia, grupo, oficina_codigo, oficina_texto, tramite_codigo,
              tramite_texto, documento, campos, origen) ON perfil_version TO cita_cms;
GRANT UPDATE (vigencia) ON perfil_version TO cita_cms;
GRANT UPDATE (documento, campos) ON tramite TO cita_cms;
