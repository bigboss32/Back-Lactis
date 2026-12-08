"""El anotador: lo que pasa con un mensaje de gasto después de que Claude lo leyó.

LO QUE PIDIÓ EL DUEÑO: que el conductor mande el gasto por Telegram y quede anotado solo
en los viáticos del viaje, que pregunte cuando algo no está claro, que el dueño se entere
sin que le suene el celular por cada almuerzo, y que todo se pueda deshacer.

CÓMO SE ANOTA (diseño §1.6 paso 11, §2.5 y las enmiendas):
1. UNA transacción por mensaje. Lo primero es el `FOR UPDATE` del vínculo: los mensajes de
   un mismo conductor se atienden en fila, así dos fotos del mismo recibo que llegan
   juntas no se anotan las dos (A4).
2. Con el candado tomado se cargan los datos FRESCOS (viajes, saldos, gastos vigentes de
   cualquier origen) y se llama `decidir()`, que es pura. Si otro hilo anotó algo
   mientras Claude leía, esta decisión ya lo ve: sale la pregunta de duplicado y no un
   gasto repetido.
3. Si la decisión es anotar, cada gasto va por `ViaticosService.anotar_gasto` (A1), con
   el origen en el MISMO dict de creación (A16), así la auditoría «crear» ya dice quién
   lo mandó y con qué palabras. La foto se guarda DESPUÉS, en un savepoint: si falla, el
   gasto queda sin foto y se dice (A12).
4. Lo que hay que mandar (confirmación, pregunta, avisos) se escribe en la bandeja del
   mensaje (`avisos.py`) dentro de la misma transacción, y se manda después del commit.
   Primero se guarda y después se manda: un rollback nunca deja al conductor leyendo
   «Anotado» de algo que no quedó.

Las respuestas a las preguntas (botón `pq:` o escritas, U3) pasan por
`resolver_respuesta`, con el mismo candado y el número de la pregunta (A5): un toque
viejo o doble no encuentra el mismo número y no hace nada. La respuesta se guarda y se
vuelve a decidir con la lectura guardada (sin otra llamada a Claude).
"""
from __future__ import annotations

import base64
import io
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from fastapi import UploadFile
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.exceptions import AppException, BusinessError, ConflictError, NotFoundError
from app.core.logging_config import get_logger
from app.modules.telegram import avisos, procesador, textos
from app.modules.telegram.decision import (
    CONSULTA_CORREGIR,
    CONSULTA_SALDO,
    DIAS_FINALIZADO_RECIENTE,
    MAX_PALABRAS_RESPUESTA,
    RESP_NO,
    RESP_SI,
    SENTIDO_NO,
    SENTIDO_SI,
    VALOR_MAXIMO,
    Anotar,
    AnotarFlete,
    ClienteCandidato,
    GastoParaDecidir,
    Decision,
    EntradaDecision,
    FinDeViaje,
    Fuente,
    GastoVigente,
    Opcion,
    Pregunta,
    Preguntar,
    Reenviar,
    Responder,
    Topes,
    ViajeCandidato,
    TIPO_FLETE,
    _fiados,
    decidir,
    respuestas_del_flete_anterior,
    lectura_desde,
    palabras_de,
    palabras_fuera_de_cifras,
    registrar_respuesta,
)
from app.modules.telegram.models import (
    AVISO_VIAJE_FIN_DEL_CONDUCTOR,
    BAJA_REEMPLAZADO,
    CLASE_DOCUMENTO,
    CLASE_FOTO,
    CLASE_TEXTO,
    MOTIVO_ERA_EL_MISMO,
    MOTIVO_FIADO_O_PAGO_OTRO,
    MOTIVO_REGLA_SERVICIO,
    MOTIVO_RESPONDIO_NO,
    MOTIVOS_GUARDADOS,
    MOTIVO_SUSCRIPCION,
    MOTIVO_VINCULO_INACTIVO,
    PREGUNTA_CAMBIAR_VALOR,
    PREGUNTA_FALTA_DATO,
    RESULTADO_ANOTADO,
    RESULTADO_NO_ANOTADO,
    RESULTADO_PREGUNTA,
    RESULTADO_REEMPLAZADO,
    RESULTADO_REENVIADO,
    RESULTADO_RESPONDIDO,
    AVISOS_CADA_GASTO,
    AVISOS_RESUMEN,
    VINCULO_ACTIVO,
    VINCULO_CONDUCTOR,
    VINCULO_USUARIO,
    TelegramAvisoViaje,
    TelegramMensaje,
    TelegramVinculo,
)
from app.modules.telegram.montos import montos_en_texto
from app.modules.telegram.vinculos_service import (
    bot_bloqueado,
    contexto_conductor,
    contexto_de_usuario,
    suscripcion_bloqueada,
    usuario_con_acceso,
    viajes_de,
    viajes_en_curso_de,
)
from app.modules.clientes.models import Cliente
from app.modules.transporte.models import (
    CATEGORIA_VIATICOS,
    ESTADO_VIAJE_EN_CURSO,
    ESTADO_VIAJE_FINALIZADO,
    ORIGEN_GASTO_TELEGRAM,
    PAGADOR_PROVEEDOR,
    VehiculoGasto,
    Viaje,
    ViajeServicio,
    ViajeViatico,
)
from app.modules.transporte.schemas import LineaServicioIn, ViajeGastoCreate, ViajeServicioCreate
from app.modules.transporte.service import (
    OBSERVACION_PAGO_DE_CONTADO,
    VehiculoGastoService,
    ViajeServicioService,
)
from app.modules.transporte.viaticos_schemas import ViaticoGastoCreate, ViaticoGastoUpdate
from app.modules.transporte.viaticos_service import ViaticosService
from app.utils.files import borrar_subida

logger = get_logger("telegram.anotador")

# Lo que hace que un servicio de transporte rechace un gasto: se le dice al conductor el
# mensaje del servicio y el mensaje queda 'no_anotado' (§2.5).
ERRORES_DEL_SERVICIO = (BusinessError, ConflictError, NotFoundError)

HORAS_PREGUNTA = procesador.HORAS_PREGUNTA_ABIERTA  # U7
HORAS_FALTA_DATO = procesador.HORAS_FALTA_DATO  # U3
HORAS_DESHACER_CONDUCTOR = 48  # A6
MAX_ANOTACIONES_PARA_CORREGIR = 3  # U6
MAX_BOTONES_VIAJE_DUENO = 3  # U0
MAX_LARGO_BOTON = 48  # lo que cabe en un botón de Telegram sin que se corte feo
# Un segundo gasto sin viaje del mismo conductor dentro de estas horas le llega al dueño
# sin sonido: ya sabe que tiene que crear el viaje (U4).
HORAS_REENVIO_SIN_SONIDO = 6
# En `respuestas` del mensaje: los gastos que el dueño anotó con [Anotar fiado en #12].
RESPUESTA_FIADO_ANOTADO = "fiado_anotado"
# En `respuestas` del mensaje: el flete (ViajeServicio) que se anotó con [Anotar].
RESPUESTA_FLETE_ANOTADO = "flete_anotado"
MAX_CLIENTES_PARA_FLETE = 5000  # el directorio entero de una empresa pequeña
# La categoría de Lactis de un gasto fiado según lo que leyó la IA. Comida y hospedaje van
# como viáticos (Lactis los muestra aparte: no salieron de la plata del conductor).
CATEGORIA_DEL_FIADO = {
    "combustible": "combustible",
    "peaje": "peajes",
    "parqueadero": "parqueadero",
    "cargue_descargue": "cargue_descargue",
    "lavada": "lavada",
    "multa": "multa",
    "comida": CATEGORIA_VIATICOS,
    "hospedaje": CATEGORIA_VIATICOS,
}
# Quien puede tocar [Anotar en #12] (U0): los demás reciben el aviso sin esos botones.
ACCIONES_ANOTAR = ("crear", "editar")
# [Anotar fiado en #12] crea un gasto nuevo: solo quien puede crear en transporte.
ACCIONES_ANOTAR_FIADO = ("crear",)
CLAVE_CAMBIO = "cambio"

_EXTENSIONES = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "application/pdf": ".pdf",
}


# =================================================================== utilidades
def _utc(momento: datetime | None) -> datetime | None:
    """SQLite devuelve las fechas sin zona aunque se guardaron en UTC."""
    if momento is None:
        return None
    return momento if momento.tzinfo is not None else momento.replace(tzinfo=timezone.utc)


def _ahora() -> datetime:
    return datetime.now(timezone.utc)


def _fecha_colombia(momento: datetime | None) -> date | None:
    return textos.a_colombia(momento).date() if momento is not None else None


def corto(valor: uuid.UUID) -> str:
    """Un uuid en 22 caracteres (base64 sin relleno): dos ids no caben en hex en los 64
    bytes de un botón de Telegram."""
    return base64.urlsafe_b64encode(valor.bytes).rstrip(b"=").decode("ascii")


def de_corto(texto: str) -> uuid.UUID:
    return uuid.UUID(bytes=base64.urlsafe_b64decode(texto + "=" * (-len(texto) % 4)))


def _uuid_hex(texto: str | None) -> uuid.UUID | None:
    try:
        return uuid.UUID(hex=texto or "")
    except ValueError:
        return None


