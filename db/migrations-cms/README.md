# Migraciones del CMS

Segunda lista de migraciones (decisión del 02/12/2026), aparte de `db/migrations/` (la del
motor), para que un cambio del CMS no obligue a publicar un motor nuevo, que reinicia
`vigilar`.

- Numeración propia (`0001_descripcion.sql`, …); se registran en `schema_migrations_cms`.
- **Solo** permisos de `cita_cms` (`GRANT`/`REVOKE`) y objetos del esquema `cms` (vistas
  propias, por ejemplo). **Nunca** crean ni cambian tablas, columnas o restricciones del
  esquema `public`: eso es del motor y va en `db/migrations/`. Un test lo comprueba.
- Inmutables una vez publicadas, como las del motor.
- Se aplican con la imagen del CMS y `db.migrar(…, pista=db.CMS)` (lo hace `./actualizar`;
  a mano, deploy/README.md, «Migraciones del CMS a mano»), que antes exige que la lista del
  motor esté exacta. `python -m cita_watcher migrar --cms` no funciona con la imagen del
  CMS: la CLI del motor importa Playwright (09/12/2026).
- El motor no mira esta lista; el CMS exige las dos exactas (`db.comprobar_cms`).
- Las 0013–0016 de `db/migrations/` (rol `cita_cms`, esquema `cms` y permisos de las
  fases 2a y 2b) son anteriores a esta lista y se quedan allí.
