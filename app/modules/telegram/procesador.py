"""El procesador del bot: toma cada update que guardó el webhook y lo atiende.

CÓMO VIAJA UN UPDATE (diseño §1.1 con las enmiendas A10 y A11):

1. El webhook (`webhook_router.py`) lo guarda en `telegram_updates` como 'pendiente',
   hace commit y llama `programar()`. En la petición web nunca se llama a Claude ni a
   Telegram: Telegram espera la respuesta en segundos y reintenta si no le llega.
2. `programar()` lo manda a un `ThreadPoolExecutor` PROPIO de dos hilos (prefijo
   «telegram»), no a BackgroundTasks: esas tareas corren en el pool de hilos de AnyIO,
   el mismo que atiende las peticiones sincrónicas de toda la API, y una lectura de
   Claude de 20 segundos dejaría a la web sin hilos. Con más de MAX_EN_COLA esperando,
   el update se queda 'pendiente' y lo toma el barrido.
3. `procesar_update()` abre su PROPIA sesión (`abrir_sesion()`), toma el update con un
   UPDATE atómico (así dos hilos o dos instancias no lo atienden a la vez), lo despacha
   y lo deja 'procesado', 'ignorado' o 'error'. Las llamadas de afuera (descargas, voz,
   Claude) van siempre FUERA de transacciones abiertas.
4. `barrer_pendientes()` corre cada 60 s en un hilo del lifespan y retoma lo que quedó
   colgado: pendientes viejos, errores con intentos disponibles y 'procesando' de un
   proceso que murió a medias. A los 3 intentos el update queda en 'error' para siempre
   y al conductor se le pide que lo mande otra vez (reintentar sin fin solo gasta
   lecturas de la IA). Después corre `tareas_barrido`, la lista de tareas periódicas.

QUÉ HACE ESTE ARCHIVO Y QUÉ NO. Aquí están la recepción, los filtros, el canje de
códigos (`/start`), la ayuda, el saldo, «Lo de hoy», los desconocidos, los límites
(ráfaga, paywall, topes de la IA) y la preparación de lo que se le manda a Claude (texto,
foto, PDF, voz, continuación). La plata NO se decide aquí: lo que Claude leyó se le pasa
a `atender_mensaje_de_gasto()`, y las respuestas a preguntas y los botones de plata a
`atender_respuesta_escrita()` y `atender_callback()`. Esas tres (y
`atender_correccion()` y `atender_cambio_de_valor()`) son el punto de entrada del
anotador (anotador.py): aquí quedan con su contrato escrito y le pasan el trabajo.

REGLA PARA TODO LO QUE CONTESTA: primero se guarda (commit) y después se manda. Si el
envío falla, lo guardado sigue en pie y el reintento no lo duplica; si se mandara antes,
un rollback dejaría al conductor leyendo algo que no pasó.
"""
from __future__ import annotations

import sys
import threading
import uuid
from collections.abc import Callable, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Iterator

from sqlalchemy import and_, delete, func, null, or_, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.exceptions import AppException, BusinessError
from app.core.fechas import hoy_colombia
from app.core.logging_config import get_logger
from app.core.storage import HORA_COLOMBIA
from app.modules.telegram import lectura as lectura_ia
from app.modules.telegram import habla, textos, voz
from app.modules.telegram.cliente import ArchivoMuyGrande, TelegramError
from app.modules.telegram.decision import (
    Opcion,
    Pregunta,
    estado_flete_para_leer,
    interpretar_respuesta_escrita,
    _palabras_de,
    palabras_de_gasto_nuevo,
    palabras_fuera_de_cifras,
)
from app.modules.telegram.models import (
    CLASE_DOCUMENTO,
    CLASE_FOTO,
    CLASE_TEXTO,
    CLASE_VOZ,
    MAX_INTENTOS_UPDATE,
    MOTIVO_SIN_IA,
    MOTIVO_BOT_APAGADO,
    MOTIVO_SUSCRIPCION,
    MOTIVO_TOPE_IA,
    MOTIVO_TOPE_VOZ,
    PREGUNTA_FALTA_DATO,
    RESULTADO_ANOTADO,
    RESULTADO_ERROR,
    RESULTADO_NO_ANOTADO,
    RESULTADO_PREGUNTA,
    UPDATE_ERROR,
    UPDATE_IGNORADO,
    UPDATE_PENDIENTE,
    UPDATE_PROCESADO,
    UPDATE_PROCESANDO,
    UPDATE_TIPO_CALLBACK,
    UPDATE_TIPO_EDITADO,
    UPDATE_TIPO_MENSAJE,
    UPDATE_TIPO_OTRO,
    VINCULO_ACTIVO,
    VINCULO_CONDUCTOR,
    VINCULO_INVITADO,
    VINCULO_PENDIENTE,
    VINCULO_USUARIO,
    IaConsumo,
    TelegramMensaje,
    TelegramUpdate,
    TelegramVinculo,
)
from app.modules.telegram.montos import montos_en_texto
from app.modules.telegram.vinculos_service import (
    CANJE_CONDUCTOR,
    CANJE_INVALIDO,
    AvisoTelegram,
    TelegramVinculoService,
    canjear_codigo,
    codigo_en_texto,
    contexto_conductor,
    contexto_de_usuario,
    dar_de_baja_pendientes_vencidos,
    duenos_para_avisar,
    suscripcion_bloqueada,
    usuario_con_acceso,
    viajes_en_curso_de,
)

logger = get_logger("telegram.procesador")

# ------------------------------------------------------------------ constantes
HILOS = 2  # A10: dos lecturas a la vez bastan para una flota y no ahogan la máquina
MAX_EN_COLA = 20  # A10: más que esto se queda 'pendiente' y lo toma el barrido
MINUTOS_PROCESANDO_VENCIDO = 10  # A11: un 'procesando' más viejo es de un proceso muerto
SEGUNDOS_PENDIENTE_PARA_BARRIDO = 60  # el barrido no le quita el turno al ejecutor
MINUTOS_ESPERA_POR_INTENTO = 2  # un error se reintenta a los 2, 4… minutos (§1.1)
MAX_UPDATES_POR_BARRIDO = 20
SEGUNDOS_PRIMER_BARRIDO = 15  # el arranque termina antes de barrer
SEGUNDOS_ENTRE_BARRIDOS = 60  # A11
DIAS_GUARDAR_UPDATES = 90  # A11: los 'ignorado'/'procesado' más viejos se borran
DIAS_GUARDAR_PAYLOAD = 30  # §4.13: el payload trae datos personales del remitente
# Un update que falló porque el token no servía (401/404) se sigue retomando este tiempo
# sin gastar intentos: lo que tarde el dueño en poner el token nuevo en el servidor.
HORAS_REINTENTO_CONFIGURACION = 24
# Clave del candado de Postgres para que dos instancias no barran a la vez (A11).
# Es un número fijo cualquiera: solo tiene que ser el mismo en todas las instancias.
CLAVE_CANDADO_BARRIDO = 7_311_904_220_510

MAX_RESPUESTAS_DESCONOCIDO = 3  # U2: por telegram_user_id y por 24 h
HORAS_DESCONOCIDO = 24
# En `telegram_updates.error` de un update 'procesado': se le contestó como desconocido
# (U2). Es lo que cuenta el tope de MAX_RESPUESTAS_DESCONOCIDO.
MARCA_DESCONOCIDO = "desconocido"
DIAS_BAJA_RECIENTE = 90  # quien fue conductor hasta hace esto recibe «Ya no está vinculado…»
RAFAGA_MAX_MENSAJES = 20  # T14: 20 mensajes en 10 minutos por conductor
RAFAGA_MINUTOS = 10
ERROR_RAFAGA = "rafaga"  # marca del update que se ignoró por la ráfaga
CLAVE_AVISOS_CANJE = "_avisos_canje"  # en el payload: avisos del canje que no salieron
CLAVE_RESPUESTA_ID = "_respuesta_message_id"  # en el payload: el mensaje con que se contestó

MAX_TEXTO_FUENTE = 2000  # telegram_mensajes.texto
MAX_BYTES_FOTO = 20 * 1024 * 1024  # lo máximo que deja bajar getFile
MAX_BYTES_DOCUMENTO = 10 * 1024 * 1024  # §1.6: documentos de ≤10 MB (el PDF, ≤2 MB, A9)

HORAS_PREGUNTA_ABIERTA = 24  # U7: después de esto la pregunta vence
HORAS_FALTA_DATO = 6  # U3: ventana para completar un falta_dato
MAX_SEGUNDOS_VOZ_RESPUESTA = 5  # U3: una nota de voz así de corta puede ser un «sí»

# Por qué se cortó una lectura (TopeAlcanzado.cual)
TOPE_LECTURAS_EMPRESA = "lecturas_empresa"
TOPE_LECTURAS_GLOBAL = "lecturas_global"
TOPE_VOZ = "voz"

# A10: en las pruebas, `programar()` atiende el update en el mismo hilo.
EN_LINEA = False
# A11: el lifespan arranca el hilo del barrido solo si esto es True. Bajo pytest nace
# apagado: el hilo abriría `SessionLocal()`, que en las pruebas NO es la base en memoria
# sino la de DATABASE_URL, y una prueba que configure el bot antes de crear el cliente
# lo dejaría barriendo una base real.
BARRIDO_AL_ARRANCAR = "pytest" not in sys.modules


# ------------------------------------------------------------------- excepciones
class FallaPasajera(Exception):
    """Algo de afuera falló y vale la pena reintentar el update más tarde (red de
    Telegram, IA caída, voz caída). `motivo` va a `telegram_updates.error` y nunca
    lleva URLs ni llaves."""

    def __init__(self, motivo: str) -> None:
        self.motivo = motivo
        super().__init__(motivo)


class TopeAlcanzado(Exception):
    """`consumir()` no dejó pasar: el tope del día ya se llenó. `cual` es uno de
    TOPE_LECTURAS_EMPRESA, TOPE_LECTURAS_GLOBAL o TOPE_VOZ."""

    def __init__(self, cual: str) -> None:
        self.cual = cual
        super().__init__(cual)


# ------------------------------------------------------------- datos de entrada
@dataclass
class MensajeEntrante:
    """Un mensaje de un conductor vinculado, ya preparado para leerlo y anotarlo.

    - `momento`: `message.date` en UTC; `fecha_mensaje`: ese momento en hora Colombia.
      Nunca la hora del proceso: un reproceso no puede cambiar la fecha del gasto.
    - `texto`: el texto o el pie de la foto/documento/audio (≤2.000).
    - `transcripcion`: lo que dijo en la nota de voz ("" si no es voz).
    - `archivo` y `archivo_tipo`: los bytes que se guardan como foto del gasto: la imagen
      YA reducida (JPEG/PNG/WebP) o el PDF tal cual. None si no hay archivo.
    - `reenviado`: el mensaje trae `forward_origin` (A14; lo decide `decidir()`).
    - `responde_a`: el message_id al que el conductor le respondió (reply), o None.
    - `anterior_id`: el mensaje con una pregunta `falta_dato` abierta (≤6 h) que este
      podría completar. Se le pasó a Claude como <mensaje_anterior>; si
      `lectura.completa_anterior` o `responde_a_anterior`, el anotador lo toma como
      continuación (el viejo queda 'reemplazado' y el nuevo con `continua_de_id`).
    """

    bot_id: int
    update_id: int
    vinculo_id: uuid.UUID
    empresa_id: uuid.UUID
    chat_id: int
    telegram_user_id: int
    telegram_message_id: int
    momento: datetime
    fecha_mensaje: date
    clase: str | None
    texto: str = ""
    transcripcion: str = ""
    archivo_file_id: str | None = None
    archivo_unique_id: str | None = None
    media_group_id: str | None = None
    archivo: bytes | None = None
    archivo_tipo: str | None = None
    reenviado: bool = False
    responde_a: int | None = None
    segundos_voz: int | None = None
    anterior_id: uuid.UUID | None = None
    responde_a_anterior: bool = False


@dataclass(frozen=True)
class Origen:
    """De dónde vino un update al que hay que contestar (lo mínimo que usa
    `contestar()`): sirve para desconocidos y dueños, que no tienen MensajeEntrante."""

    bot_id: int
    update_id: int
    chat_id: int
    telegram_message_id: int | None = None


@dataclass(frozen=True)
class CallbackEntrante:
    """Un toque de botón. `partes` es `data.split(':')`; `prefijo` es partes[0]
    ('dz', 'dz2', 'pq', 'dv'…). La autorización sale SIEMPRE de `telegram_user_id`
    (callback_query.from.id) más la base, nunca de `data`."""

    bot_id: int
    update_id: int
    callback_id: str
    telegram_user_id: int
    chat_id: int | None
    message_id: int | None
    texto_mensaje: str
    data: str
    prefijo: str
    partes: tuple[str, ...]


@dataclass(frozen=True)
class RespuestaCallback:
    """Lo que se le contesta al toque (answerCallbackQuery): un aviso corto arriba de la
    pantalla, o una alerta que hay que cerrar con `alerta=True`. Sin texto, solo se
    quita el reloj del botón."""

    texto: str | None = None
    alerta: bool = False


