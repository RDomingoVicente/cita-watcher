-- 0012: reutilizar la sesión también en la variante de acCitar sin «Aceptar».
--
-- El 01/12/2026, en el NAS, F5 resolvió el challenge en 1,4 s en las consultas repetidas
-- dentro de una sesión abierta y lo dejó SIN resolver en la primera de un navegador
-- nuevo: limita los navegadores nuevos por IP, no las consultas de uno ya abierto. Burgos
-- alterna dos variantes de acCitar sin cita; la «sin cl@ve» no trae «Aceptar» y hasta
-- ahora obligaba a abrir otro navegador. Con este parámetro a true, la siguiente consulta
-- carga index.html en la misma pestaña (mismas cookies de F5). NO VERIFICADO contra ICP
-- real: nace en false y lo enciende el usuario.
INSERT INTO parametro (nombre, vigencia, valor)
VALUES ('sesion.repetir_sin_aceptar', tstzrange(now(), NULL, '[)'), 'false'::jsonb);
