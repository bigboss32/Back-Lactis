"""Tablas del bot de Telegram.

Seis tablas, y ninguna guarda plata: la plata sigue viviendo en `vehiculo_gastos` (los
gastos que anota el bot llevan `origen='telegram'` y el id del mensaje que los trajo).
Estas tablas guardan lo necesario para que el bot no duplique nada, sepa quién le
escribe y deje rastro de lo que entendió:

- `telegram_updates`: cada update que manda Telegram, confirmado ANTES de procesarlo.
  Es global (todavía no se sabe de qué empresa es) y su llave (bot_id, update_id) hace
  que un reenvío de Telegram no se procese dos veces.
- `telegram_vinculos`: qué Telegram es de qué conductor (por nombre, porque en
  transporte el conductor es solo un texto del viaje) o de qué usuario de Lactis.
- `telegram_codigos`: los códigos de un solo uso para vincularse. Solo el hash.
- `telegram_mensajes`: cada mensaje de un conductor, con lo que leyó la IA, la pregunta
  que quedó abierta y en qué terminó. Es la auditoría de lo que entendió la IA.
- `ia_consumo`: cuántas lecturas y cuántos segundos de voz lleva cada empresa en el día,
  para cortar antes de que la factura de la IA se dispare.
- `telegram_avisos_viaje`: qué aviso de un viaje ya se mandó, para no repetirlo.
"""
import uuid
from datetime import date, datetime

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    PrimaryKeyConstraint,
    String,
    UniqueConstraint,
    Uuid,
    false,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.common.models import ESTADO_ACTIVO, ESTADO_INACTIVO, AuditMixin, TenantMixin
from app.core.database import Base

# None se guarda como NULL de SQL y no como el JSON «null»: así `IS NULL` encuentra lo
# borrado (el payload a los 30 días, una lectura que no hubo) y el barrido no reescribe
# las mismas filas para siempre.
JSON_NULO = JSON(none_as_null=True)

# Las condiciones de los índices únicos parciales de los vínculos de usuario (A8).
SOLO_USUARIO_ACTIVO = "tipo='usuario' AND deleted_at IS NULL AND estado='activo'"
SOLO_USUARIO_PENDIENTE = "tipo='usuario' AND deleted_at IS NULL AND estado='pendiente'"
SOLO_INVITADO_ACTIVO = "tipo='invitado' AND deleted_at IS NULL"

# La forma de cada tipo de vínculo (la CHECK `ck_telegram_vinculos_forma`).
FORMA_VINCULO = (
    "(tipo='conductor' AND conductor_nombre IS NOT NULL AND conductor_clave IS NOT NULL"
    " AND usuario_id IS NULL) OR "
    "(tipo='usuario' AND usuario_id IS NOT NULL AND conductor_nombre IS NULL"
    " AND conductor_clave IS NULL) OR "
    "(tipo='invitado' AND invitado_nombre IS NOT NULL AND usuario_id IS NULL"
    " AND conductor_nombre IS NULL AND conductor_clave IS NULL)"
)
TIPOS_EN_SQL = "tipo IN ('conductor','usuario','invitado')"

# ------------------------------------------------------------------ vínculos
VINCULO_CONDUCTOR = "conductor"
VINCULO_USUARIO = "usuario"
# Alguien sin usuario de Lactis a quien el dueño invitó a recibir los avisos de los gastos
# anotados (el contador, un socio, la familia). Solo lee: ningún botón, ningún comando.
VINCULO_INVITADO = "invitado"
TIPOS_VINCULO = (VINCULO_CONDUCTOR, VINCULO_USUARIO, VINCULO_INVITADO)

# El vínculo usa la columna `estado` del AuditMixin. El del dueño nace 'pendiente' hasta
# que lo confirma en Lactis (alguien que vio el enlace por encima del hombro no puede
# quedarse con los avisos); el del conductor nace 'activo'. Desvincular es soft delete:
# deja 'inactivo' y `deleted_at`.
VINCULO_PENDIENTE = "pendiente"
VINCULO_ACTIVO = ESTADO_ACTIVO
VINCULO_INACTIVO = ESTADO_INACTIVO
ESTADOS_VINCULO = (VINCULO_PENDIENTE, VINCULO_ACTIVO, VINCULO_INACTIVO)