# ============================================================ ejecutor (A10)
_ejecutor: ThreadPoolExecutor | None = None
_candado_ejecutor = threading.Lock()
_candado_cola = threading.Lock()
_en_cola = 0
# Los updates que ya están en la fila o en proceso en ESTE proceso. El barrido vuelve a
# programar lo que ve 'pendiente' o 'error' sin saber qué ya está esperando un hilo: sin
# esto, un mismo update quedaba dos o tres veces en la fila, cada copia gastaba un intento
# (y una lectura de la IA) y llenaba los cupos de MAX_EN_COLA.
_en_fila: set[tuple[int, int]] = set()


def _el_ejecutor() -> ThreadPoolExecutor:
    global _ejecutor
    with _candado_ejecutor:
        if _ejecutor is None:
            _ejecutor = ThreadPoolExecutor(max_workers=HILOS, thread_name_prefix="telegram")
        return _ejecutor


def _procesar(bot_id: int, update_id: int, ahora: datetime | None) -> None:
    # Sin `ahora` se llama con dos argumentos: así lo llama el webhook.
    if ahora is None:
        procesar_update(bot_id, update_id)
    else:
        procesar_update(bot_id, update_id, ahora)


def _correr(bot_id: int, update_id: int, ahora: datetime | None = None) -> None:
    global _en_cola
    try:
        _procesar(bot_id, update_id, ahora)
    except Exception:  # noqa: BLE001 - un hilo del pool no debe morir callado
        logger.exception("Telegram: falla sin atrapar procesando el update %s", update_id)
    finally:
        with _candado_cola:
            _en_cola -= 1
            _en_fila.discard((bot_id, update_id))


def programar(bot_id: int, update_id: int, ahora: datetime | None = None) -> Future | None:
    """Pone el update en la fila de los hilos «telegram». Devuelve el Future (las
    pruebas lo esperan), o None si se atendió en línea (EN_LINEA), si ya estaba en la
    fila (o un hilo lo está atendiendo) o si la fila está llena: en ese caso se queda
    'pendiente' y lo toma el barrido, nada se pierde. `ahora`: la hora con la que el
    barrido decidió retomarlo (la espera de un 'error' se mide con ella)."""
    global _en_cola
    if EN_LINEA:
        _procesar(bot_id, update_id, ahora)
        return None
    llave = (bot_id, update_id)
    with _candado_cola:
        if llave in _en_fila:
            return None
        if _en_cola >= MAX_EN_COLA:
            logger.warning("Telegram: fila llena; el update %s queda para el barrido", update_id)
            return None
        _en_cola += 1
        _en_fila.add(llave)
    try:
        return _el_ejecutor().submit(_correr, bot_id, update_id, ahora)
    except RuntimeError:  # el ejecutor se está apagando (fin del proceso)
        with _candado_cola:
            _en_cola -= 1
            _en_fila.discard(llave)
        return None


# ============================================================ puntos de cambio
def abrir_sesion() -> Session:
    """La sesión propia del procesador (nunca la de la petición web). Las pruebas la
    cambian por la de la base en memoria."""
    from app.core.database import SessionLocal

    return SessionLocal()


def nuevo_cliente():
    """El cliente de Telegram, uno por update. Importado aquí adentro para que las
    pruebas lo cambien por un falso sin tocar la red."""
    from app.modules.telegram.cliente import TelegramClient

    return TelegramClient()


def _cerrar_cliente(cliente: Any) -> None:
    cerrar = getattr(cliente, "cerrar", None)
    if callable(cerrar):
        try:
            cerrar()
        except Exception:  # noqa: BLE001 - cerrar nunca tumba nada
            pass


def _reducir_imagen(datos: bytes, content_type: str) -> tuple[bytes, str]:
    """La misma reducción que usan las fotos subidas a mano (≤1.600 px). Envuelta aquí
    para que las pruebas no arranquen el obrero de imágenes."""
    from app.core.imagenes import comprimir_soporte

    return comprimir_soporte(datos, content_type, nombre="recibo")


# ================================================================ utilidades
def _ahora() -> datetime:
    return datetime.now(timezone.utc)


def _utc(momento: datetime | None) -> datetime | None:
    """SQLite devuelve las fechas sin zona aunque se guardaron en UTC."""
    if momento is None:
        return None
    return momento if momento.tzinfo is not None else momento.replace(tzinfo=timezone.utc)


def inicio_del_dia_colombia(dia: date | None = None) -> datetime:
    """Las 12:00 a. m. de ese día en Colombia, en UTC (para contar «lo de hoy»)."""
    dia = dia or hoy_colombia()
    return datetime.combine(dia, time.min, tzinfo=HORA_COLOMBIA).astimezone(timezone.utc)


def _motivo_limpio(motivo: str) -> str:
    """Lo que se guarda en `telegram_updates.error`: corto y sin nada que parezca una
    URL (la de Telegram lleva el token)."""
    limpio = " ".join(str(motivo or "error").split())
    if "http" in limpio.lower() or settings.TELEGRAM_BOT_TOKEN and settings.TELEGRAM_BOT_TOKEN in limpio:
        limpio = "error (detalle omitido)"
    return limpio[:300]


def _teclado_conductor() -> list[list[str]]:
    return [list(fila) for fila in textos.TECLADO_CONDUCTOR]


def _nombre_empresa(db: Session, empresa_id: uuid.UUID) -> str:
    from app.modules.empresas.models import Empresa

    empresa = db.get(Empresa, empresa_id)
    return textos.nombre_corto_empresa(empresa.nombre if empresa is not None else None)


def _clasificar(datos: dict) -> tuple[str, int | None, int | None]:
    """(tipo, telegram_user_id, chat_id) de un update crudo, para la fila del webhook."""
    mensaje = datos.get("message") or datos.get("edited_message")
    if isinstance(mensaje, dict):
        remitente = mensaje.get("from") or {}
        chat = mensaje.get("chat") or {}
        # Un editado no es un mensaje nuevo: no cuenta para la ráfaga (la ubicación en vivo
        # manda uno cada pocos segundos) ni recibe el «no pude leer».
        tipo = UPDATE_TIPO_MENSAJE if isinstance(datos.get("message"), dict) else UPDATE_TIPO_EDITADO
        return tipo, _entero(remitente.get("id")), _entero(chat.get("id"))
    callback = datos.get("callback_query")
    if isinstance(callback, dict):
        remitente = callback.get("from") or {}
        chat = ((callback.get("message") or {}).get("chat")) or {}
        return UPDATE_TIPO_CALLBACK, _entero(remitente.get("id")), _entero(chat.get("id"))
    return UPDATE_TIPO_OTRO, None, None


def _entero(valor: Any) -> int | None:
    return valor if isinstance(valor, int) and not isinstance(valor, bool) else None


def guardar_update(db: Session, datos: dict, bot_id: int) -> bool:
    """El paso 5 del webhook: la fila 'pendiente' con commit. False si ya existía (un
    reenvío de Telegram): la llave (bot_id, update_id) lo rechaza y no se hace nada más."""
    tipo, telegram_user_id, chat_id = _clasificar(datos)
    db.add(
        TelegramUpdate(
            bot_id=bot_id,
            update_id=int(datos["update_id"]),
            recibido_en=_ahora(),
            telegram_user_id=telegram_user_id,
            chat_id=chat_id,
            tipo=tipo,
            payload=datos,
            estado=UPDATE_PENDIENTE,
        )
    )
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return False
    return True


# ============================================================ consumo de la IA (A9)
def _insertar_consumo_si_falta(db: Session, empresa_id: uuid.UUID, dia: date) -> None:
    """La fila del día, sin chocar si otro hilo la creó al mismo tiempo (ON CONFLICT DO
    NOTHING, que SQLite y Postgres entienden igual)."""
    nombre = db.get_bind().dialect.name
    if nombre == "postgresql":
        from sqlalchemy.dialects.postgresql import insert as insertar
    elif nombre == "sqlite":
        from sqlalchemy.dialects.sqlite import insert as insertar
    else:  # pragma: no cover - el proyecto solo corre en esas dos
        if db.get(IaConsumo, (empresa_id, dia)) is None:
            db.add(IaConsumo(empresa_id=empresa_id, dia=dia, lecturas=0, segundos_voz=0))
            db.flush()
        return
    db.execute(
        insertar(IaConsumo)
        .values(empresa_id=empresa_id, dia=dia, lecturas=0, segundos_voz=0)
        .on_conflict_do_nothing(index_elements=["empresa_id", "dia"])
    )


def consumir(
    db: Session,
    empresa_id: uuid.UUID,
    *,
    lecturas: int = 0,
    segundos: int = 0,
    dia: date | None = None,
) -> None:
    """Suma lo que se va a gastar en la IA ANTES de gastarlo, y lanza `TopeAlcanzado`
    si con eso se pasa del tope del día (A9). No hace commit: quien llama lo hace
    enseguida (las lecturas se cuentan aunque la llamada falle después: los reintentos
    también cuestan).

    Es un UPDATE atómico con la condición del tope en el WHERE: dos hilos a la vez no
    pueden pasar los dos el último cupo. El tope global (todas las empresas) se mira
    antes y, si después de sumar quedó por encima, se devuelve lo sumado.
    """
    dia = dia or hoy_colombia()
    _insertar_consumo_si_falta(db, empresa_id, dia)
    sin_sincronizar = {"synchronize_session": False}
    if lecturas:
        tope_empresa = int(settings.TELEGRAM_MAX_LECTURAS_DIA_EMPRESA)
        tope_global = int(settings.TELEGRAM_MAX_LECTURAS_DIA_GLOBAL)
        resultado = db.execute(
            update(IaConsumo)
            .where(
                IaConsumo.empresa_id == empresa_id,
                IaConsumo.dia == dia,
                IaConsumo.lecturas + lecturas <= tope_empresa,
            )
            .values(lecturas=IaConsumo.lecturas + lecturas)
            .execution_options(**sin_sincronizar)
        )
        if resultado.rowcount != 1:
            raise TopeAlcanzado(TOPE_LECTURAS_EMPRESA)
        total = db.scalar(
            select(func.coalesce(func.sum(IaConsumo.lecturas), 0)).where(IaConsumo.dia == dia)
        )
        if int(total or 0) > tope_global:
            db.execute(
                update(IaConsumo)
                .where(IaConsumo.empresa_id == empresa_id, IaConsumo.dia == dia)
                .values(lecturas=IaConsumo.lecturas - lecturas)
                .execution_options(**sin_sincronizar)
            )
            raise TopeAlcanzado(TOPE_LECTURAS_GLOBAL)
    if segundos:
        tope_voz = int(settings.VOZ_MAX_MINUTOS_DIA_EMPRESA) * 60
        resultado = db.execute(
            update(IaConsumo)
            .where(
                IaConsumo.empresa_id == empresa_id,
                IaConsumo.dia == dia,
                IaConsumo.segundos_voz + segundos <= tope_voz,
            )
            .values(segundos_voz=IaConsumo.segundos_voz + segundos)
            .execution_options(**sin_sincronizar)
        )
        if resultado.rowcount != 1:
            raise TopeAlcanzado(TOPE_VOZ)


def _sumar_voz_sin_tope(db: Session, empresa_id: uuid.UUID, segundos: int) -> None:
    """Si el proveedor reporta más segundos de los que se cobraron antes (la duración
    que declara Telegram es aproximada), la diferencia se suma igual: ya se gastó."""
    if segundos <= 0:
        return
    dia = hoy_colombia()
    _insertar_consumo_si_falta(db, empresa_id, dia)
    db.execute(
        update(IaConsumo)
        .where(IaConsumo.empresa_id == empresa_id, IaConsumo.dia == dia)
        .values(segundos_voz=IaConsumo.segundos_voz + segundos)
        .execution_options(synchronize_session=False)
    )


def _devolver_voz(db: Session, empresa_id: uuid.UUID, segundos: int, dia: date) -> None:
    """Resta los segundos que se cobraron antes de una transcripción que no se hizo."""
    if segundos <= 0:
        return
    db.execute(
        update(IaConsumo)
        .where(IaConsumo.empresa_id == empresa_id, IaConsumo.dia == dia, IaConsumo.segundos_voz >= segundos)
        .values(segundos_voz=IaConsumo.segundos_voz - segundos)
        .execution_options(synchronize_session=False)
    )


# ================================================================ contestar
def contestar(
    db: Session,
    cliente: Any,
    origen: Any,
    texto: str,
    *,
    botones: list[list[dict]] | None = None,
    teclado: list[list[str]] | None = None,
    responder: bool = False,
    silencioso: bool = False,
) -> int | None:
    """Le contesta a quien mandó el update, UNA sola vez por update.

    `origen` es un `MensajeEntrante`, un `Origen` o cualquier cosa con bot_id,
    update_id, chat_id y telegram_message_id. Si el update ya tiene `respondido=True`
    (un reproceso después de contestar), no se manda nada y devuelve None: así la
    confirmación no se repite. Si se manda, marca `respondido` y HACE COMMIT (lo que
    haya pendiente en la sesión se guarda con él: llámela cuando todo esté guardado).
    Devuelve el message_id. Un error de Telegram sale tal cual.
    """
    fila = db.get(TelegramUpdate, (origen.bot_id, origen.update_id))
    if fila is not None and fila.respondido:
        return None
    responder_a = getattr(origen, "telegram_message_id", None) if responder else None
    message_id = cliente.enviar(
        origen.chat_id, texto, botones=botones, responder_a=responder_a,
        teclado=teclado, silencioso=silencioso,
    )
    if fila is not None:
        fila.respondido = True
        if isinstance(message_id, int):
            # Para saber cuál fue el último mensaje del bot (U3, `_ultimo_mensaje_del_bot`).
            fila.payload = {**(fila.payload or {}), CLAVE_RESPUESTA_ID: message_id}
    db.commit()
    hablar_si_fue_voz(db, cliente, origen, texto)
    return message_id


