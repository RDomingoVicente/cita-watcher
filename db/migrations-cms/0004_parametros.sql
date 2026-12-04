-- Fase 2d-2 (03/12/2026): el CMS cambia las franjas de frecuencia (frecuencia.franjas y
-- frecuencia.por_defecto) con cita_watcher.datos.parametros.fijar_varios, que valida el
-- conjunto, cierra la versión vigente y abre la nueva en el mismo instante (se conserva el
-- historial) y avisa a `vigilar`. El resto de parámetros, solo lectura en el CMS.
--
-- INSERT de la versión nueva y UPDATE de la vigencia para cerrar la anterior: nunca el
-- valor de una versión ya guardada ni DELETE. Qué parámetros puede tocar el CMS lo decide
-- fijar_varios (`solo=`): estos permisos son por columna, no por nombre.
GRANT INSERT (nombre, vigencia, valor, origen) ON parametro TO cita_cms;
GRANT UPDATE (vigencia) ON parametro TO cita_cms;
