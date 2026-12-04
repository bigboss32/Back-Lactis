"""Endpoints de la caja y las deudas de la turbo, y del análisis del tablero.

Se montan bajo el mismo prefijo /transporte y piden los mismos permisos del módulo:
leer es `consultar`, registrar un movimiento (o cuadrar la caja con el banco, que anota
uno) es `crear` y borrarlo es `eliminar` (borrar plata registrada pide 'eliminar', como
los abonos).
"""
import uuid
from datetime import date

from fastapi import APIRouter, Depends, Query, status

from app.core.context import RequestContext
from app.core.deps import DbSession, require_permission
from app.core.pagination import Page, PageParams, page_params
from app.modules.transporte.analisis_service import AnalisisTransporteService
from app.modules.transporte.caja_schemas import (
    AnalisisTransporte,
    CajaTurbo,
    CuadreCajaCreate,
    CuadreCajaRead,
    EstadoCajaTurbo,
    MovimientoCreate,
    MovimientoRead,
)
from app.modules.transporte.caja_service import CajaTurboService, MovimientoTurboService

router = APIRouter(tags=["Transporte"])


@router.get(
    "/caja", response_model=CajaTurbo,
    summary="Caja de la turbo: flujo del período, deudas y serie para las gráficas",
)
def caja(
    db: DbSession,
    desde: date = Query(...),
    hasta: date = Query(..., description="También es el corte de la caja y las deudas"),
    vehiculo_id: uuid.UUID | None = Query(None),
    ctx: RequestContext = Depends(require_permission("transporte", "consultar")),
) -> CajaTurbo:
    return CajaTurboService(db, ctx).caja(desde, hasta, vehiculo_id)


@router.get(
    "/caja/estado", response_model=EstadoCajaTurbo,
    summary="Caja, deudas y cartera al corte (sin `hasta`: todo lo registrado)",
)
def estado_caja(
    db: DbSession,
    hasta: date | None = Query(None),
    vehiculo_id: uuid.UUID | None = Query(None),
    ctx: RequestContext = Depends(require_permission("transporte", "consultar")),
) -> EstadoCajaTurbo:
    return CajaTurboService(db, ctx).estado(hasta, vehiculo_id)


@router.get(
    "/caja/movimientos", response_model=Page[MovimientoRead],
    summary="Préstamos, pagos, aportes, retiros y ajustes con el banco de la cuenta de la turbo",
)
def listar_movimientos(
    db: DbSession,
    ctx: RequestContext = Depends(require_permission("transporte", "consultar")),
    params: PageParams = Depends(page_params),
    search: str | None = Query(None, description="Concepto o nombre del chofer o del proveedor"),
    vehiculo_id: uuid.UUID | None = Query(None),
    tipo: str | None = Query(
        None,
        description="prestamo | pago | aporte | retiro | ajuste_entra | ajuste_sale | "
        "ajuste (los dos ajustes con el banco juntos)",
    ),
    contraparte: str | None = Query(
        None, description="quesera | conductor | admin | proveedor (lo fiado)"
    ),
    desde: date | None = Query(None),
    hasta: date | None = Query(None),
) -> Page[MovimientoRead]:
    items, total = MovimientoTurboService(db, ctx).listar_filtrado(
        params, search=search, vehiculo_id=vehiculo_id, tipo=tipo,
        contraparte=contraparte, desde=desde, hasta=hasta,
    )
    return Page.build(items, total, params)


@router.post(
    "/caja/movimientos", response_model=MovimientoRead,
    status_code=status.HTTP_201_CREATED,
    summary="Registrar un préstamo, un pago de deuda (también de lo fiado), un aporte o un retiro",
)
def crear_movimiento(
    payload: MovimientoCreate,
    db: DbSession,
    ctx: RequestContext = Depends(require_permission("transporte", "crear")),
) -> MovimientoRead:
    return MovimientoTurboService(db, ctx).crear(payload)


@router.post(
    "/caja/cuadre", response_model=CuadreCajaRead,
    status_code=status.HTTP_201_CREATED,
    summary="Cuadrar la caja con el banco: anota la diferencia como un ajuste que solo "
    "mueve la caja (no la utilidad ni las deudas)",
)
def cuadrar_caja(
    payload: CuadreCajaCreate,
    db: DbSession,
    ctx: RequestContext = Depends(require_permission("transporte", "crear")),
) -> CuadreCajaRead:
    return MovimientoTurboService(db, ctx).cuadrar(payload)


@router.delete(
    "/caja/movimientos/{movimiento_id}", status_code=status.HTTP_204_NO_CONTENT,
    summary="Eliminar un movimiento mal registrado",
)
def eliminar_movimiento(
    movimiento_id: uuid.UUID,
    db: DbSession,
    ctx: RequestContext = Depends(require_permission("transporte", "eliminar")),
) -> None:
    MovimientoTurboService(db, ctx).eliminar(movimiento_id)


@router.get(
    "/analisis", response_model=AnalisisTransporte,
    summary="Cada viaje del período y cada cliente de sus fletes, para el tablero",
)
def analisis(
    db: DbSession,
    desde: date = Query(...),
    hasta: date = Query(...),
    vehiculo_id: uuid.UUID | None = Query(None),
    ctx: RequestContext = Depends(require_permission("transporte", "consultar")),
) -> AnalisisTransporte:
    return AnalisisTransporteService(db, ctx).analisis(desde, hasta, vehiculo_id)