def hablar_si_fue_voz(db: Session, cliente: Any, origen: Any, texto: str) -> None:
    """Si lo que se contesta es una nota de voz del conductor, la respuesta sale también
    en voz (después del texto; si no sale, no pasa nada). Llámela con todo guardado."""
    if getattr(origen, "clase", None) != CLASE_VOZ:
        return
    empresa_id = getattr(origen, "empresa_id", None)
    if empresa_id is None:
        return
    habla.responder_en_voz(
        db, cliente, empresa_id=empresa_id, chat_id=origen.chat_id, texto=texto,
        vinculo_id=getattr(origen, "vinculo_id", None),
    )


def marcar_respondido(db: Session, origen: Any) -> None:
    """Para quien le contesta al conductor por su cuenta (con `cliente.enviar`): deja
    constancia de que ese update ya tuvo respuesta. No hace commit."""
    fila = db.get(TelegramUpdate, (origen.bot_id, origen.update_id))
    if fila is not None:
        fila.respondido = True


def avisar_duenos(
    db: Session,
    cliente: Any,
    empresa_id: uuid.UUID,
    texto: str,
    *,
    con_sonido: bool = True,
    botones: list[list[dict]] | None = None,
    accion: str = "consultar",
    excluir_telegram_user_id: int | None = None,
) -> list[dict]:
    """Manda un aviso a cada dueño vinculado y activo de la empresa (los que hoy pueden
    `transporte:<accion>`). Devuelve [{chat_id, message_id, vinculo_id}] de los que sí
    salieron, para guardarlos en `telegram_mensajes.avisos`.

    Un envío que falla no tumba los demás. `duenos_para_avisar` puede dar de baja a quien
    perdió el acceso: quien llama hace commit después. `excluir_telegram_user_id`: el
    dueño que maneja su propio camión no recibe el aviso de lo que él mismo mandó.
    """
    enviados: list[dict] = []
    for dueno in duenos_para_avisar(db, empresa_id, accion):
        if excluir_telegram_user_id is not None and dueno.telegram_user_id == excluir_telegram_user_id:
            continue
        try:
            message_id = cliente.enviar(
                dueno.chat_id, texto, botones=botones, silencioso=not con_sonido
            )
        except TelegramError as exc:
            logger.warning("Telegram: no salió un aviso al dueño (%s)", exc.codigo)
            continue
        enviados.append(
            {"chat_id": dueno.chat_id, "message_id": message_id, "vinculo_id": str(dueno.id)}
        )
    return enviados


def mandar_avisos_canje(cliente: Any, avisos: Sequence[AvisoTelegram]) -> list[AvisoTelegram]:
    """Los avisos que devuelve el canje o el desvincular (vinculos_service), respetando
    `con_sonido`: «X vinculó su Telegram» va sin sonido; «el Telegram de X cambió» va con
    sonido (A7). Devuelve los que no salieron por un error pasajero (red, 5xx, 429)."""
    fallidos = []
    for aviso in avisos:
        try:
            cliente.enviar(
                aviso.chat_id, aviso.texto, botones=aviso.botones, silencioso=not aviso.con_sonido
            )
        except TelegramError as exc:
            logger.warning("Telegram: no salió un aviso de vínculo (%s)", exc.codigo)
            if exc.codigo is None or exc.codigo == 429 or exc.codigo >= 500:
                fallidos.append(aviso)
    return fallidos


# ======================================================= registro de mensajes
def registrar_mensaje(
    db: Session,
    entrante: MensajeEntrante,
    *,
    resultado: str,
    motivo: str | None = None,
    lectura: dict | None = None,
    uso: dict | None = None,
) -> TelegramMensaje:
    """El `telegram_mensajes` de un mensaje que termina aquí (sin anotar). Si el update
    ya tiene su fila (reproceso), devuelve esa y no crea otra. No hace commit."""
    existente = db.scalars(
        select(TelegramMensaje).where(
            TelegramMensaje.bot_id == entrante.bot_id,
            TelegramMensaje.update_id == entrante.update_id,
        )
    ).first()
    if existente is not None:
        return existente
    mensaje = TelegramMensaje(
        empresa_id=entrante.empresa_id,
        vinculo_id=entrante.vinculo_id,
        bot_id=entrante.bot_id,
        update_id=entrante.update_id,
        chat_id=entrante.chat_id,
        telegram_message_id=entrante.telegram_message_id,
        fecha_mensaje=entrante.momento,
        clase=entrante.clase or CLASE_TEXTO,
        texto=entrante.texto or None,
        transcripcion=entrante.transcripcion or None,
        archivo_file_id=entrante.archivo_file_id,
        archivo_unique_id=entrante.archivo_unique_id,
        media_group_id=entrante.media_group_id,
        lectura=lectura,
        ia_modelo=(uso or {}).get("modelo"),
        ia_request_id=(uso or {}).get("request_id"),
        ia_uso=uso,
        resultado=resultado,
        motivo=(motivo or None) and motivo[:30],
        created_by=entrante.vinculo_id,
        updated_by=entrante.vinculo_id,
    )
    db.add(mensaje)
    db.flush()
    return mensaje


def _hubo_hoy(db: Session, entrante: MensajeEntrante, motivo: str) -> bool:
    """Si hoy (hora Colombia) ya hubo en la empresa otro mensaje con ese motivo: el
    aviso al dueño del motivo real va una vez al día (U13)."""
    return (
        db.scalar(
            select(func.count())
            .select_from(TelegramMensaje)
            .where(
                TelegramMensaje.empresa_id == entrante.empresa_id,
                TelegramMensaje.motivo == motivo,
                TelegramMensaje.created_at >= inicio_del_dia_colombia(),
                or_(
                    TelegramMensaje.bot_id != entrante.bot_id,
                    TelegramMensaje.update_id != entrante.update_id,
                ),
            )
        )
        or 0
    ) > 0


def _no_puedo_anotar(
    db: Session, cliente: Any, entrante: MensajeEntrante, motivo: str, aviso_dueno: str
) -> str:
    """Suscripción bloqueada, IA sin configurar o tope del día (U13): al conductor la
    frase corta, y al dueño el motivo real con sonido, una vez al día. A15: también queda
    en la campanita de Lactis (una vez al día), por si ningún dueño tiene Telegram."""
    from app.modules.telegram.avisos import notificar_usuarios

    primera_vez_hoy = not _hubo_hoy(db, entrante, motivo)
    registrar_mensaje(db, entrante, resultado=RESULTADO_NO_ANOTADO, motivo=motivo)
    if primera_vez_hoy:
        notificar_usuarios(db, entrante.empresa_id, aviso_dueno, f"tg:{motivo}:{hoy_colombia().isoformat()}")
    db.commit()
    contestar(db, cliente, entrante, textos.no_puedo_anotar_ahora(), responder=True)
    if primera_vez_hoy:
        avisar_duenos(
            db, cliente, entrante.empresa_id, aviso_dueno, con_sonido=True,
            excluir_telegram_user_id=entrante.telegram_user_id,
        )
        db.commit()
    return UPDATE_PROCESADO


# ============================================================ saldo y lo de hoy
def texto_saldo(db: Session, vinculo: TelegramVinculo) -> str:
    """/viaticos y «Cuánto me queda» (1.5): el saldo de cada viaje en curso del
    conductor, con las MISMAS cifras de la pantalla de viáticos (`resumen`)."""
    from app.modules.transporte.viaticos_service import ViaticosService

    viajes = viajes_en_curso_de(db, vinculo)
    if not viajes:
        return textos.consulta_sin_viaje()
    servicio = ViaticosService(db, contexto_conductor(vinculo))
    empresa = _nombre_empresa(db, vinculo.empresa_id)
    bloques = []
    for viaje in viajes:
        resumen = servicio.resumen(viaje.id)
        bloques.append(
            textos.saldo_viaje(resumen.numero, resumen.origen, resumen.destino, resumen, empresa)
        )
    return bloques[0] if len(bloques) == 1 else textos.consulta_varios_viajes(bloques)


def texto_lo_de_hoy(db: Session, vinculo: TelegramVinculo, dia: date) -> str:
    """«Lo de hoy» y /hoy (U8): lo anotado ese día en cada viaje en curso (de cualquier
    origen, porque es lo que la pantalla muestra) y lo que le queda."""
    from app.modules.transporte.viaticos_service import ViaticosService

    viajes = viajes_en_curso_de(db, vinculo)
    if not viajes:
        return textos.consulta_sin_viaje()
    servicio = ViaticosService(db, contexto_conductor(vinculo))
    empresa = _nombre_empresa(db, vinculo.empresa_id)
    bloques = []
    for viaje in viajes:
        resumen = servicio.resumen(viaje.id)
        gastos = [(g.concepto or "gasto", g.valor) for g in resumen.gastos if g.fecha == dia]
        bloques.append(textos.lo_de_hoy(resumen.numero, gastos, resumen, empresa))
    return "\n\n".join(bloques)


# ============================================================== el anotador
#
# CONTRATO CON EL ANOTADOR (B6b, anotador.py). Estas funciones las llama el procesador y
# le pasan el trabajo al anotador (import tarde: el anotador importa este módulo). Si el
# anotador lanza, el update termina en error y, al tercer intento, el conductor recibe
# «No pude leer su mensaje…». Reglas comunes:
#   - Reciben la sesión del procesador SIN transacción abierta (todo lo anterior ya tiene
#     commit) y el cliente de Telegram (interfaz de cliente.TelegramClient).
#   - Hacen sus propios commits. Primero se guarda y después se manda.
#   - Para contestarle al conductor usan `contestar(db, cliente, entrante, …)` (una sola
#     vez por update; devuelve None si ya se le había contestado: no repetir), o
#     `cliente.enviar` + `marcar_respondido`. Avisos a dueños: `avisar_duenos`.
#   - NO deben lanzar después de un commit que ya movió plata: un envío que falla después
#     del commit queda en `telegram_mensajes.avisos_pendientes` para el barrido. Lo que
#     lancen ANTES de guardar hace que el update se reintente (hasta 3 veces):
#     `FallaPasajera` o cualquier excepción. Un IntegrityError por (bot_id, update_id)
#     quiere decir que el mensaje ya se procesó: contestar nada y volver.
#   - El saldo para Responder(consulta='saldo') sale de `texto_saldo(db, vinculo)`.


def atender_mensaje_de_gasto(
    db: Session,
    cliente: Any,
    entrante: MensajeEntrante,
    lectura: Any,
    uso: dict | None,
) -> None:
    """Un mensaje de gasto ya leído por Claude.

    Recibe `lectura` (la `LecturaMensaje` de lectura.py, ya validada) y `uso` (tokens y
    modelo, para `telegram_mensajes.ia_*`). Debe: armar los candidatos y los gastos
    vigentes, llamar `decision.decidir()`, y en UNA transacción (FOR UPDATE del vínculo,
    volver a decidir con datos frescos, A4) insertar el `telegram_mensajes` (UNIQUE
    bot_id+update_id) y anotar por `ViaticosService.anotar_gasto`; guardar la foto
    (`entrante.archivo`, `entrante.archivo_tipo`) después de los gastos (A12); y después
    del commit, la confirmación al conductor y los avisos a los dueños.
    Continuación: si `entrante.anterior_id` y (`lectura.completa_anterior` o
    `entrante.responde_a_anterior`), el anterior queda 'reemplazado' y el nuevo con
    `continua_de_id`. Pregunta `falta_dato`: guardar `vinculo.pregunta_pendiente_id`.
    El message_id de la pregunta o la confirmación va en
    `telegram_mensajes.respuesta_message_id`: el procesador lo usa para saber a qué
    pregunta le responden (reply) en U3.
    """
    from app.modules.telegram import anotador  # tarde: el anotador importa este módulo

    anotador.atender_mensaje_de_gasto(db, cliente, entrante, lectura, uso)


def atender_respuesta_escrita(
    db: Session,
    cliente: Any,
    entrante: MensajeEntrante,
    mensaje_id: uuid.UUID,
    n_pregunta: int,
    opcion: Opcion,
) -> None:
    """U3: el conductor contestó por escrito (o con
    una nota de voz corta) la pregunta `n_pregunta` del mensaje `mensaje_id`, y
    `interpretar_respuesta_escrita` la tradujo a `opcion`. Va por el MISMO camino que el
    botón `pq:` (A5): FOR UPDATE del mensaje, exigir resultado='pregunta' y el mismo
    n_pregunta (si no, `textos.ya_quedo_resuelto()`), `registrar_respuesta` y volver a
    decidir con la lectura guardada. Este mensaje (`entrante`) no se lee con Claude."""
    from app.modules.telegram import anotador

    anotador.atender_respuesta_escrita(db, cliente, entrante, mensaje_id, n_pregunta, opcion)


def atender_correccion(db: Session, cliente: Any, entrante: MensajeEntrante) -> None:
    """/deshacer (U6): las últimas 3 anotaciones del
    conductor en sus viajes en curso, un botón por cada una (Deshacer en dos toques), o
    `textos.sin_anotaciones_para_quitar()`."""
    from app.modules.telegram import anotador

    anotador.atender_correccion(db, cliente, entrante)


