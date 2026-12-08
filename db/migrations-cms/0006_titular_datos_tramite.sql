-- Datos del titular para más trámites (motor 0024, 08/12/2026): el CMS da de alta, lee
-- (descifra y enmascara dentro de la base) y edita el tipo de documento, el año de
-- nacimiento y la caducidad de la tarjeta, como el resto de datos del titular.
GRANT SELECT (tipo_documento, anno_nacimiento_cif, caducidad_tarjeta_cif) ON titular TO cita_cms;
GRANT INSERT (tipo_documento, anno_nacimiento_cif, caducidad_tarjeta_cif) ON titular TO cita_cms;
GRANT UPDATE (tipo_documento, anno_nacimiento_cif, caducidad_tarjeta_cif) ON titular TO cita_cms;
