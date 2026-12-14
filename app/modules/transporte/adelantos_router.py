"""«Adelantos al conductor»: una parte del pago del conductor de un viaje que se le da
antes (ver `adelantos_service.py`). Los adelantos vivos salen en el detalle del viaje
(`adelantos_conductor`).

Lo que no existe o es de otra empresa: 404. Las reglas de negocio: 422.
"""
import uuid

from fastapi import APIRouter, Depends, status

from app.core.context import RequestContext
from app.core.deps import DbSession, require_permission
from app.modules.transporte.adelantos_service import AdelantosConductorService
from app.modules.transporte.schemas import AdelantoConductorCreate, AdelantoConductorRead

router = APIRouter(tags=["Transporte"])

BASE = "/viajes/{viaje_id}/adelantos-conductor"


@router.post(
    BASE, response_model=AdelantoConductorRead, status_code=status.HTTP_201_CREATED,
    summary="Adelantarle al conductor una parte de su pago del viaje (sale de la caja ese día)",
)
def adelantar_al_conductor(
    viaje_id: uuid.UUID,
    payload: AdelantoConductorCreate,
    db: DbSession,
    ctx: RequestContext = Depends(require_permission("transporte", "crear")),
) -> AdelantoConductorRead:
    return AdelantosConductorService(db, ctx).adelantar(viaje_id, payload)


@router.delete(
    f"{BASE}/{{adelanto_id}}", status_code=status.HTTP_204_NO_CONTENT,
    summary="Eliminar un adelanto al conductor",
)
def eliminar_adelanto_al_conductor(
    viaje_id: uuid.UUID,
    adelanto_id: uuid.UUID,
    db: DbSession,
    ctx: RequestContext = Depends(require_permission("transporte", "eliminar")),
) -> None:
    AdelantosConductorService(db, ctx).eliminar(viaje_id, adelanto_id)