def atender_callback(db: Session, cliente: Any, callback: CallbackEntrante) -> RespuestaCallback:
    """Los botones de plata: 'dz' y 'dz2'
    (Deshacer en dos toques, A6), 'pq' (respuesta a una pregunta, A5) y los que agregue
    (anotar en un viaje desde el reenvío del dueño, gastos sin anotar…). 'dv'
    (Desvincular) lo atiende el procesador. Devuelve lo que se le contesta al toque; el
    procesador SIEMPRE llama answerCallbackQuery, también si esto lanza."""
    from app.modules.telegram import anotador

    return anotador.atender_callback(db, cliente, callback)


def atender_cambio_de_valor(
    db: Session, cliente: Any, entrante: MensajeEntrante, vinculo: TelegramVinculo
) -> bool:
    """U6: un valor nuevo («eran 32 mil») como reply a la confirmación de un gasto
    anotado pregunta «¿Cambio X por Y?», sin Claude. False si el mensaje no es eso."""
    from app.modules.telegram import anotador

    return anotador.atender_cambio_de_valor(db, cliente, entrante, vinculo)


# ================================================================== tomar (A11)
def _tomar(db: Session, bot_id: int, update_id: int, ahora: datetime) -> bool:
    """El UPDATE atómico que da el turno: solo un hilo (de cualquier instancia) lo gana.
    Retoma también un 'procesando' de más de 10 minutos: el proceso que lo tenía murió.

    Un 'error' solo se toma cuando cumplió su espera (2 minutos por intento, la misma
    regla del barrido): una copia vieja del update que todavía estaba en la fila no puede
    gastar otro intento enseguida, con el servicio todavía caído."""
    actual = db.execute(
        select(TelegramUpdate.estado, TelegramUpdate.intentos, TelegramUpdate.tomado_en).where(
            TelegramUpdate.bot_id == bot_id, TelegramUpdate.update_id == update_id
        )
    ).first()
    if actual is None:
        db.commit()
        return False
    if actual.estado == UPDATE_ERROR and actual.tomado_en is not None:
        espera = timedelta(minutes=MINUTOS_ESPERA_POR_INTENTO * max(actual.intentos, 1))
        if _utc(actual.tomado_en) + espera > ahora:
            db.commit()
            return False
    vencido = ahora - timedelta(minutes=MINUTOS_PROCESANDO_VENCIDO)
    resultado = db.execute(
        update(TelegramUpdate)
        .where(
            TelegramUpdate.bot_id == bot_id,
            TelegramUpdate.update_id == update_id,
            # Lo leído arriba: si otro hilo lo tomó entre tanto, este no gana.
            TelegramUpdate.intentos == actual.intentos,
            TelegramUpdate.intentos < MAX_INTENTOS_UPDATE,
            or_(
                TelegramUpdate.estado.in_((UPDATE_PENDIENTE, UPDATE_ERROR)),
                and_(
                    TelegramUpdate.estado == UPDATE_PROCESANDO,
                    TelegramUpdate.tomado_en < vencido,
                ),
            ),
        )
        .values(
            estado=UPDATE_PROCESANDO,
            intentos=TelegramUpdate.intentos + 1,
            tomado_en=ahora,
            error=None,
        )
        .execution_options(synchronize_session=False)
    )
    db.commit()
    return resultado.rowcount == 1


# Los mensajes de un mismo Telegram se atienden de a uno en este proceso: «almuerzo» y
# «15 mil» mandados seguidos se leían en paralelo, el segundo no veía la pregunta del
# primero y quedaban dos preguntas abiertas (y la continuación perdida). Con el turno,
# el segundo espera a que el primero deje su pregunta y se lee junto con ella.
_turnos: dict[int, threading.Lock] = {}
_turnos_guarda = threading.Lock()
SEGUNDOS_ESPERA_TURNO = 120  # más que una lectura lenta; después sigue sin esperar


class _Turno:
    def __init__(self, candado: threading.Lock | None) -> None:
        self.candado = candado
        self.tomado = False

    def __enter__(self) -> "_Turno":
        if self.candado is not None:
            self.tomado = self.candado.acquire(timeout=SEGUNDOS_ESPERA_TURNO)
        return self

    def __exit__(self, *_: Any) -> None:
        if self.tomado and self.candado is not None:
            self.candado.release()


def _turno_del_remitente(fila: TelegramUpdate) -> _Turno:
    """El turno de quien mandó el mensaje (solo mensajes nuevos: los toques y los
    editados no leen nada y no tienen que esperar)."""
    if fila.tipo != UPDATE_TIPO_MENSAJE or fila.telegram_user_id is None:
        return _Turno(None)
    with _turnos_guarda:
        candado = _turnos.setdefault(fila.telegram_user_id, threading.Lock())
    return _Turno(candado)


def procesar_update(bot_id: int, update_id: int, ahora: datetime | None = None) -> str | None:
    """Atiende un update. Devuelve el estado en que quedó, o None si no le tocaba (otro
    hilo lo tiene, ya se procesó, ya gastó sus intentos o su error no cumplió la espera)."""
    db = abrir_sesion()
    cliente = None
    try:
        if not _tomar(db, bot_id, update_id, ahora or _ahora()):
            return None
        fila = db.get(TelegramUpdate, (bot_id, update_id))
        if fila is None:  # pragma: no cover - se acaba de tomar
            return None
        turno = _turno_del_remitente(fila)
        db.commit()  # nada de transacción abierta mientras espera su turno
        try:
            with turno:
                cliente = nuevo_cliente()
                estado = _despachar(db, cliente, fila)
        except FallaPasajera as exc:
            db.rollback()
            return _fallo(db, cliente, bot_id, update_id, exc.motivo)
        except TelegramError as exc:
            db.rollback()
            if exc.de_configuracion:
                # El token no sirve (lo rotaron en BotFather y aquí sigue el viejo): no es
                # culpa del update. No gasta intento, para que el barrido lo retome cuando
                # el token esté bien (durante HORAS_REINTENTO_CONFIGURACION).
                return _fallo(
                    db, cliente, bot_id, update_id, f"telegram_{exc.codigo}", gasta_intento=False,
                    avisar=False,
                )
            if exc.transitorio:
                return _fallo(db, cliente, bot_id, update_id, f"telegram_{exc.codigo or 'red'}")
            # Un 4xx de Telegram (el conductor bloqueó el bot, un chat que ya no existe):
            # reintentar no lo arregla y tampoco hay cómo avisarle. Pero un 4xx al BAJAR su
            # foto o su nota (getFile: «wrong file_id», archivo que ya no está) no dice nada
            # del chat: se le pide que la mande otra vez, en vez de perderla callado.
            del_archivo = exc.metodo in ("getFile", "descarga")
            return _fallo(
                db, cliente, bot_id, update_id, f"telegram_{exc.codigo}", definitivo=True,
                avisar=del_archivo,
            )
        except Exception as exc:  # noqa: BLE001 - se registra y se reintenta
            db.rollback()
            logger.exception("Telegram: error procesando el update %s", update_id)
            return _fallo(db, cliente, bot_id, update_id, type(exc).__name__)
        fila = db.get(TelegramUpdate, (bot_id, update_id))
        fila.estado = estado
        if estado != UPDATE_IGNORADO and fila.error != MARCA_DESCONOCIDO:
            fila.error = None
        db.commit()
        return estado
    finally:
        if cliente is not None:
            _cerrar_cliente(cliente)
        db.close()


def _texto_del_payload(payload: dict | None) -> str:
    mensaje = (payload or {}).get("message") or {}
    return str(mensaje.get("text") or mensaje.get("caption") or "")


def _fallo(
    db: Session,
    cliente: Any,
    bot_id: int,
    update_id: int,
    motivo: str,
    *,
    definitivo: bool = False,
    avisar: bool = True,
    gasta_intento: bool = True,
) -> str:
    """El update queda en 'error'. Al primer intento se le dice al conductor que se está
    demorando (el barrido reintenta solo); al último (A11), que lo mande otra vez. Si el
    update ya tuvo respuesta, no se le dice nada: no se le contradice lo que ya leyó.

    `gasta_intento=False` (token que no sirve): el intento se devuelve mientras el update
    sea de las últimas HORAS_REINTENTO_CONFIGURACION; después cuenta como cualquier otro."""
    fila = db.get(TelegramUpdate, (bot_id, update_id))
    if fila is None:  # pragma: no cover
        return UPDATE_ERROR
    fila.estado = UPDATE_ERROR
    fila.error = _motivo_limpio(motivo)
    if definitivo:
        # Así el barrido no lo vuelve a tomar: el WHERE exige intentos < 3.
        fila.intentos = max(fila.intentos, MAX_INTENTOS_UPDATE)
    elif not gasta_intento:
        recibido = _utc(fila.recibido_en) or _ahora()
        if recibido >= _ahora() - timedelta(hours=HORAS_REINTENTO_CONFIGURACION):
            fila.intentos = max(fila.intentos - 1, 0)
    db.commit()
    ultimo = fila.intentos >= MAX_INTENTOS_UPDATE
    if (
        avisar
        and cliente is not None
        and fila.tipo == UPDATE_TIPO_MENSAJE
        and "message" in (fila.payload or {})
        and fila.chat_id is not None
        and not fila.respondido
    ):
        texto = (
            textos.no_pude_leer(_texto_del_payload(fila.payload))
            if ultimo
            else (textos.demorando() if fila.intentos == 1 else None)
        )
        if texto:
            try:
                cliente.enviar(fila.chat_id, texto)
                if ultimo:
                    fila.respondido = True
                    db.commit()
            except Exception as exc:  # noqa: BLE001 - el aviso del fallo no puede fallar
                logger.warning("Telegram: no salió el aviso de fallo (%s)", type(exc).__name__)
    return UPDATE_ERROR


# ================================================================== despacho
def _despachar(db: Session, cliente: Any, fila: TelegramUpdate) -> str:
    payload = fila.payload or {}
    if isinstance(payload.get("callback_query"), dict):
        return _atender_callback_query(db, cliente, fila, payload["callback_query"])
    if isinstance(payload.get("edited_message"), dict):
        return _atender_editado(db, cliente, fila, payload["edited_message"])
    mensaje = payload.get("message")
    if not isinstance(mensaje, dict):
        return UPDATE_IGNORADO  # tipos que no se pidieron
    chat = mensaje.get("chat") or {}
    remitente = mensaje.get("from") or {}
    # Solo chats privados (§4.4): en un grupo cualquiera leería los gastos de otro.
    if chat.get("type") != "private" or remitente.get("is_bot") or not _entero(remitente.get("id")):
        return UPDATE_IGNORADO
    telegram_user_id = remitente["id"]
    texto = str(mensaje.get("text") or "")
    origen = Origen(fila.bot_id, fila.update_id, chat["id"], mensaje.get("message_id"))

    conductor = _vinculo_conductor(db, telegram_user_id)
    comando, argumento = _comando(texto)
    if comando == "start" and argumento:
        desconocido = (
            conductor is None and not _vinculos_dueno(db, telegram_user_id)
            and not _vinculos_invitado(db, telegram_user_id)
        )
        return _canjear(db, cliente, origen, remitente, argumento, fila, desconocido=desconocido)
    if conductor is not None:
        # Pegó su enlace (o solo el código) en el chat: es un canje, no un gasto que
        # tenga que leer Claude.
        codigo = codigo_en_texto(texto) if not comando else None
        if codigo and ("start=" in texto or texto.strip() == codigo):
            return _canjear(db, cliente, origen, remitente, codigo, fila)
        return _atender_conductor(db, cliente, fila, mensaje, conductor, comando)

    duenos = _vinculos_dueno(db, telegram_user_id)
    if duenos:
        return _atender_dueno(db, cliente, origen, duenos, comando)

    invitado = _vinculos_invitado(db, telegram_user_id)
    if invitado:
        # Pegó otro enlace de invitado (de otra empresa, por ejemplo): es un canje.
        codigo = codigo_en_texto(texto) if not comando else None
        if codigo and ("start=" in texto or texto.strip() == codigo):
            return _canjear(db, cliente, origen, remitente, codigo, fila)
        return _atender_invitado(db, cliente, origen, invitado)

    # Desconocido: si pegó el enlace o el código en vez de tocar INICIAR (U2), se canjea.
    codigo = codigo_en_texto(texto) if not comando else None
    if codigo:
        return _canjear(db, cliente, origen, remitente, codigo, fila, desconocido=True)
    return _atender_desconocido(db, cliente, fila, origen)


def _comando(texto: str) -> tuple[str | None, str]:
    """('/start abc' -> ('start', 'abc')). Acepta '/ayuda@MiBot'."""
    limpio = texto.strip()
    if not limpio.startswith("/"):
        return None, ""
    cabeza, _, resto = limpio[1:].partition(" ")
    return cabeza.split("@", 1)[0].casefold(), resto.strip()


def _vinculo_conductor(db: Session, telegram_user_id: int) -> TelegramVinculo | None:
    return db.scalars(
        select(TelegramVinculo).where(
            TelegramVinculo.tipo == VINCULO_CONDUCTOR,
            TelegramVinculo.telegram_user_id == telegram_user_id,
            TelegramVinculo.deleted_at.is_(None),
            TelegramVinculo.estado == VINCULO_ACTIVO,
        )
    ).first()


