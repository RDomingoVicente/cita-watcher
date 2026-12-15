-- Fase 2f-3 (plan aprobado el 15/12/2026): el CMS pide reconocimientos de perfiles (motor
-- 0027) con `datos.reconocimientos`, ve cómo van y cancela los pendientes. Quien los
-- empieza y les pone resultado es el motor (vigilar). El UPDATE es para cancelar (solo los
-- pendientes: lo comprueba `datos.reconocimientos.cancelar`) y para que una versión nueva
-- del perfil cancele el pendiente de la anterior (`datos.perfiles.guardar`). Nunca borra.
GRANT SELECT ON reconocimiento TO cita_cms;
GRANT INSERT (perfil_id, perfil_version_id, origen) ON reconocimiento TO cita_cms;
GRANT UPDATE (estado, terminado, mensaje) ON reconocimiento TO cita_cms;
