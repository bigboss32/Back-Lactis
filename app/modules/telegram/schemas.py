"""Lo que la página «Transporte > Telegram» recibe y manda.

Nunca sale de aquí un chat_id, el token del bot ni el hash de un código: el chat_id
deja escribirle a alguien por fuera del bot y el hash es lo único que protege los
códigos que no se han usado.
"""
import uuid
from datetime import date, datetime
from typing import Literal

from pydantic import Field

from app.common.schemas import BaseSchema


class ViajeEnCursoCorto(BaseSchema):
    """El viaje en curso que el bot le encontró a un conductor vinculado."""

    id: uuid.UUID
    numero: int
    destino: str
    fecha_salida: date


class TelegramVinculoRead(BaseSchema):
    """Un conductor vinculado (fila de «Conductores vinculados»)."""

    id: uuid.UUID
    tipo: str
    estado: str
    conductor_nombre: str | None = None
    usuario_id: uuid.UUID | None = None
    telegram_usuario: str | None = None  # sin la @
    telegram_nombre: str | None = None
    vinculado_en: datetime
    ultimo_mensaje_en: datetime | None = None
    # El más reciente de sus viajes en curso, con la misma regla de nombres que usa el
    # bot. None = el bot no le encuentra viaje: la página avisa que revise el nombre.
    viaje_en_curso: ViajeEnCursoCorto | None = None
    viajes_en_curso: int = 0


class MiVinculoRead(BaseSchema):
    """El Telegram del usuario que mira la página («Sus avisos»).

    `estado='pendiente'`: alguien canjeó su código propio y falta que él confirme que
    ese Telegram es suyo, antes de `confirmar_antes_de`.
    """

    id: uuid.UUID
    estado: str
    telegram_usuario: str | None = None
    telegram_nombre: str | None = None
    vinculado_en: datetime
    avisos_modo: str
    confirmar_antes_de: datetime | None = None


class TelegramCodigoRead(BaseSchema):
    """Un enlace de conductor que todavía no se usa («Enlaces sin usar»)."""

    id: uuid.UUID
    tipo: str
    conductor_nombre: str | None = None
    vence_en: datetime


class TelegramCodigoCreado(BaseSchema):
    """El código recién creado. Es la ÚNICA vez que se ve: en la base queda el hash."""

    id: uuid.UUID
    tipo: str
    codigo: str
    enlace: str
    vence_en: datetime
    conductor_nombre: str | None = None
    # Si hay viajes con ese nombre de conductor (si no, el diálogo avisa que lo escriba
    # igual en el viaje)
    tiene_viajes: bool = False
    # Si ese conductor ya tiene un Telegram vinculado: al canjear este, el otro se cae
    ya_vinculado: bool = False
    # El QR del enlace en SVG (documento completo con xmlns, fondo blanco), para
    # mostrarlo como <img src="data:image/svg+xml;base64,...">. None si no se pudo armar.
    qr_svg: str | None = None


class CodigoConductorCreate(BaseSchema):
    conductor_nombre: str = Field(min_length=1, max_length=150)


class AvisosModoUpdate(BaseSchema):
    """'cada_gasto' (uno por gasto, sin sonido), 'resumen' (uno al día, 8 p. m.) o
    'ninguno'. Lo que pide que el dueño haga algo le llega siempre."""

    avisos_modo: Literal["cada_gasto", "resumen", "ninguno"]


class TelegramEstado(BaseSchema):
    """Todo lo que pinta la página «Transporte > Telegram»."""

    bot_configurado: bool
    ia_configurada: bool
    voz_configurada: bool
    # A quién se le mandan los mensajes, para el párrafo de privacidad («Google (Gemini)»,
    # «Anthropic (Claude)», «OpenAI», «Deepgram»). None si no está configurado.
    ia_servicio: str | None = None
    voz_servicio: str | None = None
    # Quién convierte en voz la respuesta del bot cuando el conductor manda una nota de
    # voz («ElevenLabs»). None si no hay respuestas en voz.
    habla_servicio: str | None = None
    habilitado: bool  # si el bot está abierto para esta empresa
    bot_usuario: str | None = None  # sin la @
    # El propio: el pendiente si alguien abrió su enlace y falta confirmar; si no, el activo.
    mi_vinculo: MiVinculoRead | None = None
    # El propio que HOY recibe los avisos (estado 'activo'), aunque haya un pendiente: los
    # dos conviven hasta que el pendiente se confirma (y reemplaza a este) o se cae.
    mi_vinculo_activo: MiVinculoRead | None = None
    vinculos: list[TelegramVinculoRead] = Field(default_factory=list)
    codigos_pendientes: list[TelegramCodigoRead] = Field(default_factory=list)
    es_superadmin: bool = False


class SugerenciaConductor(BaseSchema):
    nombre: str
    vinculado: bool = False  # tiene un Telegram vinculado y activo
    tiene_viajes: bool = False


class SugerenciasConductoresTransporte(BaseSchema):
    """Nombres de conductor para autocompletar: los de los viajes (anulados incluidos)
    y los vinculados aunque todavía no tengan viajes, sin repetir el mismo nombre
    escrito de otra forma. Orden alfabético."""

    conductores: list[SugerenciaConductor] = Field(default_factory=list)


class ErrorRecienteBot(BaseSchema):
    motivo: str
    fecha: datetime


class WebhookEstado(BaseSchema):
    """Estado del bot para la tarjeta del superadmin (lo llena el endpoint de admin del
    webhook)."""

    bot_configurado: bool
    ia_configurada: bool
    voz_configurada: bool
    bot_usuario: str | None = None
    url_registrada: str | None = None
    pendientes: int = 0
    ultimo_error_telegram: str | None = None
    errores_24h: int = 0
    ultimos_errores: list[ErrorRecienteBot] = Field(default_factory=list)
    lecturas_hoy: int = 0