def _vinculos_dueno(db: Session, telegram_user_id: int) -> list[TelegramVinculo]:
    return list(
        db.scalars(
            select(TelegramVinculo).where(
                TelegramVinculo.tipo == VINCULO_USUARIO,
                TelegramVinculo.telegram_user_id == telegram_user_id,
                TelegramVinculo.deleted_at.is_(None),
                TelegramVinculo.estado.in_((VINCULO_ACTIVO, VINCULO_PENDIENTE)),
            )
        ).all()
    )


def _vinculos_invitado(db: Session, telegram_user_id: int) -> list[TelegramVinculo]:
    return list(
        db.scalars(
            select(TelegramVinculo).where(
                TelegramVinculo.tipo == VINCULO_INVITADO,
                TelegramVinculo.telegram_user_id == telegram_user_id,
                TelegramVinculo.deleted_at.is_(None),
                TelegramVinculo.estado == VINCULO_ACTIVO,
            )
        ).all()
    )


def _atender_invitado(
    db: Session, cliente: Any, origen: Origen, vinculos: list[TelegramVinculo]
) -> str:
    """El chat del invitado es solo para avisos: no se lee ni se anota nada de lo que
    escriba (no tiene usuario de Lactis ni es conductor)."""
    empresas = sorted({_nombre_empresa(db, v.empresa_id) for v in vinculos})
    contestar(db, cliente, origen, textos.invitado_escribe(" y ".join(empresas)))
    return UPDATE_PROCESADO


# ------------------------------------------------------------------- vincular
def _canjear(
    db: Session, cliente: Any, origen: Origen, remitente: dict, codigo: str,
    fila: TelegramUpdate | None = None, *, desconocido: bool = False,
) -> str:
    """/start <código> (1.3) o el código pegado: se canjea, commit, y DESPUÉS se contesta
    (con el teclado fijo si es conductor, U8) y salen los avisos (A7, A8).

    `desconocido`: quien escribe no está vinculado. Un código bueno siempre se
    canjea, pero el «ese enlace no sirve» cuenta para el tope de U2 (3 respuestas en
    24 h): «/start basura» sin parar ya no saca una respuesta por cada intento."""
    callar = (
        desconocido and fila is not None
        and _respuestas_a_desconocido(db, fila) >= MAX_RESPUESTAS_DESCONOCIDO
    )
    nombre = " ".join(
        p for p in (remitente.get("first_name"), remitente.get("last_name")) if p
    )
    resultado = canjear_codigo(
        db, codigo,
        telegram_user_id=remitente["id"], chat_id=origen.chat_id,
        telegram_usuario=remitente.get("username"), telegram_nombre=nombre or None,
    )
    if desconocido and fila is not None and resultado.resultado == CANJE_INVALIDO:
        if callar:
            db.commit()
            return UPDATE_IGNORADO
        fila.error = MARCA_DESCONOCIDO
    db.commit()
    # Los avisos a los dueños van ANTES de la respuesta: si la respuesta falla, el update
    # se reintenta y ese reintento ya no canjea (el código quedó usado), así que los
    # avisos que no hubieran salido no salían nunca.
    # Los que no salieron en un intento anterior de ESTE update (quedaron en su payload).
    payload = dict(fila.payload or {}) if fila is not None else {}
    pendientes = [AvisoTelegram(**a) for a in payload.pop(CLAVE_AVISOS_CANJE, None) or ()]
    fallidos = mandar_avisos_canje(cliente, [*pendientes, *resultado.avisos])
    if fila is not None and (fallidos or pendientes):
        if fallidos:
            payload[CLAVE_AVISOS_CANJE] = [asdict(a) for a in fallidos]
        fila.payload = payload
        db.commit()
    teclado = _teclado_conductor() if resultado.teclado_fijo else None
    contestar(db, cliente, origen, resultado.respuesta, teclado=teclado)
    if resultado.resultado == CANJE_CONDUCTOR:
        logger.info("Telegram: conductor vinculado (vínculo %s)", resultado.vinculo_id)
    return UPDATE_PROCESADO


def _atender_desconocido(db: Session, cliente: Any, fila: TelegramUpdate, origen: Origen) -> str:
    """U2: se le contesta hasta 3 veces en 24 h; después se calla, para que el bot no sirva
    de altavoz a quien le escriba sin parar."""
    if _respuestas_a_desconocido(db, fila) >= MAX_RESPUESTAS_DESCONOCIDO:
        return UPDATE_IGNORADO
    fila.error = MARCA_DESCONOCIDO
    baja = _baja_reciente(db, fila.telegram_user_id)
    if baja is not None:
        # Fue conductor y lo desvincularon: no es que «todavía no» esté vinculado.
        contestar(db, cliente, origen, textos.desvinculado_escribe(_nombre_empresa(db, baja.empresa_id)))
    else:
        contestar(db, cliente, origen, textos.desconocido())
    return UPDATE_PROCESADO


def _respuestas_a_desconocido(db: Session, fila: TelegramUpdate) -> int:
    """Cuántas veces se le contestó como desconocido en las últimas 24 h (sin este update)."""
    desde = (_utc(fila.recibido_en) or _ahora()) - timedelta(hours=HORAS_DESCONOCIDO)
    return db.scalar(
        select(func.count())
        .select_from(TelegramUpdate)
        .where(
            TelegramUpdate.telegram_user_id == fila.telegram_user_id,
            TelegramUpdate.respondido.is_(True),
            # Solo lo que se le contestó como desconocido: lo que se le contestó cuando
            # era conductor no cuenta.
            TelegramUpdate.error == MARCA_DESCONOCIDO,
            TelegramUpdate.recibido_en >= desde,
            or_(TelegramUpdate.bot_id != fila.bot_id, TelegramUpdate.update_id != fila.update_id),
        )
    ) or 0


def _baja_reciente(db: Session, telegram_user_id: int | None) -> TelegramVinculo | None:
    """El último vínculo de conductor de ese Telegram dado de baja en los últimos
    DIAS_BAJA_RECIENTE días, si lo hay."""
    if telegram_user_id is None:
        return None
    return db.scalars(
        select(TelegramVinculo)
        .where(
            TelegramVinculo.tipo == VINCULO_CONDUCTOR,
            TelegramVinculo.telegram_user_id == telegram_user_id,
            TelegramVinculo.deleted_at.is_not(None),
            TelegramVinculo.deleted_at >= _ahora() - timedelta(days=DIAS_BAJA_RECIENTE),
        )
        .order_by(TelegramVinculo.deleted_at.desc())
    ).first()


def _atender_dueno(
    db: Session, cliente: Any, origen: Origen, vinculos: list[TelegramVinculo], comando: str | None
) -> str:
    """El chat del dueño es para avisos (1.4). Un vínculo pendiente no recibe nada más
    que el recordatorio de confirmar (A8)."""
    if not any(v.estado == VINCULO_ACTIVO for v in vinculos):
        contestar(db, cliente, origen, textos.dueno_falta_confirmar())
    elif comando in ("start", "ayuda", "help"):
        contestar(db, cliente, origen, textos.ayuda_dueno())
    else:
        contestar(db, cliente, origen, textos.dueno_otra_cosa())
    return UPDATE_PROCESADO


def _atender_editado(db: Session, cliente: Any, fila: TelegramUpdate, mensaje: dict) -> str:
    """A14: los mensajes editados no se toman, y se le dice al conductor qué hacer."""
    chat = mensaje.get("chat") or {}
    remitente = mensaje.get("from") or {}
    if chat.get("type") != "private" or not _entero(remitente.get("id")):
        return UPDATE_IGNORADO
    if mensaje.get("location") is not None or mensaje.get("live_period") is not None:
        # La ubicación en vivo llega como un editado cada pocos segundos: no es un gasto
        # ni algo que corregir, y contestar cada una llenaba el chat.
        return UPDATE_IGNORADO
    vinculo = _vinculo_conductor(db, remitente["id"])
    if vinculo is None:
        return UPDATE_IGNORADO
    origen = Origen(fila.bot_id, fila.update_id, chat["id"], mensaje.get("message_id"))
    anotado = mensaje.get("message_id") is not None and db.scalar(
        select(TelegramMensaje.id).where(
            TelegramMensaje.vinculo_id == vinculo.id,
            TelegramMensaje.chat_id == chat["id"],
            TelegramMensaje.telegram_message_id == mensaje["message_id"],
            TelegramMensaje.resultado == RESULTADO_ANOTADO,
        ).limit(1)
    ) is not None
    contestar(db, cliente, origen, textos.mensaje_editado(anotado), responder=True)
    return UPDATE_PROCESADO


# ------------------------------------------------------------------ conductor
def _entrante(fila: TelegramUpdate, mensaje: dict, vinculo: TelegramVinculo) -> MensajeEntrante:
    momento = datetime.fromtimestamp(int(mensaje.get("date") or 0), tz=timezone.utc)
    if not mensaje.get("date"):  # pragma: no cover - Telegram siempre manda date
        momento = _utc(fila.recibido_en) or _ahora()
    texto = str(mensaje.get("text") or mensaje.get("caption") or "")[:MAX_TEXTO_FUENTE]
    respuesta = mensaje.get("reply_to_message") or {}
    clase = None
    if mensaje.get("text"):
        clase = CLASE_TEXTO
    elif mensaje.get("photo"):
        clase = CLASE_FOTO
    elif mensaje.get("document"):
        clase = CLASE_DOCUMENTO
    elif mensaje.get("voice") or mensaje.get("audio"):
        clase = CLASE_VOZ
    return MensajeEntrante(
        bot_id=fila.bot_id,
        update_id=fila.update_id,
        vinculo_id=vinculo.id,
        empresa_id=vinculo.empresa_id,
        chat_id=(mensaje.get("chat") or {})["id"],
        telegram_user_id=(mensaje.get("from") or {})["id"],
        telegram_message_id=int(mensaje.get("message_id") or 0),
        momento=momento,
        fecha_mensaje=textos.a_colombia(momento).date(),
        clase=clase,
        texto=texto,
        media_group_id=mensaje.get("media_group_id"),
        reenviado=bool(mensaje.get("forward_origin") or mensaje.get("forward_date")),
        responde_a=_entero(respuesta.get("message_id")),
    )


def _atender_conductor(
    db: Session,
    cliente: Any,
    fila: TelegramUpdate,
    mensaje: dict,
    vinculo: TelegramVinculo,
    comando: str | None,
) -> str:
    """§1.6 hasta la lectura de Claude; desde ahí sigue el anotador."""
    entrante = _entrante(fila, mensaje, vinculo)
    vinculo.ultimo_mensaje_en = _ahora()
    db.commit()

    # Lo que se contesta en código, sin Claude (U8): comandos y el teclado fijo. Las
    # consultas no mueven plata: se contestan aunque el bot esté apagado para la empresa.
    if comando in ("start", "ayuda", "help"):
        contestar(db, cliente, entrante, textos.ayuda_conductor(), teclado=_teclado_conductor())
        return UPDATE_PROCESADO
    consulta = textos.comando_de_teclado(entrante.texto) if entrante.clase == CLASE_TEXTO else None
    if consulta == textos.COMANDO_VIATICOS:
        contestar(db, cliente, entrante, texto_saldo(db, vinculo))
        return UPDATE_PROCESADO
    if consulta == textos.COMANDO_HOY:
        contestar(db, cliente, entrante, texto_lo_de_hoy(db, vinculo, entrante.fecha_mensaje))
        return UPDATE_PROCESADO
    if not settings.telegram_empresa_habilitada(vinculo.empresa_id) and entrante.clase is not None:
        # El bot está apagado para la empresa: antes no se le contestaba nada y el gasto
        # se perdía en silencio. Se le dice que guarde el recibo y el dueño se entera
        # (una vez al día).
        return _no_puedo_anotar(
            db, cliente, entrante, MOTIVO_BOT_APAGADO, textos.aviso_dueno_bot_apagado()
        )
    if comando == "deshacer":
        atender_correccion(db, cliente, entrante)
        return UPDATE_PROCESADO
    if comando:  # cualquier otro comando: la ayuda
        contestar(db, cliente, entrante, textos.ayuda_conductor(), teclado=_teclado_conductor())
        return UPDATE_PROCESADO
    if entrante.clase is None:  # sticker, video, ubicación, contacto…
        contestar(db, cliente, entrante, textos.tipo_no_soportado(), responder=True)
        return UPDATE_PROCESADO

    if _excede_rafaga(db, fila):
        return _rafaga(db, cliente, fila, entrante)
    if suscripcion_bloqueada(db, vinculo.empresa_id):
        return _no_puedo_anotar(
            db, cliente, entrante, MOTIVO_SUSCRIPCION, textos.aviso_dueno_suscripcion()
        )

    archivo = _archivo_del_mensaje(mensaje)
    if archivo is not None:
        entrante.archivo_file_id = archivo.get("file_id")
        entrante.archivo_unique_id = archivo.get("file_unique_id")
        repetida = _foto_repetida(db, entrante)
        if repetida is not None:
            contestar(db, cliente, entrante, repetida, responder=True)
            return UPDATE_PROCESADO

    # U6: un valor nuevo como reply a una confirmación; va antes que U3 porque ese reply
    # no contesta ninguna pregunta abierta, corrige lo ya anotado.
    if entrante.clase == CLASE_TEXTO and atender_cambio_de_valor(db, cliente, entrante, vinculo):
        return UPDATE_PROCESADO

    # U3: una respuesta corta escrita a la pregunta abierta, sin Claude.
    if entrante.clase == CLASE_TEXTO and _respuesta_escrita(db, cliente, entrante, vinculo):
        return UPDATE_PROCESADO

    if not settings.ia_configurada:
        return _no_puedo_anotar(db, cliente, entrante, MOTIVO_SIN_IA, textos.aviso_dueno_sin_ia())

    _escribiendo(cliente, entrante.chat_id)
    if entrante.clase == CLASE_VOZ:
        fin = _preparar_voz(db, cliente, entrante, mensaje)
        if fin is not None:
            return fin
        if (
            (entrante.segundos_voz or 0) <= MAX_SEGUNDOS_VOZ_RESPUESTA
            and _respuesta_escrita(db, cliente, entrante, vinculo, entrante.transcripcion)
        ):
            return UPDATE_PROCESADO
    elif entrante.clase in (CLASE_FOTO, CLASE_DOCUMENTO):
        fin = _preparar_archivo(db, cliente, entrante, mensaje)
        if fin is not None:
            return fin

    anterior = _anterior_falta_dato(db, vinculo, _ahora())
    contenido = _contenido_para_claude(cliente, entrante, anterior)
    return _leer_y_anotar(db, cliente, fila, entrante, contenido)