# Por qué se dio de baja un vínculo (motivo_baja)
BAJA_DESVINCULADO = "desvinculado"  # lo quitó el dueño (botón o página)
BAJA_REEMPLAZADO = "reemplazado"  # otro Telegram canjeó un código del mismo conductor
BAJA_USUARIO_SIN_ACCESO = "usuario_sin_acceso"  # el usuario ya no puede ver transporte
BAJA_SIN_CONFIRMAR = "sin_confirmar"  # el dueño no confirmó su vínculo a tiempo
MOTIVOS_BAJA = (BAJA_DESVINCULADO, BAJA_REEMPLAZADO, BAJA_USUARIO_SIN_ACCESO, BAJA_SIN_CONFIRMAR)

# Cómo quiere el dueño los avisos de gastos anotados. Lo que pide que él haga algo
# (reenvíos, preguntas vencidas, fin de viaje, cambio de Telegram) llega siempre.
AVISOS_CADA_GASTO = "cada_gasto"  # uno por gasto, sin sonido
AVISOS_RESUMEN = "resumen"  # uno al día, a las 8 p. m. hora Colombia
AVISOS_NINGUNO = "ninguno"
AVISOS_MODOS = (AVISOS_CADA_GASTO, AVISOS_RESUMEN, AVISOS_NINGUNO)

# ------------------------------------------------------------------- updates
UPDATE_PENDIENTE = "pendiente"
UPDATE_PROCESANDO = "procesando"
UPDATE_PROCESADO = "procesado"
UPDATE_ERROR = "error"
UPDATE_IGNORADO = "ignorado"
ESTADOS_UPDATE = (UPDATE_PENDIENTE, UPDATE_PROCESANDO, UPDATE_PROCESADO, UPDATE_ERROR, UPDATE_IGNORADO)
# Después de tantos intentos el update queda en 'error' para siempre y se le avisa al
# conductor que lo mande otra vez: reintentar sin fin solo gasta lecturas de la IA.
MAX_INTENTOS_UPDATE = 3

UPDATE_TIPO_MENSAJE = "mensaje"
UPDATE_TIPO_CALLBACK = "callback"
UPDATE_TIPO_EDITADO = "editado"  # edited_message: no cuenta para la ráfaga
UPDATE_TIPO_OTRO = "otro"

# ------------------------------------------------------------------ mensajes
CLASE_TEXTO = "texto"
CLASE_FOTO = "foto"
CLASE_DOCUMENTO = "documento"
CLASE_VOZ = "voz"
CLASES_MENSAJE = (CLASE_TEXTO, CLASE_FOTO, CLASE_DOCUMENTO, CLASE_VOZ)

# En qué terminó el mensaje (telegram_mensajes.resultado)
RESULTADO_ANOTADO = "anotado"
RESULTADO_PREGUNTA = "pregunta"  # hay una pregunta abierta: todavía no se anota nada
RESULTADO_REENVIADO = "reenviado"  # no se anotó y se le mandó al dueño
RESULTADO_RESPONDIDO = "respondido"  # era una consulta (saldo, lo de hoy…): nada que anotar
RESULTADO_NO_ANOTADO = "no_anotado"
RESULTADO_DESHECHO = "deshecho"
RESULTADO_REEMPLAZADO = "reemplazado"  # lo completó un mensaje siguiente (continua_de_id)
RESULTADO_ERROR = "error"
RESULTADOS_MENSAJE = (
    RESULTADO_ANOTADO,
    RESULTADO_PREGUNTA,
    RESULTADO_REENVIADO,
    RESULTADO_RESPONDIDO,
    RESULTADO_NO_ANOTADO,
    RESULTADO_DESHECHO,
    RESULTADO_REEMPLAZADO,
    RESULTADO_ERROR,
)

