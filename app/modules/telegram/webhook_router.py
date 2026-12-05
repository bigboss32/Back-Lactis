"""El webhook del bot y su administración (diseño §1.1, §4.1 y §6.2; enmiendas A10, A17).

Se monta bajo /api/v1/telegram:
- POST /webhook: lo llama Telegram con cada update. Solo lo GUARDA y lo pone en la fila
  de los hilos del bot (`procesador.programar`): en la petición nunca se llama a Claude
  ni a Telegram, porque Telegram espera respuesta en segundos y reintenta si no le
  llega. Tampoco usa BackgroundTasks (A10): esas tareas comparten los hilos que
  atienden toda la API.
- GET/POST/DELETE /admin/webhook: la tarjeta del superadmin (estado del bot, conectarlo
  y apagarlo). Es del administrador general porque el bot es uno para todo Lactis.

El orden de las revisiones del webhook es a propósito: primero lo que no toca la base
(¿hay bot?, ¿el secreto cuadra?, ¿el cuerpo es razonable?) y solo al final el INSERT.
Así un extraño que le pegue a la URL no escribe nada.
"""
import hmac
import json
from datetime import timedelta

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import func, select

from app.core.config import settings
from app.core.context import RequestContext
from app.core.deps import Context, DbSession
from app.core.exceptions import AppException, BusinessError, ForbiddenError, NotFoundError
from app.core.fechas import hoy_colombia
from app.core.logging_config import get_logger
from app.modules.telegram import procesador
from app.modules.telegram.cliente import TelegramError
from app.modules.telegram.models import UPDATE_ERROR, IaConsumo, TelegramUpdate
from app.modules.telegram.schemas import ErrorRecienteBot, WebhookEstado

logger = get_logger("telegram.webhook")

router = APIRouter(tags=["Telegram"])

MAX_CUERPO_BYTES = 1024 * 1024  # A17: un update real pesa unos pocos KB
CABECERA_SECRETO = "X-Telegram-Bot-Api-Secret-Token"
MAX_ERRORES_RECIENTES = 5


class CuerpoMuyGrande(AppException):
    status_code = 413
    code = "payload_too_large"


class UpdateInvalido(AppException):
    status_code = 400
    code = "update_invalido"


def _secreto_cuadra(recibido: str | None) -> bool:
    """Comparación en tiempo constante sobre bytes (§4.1): así no se adivina el secreto
    letra por letra midiendo cuánto tarda la respuesta."""
    esperado = settings.TELEGRAM_WEBHOOK_SECRET.encode("utf-8")
    return bool(esperado) and hmac.compare_digest((recibido or "").encode("utf-8"), esperado)


async def _leer_cuerpo(request: Request) -> bytes:
    """El cuerpo, acumulado hasta 1 MB (A17). Se mira primero el Content-Length, y aun
    así se cuenta lo que va llegando: esa cabecera la pone quien manda y puede mentir."""
    largo = request.headers.get("content-length")
    if largo and largo.isdigit() and int(largo) > MAX_CUERPO_BYTES:
        raise CuerpoMuyGrande("El update es demasiado grande.")
    cuerpo = bytearray()
    async for trozo in request.stream():
        cuerpo.extend(trozo)
        if len(cuerpo) > MAX_CUERPO_BYTES:
            raise CuerpoMuyGrande("El update es demasiado grande.")
    return bytes(cuerpo)


def _guardar_y_programar(db, datos: dict, bot_id: int) -> None:
    if procesador.guardar_update(db, datos, bot_id):
        procesador.programar(bot_id, int(datos["update_id"]))


@router.post("/webhook", summary="Webhook del bot de Telegram (lo llama Telegram)")
async def webhook(request: Request, db: DbSession) -> dict:
    bot_id = settings.telegram_bot_id
    if not settings.telegram_configurado or bot_id is None:
        raise NotFoundError("No encontrado")
    if not _secreto_cuadra(request.headers.get(CABECERA_SECRETO)):
        raise ForbiddenError("No autorizado")
    cuerpo = await _leer_cuerpo(request)
    try:
        datos = json.loads(cuerpo)
    except ValueError:
        raise UpdateInvalido("El cuerpo no es un JSON válido.") from None
    if (
        not isinstance(datos, dict)
        or not isinstance(datos.get("update_id"), int)
        or isinstance(datos.get("update_id"), bool)
    ):
        raise UpdateInvalido("Falta el update_id.")
    # La base es sincrónica: el INSERT y el commit van en un hilo y no en el lazo de
    # eventos. Si el update ya existía (Telegram lo reenvió), no se hace nada más.
    await run_in_threadpool(_guardar_y_programar, db, datos, bot_id)
    return {"ok": True}


# ------------------------------------------------------------------- admin
def _exigir_superadmin(ctx: RequestContext) -> None:
    if not ctx.is_superadmin:
        raise ForbiddenError("Solo el administrador general de Lactis maneja el bot de Telegram.")