def _escribiendo(cliente: Any, chat_id: int) -> None:
    accion = getattr(cliente, "accion_escribiendo", None)
    if callable(accion):
        try:
            accion(chat_id)
        except Exception:  # noqa: BLE001 - es de mejor esfuerzo
            pass


def _enviado_en(payload: dict | None) -> int | None:
    """La hora (epoch) en que el conductor mandó el mensaje, según Telegram."""
    fecha = ((payload or {}).get("message") or {}).get("date")
    return fecha if isinstance(fecha, int) and not isinstance(fecha, bool) else None


def _excede_rafaga(db: Session, fila: TelegramUpdate) -> bool:
    """Más de 20 mensajes del mismo Telegram en los 10 minutos que terminan en este.

    Cuentan los que LLEGARON en esos 10 minutos y además se MANDARON en esos 10 minutos:
    después de una caída del servidor Telegram entrega de golpe lo que el conductor mandó
    espaciado durante una hora, y eso no es una ráfaga (antes se ignoraban sus gastos)."""
    hasta = _utc(fila.recibido_en) or _ahora()
    ventana = timedelta(minutes=RAFAGA_MINUTOS)
    payloads = db.scalars(
        select(TelegramUpdate.payload).where(
            TelegramUpdate.telegram_user_id == fila.telegram_user_id,
            TelegramUpdate.tipo == UPDATE_TIPO_MENSAJE,
            TelegramUpdate.recibido_en >= hasta - ventana,
            TelegramUpdate.recibido_en <= hasta,
        )
    ).all()
    propio = _enviado_en(fila.payload)
    if propio is None:
        return len(payloads) > RAFAGA_MAX_MENSAJES
    segundos = ventana.total_seconds()
    cuantos = 0
    for p in payloads:
        enviado = _enviado_en(p)
        if enviado is None or propio - segundos <= enviado <= propio + segundos:
            cuantos += 1
    return cuantos > RAFAGA_MAX_MENSAJES


def _rafaga(db: Session, cliente: Any, fila: TelegramUpdate, entrante: MensajeEntrante) -> str:
    """Los mensajes de más no se leen (quedan 'ignorado' con la marca «rafaga») y se le
    dice UNA vez por ráfaga que los repita."""
    hasta = _utc(fila.recibido_en) or _ahora()
    ya_avisado = db.scalar(
        select(func.count())
        .select_from(TelegramUpdate)
        .where(
            TelegramUpdate.telegram_user_id == fila.telegram_user_id,
            TelegramUpdate.error == ERROR_RAFAGA,
            TelegramUpdate.respondido.is_(True),
            TelegramUpdate.recibido_en >= hasta - timedelta(minutes=RAFAGA_MINUTOS),
        )
    ) or 0
    fila.error = ERROR_RAFAGA
    db.commit()
    if not ya_avisado:
        contestar(db, cliente, entrante, textos.muchos_mensajes())
    return UPDATE_IGNORADO


def _archivo_del_mensaje(mensaje: dict) -> dict | None:
    """El archivo que hay que bajar: la foto más grande, el documento o el audio."""
    if mensaje.get("photo"):
        fotos = [f for f in mensaje["photo"] if isinstance(f, dict)]
        if not fotos:
            return None
        return max(
            fotos,
            key=lambda f: (f.get("file_size") or 0, (f.get("width") or 0) * (f.get("height") or 0)),
        )
    for clave in ("document", "voice", "audio"):
        if isinstance(mensaje.get(clave), dict):
            return mensaje[clave]
    return None


def _foto_repetida(db: Session, entrante: MensajeEntrante) -> str | None:
    """§1.6 paso 7: la misma foto (mismo file_unique_id) ya quedó anotada en la empresa.
    No se llama a Claude: se le dice cuándo y qué se anotó con ella."""
    if entrante.clase not in (CLASE_FOTO, CLASE_DOCUMENTO) or not entrante.archivo_unique_id:
        return None
    from app.modules.transporte.models import VehiculoGasto

    anterior = db.scalars(
        select(TelegramMensaje)
        .where(
            TelegramMensaje.empresa_id == entrante.empresa_id,
            TelegramMensaje.archivo_unique_id == entrante.archivo_unique_id,
            TelegramMensaje.resultado == RESULTADO_ANOTADO,
        )
        .order_by(TelegramMensaje.created_at.desc())
    ).first()
    if anterior is None:
        return None
    gastos = db.scalars(
        select(VehiculoGasto)
        .where(
            VehiculoGasto.telegram_mensaje_id == anterior.id,
            VehiculoGasto.deleted_at.is_(None),
        )
        .order_by(VehiculoGasto.created_at)
    ).all()
    if not gastos:
        return None
    fecha = textos.a_colombia(anterior.created_at).date()
    return textos.foto_repetida(
        fecha, entrante.fecha_mensaje, [(g.concepto or "gasto", g.valor) for g in gastos]
    )


# ----------------------------------------------------------------- U3
def _pregunta_abierta(
    db: Session, vinculo: TelegramVinculo, responde_a: int | None, ahora: datetime
) -> TelegramMensaje | None:
    """La pregunta abierta del conductor: la que respondió con reply, o la más reciente.
    Una `falta_dato` vale 6 h (U3); las demás, 24 h (U7). La hora de la pregunta es la
    última modificación del mensaje (cada pregunta nueva lo modifica).

    Si respondió (reply) a OTRO mensaje del bot, no contesta ninguna pregunta: un «listo»
    como reply a la confirmación de un peaje no puede decir «sí» a «¿Lo anoto otra vez?»
    de un almuerzo."""
    candidatos = db.scalars(
        select(TelegramMensaje)
        .where(
            TelegramMensaje.vinculo_id == vinculo.id,
            TelegramMensaje.resultado == RESULTADO_PREGUNTA,
            TelegramMensaje.deleted_at.is_(None),
            TelegramMensaje.updated_at >= ahora - timedelta(hours=HORAS_PREGUNTA_ABIERTA),
        )
        .order_by(TelegramMensaje.updated_at.desc())
    ).all()
    vigentes = []
    for mensaje in candidatos:
        pregunta = mensaje.pregunta or {}
        if not pregunta:
            continue
        limite = HORAS_FALTA_DATO if pregunta.get("clase") == PREGUNTA_FALTA_DATO else HORAS_PREGUNTA_ABIERTA
        if (_utc(mensaje.updated_at) or ahora) >= ahora - timedelta(hours=limite):
            vigentes.append(mensaje)
    if responde_a is not None:
        return next((m for m in vigentes if m.respuesta_message_id == responde_a), None)
    return vigentes[0] if vigentes else None


def _ultimo_mensaje_del_bot(db: Session, vinculo: TelegramVinculo, ahora: datetime) -> int | None:
    """El message_id más alto que el bot le mandó al conductor (confirmaciones, preguntas,
    respuestas) en las últimas 24 h, según las bandejas de sus mensajes. En un chat
    privado los message_id crecen: el más alto es el último."""
    bandejas = db.scalars(
        select(TelegramMensaje.avisos).where(
            TelegramMensaje.vinculo_id == vinculo.id,
            TelegramMensaje.updated_at >= ahora - timedelta(hours=HORAS_PREGUNTA_ABIERTA),
        )
    ).all()
    ids = [
        e.get("message_id")
        for bandeja in bandejas
        for e in (bandeja or [])
        if isinstance(e, dict) and e.get("rol") == "conductor" and isinstance(e.get("message_id"), int)
    ]
    # Lo que se le contestó fuera de las bandejas (el saldo, «lo de hoy», la ayuda): un
    # «ok» después de eso es un acuse de recibo, no un «sí» a la pregunta de antes.
    if vinculo.telegram_user_id is not None:
        payloads = db.scalars(
            select(TelegramUpdate.payload).where(
                TelegramUpdate.telegram_user_id == vinculo.telegram_user_id,
                TelegramUpdate.respondido.is_(True),
                TelegramUpdate.recibido_en >= ahora - timedelta(hours=HORAS_PREGUNTA_ABIERTA),
            )
        ).all()
        ids += [
            p[CLAVE_RESPUESTA_ID] for p in payloads
            if isinstance(p, dict) and isinstance(p.get(CLAVE_RESPUESTA_ID), int)
        ]
    return max(ids) if ids else None


def _respuesta_escrita(
    db: Session,
    cliente: Any,
    entrante: MensajeEntrante,
    vinculo: TelegramVinculo,
    texto: str | None = None,
) -> bool:
    """U3. True si el mensaje se atendió como respuesta a la pregunta abierta (o se le
    pidió que toque un botón); False si hay que leerlo como un mensaje nuevo.

    Un texto que trae una cifra y le llega a una pregunta que NO es de valor se lee como
    un gasto nuevo: «peaje 12500» mientras está abierta «¿Me lo mandó dos veces?» es otro
    gasto, no una respuesta mal escrita."""
    texto = entrante.texto if texto is None else texto
    if not texto or len(texto.split()) > 4:
        return False
    abierta = _pregunta_abierta(db, vinculo, entrante.responde_a, _ahora())
    if abierta is None:
        return _si_o_no_a_los_guardados(db, cliente, entrante, vinculo, texto)
    try:
        pregunta = Pregunta.de_dict(abierta.pregunta)
    except (KeyError, TypeError, ValueError):
        return False
    if not pregunta.opciones and not pregunta.acepta_cifra:
        return False  # se contesta con un mensaje nuevo (continuación)
    es_reply = entrante.responde_a is not None and entrante.responde_a == abierta.respuesta_message_id
    # Sin reply, un «sí» / «listo» solo contesta si la pregunta es lo último que el bot le
    # mandó: si después le llegó otra confirmación, el «listo» puede ser por esa.
    ultimo = None if es_reply else _ultimo_mensaje_del_bot(db, vinculo, _ahora())
    acepta_si_no = es_reply or ultimo is None or (
        abierta.respuesta_message_id is not None and ultimo <= abierta.respuesta_message_id
    )
    opcion = interpretar_respuesta_escrita(
        pregunta, texto, es_reply=es_reply, acepta_si_no=acepta_si_no
    )
    if opcion is not None:
        atender_respuesta_escrita(db, cliente, entrante, abierta.id, pregunta.n, opcion)
        return True
    if not pregunta.opciones:
        return False
    # Un texto con una cifra que no contestó es un gasto nuevo («peaje 12500», «peaje 12»
    # mientras está abierta «¿ACPM $180.000?»): lo lee Claude. Solo la cifra pelada
    # («15») se queda aquí, porque es justo lo que la pregunta está aclarando.
    if montos_en_texto(texto) and (
        not pregunta.acepta_cifra or palabras_fuera_de_cifras(texto, pregunta)
    ):
        return False
    # Un gasto nuevo sin cifra («cena», «acpm») mientras hay un botón pendiente: lo lee
    # Claude. Contestarle «toque un botón» lo dejaba sin anotar y sin decírselo (U7). Si
    # le respondió a la pregunta misma, sí está intentando contestarla.
    if not es_reply and palabras_de_gasto_nuevo(texto, pregunta):
        return False
    # Como reply a la pregunta (no al mensaje del conductor): así ve cuáles botones tocar.
    db.commit()
    fila = db.get(TelegramUpdate, (entrante.bot_id, entrante.update_id))
    if fila is None or not fila.respondido:
        cliente.enviar(
            entrante.chat_id, textos.toque_un_boton(), responder_a=abierta.respuesta_message_id
        )
        marcar_respondido(db, entrante)
        db.commit()
    return True


# «¿Los anoto ahí?» (U7) solo se contesta con un sí o un no explícito; los acuses de
# PALABRAS_SI («ok», «listo», «dale», «eso») no cuentan.
SI_EXPLICITO = frozenset({"si", "sii", "sip"})
NO_EXPLICITO = frozenset({"no", "nop"})


