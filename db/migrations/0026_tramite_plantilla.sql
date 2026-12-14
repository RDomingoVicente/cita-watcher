-- 0026 (fase 2f-2, plan aprobado por el usuario el 14/12/2026): plantilla de cada trámite
-- para crear perfiles desde el catálogo. El catálogo da la provincia, el grupo, el código y
-- el texto de cada trámite (`catalogo.resolver`), pero no qué pide acEntrada: eso lo
-- ponen aquí el documento con el que se pide y los campos del formulario. Un perfil nuevo
-- los toma de la plantilla y se corrige después si su provincia pide otra cosa (el regreso
-- de Barcelona: solo nie y nombre). La comprobación contra ICP sigue siendo
-- `catalogo.sh reconocer`: un perfil creado así nace «sin_reconocer» (0025).
--
-- Mismas reglas que perfil_version (y que perfiles.validar). Los cinco trámites de la 0023,
-- con lo verificado en Burgos (reconocimiento del 08/12/2026); un trámite dado de alta
-- después (CMS o CLI) empieza con lo mínimo, nie y nombre con NIE, y se edita en el CMS.
--
-- Datos públicos de ICP: sin datos personales.

ALTER TABLE tramite
    ADD COLUMN documento text NOT NULL DEFAULT 'nie' CHECK (documento IN ('nie', 'pasaporte')),
    ADD COLUMN campos text[] NOT NULL DEFAULT ARRAY['nie', 'nombre'] CHECK (
        campos <@ ARRAY['nie', 'nombre', 'nacionalidad', 'anno_nacimiento', 'caducidad_tarjeta']
        AND campos @> ARRAY['nie', 'nombre']);

UPDATE tramite SET documento = 'nie', campos = ARRAY['nie', 'nombre', 'nacionalidad']
WHERE alias = 'huellas';
UPDATE tramite SET documento = 'nie', campos = ARRAY['nie', 'nombre']
WHERE alias IN ('recogida-tie', 'certificado-ue');
UPDATE tramite SET documento = 'pasaporte', campos = ARRAY['nie', 'nombre', 'nacionalidad', 'anno_nacimiento']
WHERE alias = 'asignacion-nie';
UPDATE tramite SET documento = 'nie', campos = ARRAY['nie', 'nombre', 'anno_nacimiento', 'caducidad_tarjeta']
WHERE alias = 'regreso';
