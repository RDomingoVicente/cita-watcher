-- Fase 4b (plan aprobado el 19/12/2026): el CMS enseña los motores (motor 0032 y 0033),
-- cambia de motor una búsqueda con `datos.busquedas.cambiar_motor` (el evento `motor` va en
-- busqueda_evento, cuyo INSERT ya tiene desde la 0013 del motor) y elige el motor de un
-- reconocimiento. El alta de una búsqueda con su motor no necesita nada: INSERT en toda
-- busqueda desde la 0013. El alta de motores sigue en la CLI (`motor alta`, en el NAS).
GRANT SELECT ON motor TO cita_cms;
GRANT UPDATE (motor) ON busqueda TO cita_cms;
GRANT INSERT (motor) ON reconocimiento TO cita_cms;
