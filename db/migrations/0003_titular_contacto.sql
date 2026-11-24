-- Paso 1b (añadido): móvil y email del titular.
--
-- Datos personales: se cifran con pgp_sym_encrypt (clave CITA_CLAVE_DATOS), igual que
-- nie_cif y nombre_cif, y nunca salen en claro a logs, avisos, fixtures ni mensajes de
-- error. Nullables para no romper los titulares existentes (migración aplicada sobre una
-- base con datos); el alta nuevo los exige. Los pasos 2-5 de la reserva (que rellena la
-- persona por noVNC) los necesitan.
--
-- cita_ro no tiene acceso a titular (0001), así que no hay vistas que ajustar.

ALTER TABLE titular
    ADD COLUMN movil_cif bytea,
    ADD COLUMN email_cif bytea;
