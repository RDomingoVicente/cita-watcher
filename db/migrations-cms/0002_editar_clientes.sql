-- Edición de clientes (03/12/2026). El CMS cambia los datos de un titular con
-- cita_watcher.datos.titulares.editar: el móvil, el correo y la fecha del consentimiento
-- siempre; el NIE, el nombre y la nacionalidad solo si no tiene búsquedas ni cita vigente;
-- nada con una reserva en marcha (la regla se comprueba en la transacción del UPDATE).
-- El alias nunca: va en los nombres de las búsquedas, los eventos y los logs.
GRANT UPDATE (nie_cif, nombre_cif, nacionalidad, movil_cif, email_cif, consentimiento)
      ON titular TO cita_cms;

-- Registro de la edición (motor 0018): qué campos, nunca los valores.
GRANT SELECT, INSERT ON titular_evento TO cita_cms;