def _tomar_vinculo(db: Session, vinculo_id: uuid.UUID) -> TelegramVinculo | None:
    """El candado del conductor (A4): los mensajes de un mismo vínculo se atienden en
    fila. `populate_existing` para leer lo que dejó el otro hilo y no lo de la caché."""
    return db.scalars(
        select(TelegramVinculo)
        .where(TelegramVinculo.id == vinculo_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).first()


def _tomar_mensaje(db: Session, mensaje_id: uuid.UUID) -> TelegramMensaje | None:
    """El candado del mensaje (A5). Se toma DESPUÉS del del vínculo, siempre en ese
    orden, para que dos hilos no se esperen entre sí."""
    return db.scalars(
        select(TelegramMensaje)
        .where(TelegramMensaje.id == mensaje_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).first()


def _vinculo_vivo(vinculo: TelegramVinculo | None) -> bool:
    return vinculo is not None and vinculo.deleted_at is None and vinculo.estado == VINCULO_ACTIVO


def _gastos_del_mensaje(db: Session, mensaje_id: uuid.UUID) -> list[VehiculoGasto]:
    return list(
        db.scalars(
            select(VehiculoGasto)
            .where(VehiculoGasto.telegram_mensaje_id == mensaje_id, VehiculoGasto.deleted_at.is_(None))
            .order_by(VehiculoGasto.created_at)
            .execution_options(populate_existing=True)
        ).all()
    )


def _origen(mensaje: TelegramMensaje, bot_id: int | None = None, update_id: int | None = None):
    """El update al que se contesta (para marcarlo `respondido`)."""
    return procesador.Origen(
        bot_id if bot_id is not None else mensaje.bot_id,
        update_id if update_id is not None else mensaje.update_id,
        mensaje.chat_id,
        mensaje.telegram_message_id,
    )


# ============================================================ datos para decidir
def _candidatos(
    db: Session,
    vinculo: TelegramVinculo,
    ctx: Any,
    fecha_mensaje: date,
    respuestas: dict[str, str],
) -> list[ViajeCandidato]:
    """Los viajes del conductor (por su nombre, U0) en curso y los finalizados hace poco,
    con las cinco cifras de viáticos de la pantalla. El viaje que ya escogió (o que el
    dueño escogió con [Anotar en #12]) entra aunque esté anulado: así `decidir()` puede
    decir que se anuló en vez de volver a preguntar."""
    viajes = viajes_de(db, vinculo, (ESTADO_VIAJE_EN_CURSO, ESTADO_VIAJE_FINALIZADO))
    limite = fecha_mensaje - timedelta(days=DIAS_FINALIZADO_RECIENTE)
    elegido = _uuid_hex(respuestas.get("viaje"))
    escogidos = []
    for v in viajes:
        terminado = v.fecha_regreso or _fecha_colombia(v.updated_at)
        if v.estado == ESTADO_VIAJE_EN_CURSO or v.id == elegido or (terminado and terminado >= limite):
            escogidos.append(v)
    if elegido is not None and all(v.id != elegido for v in escogidos):
        otro = db.scalars(
            select(Viaje).where(
                Viaje.id == elegido, Viaje.empresa_id == vinculo.empresa_id, Viaje.deleted_at.is_(None)
            )
        ).first()
        if otro is not None:
            escogidos.append(otro)
    servicio = ViaticosService(db, ctx)
    candidatos = []
    for v in escogidos:
        resumen = servicio.resumen(v.id)
        candidatos.append(
            ViajeCandidato(
                id=v.id, numero=v.numero, origen=v.origen, destino=v.destino, estado=v.estado,
                fecha_salida=v.fecha_salida, resumen=textos.Saldo.de_resumen(resumen),
                fecha_regreso=v.fecha_regreso, fecha_cierre=_fecha_colombia(v.updated_at),
                tarifa_kilo=v.vehiculo.tarifa_kilo if v.vehiculo is not None else None,
            )
        )
    return candidatos


def _gastos_vigentes(db: Session, viaje_ids: Sequence[uuid.UUID]) -> list[GastoVigente]:
    """Todos los gastos vigentes de esos viajes, de cualquier origen (U10), con el
    vínculo que los mandó si vinieron por Telegram."""
    if not viaje_ids:
        return []
    filas = db.execute(
        select(VehiculoGasto, TelegramMensaje.vinculo_id)
        .outerjoin(TelegramMensaje, TelegramMensaje.id == VehiculoGasto.telegram_mensaje_id)
        .where(VehiculoGasto.viaje_id.in_(list(viaje_ids)), VehiculoGasto.deleted_at.is_(None))
        .execution_options(populate_existing=True)
    ).all()
    return [
        GastoVigente(
            viaje_id=g.viaje_id, valor=g.valor, fecha=g.fecha, concepto=g.concepto or "gasto",
            creado_en=_utc(g.created_at), vinculo_id=vinculo_id,
            # Sin la categoría leída, «¿Me lo mandó dos veces?» (U10) no salía nunca y dos
            # gastos del mismo valor de categorías distintas se preguntaban igual.
            categoria=g.categoria_leida,
        )
        for g, vinculo_id in filas
    ]


def _fuente(mensaje: TelegramMensaje, anterior: TelegramMensaje | None, reenviado: bool) -> Fuente:
    previa = None
    if anterior is not None:
        previa = Fuente(anterior.clase, anterior.texto or "", anterior.transcripcion or "")
    return Fuente(
        mensaje.clase, mensaje.texto or "", mensaje.transcripcion or "", reenviado=reenviado,
        anterior=previa,
    )


@dataclass
class Caso:
    """Todo lo que hace falta para decidir y aplicar UN mensaje dentro de la
    transacción. `archivo` son los bytes que se guardan como foto (la imagen ya reducida
    o el PDF), si los hay."""

    vinculo: TelegramVinculo
    mensaje: TelegramMensaje
    ctx: Any
    empresa: str
    fuente: Fuente
    candidatos: list[ViajeCandidato]
    archivo: bytes | None = None
    archivo_tipo: str | None = None
    anterior: TelegramMensaje | None = None
    escritos: list[str] = field(default_factory=list)  # rutas de fotos guardadas (A12)
    # Lo que escribió (o dijo) para contestar la pregunta en vez de tocar el botón: «25 mil»
    # a «¿Cuánto fue?». Va en el mensaje original para que se vea de dónde salió la cifra.
    respuesta_escrita: str | None = None
    # Mensajes de Telegram que hay que editar DESPUÉS del commit (`avisos.aplicar_ediciones`).
    ediciones: list[dict] = field(default_factory=list)

    @property
    def fecha_mensaje(self) -> date:
        return _fecha_colombia(self.mensaje.fecha_mensaje)


def _armar_caso(
    db: Session,
    vinculo: TelegramVinculo,
    mensaje: TelegramMensaje,
    *,
    anterior: TelegramMensaje | None,
    archivo: bytes | None,
    archivo_tipo: str | None,
) -> Caso:
    ctx = contexto_conductor(vinculo)
    respuestas = dict(mensaje.respuestas or {})
    # Si el mensaje era reenviado, la primera pregunta fue esa (A14) y su respuesta quedó
    # guardada: así se sabe al volver a decidir sin guardar otra columna.
    reenviado = "reenviado" in respuestas or (mensaje.pregunta or {}).get("clave") == "reenviado"
    fecha = _fecha_colombia(mensaje.fecha_mensaje)
    return Caso(
        vinculo=vinculo,
        mensaje=mensaje,
        ctx=ctx,
        empresa=procesador._nombre_empresa(db, vinculo.empresa_id),
        fuente=_fuente(mensaje, anterior, reenviado),
        candidatos=_candidatos(db, vinculo, ctx, fecha, respuestas),
        archivo=archivo,
        archivo_tipo=archivo_tipo,
        anterior=anterior,
    )


def _clientes(db: Session, empresa_id: uuid.UUID) -> list[ClienteCandidato]:
    """El directorio de clientes de la empresa, para reconocer el cliente de un flete."""
    filas = db.execute(
        select(Cliente.id, Cliente.nombre)
        .where(Cliente.empresa_id == empresa_id, Cliente.deleted_at.is_(None))
        .order_by(Cliente.nombre)
        .limit(MAX_CLIENTES_PARA_FLETE)
    ).all()
    return [ClienteCandidato(id=i, nombre=n) for i, n in filas if n]


def _es_flete(mensaje: TelegramMensaje) -> bool:
    return str((mensaje.lectura or {}).get("tipo") or "").strip().casefold() == TIPO_FLETE


def _decidir(db: Session, caso: Caso, *, reenviado: bool | None = None) -> Decision:
    mensaje = caso.mensaje
    fuente = caso.fuente
    if reenviado is not None and reenviado != fuente.reenviado:
        fuente = Fuente(fuente.clase, fuente.texto, fuente.transcripcion, reenviado, fuente.anterior)
        caso.fuente = fuente
    return decidir(
        EntradaDecision(
            lectura=mensaje.lectura or {},
            fuente=fuente,
            fecha_mensaje=caso.fecha_mensaje,
            momento_mensaje=_utc(mensaje.fecha_mensaje),
            vinculo_id=caso.vinculo.id,
            candidatos=caso.candidatos,
            gastos_vigentes=_gastos_vigentes(db, [c.id for c in caso.candidatos]),
            respuestas=dict(mensaje.respuestas or {}),
            n_pregunta=mensaje.n_pregunta or 0,
            topes=Topes.desde_settings(),
            empresa=caso.empresa,
            fecha_gasto=_fecha_colombia(caso.anterior.fecha_mensaje) if caso.anterior is not None else None,
            clientes=_clientes(db, caso.vinculo.empresa_id) if _es_flete(mensaje) else (),
        )
    )


# ===================================================================== aplicar
def _aplicar(db: Session, caso: Caso, decision: Decision) -> None:
    """Escribe la decisión: la plata (si es Anotar), el estado del mensaje y su bandeja
    de salida. No hace commit; un error del servicio sale tal cual (rollback de todo)."""
    mensaje, vinculo = caso.mensaje, caso.vinculo
    if not isinstance(decision, Preguntar) and vinculo.pregunta_pendiente_id == mensaje.id:
        vinculo.pregunta_pendiente_id = None
    if isinstance(decision, Anotar):
        _anotar(db, caso, decision)
    elif isinstance(decision, AnotarFlete):
        _anotar_flete(db, caso, decision)
    elif isinstance(decision, Preguntar):
        _preguntar(caso, decision)
    elif isinstance(decision, Reenviar):
        _reenviar(db, caso, decision)
    elif isinstance(decision, FinDeViaje):
        _fin_de_viaje(db, caso, decision)
    else:
        _responder(db, caso, decision)


def _al_conductor(caso: Caso, texto: str, *, clave: str, botones=None) -> dict:
    """La entrada para el conductor: va como respuesta a su mensaje (reply), para que
    sepa de cuál se le habla."""
    return avisos.entrada(
        avisos.ROL_CONDUCTOR, caso.mensaje.chat_id, texto, clave=clave, botones=botones,
        responder_a=caso.mensaje.telegram_message_id, vinculo_id=caso.vinculo.id,
    )


def _mensaje_original(caso: Caso) -> str:
    """Lo que mandó (≤1.000), con el mensaje anterior delante si este lo completó."""
    m = caso.mensaje
    actual = textos.mensaje_original(m.clase, m.texto, m.transcripcion)
    if caso.respuesta_escrita:
        actual = f"{actual} / {caso.respuesta_escrita}"
    if caso.anterior is None:
        return textos.recortar(actual, textos.LARGO_MENSAJE_ORIGINAL)
    previo = textos.mensaje_original(caso.anterior.clase, caso.anterior.texto, caso.anterior.transcripcion)
    return textos.recortar(f"{previo} / {actual}", textos.LARGO_MENSAJE_ORIGINAL)


def _anotar(db: Session, caso: Caso, decision: Anotar) -> None:
    mensaje, vinculo, viaje = caso.mensaje, caso.vinculo, decision.viaje
    servicio = ViaticosService(db, caso.ctx)
    original = _mensaje_original(caso)
    creados = []
    for g in decision.gastos:
        creados.append(
            servicio.anotar_gasto(
                viaje.id,
                ViaticoGastoCreate(fecha=g.fecha, concepto=g.concepto, valor=Decimal(g.valor)),
                origen={
                    "origen": ORIGEN_GASTO_TELEGRAM,
                    "telegram_mensaje_id": mensaje.id,
                    "reportado_por": vinculo.conductor_nombre,
                    "mensaje_original": original,
                    "categoria_leida": g.categoria_leida,
                },
            )
        )
    foto_no_guardada = False
    if caso.archivo is not None:
        foto_no_guardada = not _guardar_foto(db, servicio, viaje.id, creados, caso)
    mensaje.resultado = RESULTADO_ANOTADO
    mensaje.motivo = None
    mensaje.viaje_id = viaje.id
    _cerrar_guardados_de_la_misma_foto(db, caso)

    saldo = textos.Saldo.de_resumen(servicio.resumen(viaje.id))
    gastos_txt = [
        textos.GastoTxt(g.concepto_leido or g.concepto, g.valor, g.fecha, g.lugar) for g in decision.gastos
    ]
    # El número del viaje solo si hace falta: tiene varios en curso, el viaje ya terminó
    # o no es el suyo (lo escogió el dueño con [Anotar en #12]).
    propios = [v.id for v in viajes_en_curso_de(db, vinculo)]
    nombrar = viaje.estado != ESTADO_VIAJE_EN_CURSO or propios != [viaje.id]
    clase = mensaje.clase
    if clase in (CLASE_FOTO, CLASE_DOCUMENTO) and not any(g.del_recibo for g in decision.gastos):
        # La cifra la escribió él (el recibo no se leía): «Del recibo: total …» sería falso.
        clase = CLASE_TEXTO
    confirmacion = textos.confirmacion_anotado(
        gastos_txt, saldo, caso.empresa, caso.fecha_mensaje, clase,
        viaje_numero=viaje.numero if nombrar else None, foto_no_guardada=foto_no_guardada,
    )
    fiados = [(f.concepto, f.valor_cop) for f in decision.fiados]
    # Si todo lo fiado tiene valor, un botón para anotarlo en este mismo viaje.
    botones_fiado = (
        _botones_fiado(mensaje, [viaje]) if fiados and fiados_para_anotar(mensaje.lectura) else None
    )
    usted_anota = botones_fiado is not None and _quien_manda_anota_fiados(db, vinculo)
    if fiados:
        confirmacion += "\n" + textos.fiados_aparte(fiados, usted_anota=usted_anota)
    aviso = textos.aviso_dueno_anotado(
        vinculo.conductor_nombre, viaje.numero, gastos_txt, saldo, caso.fecha_mensaje,
        mensaje.clase, mensaje.texto, mensaje.transcripcion,
    )
    avisos.agregar(
        mensaje,
        [
            _al_conductor(
                caso, confirmacion, clave=avisos.CLAVE_CONFIRMACION,
                # En un viaje que no está en curso el conductor ya no puede deshacer (A6):
                # ese botón siempre le diría que no.
                botones=(
                    avisos.botones_confirmacion(mensaje.id, viaje.id)
                    if viaje.estado == ESTADO_VIAJE_EN_CURSO
                    else [[avisos.boton_ver(viaje.id)]]
                ),
            ),
            *avisos.avisos_de_gasto(
                db, vinculo.empresa_id, aviso, mensaje_id=mensaje.id, viaje_id=viaje.id,
                excluir_telegram_user_id=vinculo.telegram_user_id,
            ),
        ],
    )
    if fiados:
        # Lo fiado del mismo mensaje lo tiene que anotar el dueño: aviso con sonido (U4).
        botones = botones_fiado

        def fiado(con_boton: bool) -> str:
            return textos.aviso_dueno_fiados_aparte(
                vinculo.conductor_nombre, fiados, mensaje.clase, mensaje.texto, mensaje.transcripcion,
                con_boton_fiado=con_boton,
            )

        propio = (
            [_al_conductor(caso, textos.fiado_lo_anota_usted(), clave=avisos.CLAVE_AVISO_FIADO,
                           botones=botones)]
            if usted_anota else []
        )
        avisos.agregar(
            mensaje,
            [
                *propio,
                *avisos.avisos_de_accion(
                    db, vinculo.empresa_id, fiado(botones is not None), botones=botones,
                    excluir_telegram_user_id=vinculo.telegram_user_id,
                    botones_si_puede=ACCIONES_ANOTAR_FIADO, texto_sin_botones=fiado(False),
                    copiar_de=_copia_del_mensaje(mensaje), clave=avisos.CLAVE_AVISO_FIADO,
                ),
            ],
        )
        avisos.notificar_usuarios(
            db, vinculo.empresa_id, fiado(False), f"tg:{mensaje.id}:fiado", autor_id=vinculo.id
        )


def _payload_flete(caso: Caso, decision: AnotarFlete) -> ViajeServicioCreate:
    """Lo que se le manda a Lactis, igual que si lo hubieran llenado en la pantalla. En
    observaciones queda de dónde salió (quién y qué mandó)."""
    observaciones = textos.recortar(
        f"Por Telegram, {caso.vinculo.conductor_nombre}: {_mensaje_original(caso)}", 500
    )
    try:
        if decision.queso_propio:
            linea = decision.lineas[0]
            return ViajeServicioCreate(
                sentido=decision.sentido, tipo_cobro="por_kilo", es_interno=True,
                descripcion=linea.descripcion, kilos=linea.cantidad, tarifa_kilo=linea.precio,
                observaciones=observaciones,
            )
        return ViajeServicioCreate(
            sentido=decision.sentido,
            cliente_id=decision.cliente_id,
            cliente_nombre=None if decision.cliente_id else decision.cliente_nombre,
            lineas=[
                LineaServicioIn(
                    descripcion=x.descripcion, unidad=x.unidad, cantidad=x.cantidad,
                    precio_unitario=x.precio,
                )
                for x in decision.lineas
            ],
            observaciones=observaciones,
            pagado_de_contado=decision.de_contado,
        )
    except ValidationError as exc:
        # Una cifra fuera de lo que Lactis acepta (demasiados dígitos): se le dice como
        # cualquier otra regla del servicio, sin anotar nada.
        raise BusinessError("Lactis no aceptó uno de los datos del flete: revíselo y mándemelo otra vez") from exc


def _anotar_flete(db: Session, caso: Caso, decision: AnotarFlete) -> None:
    """[Anotar] en el resumen del flete: lo crea en el viaje (con el conductor como autor,
    como un gasto del bot), le confirma con [Deshacer] [Ver en Lactis] y avisa al dueño."""
    mensaje, vinculo, viaje = caso.mensaje, caso.vinculo, decision.viaje
    flete = ViajeServicioService(db, caso.ctx).crear_en_viaje(viaje.id, _payload_flete(caso, decision))
    mensaje.resultado = RESULTADO_ANOTADO
    mensaje.motivo = None
    mensaje.viaje_id = viaje.id
    mensaje.respuestas = {**(mensaje.respuestas or {}), RESPUESTA_FLETE_ANOTADO: flete.id.hex}

    total = Decimal(flete.valor_total)
    lineas = [x.txt for x in decision.lineas]
    confirmacion = textos.confirmacion_flete(
        viaje.numero, decision.sentido, decision.cliente_nombre, total,
        de_contado=decision.de_contado, queso_propio=decision.queso_propio,
    )
    aviso = textos.aviso_dueno_flete(
        vinculo.conductor_nombre, viaje.numero, decision.sentido, decision.cliente_nombre, lineas, total,
        de_contado=decision.de_contado, ocasional=decision.ocasional, queso_propio=decision.queso_propio,
    )
    avisos.agregar(
        mensaje,
        [
            _al_conductor(
                caso, confirmacion, clave=avisos.CLAVE_CONFIRMACION,
                botones=[[avisos.boton_deshacer(mensaje.id), avisos.boton_ver_viaje(viaje.id)]],
            ),
            *avisos.avisos_de_gasto(
                db, vinculo.empresa_id, aviso, mensaje_id=mensaje.id, viaje_id=viaje.id,
                excluir_telegram_user_id=vinculo.telegram_user_id,
                modos=(AVISOS_CADA_GASTO, AVISOS_RESUMEN), ver=avisos.boton_ver_viaje,
            ),
        ],
    )


def flete_del_mensaje(db: Session, mensaje: TelegramMensaje) -> ViajeServicio | None:
    """El flete que anotó este mensaje, si sigue vivo (en Lactis se borra de verdad)."""
    flete_id = _uuid_hex((mensaje.respuestas or {}).get(RESPUESTA_FLETE_ANOTADO))
    if flete_id is None:
        return None
    flete = db.get(ViajeServicio, flete_id, populate_existing=True)
    if flete is None or flete.empresa_id != mensaje.empresa_id or flete.deleted_at is not None:
        return None
    return flete


def es_mensaje_de_flete(mensaje: TelegramMensaje) -> bool:
    return RESPUESTA_FLETE_ANOTADO in (mensaje.respuestas or {})


def _abono_automatico(abono: Any, vinculo_id: uuid.UUID) -> bool:
    """El abono que crea Lactis solo al anotar un flete de contado (no uno de verdad)."""
    return abono.observaciones == OBSERVACION_PAGO_DE_CONTADO and abono.created_by == vinculo_id


def conductor_no_puede_tocar_flete(
    db: Session, vinculo: TelegramVinculo, mensaje: TelegramMensaje, flete: ViajeServicio | None,
    ahora: datetime | None = None,
) -> bool:
    """Las mismas reglas del gasto (A6) para un flete: vínculo activo, suscripción al día,
    ≤48 h, viaje en curso y nadie lo tocó en Lactis (ni le registró un abono)."""
    ahora = ahora or _ahora()
    if not _vinculo_vivo(vinculo) or vinculo.id != mensaje.vinculo_id:
        return True
    if bot_bloqueado(db, mensaje.empresa_id):
        return True
    viaje = db.get(Viaje, mensaje.viaje_id) if mensaje.viaje_id else None
    if viaje is None or viaje.estado != ESTADO_VIAJE_EN_CURSO or viaje.deleted_at is not None:
        return True
    if flete is None:
        return False  # ya lo quitaron en Lactis: el Deshacer solo lo dice
    if ahora - _utc(flete.created_at) > timedelta(hours=HORAS_DESHACER_CONDUCTOR):
        return True
    if flete.updated_by not in (None, vinculo.id):
        return True
    return any(not _abono_automatico(a, vinculo.id) for a in flete.abonos)


def quitar_flete(db: Session, ctx: Any, flete: ViajeServicio, vinculo_id: uuid.UUID) -> None:
    """Quita el flete como lo haría Lactis: primero el abono automático del contado (si
    lo hay) y después el flete. Si tiene otros abonos, Lactis no deja y el error sube."""
    servicio = ViajeServicioService(db, ctx)
    for abono in list(flete.abonos):
        if _abono_automatico(abono, vinculo_id):
            servicio.eliminar_abono(flete.id, abono.id)
    servicio.eliminar_en_viaje(flete.viaje_id, flete.id)


def _cerrar_guardados_de_la_misma_foto(db: Session, caso: Caso) -> None:
    """A4: si esta MISMA foto (mismo archivo de Telegram) quedó guardada antes sin
    anotar (sin viaje), ese guardado ya no se ofrece ni al conductor (U7) ni al dueño
    (U0): anotarlo otra vez dejaría el gasto doble. El aviso del dueño se edita después
    del commit."""
    mensaje = caso.mensaje
    if not mensaje.archivo_unique_id:
        return
    guardados = db.scalars(
        select(TelegramMensaje)
        .where(
            TelegramMensaje.empresa_id == mensaje.empresa_id,
            TelegramMensaje.archivo_unique_id == mensaje.archivo_unique_id,
            TelegramMensaje.id != mensaje.id,
            TelegramMensaje.resultado == RESULTADO_REENVIADO,
            TelegramMensaje.motivo.in_(MOTIVOS_GUARDADOS),
        )
        .with_for_update()
    ).all()
    for guardado in guardados:
        guardado.resultado = RESULTADO_NO_ANOTADO
        guardado.motivo = MOTIVO_ERA_EL_MISMO
        caso.ediciones += avisos.marcar_entradas(
            guardado, textos.marca_foto_ya_anotada, solo_rol=avisos.ROL_DUENO
        )


def _guardar_foto(
    db: Session, servicio: ViaticosService, viaje_id: uuid.UUID, gastos: list[VehiculoGasto], caso: Caso
) -> bool:
    """A12: la foto va DESPUÉS de los gastos y en un savepoint. Si no se puede guardar
    (disco, extensión, tamaño), el gasto se queda sin foto y la confirmación lo dice;
    nunca se pierde el gasto por la foto. Cada gasto lleva su copia (§2.5)."""
    extension = _EXTENSIONES.get(caso.archivo_tipo or "")
    if extension is None:
        return False
    for gasto in gastos:
        try:
            with db.begin_nested():
                archivo = UploadFile(file=io.BytesIO(caso.archivo), filename=f"recibo{extension}")
                servicio.subir_foto(viaje_id, gasto.id, archivo)
        except (OSError, AppException) as exc:
            logger.warning("Telegram: no se pudo guardar la foto del recibo (%s)", type(exc).__name__)
            return False
        if gasto.adjunto_url:
            caso.escritos.append(gasto.adjunto_url)
    return True


def _borrar_escritos(caso: Caso | None) -> None:
    """A12: si la transacción grande se revierte, la foto que alcanzó a guardarse no
    puede quedar huérfana (en el disco o en R2)."""
    if caso is None:
        return
    for ruta in caso.escritos:
        borrar_subida(ruta)
    caso.escritos.clear()


def botones_de_pregunta(mensaje_id: uuid.UUID, pregunta: Pregunta) -> list[list[dict]] | None:
    """Un botón por opción. Dos opciones cortas («Sí» / «No») van en una fila; las
    demás, una por fila para que se lean completas en el celular."""
    if not pregunta.opciones:
        return None
    botones = [
        {"text": o.etiqueta, "callback_data": avisos.callback_pregunta(mensaje_id, pregunta.n, i)}
        for i, o in enumerate(pregunta.opciones)
    ]
    if len(botones) == 2 and all(len(b["text"]) <= 20 for b in botones):
        return [botones]
    return [[b] for b in botones]


def _preguntar(caso: Caso, decision: Preguntar) -> None:
    mensaje, pregunta = caso.mensaje, decision.pregunta
    mensaje.resultado = RESULTADO_PREGUNTA
    mensaje.motivo = None
    mensaje.pregunta = pregunta.a_dict()
    mensaje.n_pregunta = pregunta.n
    if decision.viaje is not None:
        mensaje.viaje_id = decision.viaje.id
    if pregunta.clase == PREGUNTA_FALTA_DATO:
        caso.vinculo.pregunta_pendiente_id = mensaje.id  # §1.6 paso 8: la continuación
    elif caso.vinculo.pregunta_pendiente_id == mensaje.id:
        caso.vinculo.pregunta_pendiente_id = None
    avisos.agregar(
        mensaje,
        [_al_conductor(caso, pregunta.texto, clave=avisos.CLAVE_PREGUNTA,
                       botones=botones_de_pregunta(mensaje.id, pregunta))],
    )


def _viajes_en_curso_de_la_empresa(db: Session, empresa_id: uuid.UUID) -> list[Viaje]:
    return list(
        db.scalars(
            select(Viaje)
            .where(
                Viaje.empresa_id == empresa_id,
                Viaje.deleted_at.is_(None),
                Viaje.estado == ESTADO_VIAJE_EN_CURSO,
                # Sin conductor, Lactis no deja anotar gastos de viaje: el botón siempre
                # fallaría.
                func.length(func.trim(func.coalesce(Viaje.conductor_nombre, ""))) > 0,
            )
            .order_by(Viaje.fecha_salida.desc(), Viaje.numero.desc())
            .limit(MAX_BOTONES_VIAJE_DUENO)
        ).all()
    )


def _reenvio_reciente(db: Session, mensaje: TelegramMensaje, vinculo: TelegramVinculo) -> bool:
    """Si ya hubo, en las últimas HORAS_REENVIO_SIN_SONIDO, otro gasto suyo guardado sin
    viaje (el dueño ya recibió la alarma con sonido)."""
    return db.scalar(
        select(TelegramMensaje.id)
        .where(
            TelegramMensaje.vinculo_id == vinculo.id,
            TelegramMensaje.id != mensaje.id,
            TelegramMensaje.resultado == RESULTADO_REENVIADO,
            TelegramMensaje.motivo.in_(MOTIVOS_GUARDADOS),
            TelegramMensaje.created_at >= _ahora() - timedelta(hours=HORAS_REENVIO_SIN_SONIDO),
        )
        .limit(1)
    ) is not None


def _reenviar(db: Session, caso: Caso, decision: Reenviar, detalle: str | None = None) -> None:
    """No se anota y el dueño se entera con sonido (U4) y en la campanita (A15). Sin
    viaje (o si el conductor dijo que no es de sus viajes en curso), el dueño que puede
    anotar tiene un botón por viaje en curso para anotarlo ahí (U0); el mensaje queda
    guardado con su lectura para el barrido (U7). El segundo de esos gastos en pocas
    horas le llega sin sonido."""
    mensaje, vinculo = caso.mensaje, caso.vinculo
    mensaje.resultado = RESULTADO_REENVIADO
    mensaje.motivo = decision.motivo
    if decision.viaje is not None:
        mensaje.viaje_id = decision.viaje.id
    guardado = decision.motivo in MOTIVOS_GUARDADOS
    fiado = decision.motivo == MOTIVO_FIADO_O_PAGO_OTRO
    botones = None
    if guardado:
        botones = [
            [{
                "text": textos.recortar(textos.boton_anotar_en_viaje(v.numero, v.destino), MAX_LARGO_BOTON),
                "callback_data": f"{avisos.PREFIJO_ANOTAR_EN_VIAJE}:{mensaje.id.hex}:{corto(v.id)}",
            }]
            for v in _viajes_en_curso_de_la_empresa(db, vinculo.empresa_id)
        ] or None
    elif fiado and fiados_para_anotar(mensaje.lectura):
        propios = viajes_en_curso_de(db, vinculo)[:MAX_BOTONES_VIAJE_DUENO]
        botones = _botones_fiado(mensaje, propios or _viajes_en_curso_de_la_empresa(db, vinculo.empresa_id))

    def texto(con_botones: bool) -> str:
        return textos.aviso_dueno_reenvio(
            vinculo.conductor_nombre, decision.motivo, mensaje.clase, mensaje.texto, mensaje.transcripcion,
            conductor_nombre=vinculo.conductor_nombre, detalle=detalle or decision.detalle,
            viaje_numero=decision.viaje.numero if decision.viaje is not None else None,
            con_botones_de_viaje=con_botones and guardado,
            con_boton_fiado=con_botones and fiado,
        )

    sin_botones = texto(False)
    silencioso = guardado and _reenvio_reciente(db, mensaje, vinculo)
    respuesta = _al_conductor(caso, decision.texto_conductor, clave=avisos.CLAVE_RESPUESTA)
    if fiado and botones is not None and _quien_manda_anota_fiados(db, vinculo):
        respuesta = _al_conductor(
            caso, textos.fiado_lo_anota_usted(), clave=avisos.CLAVE_AVISO_FIADO, botones=botones
        )
    avisos.agregar(
        mensaje,
        [
            respuesta,
            *avisos.avisos_de_accion(
                db, vinculo.empresa_id, texto(botones is not None), botones=botones,
                excluir_telegram_user_id=vinculo.telegram_user_id,
                botones_si_puede=ACCIONES_ANOTAR_FIADO if fiado else ACCIONES_ANOTAR,
                texto_sin_botones=sin_botones, silencioso=silencioso,
                copiar_de=_copia_del_mensaje(mensaje),
                clave=avisos.CLAVE_AVISO_FIADO if fiado else avisos.CLAVE_AVISO,
            ),
        ],
    )
    # En la campanita de Lactis no hay botones.
    avisos.notificar_usuarios(db, vinculo.empresa_id, sin_botones, f"tg:{mensaje.id}", autor_id=vinculo.id)


def _copia_del_mensaje(mensaje: TelegramMensaje) -> tuple[int, int] | None:
    """La foto, el PDF o la nota de voz del conductor van copiados al dueño antes del aviso:
    sin eso el aviso decía «foto del recibo» y el dueño no la veía. El texto no hace falta:
    el aviso ya lo cita."""
    if mensaje.clase == CLASE_TEXTO:
        return None
    return mensaje.chat_id, mensaje.telegram_message_id


def fiados_para_anotar(lectura: Any) -> list[GastoParaDecidir] | None:
    """Los gastos que el dueño puede anotar con [Anotar fiado en #12]: todos los que se le
    pasaron, si TODOS quedaron fiados y tienen valor. «Lo pagó otra persona» no: no se
    sabe quién ni si se le debe. Sin valor tampoco: el bot no inventa la cifra."""
    lec = lectura_desde(lectura or {})
    indices = sorted(_fiados(lec))
    if not indices:
        return None
    por_gasto = any(g.forma_pago not in ("", "no_dice") for g in lec.gastos)
    gastos = [lec.gastos[i] for i in indices]
    for g in gastos:
        forma = g.forma_pago if por_gasto else lec.forma_pago
        if forma != "fiado" or not g.valor_cop or not 0 < g.valor_cop <= VALOR_MAXIMO:
            return None
    return gastos


def _quien_manda_anota_fiados(db: Session, vinculo: TelegramVinculo) -> bool:
    """El que mandó el fiado también es dueño (maneja su propio camión, o prueba el bot):
    su Telegram tiene vínculo de dueño en la empresa y puede crear en transporte. El aviso
    de dueño no se le manda a quien mandó el mensaje, así que sin esto nunca veía el botón."""
    usuario = _dueno_del_toque(db, vinculo.telegram_user_id, vinculo.empresa_id)
    return any(usuario_con_acceso(usuario, vinculo.empresa_id, a) for a in ACCIONES_ANOTAR_FIADO)


def _botones_fiado(mensaje: TelegramMensaje, viajes: Sequence[Viaje]) -> list[list[dict]] | None:
    return [
        [{
            "text": textos.recortar(textos.boton_anotar_fiado(v.numero, v.destino), MAX_LARGO_BOTON),
            "callback_data": f"{avisos.PREFIJO_ANOTAR_FIADO}:{mensaje.id.hex}:{corto(v.id)}",
        }]
        for v in viajes[:MAX_BOTONES_VIAJE_DUENO]
    ] or None


def _fin_de_viaje(db: Session, caso: Caso, decision: FinDeViaje) -> None:
    """U9: al conductor, cómo quedaron las cuentas; al dueño, con sonido, que lo cierre.
    El aviso al dueño sale UNA vez por viaje (`telegram_avisos_viaje`) aunque el
    conductor lo diga varias veces."""
    mensaje, vinculo, viaje = caso.mensaje, caso.vinculo, decision.viaje
    mensaje.resultado = decision.resultado
    mensaje.motivo = decision.motivo
    mensaje.viaje_id = viaje.id
    if db.get(TelegramAvisoViaje, (viaje.id, AVISO_VIAJE_FIN_DEL_CONDUCTOR)) is not None:
        # Ya se le avisó al dueño (el aviso sale una vez): «Le aviso al dueño…» sería falso.
        texto = textos.fin_de_viaje_ya_avisado(viaje.numero, viaje.resumen, caso.empresa)
        avisos.agregar(mensaje, [_al_conductor(caso, texto, clave=avisos.CLAVE_RESPUESTA)])
        return
    db.add(TelegramAvisoViaje(viaje_id=viaje.id, tipo=AVISO_VIAJE_FIN_DEL_CONDUCTOR,
                              empresa_id=vinculo.empresa_id))
    texto = textos.aviso_dueno_fin_de_viaje(vinculo.conductor_nombre, viaje.numero, viaje.destino)
    entradas = [
        _al_conductor(caso, decision.texto_conductor, clave=avisos.CLAVE_RESPUESTA),
        *avisos.avisos_de_accion(
            db, vinculo.empresa_id, texto, botones=[[avisos.boton_ver(viaje.id)]],
            excluir_telegram_user_id=vinculo.telegram_user_id,
        ),
    ]
    avisos.notificar_usuarios(db, vinculo.empresa_id, texto, f"tg:{mensaje.id}", autor_id=vinculo.id)
    avisos.agregar(mensaje, entradas)


def _responder(db: Session, caso: Caso, decision: Responder) -> None:
    mensaje = caso.mensaje
    mensaje.resultado = decision.resultado
    mensaje.motivo = decision.motivo
    botones = None
    texto = decision.texto
    if decision.consulta == CONSULTA_SALDO:
        texto = procesador.texto_saldo(db, caso.vinculo)
    elif decision.consulta == CONSULTA_CORREGIR:
        texto, botones = lista_para_corregir(db, caso.vinculo, caso.fecha_mensaje)
    avisos.agregar(
        mensaje, [_al_conductor(caso, texto or textos.sin_gasto(), clave=avisos.CLAVE_RESPUESTA, botones=botones)]
    )


# =========================================================== U6: corregir fácil
def ultimas_anotaciones(
    db: Session, vinculo: TelegramVinculo, limite: int = MAX_ANOTACIONES_PARA_CORREGIR
) -> list[tuple[TelegramMensaje, list[VehiculoGasto]]]:
    """Los últimos mensajes anotados del conductor en sus viajes EN CURSO, con sus
    gastos vigentes (los que el Deshacer quitaría)."""
    return _ultimas(db, vinculo, limite)[0]


def _ultimas(
    db: Session, vinculo: TelegramVinculo, limite: int
) -> tuple[list[tuple[TelegramMensaje, list[VehiculoGasto]]], bool]:
    """Lo de `ultimas_anotaciones` y si se dejó por fuera alguna que el conductor ya no
    puede quitar (A6): con eso /deshacer no dice «No tengo gastos suyos anotados» cuando
    sí los hay."""
    viajes = [v.id for v in viajes_en_curso_de(db, vinculo)]
    if not viajes:
        return [], False
    mensajes = db.scalars(
        select(TelegramMensaje)
        .where(
            TelegramMensaje.vinculo_id == vinculo.id,
            TelegramMensaje.resultado == RESULTADO_ANOTADO,
            TelegramMensaje.viaje_id.in_(viajes),
        )
        # Desempate por el número del mensaje en el chat: crece con cada mensaje, y dos
        # anotaciones del mismo segundo no pueden salir en desorden.
        .order_by(TelegramMensaje.created_at.desc(), TelegramMensaje.telegram_message_id.desc())
        .limit(limite * 3)
    ).all()
    resultado = []
    bloqueadas = False
    for m in mensajes:
        gastos = _gastos_del_mensaje(db, m.id)
        if not gastos:
            continue
        # Lo que el conductor ya no puede quitar (A6) no se lista: el botón siempre le
        # diría que no.
        if conductor_no_puede_tocar(db, vinculo, m, gastos):
            bloqueadas = True
            continue
        resultado.append((m, gastos))
        if len(resultado) >= limite:
            break
    return resultado, bloqueadas


def lista_para_corregir(
    db: Session, vinculo: TelegramVinculo, referencia: date
) -> tuple[str, list[list[dict]] | None]:
    """U6: un botón por anotación ([Almuerzo $23.000 – hoy]); tocarlo es el Deshacer en
    dos toques (A6). Si el mensaje trajo varios gastos, el botón dice cuántos, porque el
    Deshacer los quita todos."""
    filas = []
    ultimas, bloqueadas = _ultimas(db, vinculo, MAX_ANOTACIONES_PARA_CORREGIR)
    for m, gastos in ultimas:
        total = sum((g.valor for g in gastos), Decimal(0))
        concepto = gastos[0].concepto or "gasto"
        if len(gastos) > 1:
            concepto = f"{concepto} y {len(gastos) - 1} más"
        etiqueta = textos.boton_anotacion(
            textos.recortar(concepto, 28), total, max(g.fecha for g in gastos), referencia
        )
        filas.append([{"text": etiqueta, "callback_data": f"{avisos.PREFIJO_DESHACER}:{m.id.hex}"}])
    if not filas:
        # Hay gastos suyos, pero ninguno lo puede quitar él (una entrega después, más de
        # 48 h, lo editaron en Lactis, suscripción bloqueada): decir «No tengo gastos
        # suyos» sería falso.
        if bloqueadas:
            return textos.conductor_no_puede_deshacer(), None
        return textos.sin_anotaciones_para_quitar(), None
    return textos.elegir_cual_quitar(), filas


# ============================================================= mensaje nuevo
def _continuacion(db: Session, entrante: Any, lectura: dict) -> TelegramMensaje | None:
    """§1.6 paso 8: el mensaje con la pregunta falta_dato que este completa, si lo
    completa (reply a la pregunta o Claude dijo que sí)."""
    if entrante.anterior_id is None:
        return None
    if not (lectura.get("completa_anterior") or entrante.responde_a_anterior):
        return None
    anterior = db.get(TelegramMensaje, entrante.anterior_id)
    if anterior is None or anterior.resultado != RESULTADO_PREGUNTA or anterior.vinculo_id != entrante.vinculo_id:
        return None
    # La continuación REEMPLAZA al anterior: la lectura tiene que traer sus gastos y los
    # nuevos juntos. Si trae menos gastos de los que tenía el anterior (un reply con otro
    # gasto aparte, «el parqueadero fue 8 mil», leído sin juntar), tomarla como
    # continuación borraba en silencio el almuerzo del anterior: se lee como mensaje nuevo
    # y la pregunta del anterior sigue abierta.
    previos = len((anterior.lectura or {}).get("gastos") or [])
    if len(lectura.get("gastos") or []) < previos:
        return None
    # Igual con un flete a medias: si lo que llegó no es ese flete (un gasto, otra cosa),
    # se lee aparte y la pregunta del flete sigue abierta. Si no, el flete se perdía
    # callado (quedaba «reemplazado» por un mensaje sin él).
    if _es_flete(anterior) and str(lectura.get("tipo") or "").strip().casefold() != TIPO_FLETE:
        return None
    return anterior


def _archivo_de(cliente: Any, file_id: str | None) -> tuple[bytes | None, str | None]:
    """Vuelve a bajar la foto o el PDF de un mensaje (para guardarlo al anotar una
    continuación o una respuesta). Es de mejor esfuerzo: sin él se anota sin foto."""
    if not file_id:
        return None, None
    try:
        datos = procesador._bajar(cliente, file_id, procesador.MAX_BYTES_FOTO)
    except Exception as exc:  # noqa: BLE001 - la foto nunca tumba el gasto
        logger.info("Telegram: no se pudo volver a bajar el archivo (%s)", type(exc).__name__)
        return None, None
    if datos is None:
        return None, None
    if datos.startswith(b"%PDF"):
        return datos, "application/pdf"
    lista = procesador._imagen_lista(datos)
    return lista if lista is not None else (None, None)


def _misma_foto(db: Session, mensaje: TelegramMensaje) -> TelegramMensaje | None:
    """A4: otro mensaje de la empresa con el mismo archivo de Telegram, ya anotado o
    con una pregunta abierta (las dos fotos llegaron casi juntas)."""
    if not mensaje.archivo_unique_id:
        return None
    return db.scalars(
        select(TelegramMensaje)
        .where(
            TelegramMensaje.empresa_id == mensaje.empresa_id,
            TelegramMensaje.archivo_unique_id == mensaje.archivo_unique_id,
            TelegramMensaje.id != mensaje.id,
            TelegramMensaje.resultado.in_((RESULTADO_ANOTADO, RESULTADO_PREGUNTA)),
        )
        .order_by(TelegramMensaje.created_at)
    ).first()


def _por_la_misma_foto(db: Session, caso: Caso, decision: Decision) -> Decision:
    """Si la misma foto ya quedó anotada y aun así la decisión dice «anotar» (la segunda
    lectura dio otra cifra), no se anota dos veces; si la otra está esperando respuesta,
    se le pide que conteste allá."""
    otra = _misma_foto(db, caso.mensaje)
    if otra is None or not isinstance(decision, (Anotar, Preguntar)):
        return decision
    if otra.resultado == RESULTADO_ANOTADO:
        if not isinstance(decision, Anotar):
            return decision  # ya pregunta (duplicado u otra cosa): él decide
        gastos = _gastos_del_mensaje(db, otra.id)
        if not gastos:
            return decision
        texto = textos.foto_repetida(
            _fecha_colombia(otra.created_at), caso.fecha_mensaje,
            [(g.concepto or "gasto", g.valor) for g in gastos],
        )
        return Responder(texto, resultado=RESULTADO_NO_ANOTADO, motivo=MOTIVO_ERA_EL_MISMO)
    if not (otra.pregunta or {}).get("opciones") and otra.vinculo_id == caso.vinculo.id:
        # La otra espera una respuesta ESCRITA (no se leía el total, no se sabía en qué
        # fue): mandar la misma foto otra vez, con el dato, es contestarla. Pedirle que
        # «toque un botón» que no existe lo dejaba sin salida. La otra queda reemplazada.
        otra = _tomar_mensaje(db, otra.id)
        if otra is not None and otra.resultado == RESULTADO_PREGUNTA:
            otra.resultado = RESULTADO_REEMPLAZADO
            if caso.mensaje.continua_de_id is None:
                caso.mensaje.continua_de_id = otra.id
            if caso.vinculo.pregunta_pendiente_id == otra.id:
                caso.vinculo.pregunta_pendiente_id = None
        return decision
    caso.mensaje.resultado = RESULTADO_NO_ANOTADO
    caso.mensaje.motivo = MOTIVO_ERA_EL_MISMO
    avisos.agregar(
        caso.mensaje,
        [avisos.entrada(avisos.ROL_CONDUCTOR, caso.mensaje.chat_id, textos.toque_un_boton(),
                        clave=avisos.CLAVE_RESPUESTA, responder_a=otra.respuesta_message_id,
                        vinculo_id=caso.vinculo.id)],
    )
    return None  # type: ignore[return-value]  # ya quedó escrito


def atender_mensaje_de_gasto(
    db: Session, cliente: Any, entrante: Any, lectura: Any, uso: dict | None
) -> None:
    """El punto de entrada del procesador (ver su contrato en procesador.py)."""
    lectura_dict = lectura.model_dump(mode="json") if hasattr(lectura, "model_dump") else dict(lectura)
    existente = db.scalars(
        select(TelegramMensaje).where(
            TelegramMensaje.bot_id == entrante.bot_id, TelegramMensaje.update_id == entrante.update_id
        )
    ).first()
    if existente is not None:
        # Reproceso de un update que ya quedó guardado: no se decide otra vez; solo sale
        # lo que no alcanzó a salir.
        avisos.entregar(db, cliente, existente, entrante)
        return

    anterior = _continuacion(db, entrante, lectura_dict)
    archivo, archivo_tipo = entrante.archivo, entrante.archivo_tipo
    if anterior is not None and archivo is None and anterior.archivo_file_id:
        archivo, archivo_tipo = _archivo_de(cliente, anterior.archivo_file_id)  # fuera de la transacción
    db.commit()

    caso = None
    try:
        vinculo = _tomar_vinculo(db, entrante.vinculo_id)
        if not _vinculo_vivo(vinculo):
            # Lo desvincularon mientras Claude leía: no se anota nada a su nombre ni se le
            # contesta nada que diga lo contrario. Queda registrado, sin respuesta.
            db.rollback()
            procesador.registrar_mensaje(
                db, entrante, resultado=RESULTADO_NO_ANOTADO, motivo=MOTIVO_VINCULO_INACTIVO,
                lectura=lectura_dict, uso=uso,
            )
            db.commit()
            return
        if suscripcion_bloqueada(db, vinculo.empresa_id):
            db.rollback()
            procesador._no_puedo_anotar(
                db, cliente, entrante, MOTIVO_SUSCRIPCION, textos.aviso_dueno_suscripcion()
            )
            return
        mensaje = procesador.registrar_mensaje(
            db, entrante, resultado=RESULTADO_PREGUNTA, lectura=lectura_dict, uso=uso
        )
        if anterior is not None:
            anterior = _tomar_mensaje(db, anterior.id)
            if anterior is not None and anterior.resultado == RESULTADO_PREGUNTA:
                anterior.resultado = RESULTADO_REEMPLAZADO
                mensaje.continua_de_id = anterior.id
                # Un flete a medias: lo contestado con botones (viaje, ida o regreso,
                # cliente, contado o crédito) no se vuelve a preguntar.
                siguen = respuestas_del_flete_anterior(anterior.lectura, anterior.respuestas, lectura_dict)
                if siguen:
                    mensaje.respuestas = {**(mensaje.respuestas or {}), **siguen}
                if vinculo.pregunta_pendiente_id == anterior.id:
                    vinculo.pregunta_pendiente_id = None
                if not mensaje.archivo_unique_id and anterior.archivo_unique_id:
                    mensaje.archivo_file_id = anterior.archivo_file_id
                    mensaje.archivo_unique_id = anterior.archivo_unique_id
            else:
                anterior = None
        db.flush()
        caso = _armar_caso(db, vinculo, mensaje, anterior=anterior, archivo=archivo, archivo_tipo=archivo_tipo)
        decision = _decidir(db, caso, reenviado=bool(entrante.reenviado))
        decision = _por_la_misma_foto(db, caso, decision)
        if decision is not None:
            _aplicar(db, caso, decision)
        db.commit()
    except ERRORES_DEL_SERVICIO as exc:
        db.rollback()
        _borrar_escritos(caso)
        _rechazado(db, cliente, entrante=entrante, lectura=lectura_dict, uso=uso, detalle=exc.detail)
        return
    except Exception:
        db.rollback()
        _borrar_escritos(caso)
        raise
    avisos.aplicar_ediciones(cliente, caso.ediciones)
    avisos.entregar(db, cliente, caso.mensaje, entrante)


def _rechazado(
    db: Session,
    cliente: Any,
    *,
    detalle: str,
    entrante: Any = None,
    lectura: dict | None = None,
    uso: dict | None = None,
    mensaje_id: uuid.UUID | None = None,
    origen: Any = None,
) -> None:
    """§2.5: un servicio de transporte no dejó anotar (viaje anulado mientras tanto,
    fecha futura…). Todo se revirtió; en una transacción nueva el mensaje queda
    'no_anotado' (regla_servicio), al conductor se le dice por qué y al dueño también."""
    if mensaje_id is not None:
        mensaje = db.get(TelegramMensaje, mensaje_id)
    else:
        mensaje = procesador.registrar_mensaje(
            db, entrante, resultado=RESULTADO_NO_ANOTADO, motivo=MOTIVO_REGLA_SERVICIO,
            lectura=lectura, uso=uso,
        )
    vinculo = db.get(TelegramVinculo, mensaje.vinculo_id)
    mensaje.resultado = RESULTADO_NO_ANOTADO
    mensaje.motivo = MOTIVO_REGLA_SERVICIO
    if vinculo is not None and vinculo.pregunta_pendiente_id == mensaje.id:
        vinculo.pregunta_pendiente_id = None
    texto_dueno = textos.aviso_dueno_reenvio(
        vinculo.conductor_nombre, MOTIVO_REGLA_SERVICIO, mensaje.clase, mensaje.texto,
        mensaje.transcripcion, conductor_nombre=vinculo.conductor_nombre, detalle=detalle,
    )
    avisos.agregar(
        mensaje,
        [
            avisos.entrada(avisos.ROL_CONDUCTOR, mensaje.chat_id, textos.no_lo_pude_anotar(detalle),
                           clave=avisos.CLAVE_RESPUESTA, responder_a=mensaje.telegram_message_id,
                           vinculo_id=vinculo.id),
            *avisos.avisos_de_accion(db, vinculo.empresa_id, texto_dueno,
                                     excluir_telegram_user_id=vinculo.telegram_user_id),
        ],
    )
    avisos.notificar_usuarios(db, vinculo.empresa_id, texto_dueno, f"tg:{mensaje.id}", autor_id=vinculo.id)
    db.commit()
    avisos.entregar(db, cliente, mensaje, origen or entrante)


# ======================================================== respuestas (A5, U3)
# Lo que se le contesta al toque del botón (o, si la respuesta fue escrita, al conductor).
Resultado = procesador.RespuestaCallback


def _vencida(mensaje: TelegramMensaje, pregunta: Pregunta, ahora: datetime) -> bool:
    horas = HORAS_FALTA_DATO if pregunta.clase == PREGUNTA_FALTA_DATO else HORAS_PREGUNTA
    return (_utc(mensaje.updated_at) or ahora) < ahora - timedelta(hours=horas)


def _editar_pregunta(cliente: Any, chat_id: int, message_id: int | None, texto: str, etiqueta: str) -> None:
    """La pregunta contestada queda con «Respondió: …» y sin botones."""
    if message_id is None:
        return
    try:
        cliente.editar(chat_id, message_id, textos.marca_respondio(texto, etiqueta))
    except Exception as exc:  # noqa: BLE001 - es de mejor esfuerzo
        logger.info("Telegram: no se pudo marcar la pregunta como respondida (%s)", type(exc).__name__)


def _lo_que_contesto(origen: Any) -> str | None:
    """El texto (o la transcripción) con que contestó la pregunta sin tocar el botón."""
    texto = (getattr(origen, "transcripcion", None) or getattr(origen, "texto", None) or "").strip()
    return texto or None


def resolver_respuesta(
    db: Session,
    cliente: Any,
    *,
    mensaje_id: uuid.UUID,
    n: int,
    telegram_user_id: int,
    origen: Any,
    indice: int | None = None,
    opcion: Opcion | None = None,
) -> Resultado:
    """Una respuesta a la pregunta `n` del mensaje (botón con `indice`, o escrita con
    `opcion`). Mismo camino y mismo candado para las dos (A5)."""
    previo = db.get(TelegramMensaje, mensaje_id)
    if previo is None:
        return Resultado(textos.ya_quedo_resuelto())
    archivo = archivo_tipo = None
    if previo.archivo_file_id and previo.lectura is not None and previo.resultado == RESULTADO_PREGUNTA:
        # Si la respuesta termina en anotar, la foto se guarda: se baja ANTES de abrir la
        # transacción (nada de red con candados tomados).
        archivo, archivo_tipo = _archivo_de(cliente, previo.archivo_file_id)
    vinculo_id = previo.vinculo_id
    db.commit()

    caso = None
    try:
        vinculo = _tomar_vinculo(db, vinculo_id)
        mensaje = _tomar_mensaje(db, mensaje_id)
        if mensaje is None or mensaje.resultado != RESULTADO_PREGUNTA or mensaje.n_pregunta != n:
            db.rollback()
            return Resultado(textos.ya_quedo_resuelto())
        if vinculo is None or vinculo.telegram_user_id != telegram_user_id:
            db.rollback()
            return Resultado(textos.pregunta_de_otro(), alerta=True)
        if not _vinculo_vivo(vinculo):
            empresa = procesador._nombre_empresa(db, mensaje.empresa_id)
            db.rollback()
            return Resultado(textos.ya_no_vinculado(empresa), alerta=True)
        try:
            pregunta = Pregunta.de_dict(mensaje.pregunta or {})
        except (KeyError, TypeError, ValueError):
            db.rollback()
            return Resultado(textos.ya_quedo_resuelto())
        if indice is not None:
            if not 0 <= indice < len(pregunta.opciones):
                db.rollback()
                return Resultado(textos.ya_quedo_resuelto())
            opcion = pregunta.opciones[indice]
        if opcion is None:
            db.rollback()
            return Resultado(textos.ya_quedo_resuelto())
        if _vencida(mensaje, pregunta, _ahora()):
            db.rollback()
            return Resultado(textos.pregunta_ya_vencida(), alerta=True)
        if bot_bloqueado(db, mensaje.empresa_id):  # A18 y bot apagado para la empresa
            db.rollback()
            return Resultado(textos.no_puedo_anotar_ahora(), alerta=True)

        pregunta_message_id = mensaje.respuesta_message_id
        mensaje.respuestas = registrar_respuesta(mensaje.respuestas, pregunta, opcion)
        if pregunta.clase == PREGUNTA_CAMBIAR_VALOR:
            objetivo_editar = _resolver_cambio(db, vinculo, mensaje, pregunta, opcion)
        else:
            objetivo_editar = None
            anterior = db.get(TelegramMensaje, mensaje.continua_de_id) if mensaje.continua_de_id else None
            caso = _armar_caso(db, vinculo, mensaje, anterior=anterior, archivo=archivo, archivo_tipo=archivo_tipo)
            if indice is None:  # contestó escribiendo o con una nota corta
                caso.respuesta_escrita = _lo_que_contesto(origen)
            decision = _decidir(db, caso)
            _aplicar(db, caso, decision)
        db.commit()
    except ERRORES_DEL_SERVICIO as exc:
        db.rollback()
        _borrar_escritos(caso)
        _rechazado(db, cliente, detalle=exc.detail, mensaje_id=mensaje_id, origen=origen)
        return Resultado()
    except Exception:
        db.rollback()
        _borrar_escritos(caso)
        raise
    _editar_pregunta(cliente, mensaje.chat_id, pregunta_message_id, pregunta.texto, opcion.etiqueta)
    if caso is not None:
        avisos.aplicar_ediciones(cliente, caso.ediciones)
    if objetivo_editar is not None:
        objetivo_editar(cliente)
        db.commit()
    avisos.entregar(db, cliente, mensaje, origen)
    return Resultado()


def atender_respuesta_escrita(
    db: Session, cliente: Any, entrante: Any, mensaje_id: uuid.UUID, n_pregunta: int, opcion: Opcion
) -> None:
    """U3: «sí», «el 12», «32000»… escrito (o dicho en una nota corta) contesta la
    pregunta abierta por el mismo camino del botón. Si ya no aplica, se le dice."""
    resultado = resolver_respuesta(
        db, cliente, mensaje_id=mensaje_id, n=n_pregunta, telegram_user_id=entrante.telegram_user_id,
        origen=entrante, opcion=opcion,
    )
    if resultado.texto:
        procesador.contestar(db, cliente, entrante, resultado.texto, responder=True)
    else:
        procesador.marcar_respondido(db, entrante)
        db.commit()


# ===================================================== U6: cambiar el valor
def conductor_no_puede_tocar(
    db: Session, vinculo: TelegramVinculo, mensaje: TelegramMensaje, gastos: list[VehiculoGasto],
    ahora: datetime | None = None,
) -> bool:
    """A6: el conductor solo deshace (o cambia) lo suyo si TODO se cumple: vínculo activo,
    suscripción al día, ≤48 h desde que se anotó, viaje en curso, nadie lo editó en
    Lactis y no hubo entregas ni devoluciones del viaje después. Si no, que lo corrija
    el dueño en Lactis: después de eso la plata ya se movió con esas cifras."""
    ahora = ahora or _ahora()
    if not _vinculo_vivo(vinculo) or vinculo.id != mensaje.vinculo_id:
        return True
    if bot_bloqueado(db, mensaje.empresa_id):
        return True
    viaje = db.get(Viaje, mensaje.viaje_id) if mensaje.viaje_id else None
    if viaje is None or viaje.estado != ESTADO_VIAJE_EN_CURSO or viaje.deleted_at is not None:
        return True
    if not gastos:
        return False
    anotado_en = min(_utc(g.created_at) for g in gastos)
    if ahora - anotado_en > timedelta(hours=HORAS_DESHACER_CONDUCTOR):
        return True
    # Editado en Lactis: lo tocó alguien que no es este vínculo (el bot pone el vínculo
    # como autor al crear, al subir la foto y al cambiar el valor por U6).
    if any(g.updated_by not in (None, vinculo.id) for g in gastos):
        return True
    # Las entregas y devoluciones del viaje son pocas: se comparan aquí y no en SQL, para
    # que la hora se compare como hora en cualquier motor (en SQLite se guarda como texto
    # y «17:40:01» < «17:40:01.000000»).
    creados = db.scalars(
        select(ViajeViatico.created_at).where(
            ViajeViatico.viaje_id == viaje.id, ViajeViatico.deleted_at.is_(None)
        )
    ).all()
    return any(_utc(c) > anotado_en for c in creados if c is not None)


_PALABRAS_DE_CORRECCION = frozenset(
    {"perdon", "corrijo", "corrige", "corregir", "cambie", "cambia", "cambiar", "mejor", "error",
     "equivoque", "sino", "era", "es", "fue", "no", "si", "ese", "eso", "ahi", "mal", "bien",
     "realidad", "verdad", "jefe", "patron", "y", "que"}
)


def atender_cambio_de_valor(db: Session, cliente: Any, entrante: Any, vinculo: TelegramVinculo) -> bool:
    """U6: reply a una confirmación con UN valor nuevo («eran 32 mil»), cuando ese
    mensaje anotó un solo gasto: «¿Cambio almuerzo $23.000 por $32.000?» [Sí, cambiar]
    [No]. Devuelve False si no es eso (sigue como un mensaje normal)."""
    if entrante.clase != CLASE_TEXTO or entrante.responde_a is None:
        return False
    objetivo = db.scalars(
        select(TelegramMensaje).where(
            TelegramMensaje.vinculo_id == vinculo.id,
            TelegramMensaje.resultado == RESULTADO_ANOTADO,
            TelegramMensaje.respuesta_message_id == entrante.responde_a,
        )
    ).first()
    if objetivo is None:
        return False
    gastos = _gastos_del_mensaje(db, objetivo.id)
    tramos = montos_en_texto(entrante.texto)
    if len(gastos) != 1 or len((entrante.texto or "").split()) > MAX_PALABRAS_RESPUESTA:
        return False
    if len(tramos) == 1:
        nuevo = tramos[0].valor
    elif len(tramos) == 2:
        nuevo = _el_otro_valor([t.valor for t in tramos], gastos[0].valor)
    else:
        return False
    if nuevo is None or not 1000 <= nuevo <= VALOR_MAXIMO or Decimal(nuevo) == gastos[0].valor:
        return False
    # «peaje 32 mil» como reply a «Anotado: almuerzo $23.000» es un gasto NUEVO, no el
    # valor corregido del almuerzo: una palabra que no es del gasto anotado ni de una
    # corrección («eran», «perdón», «no») dice que habla de otra cosa.
    propias = set(palabras_de(_concepto_corto(objetivo, gastos[0]))) | set(palabras_de(gastos[0].concepto))
    otras = [
        p for p in palabras_fuera_de_cifras(entrante.texto)
        if p.strip("¿?¡!.,;:") not in propias and p.strip("¿?¡!.,;:") not in _PALABRAS_DE_CORRECCION
    ]
    if otras:
        return False
    if conductor_no_puede_tocar(db, vinculo, objetivo, gastos):
        procesador.contestar(db, cliente, entrante, textos.conductor_no_puede_cambiar(), responder=True)
        return True
    gasto = gastos[0]
    concepto = _concepto_corto(objetivo, gasto)
    ptxt = textos.pregunta_cambiar_valor(concepto, gasto.valor, nuevo)
    pregunta = Pregunta(
        PREGUNTA_CAMBIAR_VALOR, str(ptxt), CLAVE_CAMBIO, 1,
        (Opcion(ptxt.opciones[0], RESP_SI, SENTIDO_SI), Opcion(ptxt.opciones[1], RESP_NO, SENTIDO_NO)),
    )
    mensaje = procesador.registrar_mensaje(db, entrante, resultado=RESULTADO_PREGUNTA)
    # Lo que se va a cambiar va con la pregunta: la respuesta no vuelve a leer nada.
    mensaje.pregunta = {
        **pregunta.a_dict(), "gasto_id": gasto.id.hex, "objetivo_id": objetivo.id.hex,
        "viejo": str(gasto.valor), "nuevo": nuevo, "concepto": concepto,
    }
    mensaje.n_pregunta = pregunta.n
    mensaje.viaje_id = objetivo.viaje_id
    caso_minimo = Caso(vinculo, mensaje, None, "", Fuente(CLASE_TEXTO), [])
    avisos.agregar(
        mensaje,
        [_al_conductor(caso_minimo, pregunta.texto, clave=avisos.CLAVE_PREGUNTA,
                       botones=botones_de_pregunta(mensaje.id, pregunta))],
    )
    db.commit()
    avisos.entregar(db, cliente, mensaje, entrante)
    return True


def _el_otro_valor(valores: list[int | None], actual: Decimal) -> int | None:
    """«era 32 no 23» contestando a «Anotado: almuerzo $23.000»: uno de los dos es el
    valor que ya está (23 o 23000) y el otro es el nuevo, dicho de la misma forma (si el
    viejo vino en miles, el nuevo también: 32 → $32.000). Si ninguno o los dos son el de
    ahora, no se sabe cuál es el nuevo: None."""
    if any(v is None for v in valores):
        return None
    iguales = {i for i, v in enumerate(valores) if Decimal(v) == actual}
    en_miles = {i for i, v in enumerate(valores) if v < 1000 and Decimal(v) * 1000 == actual}
    if len(iguales | en_miles) != 1:
        return None
    (i,) = iguales | en_miles
    otro = valores[1 - i]
    return otro * 1000 if i in en_miles and otro < 1000 else otro


def _concepto_corto(objetivo: TelegramMensaje, gasto: VehiculoGasto) -> str:
    """«almuerzo» (lo que leyó Claude) en vez de «Comida: almuerzo – Puerto Boyacá»."""
    leidos = (objetivo.lectura or {}).get("gastos") or []
    if len(leidos) == 1 and (leidos[0] or {}).get("concepto"):
        return str(leidos[0]["concepto"])
    return gasto.concepto or "el gasto"


def _resolver_cambio(
    db: Session, vinculo: TelegramVinculo, mensaje: TelegramMensaje, pregunta: Pregunta, opcion: Opcion
):
    """La respuesta a «¿Cambio X por Y?». Con «Sí» se corrige el valor por
    `ViaticosService.corregir_gasto` con las mismas reglas del Deshacer (A6). Devuelve una
    función que edita la confirmación y los avisos después del commit, o None."""
    datos = mensaje.pregunta or {}
    nuevo = int(datos.get("nuevo") or 0)
    concepto = str(datos.get("concepto") or "el gasto")
    caso = Caso(vinculo, mensaje, None, "", Fuente(CLASE_TEXTO), [])
    if opcion.valor != RESP_SI:
        mensaje.resultado = RESULTADO_NO_ANOTADO
        mensaje.motivo = MOTIVO_RESPONDIO_NO
        avisos.agregar(mensaje, [_al_conductor(caso, textos.cambio_cancelado(), clave=avisos.CLAVE_RESPUESTA)])
        return None
    objetivo = db.get(TelegramMensaje, _uuid_hex(datos.get("objetivo_id")))
    gasto = db.get(VehiculoGasto, _uuid_hex(datos.get("gasto_id")))
    if objetivo is None or gasto is None or gasto.deleted_at is not None or objetivo.resultado != RESULTADO_ANOTADO:
        mensaje.resultado = RESULTADO_NO_ANOTADO
        mensaje.motivo = MOTIVO_RESPONDIO_NO
        avisos.agregar(mensaje, [_al_conductor(caso, textos.ya_quedo_resuelto(), clave=avisos.CLAVE_RESPUESTA)])
        return None
    if conductor_no_puede_tocar(db, vinculo, objetivo, [gasto]):
        mensaje.resultado = RESULTADO_NO_ANOTADO
        mensaje.motivo = MOTIVO_RESPONDIO_NO
        avisos.agregar(mensaje, [_al_conductor(caso, textos.conductor_no_puede_cambiar(), clave=avisos.CLAVE_RESPUESTA)])
        return None
    viejo = gasto.valor
    servicio = ViaticosService(db, contexto_conductor(vinculo))
    servicio.corregir_gasto(gasto.viaje_id, gasto.id, ViaticoGastoUpdate(valor=Decimal(nuevo)))
    empresa = procesador._nombre_empresa(db, vinculo.empresa_id)
    saldo = servicio.resumen(gasto.viaje_id)
    mensaje.resultado = RESULTADO_RESPONDIDO
    mensaje.motivo = None
    texto = f"{textos.cambio_hecho(concepto, nuevo)}\n{textos.linea_saldo(saldo, empresa)}"
    quien = vinculo.conductor_nombre or "el conductor"
    viaje = db.get(Viaje, gasto.viaje_id)
    # Al dueño, como un gasto anotado (sin sonido, a quien pidió cada gasto): el conductor
    # le cambió plata y el aviso viejo ya no dice la verdad.
    aviso = textos.aviso_dueno_cambio_valor(quien, viaje.numero, concepto, viejo, nuevo, saldo)
    avisos.agregar(
        mensaje,
        [
            _al_conductor(caso, texto, clave=avisos.CLAVE_RESPUESTA),
            *avisos.avisos_de_gasto(
                db, vinculo.empresa_id, aviso, mensaje_id=objetivo.id, viaje_id=gasto.viaje_id,
                excluir_telegram_user_id=vinculo.telegram_user_id,
            ),
        ],
    )

    def editar(cliente: Any) -> None:
        objetivo.avisos = avisos.editar_entradas(
            cliente, objetivo, lambda t: textos.marca_cambiado(t, concepto, viejo, nuevo, quien),
            quitar_botones=False,
        )

    return editar


# ============================================== U0: el dueño escoge el viaje
def _vinculo_vigente_del_conductor(db: Session, vinculo_id: uuid.UUID) -> uuid.UUID:
    """El vínculo con que se anota un gasto guardado. Si el del mensaje se dio de baja
    porque el MISMO conductor vinculó otro Telegram (BAJA_REEMPLAZADO), el gasto sigue
    siendo suyo: se usa su vínculo nuevo. Antes el botón del dueño decía «Eso ya quedó
    resuelto» y el gasto quedaba sin anotar para siempre."""
    vinculo = db.get(TelegramVinculo, vinculo_id)
    if vinculo is None or vinculo.deleted_at is None or vinculo.motivo_baja != BAJA_REEMPLAZADO:
        return vinculo_id
    nuevo = db.scalars(
        select(TelegramVinculo.id).where(
            TelegramVinculo.tipo == VINCULO_CONDUCTOR,
            TelegramVinculo.empresa_id == vinculo.empresa_id,
            TelegramVinculo.conductor_clave == vinculo.conductor_clave,
            TelegramVinculo.deleted_at.is_(None),
        )
    ).first()
    return nuevo or vinculo_id


def anotar_en_viaje_por_dueno(db: Session, cliente: Any, cb: Any) -> Resultado:
    """[Anotar en #12 a Bogotá] del reenvío sin viaje (U0): el dueño (con permiso de
    crear o editar en transporte) dice en qué viaje va. Se decide con las mismas reglas,
    así que puede salir una pregunta, y esa le llega al conductor."""
    from app.modules.usuarios.models import Usuario

    try:
        mensaje_id = uuid.UUID(hex=cb.partes[1])
        viaje_id = de_corto(cb.partes[2])
    except (IndexError, ValueError):
        return Resultado(textos.ya_quedo_resuelto())
    previo = db.get(TelegramMensaje, mensaje_id)
    if previo is None:
        return Resultado(textos.ya_quedo_resuelto())
    dueno = db.scalars(
        select(TelegramVinculo).where(
            TelegramVinculo.tipo == VINCULO_USUARIO,
            TelegramVinculo.telegram_user_id == cb.telegram_user_id,
            TelegramVinculo.empresa_id == previo.empresa_id,
            TelegramVinculo.deleted_at.is_(None),
            TelegramVinculo.estado == VINCULO_ACTIVO,
        )
    ).first()
    usuario = db.get(Usuario, dueno.usuario_id) if dueno is not None else None
    if not (
        usuario_con_acceso(usuario, previo.empresa_id, "crear")
        or usuario_con_acceso(usuario, previo.empresa_id, "editar")
    ):
        return Resultado(textos.no_puede_anotar(), alerta=True)
    if bot_bloqueado(db, previo.empresa_id):
        return Resultado(textos.no_puedo_anotar_ahora(), alerta=True)
    archivo, archivo_tipo = _archivo_de(cliente, previo.archivo_file_id)
    vinculo_id = _vinculo_vigente_del_conductor(db, previo.vinculo_id)
    db.commit()

    caso = None
    try:
        vinculo = _tomar_vinculo(db, vinculo_id)
        mensaje = _tomar_mensaje(db, mensaje_id)
        if (
            mensaje is None or vinculo is None or vinculo.deleted_at is not None
            or mensaje.resultado != RESULTADO_REENVIADO or mensaje.motivo not in MOTIVOS_GUARDADOS
        ):
            db.rollback()
            return Resultado(textos.ya_quedo_resuelto())
        viaje = db.scalars(
            select(Viaje).where(
                Viaje.id == viaje_id, Viaje.empresa_id == mensaje.empresa_id, Viaje.deleted_at.is_(None)
            )
        ).first()
        if viaje is None:
            db.rollback()
            return Resultado(textos.ya_quedo_resuelto())
        mensaje.respuestas = {**(mensaje.respuestas or {}), "viaje": viaje.id.hex}
        anterior = db.get(TelegramMensaje, mensaje.continua_de_id) if mensaje.continua_de_id else None
        caso = _armar_caso(db, vinculo, mensaje, anterior=anterior, archivo=archivo, archivo_tipo=archivo_tipo)
        decision = _por_la_misma_foto(db, caso, _decidir(db, caso))  # A4
        if decision is not None:
            _aplicar(db, caso, decision)
        quien = usuario.nombre_completo
        # Los botones [Anotar en #…] ya no sirven. Se marcan aquí (sin red) y se editan
        # en Telegram después del commit: nada de red con candados tomados.
        caso.ediciones += avisos.marcar_entradas(
            mensaje, lambda t: textos.marca_anotado_por_dueno(t, viaje.numero, quien),
            solo_rol=avisos.ROL_DUENO,
        )
        db.commit()
    except ERRORES_DEL_SERVICIO as exc:
        # Lactis no lo dejó anotar en ESE viaje: no se toca nada y el gasto sigue guardado
        # para que el dueño escoja otro. Solo él se entera (el conductor no escogió nada).
        db.rollback()
        _borrar_escritos(caso)
        return Resultado(textos.no_lo_pude_anotar(exc.detail), alerta=True)
    except Exception:
        db.rollback()
        _borrar_escritos(caso)
        raise
    avisos.aplicar_ediciones(cliente, caso.ediciones)
    avisos.entregar(db, cliente, caso.mensaje)
    return Resultado()


def _dueno_del_toque(db: Session, telegram_user_id: int, empresa_id: uuid.UUID):
    """El usuario de Lactis detrás del Telegram que tocó el botón (vínculo de dueño activo
    en ESA empresa), o None."""
    from app.modules.usuarios.models import Usuario

    dueno = db.scalars(
        select(TelegramVinculo).where(
            TelegramVinculo.tipo == VINCULO_USUARIO,
            TelegramVinculo.telegram_user_id == telegram_user_id,
            TelegramVinculo.empresa_id == empresa_id,
            TelegramVinculo.deleted_at.is_(None),
            TelegramVinculo.estado == VINCULO_ACTIVO,
        )
    ).first()
    return db.get(Usuario, dueno.usuario_id) if dueno is not None else None


def _fecha_del_fiado(g: GastoParaDecidir, fecha_mensaje: date) -> date:
    """La que leyó la IA si es de antes del mensaje; si no, la del mensaje."""
    return g.fecha if g.fecha is not None and g.fecha <= fecha_mensaje else fecha_mensaje


def anotar_fiado_por_dueno(db: Session, cliente: Any, cb: Any) -> Resultado:
    """[Anotar fiado en #12] del aviso de un fiado: el dueño (con permiso de crear en
    transporte) lo anota en ese viaje como gasto fiado, es decir como deuda con quien lo
    fió (pagado_por='proveedor'). El bot no sabe quién fió: queda «Proveedor en <lugar>»
    y el aviso le pide al dueño cambiar el nombre en Lactis. No va por los
    viáticos: el conductor no puso esa plata, así que no le cambia lo que le queda.

    Queda a nombre del dueño (su contexto real) y SIN el mensaje de Telegram en el gasto:
    así el «Deshacer» y las correcciones del conductor, que van por mensaje, no lo tocan.
    La foto del recibo va de soporte. Un segundo toque (o el de otro dueño) no lo anota
    dos veces."""
    try:
        mensaje_id = uuid.UUID(hex=cb.partes[1])
        viaje_id = de_corto(cb.partes[2])
    except (IndexError, ValueError):
        return Resultado(textos.ya_quedo_resuelto())
    previo = db.get(TelegramMensaje, mensaje_id)
    if previo is None:
        return Resultado(textos.ya_quedo_resuelto())
    usuario = _dueno_del_toque(db, cb.telegram_user_id, previo.empresa_id)
    if not usuario_con_acceso(usuario, previo.empresa_id, "crear"):
        return Resultado(textos.no_puede_anotar(), alerta=True)
    if bot_bloqueado(db, previo.empresa_id):
        return Resultado(textos.no_puedo_anotar_ahora(), alerta=True)
    archivo, archivo_tipo = _archivo_de(cliente, previo.archivo_file_id)
    db.commit()

    escritos: list[str] = []
    try:
        mensaje = _tomar_mensaje(db, mensaje_id)
        fiados = fiados_para_anotar(mensaje.lectura) if mensaje is not None else None
        if mensaje is None or not fiados or (mensaje.respuestas or {}).get(RESPUESTA_FIADO_ANOTADO):
            db.rollback()
            return Resultado(textos.ya_quedo_resuelto())
        viaje = db.scalars(
            select(Viaje).where(
                Viaje.id == viaje_id, Viaje.empresa_id == mensaje.empresa_id, Viaje.deleted_at.is_(None)
            )
        ).first()
        if viaje is None:
            db.rollback()
            return Resultado(textos.ya_quedo_resuelto())
        servicio = VehiculoGastoService(db, contexto_de_usuario(usuario, mensaje.empresa_id))
        fecha_mensaje = _fecha_colombia(mensaje.fecha_mensaje)
        creados, proveedores = [], []
        for g in fiados:
            proveedor = textos.proveedor_del_fiado(g.lugar)
            creados.append(
                servicio.crear_en_viaje(
                    viaje.id,
                    ViajeGastoCreate(
                        fecha=_fecha_del_fiado(g, fecha_mensaje),
                        categoria=CATEGORIA_DEL_FIADO.get(g.categoria, "otros"),
                        concepto=textos.concepto_del_gasto(g.categoria, g.concepto, None),
                        valor=Decimal(g.valor_cop),
                        pagado_por=PAGADOR_PROVEEDOR,
                        pagado_por_nombre=proveedor,
                    ),
                )
            )
            proveedores.append(proveedor)
        extension = _EXTENSIONES.get(archivo_tipo or "") if archivo is not None else None
        if extension is not None:
            for gasto in creados:
                try:
                    with db.begin_nested():
                        servicio.guardar_foto(
                            gasto, UploadFile(file=io.BytesIO(archivo), filename=f"recibo{extension}")
                        )
                except (OSError, AppException) as exc:
                    # Sin la foto, el fiado queda anotado igual.
                    logger.warning("Telegram: no se pudo guardar la foto del fiado (%s)", type(exc).__name__)
                    break
                if gasto.adjunto_url:
                    escritos.append(gasto.adjunto_url)
        mensaje.respuestas = {
            **(mensaje.respuestas or {}), RESPUESTA_FIADO_ANOTADO: [g.id.hex for g in creados],
        }
        quien = usuario.nombre_completo
        ediciones = avisos.marcar_entradas(
            mensaje, lambda t: textos.marca_fiado_anotado(t, viaje.numero, quien, proveedores),
            claves=(avisos.CLAVE_AVISO_FIADO,),
        )
        db.commit()
    except ERRORES_DEL_SERVICIO as exc:
        # Lactis no lo dejó anotar en ESE viaje (finalizado, anulado…): no se toca nada y
        # el botón sigue ahí para otro viaje. Solo el dueño se entera.
        db.rollback()
        for ruta in escritos:
            borrar_subida(ruta)
        return Resultado(textos.no_lo_pude_anotar(exc.detail), alerta=True)
    except Exception:
        db.rollback()
        for ruta in escritos:
            borrar_subida(ruta)
        raise
    avisos.aplicar_ediciones(cliente, ediciones)
    return Resultado()


# ================================================================ callbacks
def atender_callback(db: Session, cliente: Any, cb: Any) -> Resultado:
    """Los botones de plata: dz/dz2 (Deshacer en dos toques, A6), pq (respuesta, A5) y
    av (el dueño escoge el viaje, U0). La autorización sale de `cb.telegram_user_id`
    más la base, nunca del callback_data."""
    from app.modules.telegram import barrido, deshacer

    if cb.prefijo in (avisos.PREFIJO_DESHACER, avisos.PREFIJO_DESHACER_SEGURO):
        return deshacer.atender(db, cliente, cb)
    if cb.prefijo == avisos.PREFIJO_PREGUNTA:
        try:
            mensaje_id = uuid.UUID(hex=cb.partes[1])
            n, indice = int(cb.partes[2]), int(cb.partes[3])
        except (IndexError, ValueError):
            return Resultado(textos.ya_quedo_resuelto())
        previo = db.get(TelegramMensaje, mensaje_id)
        if previo is None:
            return Resultado(textos.ya_quedo_resuelto())
        return resolver_respuesta(
            db, cliente, mensaje_id=mensaje_id, n=n, indice=indice,
            telegram_user_id=cb.telegram_user_id, origen=_origen(previo, cb.bot_id, cb.update_id),
        )
    if cb.prefijo == avisos.PREFIJO_ANOTAR_EN_VIAJE:
        return anotar_en_viaje_por_dueno(db, cliente, cb)
    if cb.prefijo == avisos.PREFIJO_ANOTAR_FIADO:
        return anotar_fiado_por_dueno(db, cliente, cb)
    if cb.prefijo == barrido.PREFIJO_GASTOS_SIN_ANOTAR:
        # U7: «¿Los anoto ahí?» que el barrido le hizo al conductor.
        return barrido.atender_gastos_sin_anotar(db, cliente, cb)
    return Resultado(textos.ya_quedo_resuelto())


def atender_correccion(db: Session, cliente: Any, entrante: Any) -> None:
    """/deshacer (U6): las últimas anotaciones con un botón cada una."""
    vinculo = db.get(TelegramVinculo, entrante.vinculo_id)
    texto, botones = lista_para_corregir(db, vinculo, entrante.fecha_mensaje)
    procesador.contestar(db, cliente, entrante, texto, botones=botones, responder=True)