def _exigir_bot_configurado() -> None:
    if not settings.telegram_configurado:
        raise BusinessError(
            "El bot de Telegram todavía no está configurado en el servidor.",
            code="telegram_no_configurado",
        )


def _estado(db) -> WebhookEstado:
    """Lo que pinta la tarjeta del superadmin. Lo de Telegram (URL registrada, updates
    en espera, último error) se pide en el momento; si Telegram no contesta, la tarjeta
    lo dice en vez de fallar."""
    url = None
    pendientes = 0
    ultimo_error = None
    if settings.telegram_configurado:
        cliente = None
        try:
            cliente = procesador.nuevo_cliente()
            info = cliente.webhook_info() or {}
            url = info.get("url") or None
            pendientes = int(info.get("pending_update_count") or 0)
            ultimo_error = info.get("last_error_message") or None
        except TelegramError as exc:
            ultimo_error = f"No se pudo consultar a Telegram ({exc.descripcion or exc.codigo})."
        finally:
            if cliente is not None:
                procesador._cerrar_cliente(cliente)
    desde = procesador._ahora() - timedelta(hours=24)
    errores_24h = db.scalar(
        select(func.count())
        .select_from(TelegramUpdate)
        .where(TelegramUpdate.estado == UPDATE_ERROR, TelegramUpdate.recibido_en >= desde)
    ) or 0
    recientes = db.execute(
        select(TelegramUpdate.error, TelegramUpdate.tomado_en, TelegramUpdate.recibido_en)
        .where(TelegramUpdate.estado == UPDATE_ERROR)
        .order_by(TelegramUpdate.recibido_en.desc())
        .limit(MAX_ERRORES_RECIENTES)
    ).all()
    lecturas_hoy = db.scalar(
        select(func.coalesce(func.sum(IaConsumo.lecturas), 0)).where(IaConsumo.dia == hoy_colombia())
    ) or 0
    return WebhookEstado(
        bot_configurado=settings.telegram_configurado,
        ia_configurada=settings.ia_configurada,
        voz_configurada=settings.voz_configurada,
        bot_usuario=settings.TELEGRAM_BOT_USERNAME.lstrip("@") or None,
        url_registrada=url,
        pendientes=pendientes,
        ultimo_error_telegram=ultimo_error,
        errores_24h=int(errores_24h),
        ultimos_errores=[
            ErrorRecienteBot(
                motivo=fila.error or "error",
                fecha=procesador._utc(fila.tomado_en or fila.recibido_en),
            )
            for fila in recientes
        ],
        lecturas_hoy=int(lecturas_hoy),
    )


@router.get(
    "/admin/webhook", response_model=WebhookEstado,
    summary="Estado del bot de Telegram (solo el administrador general)",
)
def estado_webhook(db: DbSession, ctx: Context) -> WebhookEstado:
    _exigir_superadmin(ctx)
    return _estado(db)


@router.post(
    "/admin/webhook", response_model=WebhookEstado,
    summary="Conectar el bot: registra en Telegram la URL del webhook con su secreto",
)
def conectar_webhook(request: Request, db: DbSession, ctx: Context) -> WebhookEstado:
    _exigir_superadmin(ctx)
    _exigir_bot_configurado()
    # Sin TELEGRAM_WEBHOOK_URL se arma con el host por el que entró el superadmin: en
    # Render es el dominio público del back.
    url = settings.TELEGRAM_WEBHOOK_URL or (
        f"https://{request.headers.get('host', '')}{settings.API_V1_PREFIX}/telegram/webhook"
    )
    cliente = procesador.nuevo_cliente()
    try:
        cliente.set_webhook(url, settings.TELEGRAM_WEBHOOK_SECRET)
    except TelegramError as exc:
        raise BusinessError(
            f"Telegram no aceptó la conexión: {exc.descripcion or exc.codigo}.",
            code="telegram_error",
        ) from None
    finally:
        procesador._cerrar_cliente(cliente)
    logger.info("Telegram: webhook conectado por %s", ctx.user_id)
    return _estado(db)


@router.delete(
    "/admin/webhook", response_model=WebhookEstado,
    summary="Desconectar el bot (Telegram deja de mandar mensajes; nada se borra)",
)
def desconectar_webhook(db: DbSession, ctx: Context) -> WebhookEstado:
    _exigir_superadmin(ctx)
    _exigir_bot_configurado()
    cliente = procesador.nuevo_cliente()
    try:
        cliente.borrar_webhook()
    except TelegramError as exc:
        raise BusinessError(
            f"Telegram no aceptó la desconexión: {exc.descripcion or exc.codigo}.",
            code="telegram_error",
        ) from None
    finally:
        procesador._cerrar_cliente(cliente)
    logger.info("Telegram: webhook desconectado por %s", ctx.user_id)
    return _estado(db)
