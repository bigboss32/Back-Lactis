"""Página «Transporte > Telegram»: vincular conductores y el Telegram propio, y las
sugerencias de nombres de conductor.

Se monta bajo /transporte y usa los permisos de transporte. El webhook del bot y los
endpoints de administración del webhook viven aparte (`webhook_router.py`).

Lo que no existe o es de otra empresa: 404. Las reglas (bot sin configurar, empresa no
activada, enlace ya usado…): 422.

Los avisos por Telegram (al conductor que se desvinculó, al dueño que confirmó) salen en
segundo plano DESPUÉS de un commit explícito: si la base fallara, nadie debe leer en
Telegram algo que no quedó guardado.
"""
import uuid

from fastapi import APIRouter, BackgroundTasks, Depends, status

from app.core.context import RequestContext
from app.core.deps import DbSession, require_permission
from app.modules.telegram.gasto_ia import gasto_ia
from app.modules.telegram.schemas import (
    AvisosModoUpdate,
    CodigoConductorCreate,
    CodigoInvitadoCreate,
    InvitadoRead,
    GastoIa,
    MiVinculoRead,
    SugerenciasConductoresTransporte,
    TelegramCodigoCreado,
    TelegramEstado,
)
from app.modules.telegram.vinculos_service import (
    AvisoTelegram,
    TelegramCodigoService,
    TelegramVinculoService,
    mandar_avisos,
)

router = APIRouter(tags=["Transporte - Telegram"])


def _commit_y_avisar(db, background: BackgroundTasks, avisos: list[AvisoTelegram]) -> None:
    db.commit()
    if avisos:
        background.add_task(mandar_avisos, avisos)


@router.get(
    "/telegram", response_model=TelegramEstado,
    summary="Estado del bot para la empresa: vínculos, enlaces sin usar y el propio",
)
def estado_telegram(
    db: DbSession,
    ctx: RequestContext = Depends(require_permission("transporte", "consultar")),
) -> TelegramEstado:
    return TelegramVinculoService(db, ctx).estado()


@router.post(
    "/telegram/codigos", response_model=TelegramCodigoCreado,
    status_code=status.HTTP_201_CREATED,
    summary="Enlace para vincular el Telegram de un conductor (anula los anteriores suyos)",
)
def crear_codigo_conductor(
    payload: CodigoConductorCreate,
    db: DbSession,
    ctx: RequestContext = Depends(require_permission("transporte", "editar")),
) -> TelegramCodigoCreado:
    return TelegramCodigoService(db, ctx).crear_para_conductor(payload.conductor_nombre)


@router.post(
    "/telegram/codigos/invitado", response_model=TelegramCodigoCreado,
    status_code=status.HTTP_201_CREATED,
    summary="Enlace para que alguien sin usuario de Lactis reciba los avisos de los gastos",
)
def crear_codigo_invitado(
    payload: CodigoInvitadoCreate,
    db: DbSession,
    ctx: RequestContext = Depends(require_permission("transporte", "editar")),
) -> TelegramCodigoCreado:
    return TelegramCodigoService(db, ctx).crear_para_invitado(payload.nombre)


@router.post(
    "/telegram/codigos/mio", response_model=TelegramCodigoCreado,
    status_code=status.HTTP_201_CREATED,
    summary="Enlace para recibir los avisos en el Telegram propio (vence en 30 minutos)",
)
def crear_codigo_mio(
    db: DbSession,
    ctx: RequestContext = Depends(require_permission("transporte", "consultar")),
) -> TelegramCodigoCreado:
    return TelegramCodigoService(db, ctx).crear_mio()


@router.delete(
    "/telegram/codigos/{codigo_id}", status_code=status.HTTP_204_NO_CONTENT,
    summary="Anular un enlace que todavía no se usa",
)
def anular_codigo(
    codigo_id: uuid.UUID,
    db: DbSession,
    ctx: RequestContext = Depends(require_permission("transporte", "eliminar")),
) -> None:
    TelegramCodigoService(db, ctx).anular(codigo_id)


