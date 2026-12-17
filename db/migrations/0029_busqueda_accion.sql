-- 0029: modo de cada búsqueda ante un HAY_CITA (fase 3d de la etapa 3, plan aprobado el
-- 17/12/2026).
--
--   reservar (por defecto, como hasta la 0028): reserva automática si `reserva.automatica`
--            está activo; si no, la sesión queda para la persona.
--   detectar: nunca reserva ni deja la sesión a la persona. Registra los huecos
--            (`cita_ofertada`, como siempre), avisa, cierra el navegador y la búsqueda
--            sigue con su cadencia. Coste conocido: la consulta siguiente abre navegador
--            nuevo y gasta el turno global de `sesion.nueva_min_s`.
--
-- Cada cambio queda en busqueda_evento (modo_reservar, modo_detectar). cita_ro ya lee
-- busqueda entera (0001); el permiso de UPDATE de cita_cms va en la lista del CMS (0011).
ALTER TABLE busqueda
    ADD COLUMN accion text NOT NULL DEFAULT 'reservar'
        CONSTRAINT busqueda_accion_check CHECK (accion IN ('reservar', 'detectar'));

ALTER TABLE busqueda_evento DROP CONSTRAINT busqueda_evento_evento_check;
ALTER TABLE busqueda_evento ADD CONSTRAINT busqueda_evento_evento_check
    CHECK (evento IN ('alta', 'activada', 'desactivada', 'titular_baja', 'cita_anulada', 'reabierta', 'archivada',
                      'modo_reservar', 'modo_detectar'));