# Por qué no se anotó (telegram_mensajes.motivo, String(30)). No lleva CHECK en la base:
# es una explicación para la pantalla y el soporte, y agregar uno no debe pedir migración.
MOTIVO_SIN_VIAJE = "sin_viaje"
MOTIVO_ENTREGA_DE_VIATICOS = "entrega_de_viaticos"
MOTIVO_DEVOLUCION = "devolucion"
MOTIVO_FIADO_O_PAGO_OTRO = "fiado_o_pago_otro"
MOTIVO_REGLA_SERVICIO = "regla_servicio"  # un servicio de transporte rechazó el gasto
MOTIVO_PREGUNTA_VENCIDA = "pregunta_vencida"
MOTIVO_RESPONDIO_NO = "respondio_no"  # a «¿lo anoto?» respondió que no
MOTIVO_ERA_EL_MISMO = "era_el_mismo"  # duplicado confirmado: el gasto ya estaba
MOTIVO_REENVIADO_AJENO = "reenviado_ajeno"  # mensaje reenviado que no pagó él
MOTIVO_SIN_GASTO = "sin_gasto"  # el mensaje no traía ningún gasto
MOTIVO_DEMASIADOS_GASTOS = "demasiados_gastos"
MOTIVO_VIAJE_ANULADO = "viaje_anulado"
MOTIVO_TOPE_IA = "tope_ia"  # se llegó al tope de lecturas del día
MOTIVO_TOPE_VOZ = "tope_voz"  # se llegó al tope de minutos de voz del día (aviso aparte)
MOTIVO_SIN_IA = "sin_ia"  # la IA (o la voz) no está configurada
MOTIVO_SUSCRIPCION = "suscripcion"  # la suscripción de la empresa está bloqueada
MOTIVO_ARCHIVO_NO_SOPORTADO = "archivo_no_soportado"
MOTIVO_FIN_DE_VIAJE = "fin_de_viaje"
# Dijo que el gasto no es de ninguno de sus viajes en curso (botón [Ninguno] o «No, es de
# otro viaje»): no es lo mismo que no tener viaje, y el texto no puede decir que no lo tiene.
MOTIVO_NO_ES_DE_SUS_VIAJES = "no_es_de_sus_viajes"
# El bot está apagado para la empresa (TELEGRAM_EMPRESAS_HABILITADAS).
MOTIVO_BOT_APAGADO = "bot_apagado"
# Lo desvincularon mientras Claude leía el mensaje: no se anota nada a su nombre.
MOTIVO_VINCULO_INACTIVO = "vinculo_inactivo"
# Los mensajes que esperan que el dueño (o el conductor, U7) escoja el viaje.
MOTIVOS_GUARDADOS = (MOTIVO_SIN_VIAJE, MOTIVO_NO_ES_DE_SUS_VIAJES)
# Fletes por el bot: no se guardan para después (van solo en un viaje en curso).
MOTIVO_FLETE_SIN_VIAJE = "flete_sin_viaje"
MOTIVO_FLETE_VIAJE_CERRADO = "flete_viaje_cerrado"
MOTIVO_VARIOS_FLETES = "varios_fletes"

# Tipos de pregunta (telegram_mensajes.pregunta["tipo"])
PREGUNTA_FALTA_DATO = "falta_dato"
PREGUNTA_CONFIRMAR_MIL = "confirmar_mil"
PREGUNTA_VALOR_CUAL = "valor_cual"
PREGUNTA_CONFIRMAR_FOTO = "confirmar_foto"
PREGUNTA_CONFIRMAR_VOZ = "confirmar_voz"
PREGUNTA_VALOR_ALTO = "valor_alto"
PREGUNTA_DUPLICADO = "duplicado"
PREGUNTA_FECHA = "fecha"
PREGUNTA_ELEGIR_VIAJE = "elegir_viaje"
PREGUNTA_VIAJE_RECIENTE = "viaje_reciente"
PREGUNTA_REENVIADO = "reenviado"
PREGUNTA_GASTOS_SIN_ANOTAR = "gastos_sin_anotar"
PREGUNTA_CAMBIAR_VALOR = "cambiar_valor"
PREGUNTA_FLETE_SENTIDO = "flete_sentido"
PREGUNTA_FLETE_CLIENTE = "flete_cliente"
PREGUNTA_FLETE_PAGO = "flete_pago"
PREGUNTA_CONFIRMAR_FLETE = "confirmar_flete"

# La categoría que leyó el modelo (vehiculo_gastos.categoria_leida). Todo gasto del bot
# va por viáticos con categoría 'viaticos'; esta columna es la que deja analizar en qué
# se fue la plata sin cambiar el camino del gasto.
CATEGORIAS_LEIDAS = (
    "comida",
    "hospedaje",
    "combustible",
    "peaje",
    "parqueadero",
    "cargue_descargue",
    "lavada",
    "multa",
    "reparacion_en_ruta",
    "otro",
)

# ------------------------------------------------------------ avisos de viaje
AVISO_VIAJE_FIN_DEL_CONDUCTOR = "fin_del_conductor"  # el conductor dijo que terminó
AVISO_VIAJE_FINALIZADO = "viaje_finalizado"  # el dueño lo cerró en Lactis
AVISO_VIAJE_GASTOS_SIN_ANOTAR = "gastos_sin_anotar"  # viaje nuevo con gastos guardados