def _si_o_no_a_los_guardados(
    db: Session, cliente: Any, entrante: MensajeEntrante, vinculo: TelegramVinculo, texto: str
) -> bool:
    """«sí» / «no» escrito cuando lo que está abierto es «¿Los anoto ahí?» de los gastos
    guardados (U7): no se lee con Claude como un gasto nuevo; se le pide que toque el
    botón (la pregunta lleva la suma exacta de lo que se anotaría). La respuesta va como
    reply a ESA pregunta, que es la que tiene los botones.

    Solo un sí o un no explícito: un «ok», «listo» o «dale» suele ser el acuse de la
    última confirmación (U3), no la respuesta. Y si el texto es reply a otro mensaje del
    bot, no es para esta pregunta."""
    from app.modules.telegram import barrido

    palabras = _palabras_de(texto)
    if not palabras or any(p not in SI_EXPLICITO | NO_EXPLICITO for p in palabras):
        return False
    if (SI_EXPLICITO & set(palabras)) and (NO_EXPLICITO & set(palabras)):
        return False
    aviso = barrido.pregunta_de_guardados(db, vinculo, _ahora())
    if aviso is None or aviso.message_id is None:
        return False  # sin el mensaje de la pregunta no hay a qué botones mandarlo
    if entrante.responde_a is not None and entrante.responde_a != aviso.message_id:
        return False
    pregunta_id = aviso.message_id
    db.commit()
    fila = db.get(TelegramUpdate, (entrante.bot_id, entrante.update_id))
    if fila is None or not fila.respondido:
        cliente.enviar(entrante.chat_id, textos.toque_un_boton(), responder_a=pregunta_id)
        marcar_respondido(db, entrante)
        db.commit()
    return True


def _anterior_falta_dato(
    db: Session, vinculo: TelegramVinculo, ahora: datetime
) -> TelegramMensaje | None:
    """§1.6 paso 8: el mensaje con una pregunta `falta_dato` abierta (≤6 h) que este
    podría completar."""
    if vinculo.pregunta_pendiente_id is None:
        return None
    anterior = db.get(TelegramMensaje, vinculo.pregunta_pendiente_id)
    if (
        anterior is None
        or anterior.vinculo_id != vinculo.id
        or anterior.resultado != RESULTADO_PREGUNTA
        or (anterior.pregunta or {}).get("clase") != PREGUNTA_FALTA_DATO
        or (_utc(anterior.updated_at) or ahora) < ahora - timedelta(hours=HORAS_FALTA_DATO)
    ):
        return None
    return anterior


# ------------------------------------------------------- preparar el contenido
def _preparar_voz(db: Session, cliente: Any, entrante: MensajeEntrante, mensaje: dict) -> str | None:
    """Baja y transcribe la nota de voz. Devuelve el estado final si el mensaje terminó
    aquí (muy larga, voz sin configurar, tope, no se entendió), o None para seguir."""
    audio_info = mensaje.get("voice") or mensaje.get("audio") or {}
    duracion = _entero(audio_info.get("duration"))
    tamano = _entero(audio_info.get("file_size")) or 0
    if (duracion or 0) > voz.MAX_SEGUNDOS_NOTA or tamano > voz.MAX_BYTES_AUDIO:
        contestar(db, cliente, entrante, textos.voz_muy_larga(), responder=True)
        return UPDATE_PROCESADO
    if not settings.voz_configurada:
        contestar(db, cliente, entrante, textos.voz_no_disponible(), responder=True)
        return UPDATE_PROCESADO
    try:
        ruta, _ = cliente.archivo(entrante.archivo_file_id)
        audio = cliente.descargar(ruta, voz.MAX_BYTES_AUDIO)
    except ArchivoMuyGrande:
        contestar(db, cliente, entrante, textos.voz_muy_larga(), responder=True)
        return UPDATE_PROCESADO
    cobrados = voz.segundos_a_cobrar(duracion, len(audio))
    dia_cobro = hoy_colombia()
    try:
        consumir(db, entrante.empresa_id, segundos=cobrados, dia=dia_cobro)
        db.commit()
    except TopeAlcanzado:
        db.rollback()
        return _no_puedo_anotar(db, cliente, entrante, MOTIVO_TOPE_VOZ, textos.aviso_dueno_tope_voz())
    try:
        transcripcion = voz.transcribir(
            audio, audio_info.get("mime_type"), nombre=audio_info.get("file_name"),
            duracion_declarada=duracion,
        )
    except voz.VozFallida as exc:
        if exc.transitoria:
            # La transcripción no se hizo (red, 5xx, 429): lo cobrado se devuelve, o el
            # reintento del update lo cobraba otra vez y el tope se gastaba en fallas.
            _devolver_voz(db, entrante.empresa_id, cobrados, dia_cobro)
            db.commit()
            raise FallaPasajera(exc.motivo) from None
        if exc.motivo == "voz_sin_llave":
            contestar(db, cliente, entrante, textos.voz_no_disponible(), responder=True)
            return UPDATE_PROCESADO
        logger.error("Telegram: la voz no se pudo transcribir (%s)", exc.motivo)
        registrar_mensaje(db, entrante, resultado=RESULTADO_ERROR, motivo=exc.motivo)
        db.commit()
        contestar(db, cliente, entrante, textos.error_del_sistema(), responder=True)
        return UPDATE_PROCESADO
    if transcripcion.segundos > cobrados:
        _sumar_voz_sin_tope(db, entrante.empresa_id, transcripcion.segundos - cobrados)
        db.commit()
    entrante.segundos_voz = transcripcion.segundos
    entrante.transcripcion = (transcripcion.texto or "").strip()[:MAX_TEXTO_FUENTE]
    if not entrante.transcripcion:
        contestar(db, cliente, entrante, textos.voz_no_entendida(), responder=True)
        return UPDATE_PROCESADO
    return None


def _imagen_lista(datos: bytes) -> tuple[bytes, str] | None:
    """Los bytes de una imagen reducida y su tipo, o None si no es una imagen que la IA
    pueda leer (HEIC que no se pudo convertir, archivo dañado, otro formato)."""
    from app.core.imagenes import detectar_tipo

    tipo = detectar_tipo(datos[:64])
    if not tipo or not tipo.startswith("image/"):
        return None
    try:
        reducida, tipo_final = _reducir_imagen(datos, tipo)
    except (BusinessError, AppException, OSError, ValueError):
        return None
    if tipo_final not in lectura_ia.TIPOS_IMAGEN:
        return None
    return reducida, tipo_final


def _bajar(cliente: Any, file_id: str, maximo: int) -> bytes | None:
    """getFile + descarga. None si pasa del máximo."""
    try:
        ruta, tamano = cliente.archivo(file_id)
        if tamano is not None and tamano > maximo:
            return None
        return cliente.descargar(ruta, maximo)
    except ArchivoMuyGrande:
        return None


def _preparar_archivo(
    db: Session, cliente: Any, entrante: MensajeEntrante, mensaje: dict
) -> str | None:
    """Foto o documento: se baja, se valida por sus bytes (no por lo que dice el nombre)
    y, si es imagen, se reduce. El PDF va tal cual si pasa A9 (≤2 MB, 1 a 3 páginas)."""
    info = _archivo_del_mensaje(mensaje) or {}
    maximo = MAX_BYTES_FOTO if entrante.clase == CLASE_FOTO else MAX_BYTES_DOCUMENTO
    if (_entero(info.get("file_size")) or 0) > maximo or not entrante.archivo_file_id:
        contestar(db, cliente, entrante, textos.archivo_no_soportado(), responder=True)
        return UPDATE_PROCESADO
    datos = _bajar(cliente, entrante.archivo_file_id, maximo)
    if datos is None:
        contestar(db, cliente, entrante, textos.archivo_no_soportado(), responder=True)
        return UPDATE_PROCESADO
    if datos.startswith(b"%PDF"):
        if entrante.clase != CLASE_DOCUMENTO or not lectura_ia.pdf_admitido(datos):
            contestar(db, cliente, entrante, textos.archivo_no_soportado(), responder=True)
            return UPDATE_PROCESADO
        entrante.archivo, entrante.archivo_tipo = datos, "application/pdf"
        return None
    imagen = _imagen_lista(datos)
    if imagen is None:
        contestar(db, cliente, entrante, textos.archivo_no_soportado(), responder=True)
        return UPDATE_PROCESADO
    entrante.archivo, entrante.archivo_tipo = imagen
    return None


def _contenido_para_claude(
    cliente: Any, entrante: MensajeEntrante, anterior: TelegramMensaje | None
) -> list[dict]:
    """Los bloques para `lectura.leer`. Si hay un falta_dato abierto, su mensaje va como
    <mensaje_anterior> y, si era una foto y el nuevo no trae una, la foto se vuelve a
    bajar por su file_id (§1.6 paso 8)."""
    imagen = pdf = None
    imagen_tipo = "image/jpeg"
    if entrante.archivo is not None:
        if entrante.archivo_tipo == "application/pdf":
            pdf = entrante.archivo
        else:
            imagen, imagen_tipo = entrante.archivo, entrante.archivo_tipo or "image/jpeg"
    texto_anterior = None
    if anterior is not None:
        entrante.anterior_id = anterior.id
        entrante.responde_a_anterior = (
            entrante.responde_a is not None
            and entrante.responde_a == anterior.respuesta_message_id
        )
        texto_anterior = textos.mensaje_original(
            anterior.clase, anterior.texto, anterior.transcripcion
        ) or None
        # Un flete a medias: lo que ya se sabe (botones, el precio escrito solo y lo de los
        # mensajes anteriores) va también, para que la respuesta lo complete sin perderlo.
        estado = estado_flete_para_leer(anterior.lectura, anterior.respuestas)
        if estado:
            texto_anterior = f"{texto_anterior}\n({estado})" if texto_anterior else estado
        if imagen is None and pdf is None and anterior.archivo_file_id:
            try:
                datos = _bajar(cliente, anterior.archivo_file_id, MAX_BYTES_DOCUMENTO)
            except TelegramError as exc:
                if exc.transitorio:
                    raise
                datos = None  # el archivo ya no está en Telegram: se sigue sin él
            if datos is not None:
                if datos.startswith(b"%PDF") and lectura_ia.pdf_admitido(datos):
                    pdf = datos
                else:
                    lista = _imagen_lista(datos)
                    if lista is not None:
                        imagen, imagen_tipo = lista
    return lectura_ia.armar_contenido(
        fecha_mensaje=entrante.momento,
        texto=entrante.texto or None,
        transcripcion=entrante.transcripcion if entrante.clase == CLASE_VOZ else None,
        anterior=texto_anterior,
        imagen=imagen,
        imagen_tipo=imagen_tipo,
        pdf=pdf,
        fecha_anterior=_utc(anterior.fecha_mensaje) if anterior is not None else None,
    )


def _leer_y_anotar(
    db: Session, cliente: Any, fila: TelegramUpdate, entrante: MensajeEntrante, contenido: list[dict]
) -> str:
    """La lectura de Claude, con la lectura sumada en ia_consumo ANTES de cada llamada
    (A9), y el reparto de sus errores (B3). Si todo sale bien, sigue el anotador."""
    intentos = fila.intentos

    def antes_de_cada_llamada() -> None:
        consumir(db, entrante.empresa_id, lecturas=1)
        db.commit()

    try:
        leida, uso = lectura_ia.leer(contenido, antes_de_cada_llamada=antes_de_cada_llamada)
    except TopeAlcanzado:
        db.rollback()
        return _no_puedo_anotar(
            db, cliente, entrante, MOTIVO_TOPE_IA, textos.aviso_dueno_tope_lecturas()
        )
    except lectura_ia.LecturaFallida as exc:
        db.rollback()
        if exc.motivo == "sin_ia":
            return _no_puedo_anotar(db, cliente, entrante, MOTIVO_SIN_IA, textos.aviso_dueno_sin_ia())
        # Una salida inválida o vacía puede salir bien la segunda vez; la tercera no.
        reintentable = exc.transitoria and not (
            exc.motivo in ("ia_salida_invalida", "ia_sin_texto") and intentos >= 2
        )
        if reintentable:
            raise FallaPasajera(exc.motivo) from None
        if exc.motivo.startswith("ia_config") or (
            exc.motivo.startswith("ia_4") and exc.motivo[3:].isdigit()
        ):
            registrar_mensaje(db, entrante, resultado=RESULTADO_ERROR, motivo=exc.motivo, uso=exc.uso)
            db.commit()
            contestar(db, cliente, entrante, textos.error_del_sistema(), responder=True)
            return UPDATE_PROCESADO
        registrar_mensaje(db, entrante, resultado=RESULTADO_NO_ANOTADO, motivo=exc.motivo, uso=exc.uso)
        db.commit()
        contestar(db, cliente, entrante, textos.no_pude_leer_bien(), responder=True)
        return UPDATE_PROCESADO
    atender_mensaje_de_gasto(db, cliente, entrante, leida, uso)
    return UPDATE_PROCESADO


