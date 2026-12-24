"""«Viáticos del viaje»: lo que la caja le entrega al conductor de un viaje, en qué lo
gasta y lo que devuelve (ver `viaticos_service.py`).

Lo que no existe o es de otra empresa: 404. Las reglas de negocio: 422. Pagarle al
conductor lo que puso de su bolsillo es una ENTREGA más (POST .../entregas).
"""
import uuid

from fastapi import APIRouter, Depends, UploadFile, status

from app.core.context import RequestContext
from app.core.deps import DbSession, require_permission
from app.modules.transporte.schemas import VehiculoGastoRead
from app.modules.transporte.viaticos_schemas import (
    ViaticoGastoCreate,
    ViaticoGastoUpdate,
    ViaticoMovimientoCreate,
    ViaticoMovimientoRead,
    ViaticosDelViaje,
    ViaticoTraspasoCreate,
)
from app.modules.transporte.viaticos_service import ViaticosService

router = APIRouter(tags=["Transporte"])

BASE = "/viajes/{viaje_id}/viaticos"


@router.get(
    BASE, response_model=ViaticosDelViaje,
    summary="Viáticos del viaje: lo entregado, lo gastado, lo devuelto y el saldo",
)
def resumen_viaticos(
    viaje_id: uuid.UUID,
    db: DbSession,
    ctx: RequestContext = Depends(require_permission("transporte", "consultar")),
) -> ViaticosDelViaje:
    return ViaticosService(db, ctx).resumen(viaje_id)


@router.post(
    f"{BASE}/entregas", response_model=ViaticoMovimientoRead,
    status_code=status.HTTP_201_CREATED,
    summary="Entregarle viáticos al conductor (sale de la caja ese día; también es como se "
            "le paga lo que puso de su bolsillo)",
)
def entregar_viaticos(
    viaje_id: uuid.UUID,
    payload: ViaticoMovimientoCreate,
    db: DbSession,
    ctx: RequestContext = Depends(require_permission("transporte", "crear")),
) -> ViaticoMovimientoRead:
    return ViaticosService(db, ctx).entregar(viaje_id, payload)


@router.post(
    f"{BASE}/devoluciones", response_model=ViaticoMovimientoRead,
    status_code=status.HTTP_201_CREATED,
    summary="Registrar lo que el conductor devolvió (vuelve a la caja ese día)",
)
def devolver_viaticos(
    viaje_id: uuid.UUID,
    payload: ViaticoMovimientoCreate,
    db: DbSession,
    ctx: RequestContext = Depends(require_permission("transporte", "crear")),
) -> ViaticoMovimientoRead:
    return ViaticosService(db, ctx).devolver(viaje_id, payload)


@router.post(
    f"{BASE}/traspasos", response_model=ViaticoMovimientoRead,
    status_code=status.HTTP_201_CREATED,
    summary="Pasar los viáticos que sobraron de este viaje a otro posterior del mismo "
            "conductor (la caja no cambia)",
)
def traspasar_viaticos(
    viaje_id: uuid.UUID,
    payload: ViaticoTraspasoCreate,
    db: DbSession,
    ctx: RequestContext = Depends(require_permission("transporte", "crear")),
) -> ViaticoMovimientoRead:
    return ViaticosService(db, ctx).traspasar(viaje_id, payload)


@router.delete(
    f"{BASE}/movimientos/{{movimiento_id}}", status_code=status.HTTP_204_NO_CONTENT,
    summary="Eliminar una entrega o una devolución de viáticos (lo que pasó de un viaje a "
            "otro se elimina en los dos)",
)
def eliminar_movimiento_viaticos(
    viaje_id: uuid.UUID,
    movimiento_id: uuid.UUID,
    db: DbSession,
    ctx: RequestContext = Depends(require_permission("transporte", "eliminar")),
) -> None:
    ViaticosService(db, ctx).eliminar_movimiento(viaje_id, movimiento_id)


@router.post(
    f"{BASE}/gastos", response_model=VehiculoGastoRead, status_code=status.HTTP_201_CREATED,
    summary="Anotar en qué se gastó plata de los viáticos (cuenta como gasto del viaje)",
)
def anotar_gasto_viaticos(
    viaje_id: uuid.UUID,
    payload: ViaticoGastoCreate,
    db: DbSession,
    ctx: RequestContext = Depends(require_permission("transporte", "crear")),
) -> VehiculoGastoRead:
    return ViaticosService(db, ctx).anotar_gasto(viaje_id, payload)


@router.put(
    f"{BASE}/gastos/{{gasto_id}}", response_model=VehiculoGastoRead,
    summary="Corregir un gasto de viáticos (fecha, en qué y valor)",
)
def corregir_gasto_viaticos(
    viaje_id: uuid.UUID,
    gasto_id: uuid.UUID,
    payload: ViaticoGastoUpdate,
    db: DbSession,
    ctx: RequestContext = Depends(require_permission("transporte", "editar")),
) -> VehiculoGastoRead:
    return ViaticosService(db, ctx).corregir_gasto(viaje_id, gasto_id, payload)


@router.delete(
    f"{BASE}/gastos/{{gasto_id}}", status_code=status.HTTP_204_NO_CONTENT,
    summary="Eliminar un gasto de viáticos",
)
def eliminar_gasto_viaticos(
    viaje_id: uuid.UUID,
    gasto_id: uuid.UUID,
    db: DbSession,
    ctx: RequestContext = Depends(require_permission("transporte", "eliminar")),
) -> None:
    ViaticosService(db, ctx).eliminar_gasto(viaje_id, gasto_id)


@router.post(
    f"{BASE}/gastos/{{gasto_id}}/foto", response_model=VehiculoGastoRead,
    summary="Subir la foto del recibo de un gasto de viáticos (cambiar una que ya está "
            "pide permiso para editar)",
)
def subir_foto_gasto_viaticos(
    viaje_id: uuid.UUID,
    gasto_id: uuid.UUID,
    file: UploadFile,
    db: DbSession,
    ctx: RequestContext = Depends(require_permission("transporte", "crear")),
) -> VehiculoGastoRead:
    return ViaticosService(db, ctx).subir_foto(viaje_id, gasto_id, file)
