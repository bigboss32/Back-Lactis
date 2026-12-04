"""La fecha de HOY tal como la vive el negocio: la de Colombia, no la del servidor.

El servidor (Render) corre en UTC. Entre las 7:00 p. m. y la medianoche de Colombia
`date.today()` ya da el día siguiente: un documento que vence hoy sale «vencido»,
un viaje que se finaliza sin fecha queda con regreso de mañana y una fecha de
mañana pasa por «no futura». Toda regla que dependa de «hoy» usa esta función.
"""
from __future__ import annotations

from datetime import date, datetime

from app.core.storage import HORA_COLOMBIA


def hoy_colombia() -> date:
    """La fecha de hoy en Colombia (UTC-5 fijo, sin horario de verano)."""
    return datetime.now(HORA_COLOMBIA).date()