# ================================================================= callbacks
def _atender_callback_query(db: Session, cliente: Any, fila: TelegramUpdate, callback: dict) -> str:
    """§1.7: siempre se contesta el toque (answerCallbackQuery), también si algo falla."""
    remitente = callback.get("from") or {}
    mensaje = callback.get("message") or {}
    data = str(callback.get("data") or "")
    partes = tuple(data.split(":"))
    entrada = CallbackEntrante(
        bot_id=fila.bot_id,
        update_id=fila.update_id,
        callback_id=str(callback.get("id") or ""),
        telegram_user_id=_entero(remitente.get("id")) or 0,
        chat_id=_entero((mensaje.get("chat") or {}).get("id")),
        message_id=_entero(mensaje.get("message_id")),
        texto_mensaje=str(mensaje.get("text") or ""),
        data=data,
        prefijo=partes[0] if partes else "",
        partes=partes,
    )
    respuesta = RespuestaCallback()
    try:
        if not entrada.telegram_user_id or not data:
            return UPDATE_IGNORADO
        if entrada.prefijo == "dv":
            respuesta = _callback_desvincular(db, cliente, entrada)
        else:
            respuesta = atender_callback(db, cliente, entrada) or RespuestaCallback()
        return UPDATE_PROCESADO
    finally:
        if entrada.callback_id:
            try:
                cliente.responder_callback(entrada.callback_id, respuesta.texto, respuesta.alerta)
            except Exception as exc:  # noqa: BLE001 - un toque vencido no es un error
                logger.info("Telegram: no se pudo contestar el toque (%s)", type(exc).__name__)


def _callback_desvincular(db: Session, cliente: Any, cb: CallbackEntrante) -> RespuestaCallback:
    """[Desvincular] del aviso de vinculación (1.7): solo un dueño ACTIVO de esa misma
    empresa que hoy tenga `transporte:eliminar` (o sea superadmin)."""
    from app.modules.usuarios.models import Usuario

    try:
        objetivo_id = uuid.UUID(hex=cb.partes[1])
    except (IndexError, ValueError):
        return RespuestaCallback(textos.ya_quedo_resuelto())
    objetivo = db.get(TelegramVinculo, objetivo_id)
    if objetivo is None:
        return RespuestaCallback(textos.no_puede_desvincular(), alerta=True)
    es_invitado = objetivo.tipo == VINCULO_INVITADO
    dueno = db.scalars(
        select(TelegramVinculo).where(
            TelegramVinculo.tipo == VINCULO_USUARIO,
            TelegramVinculo.telegram_user_id == cb.telegram_user_id,
            TelegramVinculo.empresa_id == objetivo.empresa_id,
            TelegramVinculo.deleted_at.is_(None),
            TelegramVinculo.estado == VINCULO_ACTIVO,
        )
    ).first()
    usuario = db.get(Usuario, dueno.usuario_id) if dueno is not None else None
    if usuario is None or not usuario_con_acceso(usuario, objetivo.empresa_id, "eliminar"):
        return RespuestaCallback(textos.no_puede_desvincular(es_invitado), alerta=True)
    if objetivo.deleted_at is not None:
        return RespuestaCallback(textos.ya_quedo_resuelto())
    servicio = TelegramVinculoService(db, contexto_de_usuario(usuario, objetivo.empresa_id))
    avisos = servicio.desvincular(objetivo.id)
    db.commit()
    if cb.chat_id is not None and cb.message_id is not None:
        try:
            cliente.editar(
                cb.chat_id, cb.message_id,
                textos.marca_desvinculado(cb.texto_mensaje, usuario.nombre_completo),
            )
        except TelegramError as exc:
            logger.info("Telegram: no se pudo marcar el aviso como desvinculado (%s)", exc.codigo)
    mandar_avisos_canje(cliente, avisos)
    return RespuestaCallback("Listo, quedó desvinculado.")


# ================================================================== barrido (A11)
_candado_barrido = threading.Lock()


def _tarea_bajas_sin_confirmar(db: Session, ahora: datetime) -> None:
    """A8: el vínculo de dueño que nadie confirmó en 30 minutos se da de baja."""
    dar_de_baja_pendientes_vencidos(db, ahora)


def _tarea_limpiar_updates(db: Session, ahora: datetime) -> None:
    """§4.13 y A11: el payload (datos personales del remitente) se borra a los 30 días y
    las filas que ya no sirven ('ignorado'/'procesado'), a los 90. Los errores se quedan:
    son los que ve el superadmin."""
    db.execute(
        update(TelegramUpdate)
        .where(
            TelegramUpdate.recibido_en < ahora - timedelta(days=DIAS_GUARDAR_PAYLOAD),
            TelegramUpdate.payload.is_not(None),
        )
        # NULL de SQL (no el JSON «null»), o el WHERE lo vuelve a encontrar cada minuto.
        .values(payload=null())
        .execution_options(synchronize_session=False)
    )
    db.execute(
        delete(TelegramUpdate)
        .where(
            TelegramUpdate.recibido_en < ahora - timedelta(days=DIAS_GUARDAR_UPDATES),
            TelegramUpdate.estado.in_((UPDATE_IGNORADO, UPDATE_PROCESADO)),
        )
        .execution_options(synchronize_session=False)
    )


# Las tareas periódicas que corren en cada barrido, después de retomar los updates. Cada
# una recibe (db, ahora), corre en su propia sesión con su propio commit, y si lanza se
# registra y se sigue con la siguiente. Aquí se agregan las del resto del bot (avisos
# pendientes, preguntas vencidas, gastos sin anotar, viajes cerrados, resumen diario):
#     procesador.tareas_barrido.append(mi_tarea)
TareaBarrido = Callable[[Session, datetime], None]
tareas_barrido: list[TareaBarrido] = [_tarea_bajas_sin_confirmar, _tarea_limpiar_updates]


def _tarea_avisos_pendientes(db: Session, ahora: datetime) -> None:
    """A11: lo que se guardó pero no alcanzó a salir (confirmaciones, avisos al dueño)."""
    from app.modules.telegram import avisos

    avisos.tarea_avisos_pendientes(db, ahora)


tareas_barrido.append(_tarea_avisos_pendientes)


def _tarea_de_barrido_py(nombre: str) -> TareaBarrido:
    """Las tareas de barrido.py (U7 preguntas vencidas y gastos sin anotar, U9 viaje
    cerrado, U4 resumen diario), con import tarde: barrido.py importa este módulo. Cada
    una queda como tarea aparte para que, si una falla, las demás corran igual."""

    def tarea(db: Session, ahora: datetime) -> None:
        from app.modules.telegram import barrido

        getattr(barrido, nombre)(db, ahora)

    tarea.__name__ = nombre
    return tarea


tareas_barrido.extend(
    _tarea_de_barrido_py(nombre)
    for nombre in (
        "tarea_preguntas_vencidas",
        "tarea_gastos_sin_anotar",
        "tarea_viajes_cerrados",
        "tarea_resumen_diario",
    )
)


@contextmanager
def _candado_entre_instancias(db: Session) -> Iterator[bool]:
    """En Postgres, `pg_try_advisory_lock` en una conexión aparte que se queda abierta
    todo el barrido: si otra instancia lo tiene, esta no barre. En SQLite (pruebas, un
    solo proceso) no aplica."""
    motor = db.get_bind()
    if motor.dialect.name != "postgresql":
        yield True
        return
    conexion = motor.connect()
    try:
        obtenido = bool(
            conexion.execute(
                text("SELECT pg_try_advisory_lock(:clave)"), {"clave": CLAVE_CANDADO_BARRIDO}
            ).scalar()
        )
        conexion.commit()
        try:
            yield obtenido
        finally:
            if obtenido:
                conexion.execute(
                    text("SELECT pg_advisory_unlock(:clave)"), {"clave": CLAVE_CANDADO_BARRIDO}
                )
                conexion.commit()
    finally:
        conexion.close()


def _para_retomar(db: Session, ahora: datetime) -> list[tuple[int, int]]:
    """Los updates que el barrido vuelve a poner en la fila (A11), del más viejo al más
    nuevo, máximo MAX_UPDATES_POR_BARRIDO."""
    pendientes = db.execute(
        select(TelegramUpdate.bot_id, TelegramUpdate.update_id, TelegramUpdate.recibido_en)
        .where(
            TelegramUpdate.estado == UPDATE_PENDIENTE,
            TelegramUpdate.intentos < MAX_INTENTOS_UPDATE,
            TelegramUpdate.recibido_en < ahora - timedelta(seconds=SEGUNDOS_PENDIENTE_PARA_BARRIDO),
        )
        .order_by(TelegramUpdate.recibido_en)
        .limit(MAX_UPDATES_POR_BARRIDO)
    ).all()
    colgados = db.execute(
        select(TelegramUpdate.bot_id, TelegramUpdate.update_id, TelegramUpdate.recibido_en)
        .where(
            TelegramUpdate.estado == UPDATE_PROCESANDO,
            TelegramUpdate.intentos < MAX_INTENTOS_UPDATE,
            TelegramUpdate.tomado_en < ahora - timedelta(minutes=MINUTOS_PROCESANDO_VENCIDO),
        )
        .order_by(TelegramUpdate.recibido_en)
        .limit(MAX_UPDATES_POR_BARRIDO)
    ).all()
    # Los errores esperan 2 minutos por cada intento que llevan, para no martillar a un
    # servicio caído. La cuenta se hace en Python por las fechas sin zona de SQLite.
    errores = [
        fila
        for fila in db.execute(
            select(
                TelegramUpdate.bot_id, TelegramUpdate.update_id, TelegramUpdate.recibido_en,
                TelegramUpdate.tomado_en, TelegramUpdate.intentos,
            )
            .where(
                TelegramUpdate.estado == UPDATE_ERROR,
                TelegramUpdate.intentos < MAX_INTENTOS_UPDATE,
            )
            .order_by(TelegramUpdate.recibido_en)
            .limit(MAX_UPDATES_POR_BARRIDO * 5)
        ).all()
        if (_utc(fila.tomado_en) or _utc(fila.recibido_en))
        + timedelta(minutes=MINUTOS_ESPERA_POR_INTENTO * max(fila.intentos, 1))
        <= ahora
    ]
    todos = sorted(
        [*pendientes, *colgados, *errores], key=lambda f: _utc(f.recibido_en) or ahora
    )
    return [(f.bot_id, f.update_id) for f in todos[:MAX_UPDATES_POR_BARRIDO]]


def _cerrar_colgados_sin_intentos(db: Session, ahora: datetime) -> None:
    """Un 'procesando' vencido que ya gastó sus 3 intentos no se puede retomar: queda en
    'error' para siempre y al conductor se le pide que lo mande otra vez (A11)."""
    filas = db.scalars(
        select(TelegramUpdate).where(
            TelegramUpdate.estado == UPDATE_PROCESANDO,
            TelegramUpdate.intentos >= MAX_INTENTOS_UPDATE,
            TelegramUpdate.tomado_en < ahora - timedelta(minutes=MINUTOS_PROCESANDO_VENCIDO),
        )
    ).all()
    if not filas:
        return
    cliente = None
    try:
        for fila in filas:
            fila.estado = UPDATE_ERROR
            fila.error = "no_termino"
            db.commit()
            if fila.tipo != UPDATE_TIPO_MENSAJE or fila.chat_id is None or fila.respondido:
                continue
            if "message" not in (fila.payload or {}):
                continue
            try:
                cliente = cliente or nuevo_cliente()
                cliente.enviar(fila.chat_id, textos.no_pude_leer(_texto_del_payload(fila.payload)))
                fila.respondido = True
                db.commit()
            except Exception as exc:  # noqa: BLE001
                logger.warning("Telegram: no salió el aviso de fallo (%s)", type(exc).__name__)
    finally:
        if cliente is not None:
            _cerrar_cliente(cliente)


def barrer_pendientes(ahora: datetime | None = None) -> int:
    """Un barrido (A11). Devuelve cuántos updates volvió a poner en la fila.

    No corre si el bot no está configurado, si otro hilo de este proceso ya está
    barriendo o si otra instancia tiene el candado de Postgres."""
    if not settings.telegram_configurado:
        return 0
    if not _candado_barrido.acquire(blocking=False):
        return 0
    try:
        ahora = ahora or _ahora()
        db = abrir_sesion()
        try:
            with _candado_entre_instancias(db) as obtenido:
                if not obtenido:
                    return 0
                _cerrar_colgados_sin_intentos(db, ahora)
                retomar = _para_retomar(db, ahora)
                db.commit()
                for bot_id, update_id in retomar:
                    programar(bot_id, update_id, ahora)
                _correr_tareas(ahora)
                return len(retomar)
        finally:
            db.close()
    finally:
        _candado_barrido.release()


def _correr_tareas(ahora: datetime) -> None:
    for tarea in list(tareas_barrido):
        db = abrir_sesion()
        try:
            tarea(db, ahora)
            db.commit()
        except Exception:  # noqa: BLE001 - una tarea rota no detiene las demás
            db.rollback()
            logger.exception("Telegram: falló la tarea del barrido %s", getattr(tarea, "__name__", tarea))
        finally:
            db.close()


def _bucle_barrido(parar: threading.Event) -> None:
    if parar.wait(SEGUNDOS_PRIMER_BARRIDO):
        return
    while True:
        try:
            barrer_pendientes()
        except Exception:  # noqa: BLE001 - el hilo del barrido no se muere por un error
            logger.exception("Telegram: falló el barrido")
        if parar.wait(SEGUNDOS_ENTRE_BARRIDOS):
            return


def iniciar_barrido() -> threading.Event | None:
    """Para el lifespan: arranca el hilo daemon del barrido y devuelve el Event que lo
    detiene al apagar. None si el bot no está configurado o el barrido está apagado."""
    if not BARRIDO_AL_ARRANCAR or not settings.telegram_configurado:
        return None
    parar = threading.Event()
    hilo = threading.Thread(
        target=_bucle_barrido, args=(parar,), name="telegram-barrido", daemon=True
    )
    hilo.start()
    return parar
