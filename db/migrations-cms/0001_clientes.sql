-- Fase 2c (clientes, decisión del 03/12/2026): el CMS da de alta, lista enmascarado y da
-- de baja titulares con las funciones de cita_watcher.datos.titulares, como la CLI.
--
-- Para eso necesita CITA_CLAVE_DATOS y leer las columnas cifradas: el descifrado y el
-- enmascarado se hacen dentro de PostgreSQL (el dato en claro no llega a Python, salvo
-- en el alta, que lo escribe la persona). Sin UPDATE: un titular no se edita.
GRANT SELECT (nie_cif, nombre_cif, movil_cif, email_cif, consentimiento) ON titular TO cita_cms;
GRANT INSERT (alias, nie_cif, nombre_cif, nacionalidad, movil_cif, email_cif, consentimiento)
      ON titular TO cita_cms;
GRANT DELETE ON titular TO cita_cms;

-- Trámites de cada cliente: sus reservas (detalle y próxima cita).
GRANT SELECT ON sesion_reserva, cita_reservada TO cita_cms;
