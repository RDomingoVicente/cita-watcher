-- 0016: fase 2b del CMS, horario (ventana) de cada búsqueda.
--
-- El CMS escribe solo con datos.horarios (establecer y cancelar_programado), como la
-- CLI: abrir la ventana nueva, cerrar la vigente (UPDATE de vigencia) y borrar la
-- programada que no llegó a regir.
GRANT INSERT, DELETE ON busqueda_horario TO cita_cms;
GRANT UPDATE (vigencia) ON busqueda_horario TO cita_cms;