class TelegramUpdate(Base):
    """Un update de Telegram tal como llegó al webhook.

    Se confirma en la base ANTES de procesarlo: si el proceso muere a medias, el barrido
    lo retoma, y si Telegram lo reenvía, la llave primaria lo rechaza. Es global porque
    llega antes de saber de qué empresa es. `bot_id` va en la llave porque si cambia el
    token, el bot nuevo vuelve a contar los update_id desde otro número y podrían chocar.
    """

    __tablename__ = "telegram_updates"
    __table_args__ = (
        PrimaryKeyConstraint("bot_id", "update_id", name="pk_telegram_updates"),
        Index("ix_tg_updates_usuario_fecha", "telegram_user_id", "recibido_en"),
        CheckConstraint(
            "estado IN ('pendiente','procesando','procesado','error','ignorado')",
            name="ck_telegram_updates_estado",
        ),
    )

    bot_id: Mapped[int] = mapped_column(BigInteger, autoincrement=False)
    update_id: Mapped[int] = mapped_column(BigInteger, autoincrement=False)
    recibido_en: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False, index=True
    )
    telegram_user_id: Mapped[int | None] = mapped_column(BigInteger)
    chat_id: Mapped[int | None] = mapped_column(BigInteger)
    tipo: Mapped[str] = mapped_column(String(12), nullable=False)  # mensaje | callback | otro
    # Se pone en NULL a los 30 días: lo que hace falta a largo plazo ya quedó en
    # telegram_mensajes, y el payload trae datos personales del remitente.
    payload: Mapped[dict | None] = mapped_column(JSON_NULO)
    estado: Mapped[str] = mapped_column(
        String(12), default=UPDATE_PENDIENTE, server_default=UPDATE_PENDIENTE,
        nullable=False, index=True,
    )
    intentos: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    tomado_en: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Si el bot ya le contestó algo a este remitente (para contestarle a un desconocido
    # solo unas pocas veces al día y no servir de altavoz).
    respondido: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=false(), nullable=False
    )
    # Recortado a 300 y SIN la URL de Telegram: esa URL lleva el token del bot.
    error: Mapped[str | None] = mapped_column(String(300))