# Las rutas /vinculos/mio van ANTES de /vinculos/{vinculo_id}: si mañana se agrega un
# método que esté en las dos, «mio» no debe leerse como un id.
@router.post(
    "/telegram/vinculos/mio/confirmar", response_model=MiVinculoRead,
    summary="«Sí, soy yo»: confirma que el Telegram pendiente es del usuario",
)
def confirmar_mi_vinculo(
    db: DbSession,
    background: BackgroundTasks,
    ctx: RequestContext = Depends(require_permission("transporte", "consultar")),
    vinculo_id: uuid.UUID | None = None,
) -> MiVinculoRead:
    # `vinculo_id` (opcional): el pendiente que la página mostró. Si ya no está, 404 en
    # vez de «confirmar» el activo que convive con él.
    vinculo, avisos = TelegramVinculoService(db, ctx).confirmar_mio(vinculo_id)
    respuesta = MiVinculoRead.model_validate(vinculo)
    _commit_y_avisar(db, background, avisos)
    return respuesta


@router.patch(
    "/telegram/vinculos/mio", response_model=MiVinculoRead,
    summary="Cómo quiere los avisos: cada gasto, un resumen al día o ninguno",
)
def cambiar_mis_avisos(
    payload: AvisosModoUpdate,
    db: DbSession,
    ctx: RequestContext = Depends(require_permission("transporte", "consultar")),
) -> MiVinculoRead:
    return MiVinculoRead.model_validate(
        TelegramVinculoService(db, ctx).cambiar_avisos_mios(payload.avisos_modo)
    )


# Es un POST y no un DELETE a propósito: en este proyecto todo DELETE exige 'eliminar'
# (tests/test_permisos_de_papeles_y_borrados.py), y aquí basta 'consultar'. Quien solo
# consulta puede vincular su Telegram, así que tiene que poder soltarlo o decir «No soy
# yo» sin pedirle permiso a nadie. No borra datos del negocio: apaga sus avisos.
@router.post(
    "/telegram/vinculos/mio/desvincular", status_code=status.HTTP_204_NO_CONTENT,
    summary="Dejar de recibir los avisos («Dejar de recibir» o «No soy yo»)",
)
def desvincular_mio(
    db: DbSession,
    background: BackgroundTasks,
    ctx: RequestContext = Depends(require_permission("transporte", "consultar")),
    vinculo_id: uuid.UUID | None = None,
) -> None:
    # `vinculo_id` (opcional): cuál de los suyos. El pendiente y el activo conviven:
    # «Dejar de recibir» manda el del activo y «No soy yo» el del pendiente. Sin él, el
    # pendiente si hay, si no el activo.
    avisos = TelegramVinculoService(db, ctx).desvincular_mio(vinculo_id)
    _commit_y_avisar(db, background, avisos)


@router.patch(
    "/telegram/vinculos/{vinculo_id}/avisos", response_model=InvitadoRead,
    summary="Cómo le llegan los avisos a un invitado: cada gasto, un resumen al día o ninguno",
)
def cambiar_avisos_invitado(
    vinculo_id: uuid.UUID,
    payload: AvisosModoUpdate,
    db: DbSession,
    ctx: RequestContext = Depends(require_permission("transporte", "editar")),
) -> InvitadoRead:
    return InvitadoRead.model_validate(
        TelegramVinculoService(db, ctx).cambiar_avisos_invitado(vinculo_id, payload.avisos_modo)
    )


@router.delete(
    "/telegram/vinculos/{vinculo_id}", status_code=status.HTTP_204_NO_CONTENT,
    summary="Desvincular un Telegram (lo ya anotado no se toca)",
)
def desvincular(
    vinculo_id: uuid.UUID,
    db: DbSession,
    background: BackgroundTasks,
    ctx: RequestContext = Depends(require_permission("transporte", "eliminar")),
) -> None:
    avisos = TelegramVinculoService(db, ctx).desvincular(vinculo_id)
    _commit_y_avisar(db, background, avisos)


@router.get(
    "/conductores/sugerencias", response_model=SugerenciasConductoresTransporte,
    summary="Nombres de conductor para autocompletar (de los viajes y los vinculados)",
)
def sugerencias_conductores(
    db: DbSession,
    ctx: RequestContext = Depends(require_permission("transporte", "consultar")),
) -> SugerenciasConductoresTransporte:
    return TelegramVinculoService(db, ctx).sugerencias()


@router.get(
    "/telegram/gasto-ia", response_model=GastoIa,
    summary="Uso de la IA del bot y su costo ESTIMADO: hoy, el mes y los últimos días",
)
def gasto_ia_telegram(
    db: DbSession,
    ctx: RequestContext = Depends(require_permission("transporte", "consultar")),
) -> GastoIa:
    # Aparte de GET /telegram: es otra tarjeta, y si estas cuentas fallan, lo demás de la
    # página (vincular, avisos) tiene que seguir cargando.
    return gasto_ia(db, ctx.empresa_id)
