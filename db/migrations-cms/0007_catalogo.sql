-- Fase 2e-3 (09/12/2026): el catálogo de trámites en el CMS (motor 0023). El CMS lo lee,
-- importa tramites.json con vista previa, da de alta trámites, cambia sus códigos y marca
-- qué provincias recorre el crawler. Siempre con cita_watcher.datos.catalogo, como la CLI.
--
-- Datos públicos de ICP, sin datos personales. Nunca: renombrar ni borrar trámites
-- (UPDATE/DELETE en tramite), borrar provincias o lo visto en ellas (nunca se borra: queda
-- `ausente`), ni escribir en catalogo_rechazo (solo el crawler).
GRANT SELECT ON provincia, provincia_tramite, tramite, tramite_codigo, catalogo_rechazo TO cita_cms;

-- Importar (catalogo.importar): provincia nueva o su captura, y lo visto en su desplegable.
-- El SELECT … FOR UPDATE de importar necesita algún UPDATE en provincia: lo dan estos.
GRANT INSERT (nombre, p, base_path, capturada, fuente) ON provincia TO cita_cms;
GRANT UPDATE (p, base_path, capturada, fuente,
              fallo_estado, fallo_paso, fallo_mensaje, fallo_instante) ON provincia TO cita_cms;
GRANT INSERT (provincia_id, codigo, grupo, texto, visto) ON provincia_tramite TO cita_cms;
GRANT UPDATE (grupo, texto, visto, ausente) ON provincia_tramite TO cita_cms;

-- Qué provincias recorre el crawler (catalogo.fijar_objetivo).
GRANT UPDATE (objetivo) ON provincia TO cita_cms;

-- Trámites (catalogo.alta_tramite y fijar_codigos: cambiar los códigos los reescribe).
GRANT INSERT (alias, nombre, grupo) ON tramite TO cita_cms;
GRANT INSERT (alias, codigo, prioridad) ON tramite_codigo TO cita_cms;
GRANT DELETE ON tramite_codigo TO cita_cms;
