"""«Adelantos al conductor»: una parte del pago del conductor de un viaje que la caja de la
turbo le da ANTES.

LO QUE PIDIÓ EL DUEÑO: «la turbo le adelantó al chofer algo». El pago del conductor de un
viaje (`Viaje.pago_conductor`) se le puede dar en partes: lo adelantado sale de la caja el
día de cada adelanto y solo el resto sale el día de salida (que es lo que se suponía de
todo el pago antes de esto). La utilidad del viaje no cambia: el pago es el mismo.

    pago_conductor = adelantado_conductor + pago_conductor_restante

LAS REGLAS:
  · nada con fecha futura (es plata que ya se movió);
  · con el viaje EN CURSO o FINALIZADO se puede adelantar y borrar (se le suele pagar al
    volver); con el viaje ANULADO, nada (anular un viaje con adelantos no se deja);
  · lo adelantado nunca pasa el pago del conductor del viaje: primero se anota cuánto se le
    paga («Editar» del viaje) y luego se le adelanta una parte. Editar el viaje tampoco deja
    bajar el pago por debajo de lo adelantado (`ViajeService.actualizar`, con
    `mensaje_pago_menor_que_adelantado`).

Toda escritura toma la cuenta del vehículo (`tomar_viaje_con_cuenta`): editar el pago del
viaje a la vez no deja pasar un adelanto mayor que el pago.
"""
import uuid
from decimal import Decimal

from app.common.repository import BaseRepository
from app.common.service import BaseService
from app.core.exceptions import BusinessError, NotFoundError
from app.core.fechas import hoy_colombia
from app.modules.transporte.caja_service import normalizar_nombre
from app.modules.transporte.models import (
    CERO_PLATA,
    ESTADO_VIAJE_ANULADO,
    ESTADO_VIAJE_FINALIZADO,
    Viaje,
    ViajeAdelantoConductor,
)
from app.modules.transporte.repository import ViajeRepository
from app.modules.transporte.schemas import AdelantoConductorCreate
from app.modules.transporte.viaticos_service import tomar_viaje_con_cuenta
from app.utils.export import pesos

MENSAJE_ADELANTO_FUTURO = "La fecha del adelanto no puede ser futura"
MENSAJE_ADELANTO_VIAJE_ANULADO = (
    "El viaje está anulado: sus adelantos al conductor ya no se modifican"
)
MENSAJE_ADELANTO_NO_ENCONTRADO = "Adelanto no encontrado"


def _donde_se_cambia_el_pago(viaje: Viaje) -> str:
    """Un viaje finalizado hay que reabrirlo para editarlo."""
    if viaje.estado == ESTADO_VIAJE_FINALIZADO:
        return "reabra el viaje y use «Editar»"
    return "use «Editar» del viaje"


def mensaje_adelanto_sin_pago(viaje: Viaje) -> str:
    return (
        "Este viaje no tiene anotado cuánto se le paga al conductor, y el adelanto es una "
        f"parte de ese pago. Para anotarlo, {_donde_se_cambia_el_pago(viaje)}"
    )


def mensaje_adelanto_de_mas(viaje: Viaje, valor: Decimal) -> str:
    """El adelanto pasaría el pago del conductor del viaje."""
    pago = Decimal(viaje.pago_conductor or CERO_PLATA)
    adelantado = viaje.adelantado_conductor
    if adelantado > CERO_PLATA:
        cuanto = (
            f"el pago del conductor en este viaje es {pesos(pago)} y ya se le adelantaron "
            f"{pesos(adelantado)}, así que falta {pesos(viaje.pago_conductor_restante)}"
        )
    else:
        cuanto = f"el pago del conductor en este viaje es {pesos(pago)}"
    return (
        f"No se puede adelantar {pesos(valor)}: {cuanto}. Si se le va a pagar más, cambie "
        f"primero el pago ({_donde_se_cambia_el_pago(viaje)})"
    )


class AdelantoConductorRepository(BaseRepository[ViajeAdelantoConductor]):
    model = ViajeAdelantoConductor
    search_fields = ("concepto",)
    default_order_by = "fecha"


class AdelantoConductorService(BaseService[ViajeAdelantoConductor]):
    """Registrar y borrar adelantos con la auditoría de siempre. Las reglas están en
    `AdelantosConductorService`: este no se usa solo."""

    repository_cls = AdelantoConductorRepository
    modulo = "transporte"


class AdelantosConductorService:
    def __init__(self, db, ctx):
        self.db = db
        self.ctx = ctx
        self.viajes = ViajeRepository(db, ctx.empresa_id)
        self.adelantos = AdelantoConductorService(db, ctx)

    def adelantar(
        self, viaje_id: uuid.UUID, payload: AdelantoConductorCreate
    ) -> ViajeAdelantoConductor:
        """Sale de la caja ese día. Nunca más de lo que falta del pago del conductor."""
        viaje = tomar_viaje_con_cuenta(self.db, self.ctx, self.viajes, viaje_id)
        if viaje.estado == ESTADO_VIAJE_ANULADO:
            raise BusinessError(MENSAJE_ADELANTO_VIAJE_ANULADO)
        # "Hoy" es el de Colombia: el servidor corre en UTC y desde las 7 p. m. ya es mañana
        if payload.fecha > hoy_colombia():
            raise BusinessError(MENSAJE_ADELANTO_FUTURO)
        if Decimal(viaje.pago_conductor or CERO_PLATA) <= CERO_PLATA:
            raise BusinessError(mensaje_adelanto_sin_pago(viaje))
        valor = Decimal(payload.valor)
        if valor > viaje.pago_conductor_restante:
            raise BusinessError(mensaje_adelanto_de_mas(viaje, valor))
        adelanto = self.adelantos.crear({
            "viaje_id": viaje.id,
            "fecha": payload.fecha,
            "valor": valor,
            "concepto": normalizar_nombre(payload.concepto) or None,
        })
        self.db.expire(viaje, ["adelantos_conductor"])  # la colección ya cargada no lo trae
        return adelanto

    def eliminar(self, viaje_id: uuid.UUID, adelanto_id: uuid.UUID) -> None:
        viaje = tomar_viaje_con_cuenta(self.db, self.ctx, self.viajes, viaje_id)
        adelanto = next(
            (a for a in viaje.adelantos_conductor_vigentes if a.id == adelanto_id), None
        )
        if adelanto is None:
            raise NotFoundError(MENSAJE_ADELANTO_NO_ENCONTRADO)
        if viaje.estado == ESTADO_VIAJE_ANULADO:
            raise BusinessError(MENSAJE_ADELANTO_VIAJE_ANULADO)
        self.adelantos.eliminar(adelanto.id)
        self.db.expire(viaje, ["adelantos_conductor"])