class TelegramVinculo(TenantMixin, AuditMixin, Base):
    """Qué Telegram es de quién en una empresa.

    El conductor se identifica por NOMBRE (`conductor_nombre`, canónico) porque en
    transporte el conductor es solo el texto `Viaje.conductor_nombre`: no hay tabla de
    conductores. `conductor_clave` es `clave_de_nombre(conductor_nombre)` y es la que
    impide dos vínculos activos para el mismo conductor en la misma empresa: si dos
    Telegram anotaran a nombre del mismo conductor, nadie sabría quién mandó qué.
    """

    __tablename__ = "telegram_vinculos"
    __table_args__ = (
        CheckConstraint(TIPOS_EN_SQL, name="ck_telegram_vinculos_tipo"),
        CheckConstraint(FORMA_VINCULO, name="ck_telegram_vinculos_forma"),
        CheckConstraint(
            "estado IN ('pendiente','activo','inactivo')", name="ck_telegram_vinculos_estado"
        ),
        CheckConstraint(
            "avisos_modo IN ('cada_gasto','resumen','ninguno')",
            name="ck_telegram_vinculos_avisos_modo",
        ),
        # Un Telegram es conductor de UNA sola empresa a la vez: si fuera de dos, no se
        # sabría en cuál anotar lo que manda.
        Index(
            "uq_tg_conductor_activo", "telegram_user_id", unique=True,
            postgresql_where=text("tipo='conductor' AND deleted_at IS NULL"),
            sqlite_where=text("tipo='conductor' AND deleted_at IS NULL"),
        ),
        # Y un conductor (por su nombre) tiene UN solo Telegram activo por empresa.
        Index(
            "uq_tg_conductor_clave", "empresa_id", "conductor_clave", unique=True,
            postgresql_where=text("tipo='conductor' AND deleted_at IS NULL"),
            sqlite_where=text("tipo='conductor' AND deleted_at IS NULL"),
        ),
        # Un usuario tiene UN Telegram activo por empresa y un Telegram trae los avisos de
        # UN usuario por empresa. El pendiente (A8) va aparte: convive con el activo hasta
        # que se confirme, así un enlace abierto por un extraño no deja al dueño sin avisos.
        Index(
            "uq_tg_usuario_activo", "empresa_id", "usuario_id", unique=True,
            postgresql_where=text(SOLO_USUARIO_ACTIVO),
            sqlite_where=text(SOLO_USUARIO_ACTIVO),
        ),
        Index(
            "uq_tg_usuario_chat", "empresa_id", "telegram_user_id", unique=True,
            postgresql_where=text(SOLO_USUARIO_ACTIVO),
            sqlite_where=text(SOLO_USUARIO_ACTIVO),
        ),
        Index(
            "uq_tg_usuario_pendiente", "empresa_id", "usuario_id", unique=True,
            postgresql_where=text(SOLO_USUARIO_PENDIENTE),
            sqlite_where=text(SOLO_USUARIO_PENDIENTE),
        ),
        Index(
            "uq_tg_usuario_chat_pendiente", "empresa_id", "telegram_user_id", unique=True,
            postgresql_where=text(SOLO_USUARIO_PENDIENTE),
            sqlite_where=text(SOLO_USUARIO_PENDIENTE),
        ),
        # Un Telegram se invita UNA vez por empresa: dos vínculos le mandarían cada aviso
        # dos veces.
        Index(
            "uq_tg_invitado_chat", "empresa_id", "telegram_user_id", unique=True,
            postgresql_where=text(SOLO_INVITADO_ACTIVO),
            sqlite_where=text(SOLO_INVITADO_ACTIVO),
        ),
    )

    tipo: Mapped[str] = mapped_column(String(10), nullable=False)
    # Solo del invitado: el nombre con el que el dueño lo invitó («Contador», «Ana»)
    invitado_nombre: Mapped[str | None] = mapped_column(String(150))
    conductor_nombre: Mapped[str | None] = mapped_column(String(150))  # normalizar_nombre
    conductor_clave: Mapped[str | None] = mapped_column(String(150))  # clave_de_nombre
    usuario_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("usuarios.id"), index=True)
    telegram_user_id: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    chat_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    telegram_usuario: Mapped[str | None] = mapped_column(String(64))  # @username
    telegram_nombre: Mapped[str | None] = mapped_column(String(150))
    vinculado_en: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    ultimo_mensaje_en: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    motivo_baja: Mapped[str | None] = mapped_column(String(30))
    # Sin FK a propósito: telegram_mensajes ya apunta a esta tabla y un FK de vuelta
    # haría un ciclo que complica crear y borrar las tablas.
    pregunta_pendiente_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    # Solo para el vínculo del dueño
    avisos_modo: Mapped[str] = mapped_column(
        String(12), default=AVISOS_CADA_GASTO, server_default=AVISOS_CADA_GASTO, nullable=False
    )
    # El último día (hora Colombia) en que se le mandó el resumen: el barrido corre cada
    # minuto y sin esto lo mandaría muchas veces.
    ultimo_resumen_dia: Mapped[date | None] = mapped_column(Date)


class TelegramCodigo(TenantMixin, AuditMixin, Base):
    """Código de un solo uso para vincular un Telegram. Se guarda SOLO el SHA-256: un
    código mete plata en los libros, así que no puede quedar legible en la base.
    Anular = soft delete."""

    __tablename__ = "telegram_codigos"
    __table_args__ = (
        CheckConstraint(TIPOS_EN_SQL, name="ck_telegram_codigos_tipo"),
    )

    codigo_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    tipo: Mapped[str] = mapped_column(String(10), nullable=False)
    conductor_nombre: Mapped[str | None] = mapped_column(String(150))
    invitado_nombre: Mapped[str | None] = mapped_column(String(150))
    usuario_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("usuarios.id"))
    vence_en: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    usado_en: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    vinculo_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("telegram_vinculos.id"))


