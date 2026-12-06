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


class InvitadoRead(BaseSchema):
    """Alguien sin usuario de Lactis que recibe los avisos de los gastos anotados."""

    id: uuid.UUID
    invitado_nombre: str
    telegram_usuario: str | None = None  # sin la @
    telegram_nombre: str | None = None
    vinculado_en: datetime
    avisos_modo: str


class TelegramCodigoRead(BaseSchema):
    """Un enlace que todavía no se usa: de conductor («Enlaces sin usar») o de invitado
    a los avisos."""

    id: uuid.UUID
    tipo: str
    conductor_nombre: str | None = None
    invitado_nombre: str | None = None
    vence_en: datetime


class TelegramCodigoCreado(BaseSchema):
    """El código recién creado. Es la ÚNICA vez que se ve: en la base queda el hash."""

    id: uuid.UUID
    tipo: str
    codigo: str
    enlace: str
    vence_en: datetime
    conductor_nombre: str | None = None
    invitado_nombre: str | None = None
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


class CodigoInvitadoCreate(BaseSchema):
    nombre: str = Field(min_length=1, max_length=150)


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
    # Los invitados a los avisos (sin usuario de Lactis) y sus enlaces sin usar
    invitados: list[InvitadoRead] = Field(default_factory=list)
    invitaciones_pendientes: list[TelegramCodigoRead] = Field(default_factory=list)
    max_invitados: int = 0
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


# ------------------------------------------------------------------ gasto en IA
# Los costos son ESTIMADOS con los precios de config.py (la factura real está en Google y
# en ElevenLabs) y van como número con decimales, no como plata de los libros.
# Regla de los costos: None = hubo uso y no se puede calcular (modelo o proveedor sin
# precio configurado); 0 = no hubo uso. `completo=False` = el número es un piso: una parte
# del uso no entró en el estimado.


class GastoGemini(BaseSchema):
    """Lo de Google (Gemini) en un día o en el mes: lecturas de gastos y notas de voz."""

    # Llamadas a la IA cobradas (ia_consumo.lecturas): incluye reintentos y fallas.
    lecturas: int = 0
    # Llamadas cuyos tokens quedaron guardados (las únicas que se pueden estimar)
    lecturas_con_tokens: int = 0
    # Llamadas cobradas que no dejaron sus tokens: no entran en el estimado
    lecturas_sin_tokens: int = 0
    # Llamadas con tokens de un modelo sin precio (p. ej. Claude, u otro Gemini)
    lecturas_sin_precio: int = 0
    tokens_entrada: int = 0  # sin los leídos de la caché
    tokens_cache: int = 0
    tokens_salida: int = 0  # con los de pensamiento
    lecturas_usd: float | None = 0
    # Notas de voz pasadas a texto (ia_consumo.segundos_voz)
    segundos_voz: int = 0
    voz_usd: float | None = 0
    voz_completa: bool = True  # False: algunos días sin precio, voz_usd es un piso
    usd: float | None = 0
    cop: float | None = 0
    completo: bool = True


class GastoElevenLabs(BaseSchema):
    """Lo de ElevenLabs (respuestas en voz) en un día o en el mes."""

    caracteres: int = 0
    creditos: float = 0
    # La parte del plan mensual que corresponde a esos créditos
    usd: float | None = 0
    cop: float | None = 0


class GastoIaPeriodo(BaseSchema):
    desde: date
    hasta: date
    gemini: GastoGemini
    elevenlabs: GastoElevenLabs
    total_usd: float | None = 0
    total_cop: float | None = 0
    completo: bool = True


class GastoIa(BaseSchema):
    """GET /transporte/telegram/gasto-ia: uso y costo estimado de la IA de la empresa."""

    hoy: GastoIaPeriodo
    mes: GastoIaPeriodo  # del día 1 del mes (hora Colombia) a hoy
    dias: list[GastoIaPeriodo] = Field(default_factory=list)  # hoy primero, hacia atrás
    # Quién lee y quién transcribe HOY según la configuración («Google (Gemini)»…)
    ia_servicio: str | None = None
    voz_servicio: str | None = None
    # Los modelos de Gemini que respondieron en el mes, y el que se usó para estimar la voz
    modelos_gemini: list[str] = Field(default_factory=list)
    modelo_voz: str | None = None
    # Por qué no se pudo estimar la voz o las lecturas (texto para la pantalla), si aplica
    motivo_sin_precio_voz: str | None = None
    motivo_sin_precio_lecturas: str | None = None
    habla_modelo: str
    habla_creditos_por_caracter: float
    habla_tope_dia: int  # HABLA_MAX_CARACTERES_DIA_EMPRESA
    habla_plan_usd_mes: float
    habla_creditos_mes: int  # cupo del plan (de toda la cuenta de ElevenLabs)
    tasa_cop_por_usd: float