class TelegramMensaje(TenantMixin, AuditMixin, Base):
    """Un mensaje de un conductor y en qué terminó.

    UNIQUE(bot_id, update_id) y se inserta en la MISMA transacción que los gastos: si el
    update se reprocesa, el segundo INSERT choca y no se anota dos veces la misma plata.
    """

    __tablename__ = "telegram_mensajes"
    __table_args__ = (
        UniqueConstraint("bot_id", "update_id", name="uq_tg_mensaje_update"),
        CheckConstraint(
            "clase IN ('texto','foto','documento','voz')", name="ck_telegram_mensajes_clase"
        ),
        CheckConstraint(
            "resultado IN ('anotado','pregunta','reenviado','respondido','no_anotado',"
            "'deshecho','reemplazado','error')",
            name="ck_telegram_mensajes_resultado",
        ),
    )

    vinculo_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("telegram_vinculos.id"), nullable=False, index=True
    )
    bot_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    update_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    chat_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    telegram_message_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    # La hora del MENSAJE (message.date) y no la de proceso: un reproceso no puede
    # cambiar la fecha del gasto.
    fecha_mensaje: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    clase: Mapped[str] = mapped_column(String(12), nullable=False)
    texto: Mapped[str | None] = mapped_column(String(2000))  # texto o caption
    transcripcion: Mapped[str | None] = mapped_column(String(2000))
    archivo_file_id: Mapped[str | None] = mapped_column(String(200))
    archivo_unique_id: Mapped[str | None] = mapped_column(String(64), index=True)
    media_group_id: Mapped[str | None] = mapped_column(String(64))
    lectura: Mapped[dict | None] = mapped_column(JSON_NULO)  # lo que leyó la IA, ya validado
    ia_modelo: Mapped[str | None] = mapped_column(String(40))
    ia_request_id: Mapped[str | None] = mapped_column(String(80))
    ia_uso: Mapped[dict | None] = mapped_column(JSON_NULO)  # tokens de entrada, salida y caché
    resultado: Mapped[str] = mapped_column(String(14), nullable=False, index=True)
    motivo: Mapped[str | None] = mapped_column(String(30))
    viaje_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("viajes.id"))
    # {tipo, texto, opciones:[{n, etiqueta, valor}], expira_en, message_id}
    pregunta: Mapped[dict | None] = mapped_column(JSON_NULO)
    # Sube con cada pregunta nueva del mensaje y viaja en el botón: un toque sobre una
    # pregunta vieja (o un doble toque) no encuentra el mismo número y no hace nada.
    n_pregunta: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    respuestas: Mapped[dict | None] = mapped_column(JSON_NULO)  # lo que contestó a cada pregunta
    respuesta_message_id: Mapped[int | None] = mapped_column(BigInteger)  # la confirmación
    avisos: Mapped[list | None] = mapped_column(JSON_NULO)  # [{chat_id, message_id, vinculo_id}]
    avisos_pendientes: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=false(), nullable=False
    )
    continua_de_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("telegram_mensajes.id"))
    deshecho_en: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    deshecho_por: Mapped[str | None] = mapped_column(String(150))  # el nombre que se mostró


class IaConsumo(Base):
    """Lecturas de la IA y segundos de voz de una empresa en un día (hora Colombia).

    Se incrementa con un UPDATE atómico ANTES de cada llamada (también los reintentos),
    así que dos hilos a la vez no pueden pasarse del tope. El tope global de la
    plataforma es la suma de todas las empresas del día.
    """

    __tablename__ = "ia_consumo"
    __table_args__ = (PrimaryKeyConstraint("empresa_id", "dia", name="pk_ia_consumo"),)

    empresa_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("empresas.id"))
    dia: Mapped[date] = mapped_column(Date)
    lecturas: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    segundos_voz: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )


class HablaConsumo(Base):
    """Caracteres de respuestas en voz (ElevenLabs) de una empresa en un día (hora
    Colombia). Mismo patrón que `IaConsumo`: se suman con un UPDATE atómico ANTES de
    pedir la voz, con el tope en el WHERE, y se devuelven si la voz no se hizo."""

    __tablename__ = "habla_consumo"
    __table_args__ = (PrimaryKeyConstraint("empresa_id", "dia", name="pk_habla_consumo"),)

    empresa_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("empresas.id"))
    dia: Mapped[date] = mapped_column(Date)
    caracteres: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    # Los créditos que gastaron esos caracteres con el modelo de cada respuesta (0,5 o 1
    # por carácter). NULL = fila de antes de la columna: se estima con el modelo de hoy.
    creditos: Mapped[float | None] = mapped_column(Float, nullable=True)


class TelegramAvisoViaje(Base):
    """Un aviso de un viaje que ya se mandó (fin del viaje, viaje cerrado, gastos
    guardados sin anotar). La llave (viaje_id, tipo) es la que impide mandarlo dos
    veces aunque el barrido corra cada minuto o en dos instancias."""

    __tablename__ = "telegram_avisos_viaje"
    __table_args__ = (PrimaryKeyConstraint("viaje_id", "tipo", name="pk_telegram_avisos_viaje"),)

    viaje_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("viajes.id"))
    tipo: Mapped[str] = mapped_column(String(30))
    empresa_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("empresas.id"), nullable=False, index=True
    )
    enviado_en: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    # El mensaje del bot con la pregunta («¿Los anoto ahí?»), para contestar un «sí»
    # escrito como reply a ella. NULL mientras no ha salido.
    message_id: Mapped[int | None] = mapped_column(BigInteger)
