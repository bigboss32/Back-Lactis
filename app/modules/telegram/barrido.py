"""Las tareas del barrido que no atienden un update: lo que el bot hace solo, cada minuto.

POR QUÉ EXISTEN (enmiendas U7, U9 y U4): el bot no puede dejar que algo se pierda en
silencio. Un gasto que llegó sin viaje, una pregunta que el conductor nunca contestó o un
viaje que el dueño cerró en Lactis son cosas que pasan SIN que llegue un mensaje nuevo, así
que nadie las atendería si no hubiera alguien mirando de vez en cuando. Ese alguien es el
barrido de `procesador.py` (A11), que corre cada 60 s y llama estas tareas:

- `tarea_preguntas_vencidas` (U7): una pregunta sin respuesta vence (24 h; la de «falta un
  dato», 6 h, porque después de eso el bot ya no junta el mensaje que la completa). El
  mensaje queda 'no_anotado' con motivo 'pregunta_vencida' y el dueño se entera con sonido
  y en la campanita de Lactis (A15): «… y no terminó de responderme. No quedó anotado.»
- `tarea_gastos_sin_anotar` (U7): los gastos que llegaron sin viaje quedaron guardados con
  su lectura. Si el dueño crea el viaje en los 7 días siguientes, se le pregunta al
  conductor UNA vez por viaje si los anota ahí. Las respuestas llegan como botón `gs:`
  (`atender_gastos_sin_anotar`).
- `tarea_viajes_cerrados` (U9): cuando un viaje se finaliza en Lactis, el conductor recibe
  sus cuentas con las MISMAS cifras de la pantalla de viáticos, una sola vez por viaje.
- `tarea_resumen_diario` (U4): a las 8 p. m. hora de Colombia, el dueño que pidió un
  resumen (`avisos_modo='resumen'`) recibe un mensaje con lo que anotaron hoy.

Las otras tareas del barrido ya estaban en `procesador.py` y no se repiten aquí: bajas de
dueños que no confirmaron (A8), limpieza de `telegram_updates` (A11) y reintento de los
avisos que no salieron (`avisos.tarea_avisos_pendientes`).

«Una sola vez» se cuida con `telegram_avisos_viaje` (llave viaje + tipo) y con
`telegram_vinculos.ultimo_resumen_dia`: la marca se guarda ANTES de mandar (primero se
guarda y después se manda) y, si Telegram falla por algo pasajero, se quita para que el
siguiente barrido lo intente otra vez. Un error definitivo (el conductor bloqueó el bot) deja
la marca: insistir no sirve.

Cada tarea recibe la sesión SIN transacción abierta y hace un commit por cosa atendida: si
una falla a medias, lo anterior ya quedó y el barrido sigue con la siguiente tarea.
"""
from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Sequence
from datetime import date, datetime, time, timedelta, timezone
from typing import Any

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.logging_config import get_logger
from app.modules.telegram import anotador, avisos, procesador, textos
from app.modules.telegram.cliente import TelegramError
from app.modules.telegram.decision import (
    RESP_HOY,
    RESP_MISMO,
    RESP_OTRO,
    RESP_SI,
    SENTIDO_SI,
    Anotar,
    EntradaDecision,
    Topes,
    decidir,
)
from app.modules.telegram.models import (
    AVISO_VIAJE_FINALIZADO,
    AVISO_VIAJE_GASTOS_SIN_ANOTAR,
    AVISOS_RESUMEN,
    MOTIVO_ERA_EL_MISMO,
    MOTIVO_PREGUNTA_VENCIDA,
    MOTIVOS_GUARDADOS,
    PREGUNTA_DUPLICADO,
    PREGUNTA_CAMBIAR_VALOR,
    PREGUNTA_FALTA_DATO,
    RESULTADO_ANOTADO,
    RESULTADO_NO_ANOTADO,
    RESULTADO_PREGUNTA,
    RESULTADO_REENVIADO,
    VINCULO_ACTIVO,
    VINCULO_CONDUCTOR,
    VINCULO_INVITADO,
    VINCULO_USUARIO,
    TelegramAvisoViaje,
    TelegramMensaje,
    TelegramVinculo,
)
from app.modules.telegram.nombres import vinculo_del_viaje
from app.modules.telegram.vinculos_service import (
    bot_bloqueado,
    contexto_del_bot,
    pares_conductores_activos,
    contexto_conductor,
    duenos_para_avisar,
    invitados_para_avisar,
    viajes_en_curso_de,
)
from app.modules.transporte.models import (
    ESTADO_VIAJE_FINALIZADO,
    ORIGEN_GASTO_TELEGRAM,
    VehiculoGasto,
    Viaje,
)
from app.modules.transporte.viaticos_service import ViaticosService

logger = get_logger("telegram.barrido")

Resultado = procesador.RespuestaCallback

# Botón «¿Los anoto ahí?» (U7): `gs:{viaje en 22 caracteres}:{s|n}` (≤ 64 bytes).
PREFIJO_GASTOS_SIN_ANOTAR = "gs"
GS_SI = "s"
GS_NO = "n"
# En `telegram_mensajes.respuestas` del gasto guardado: el conductor dijo que NO va en ese
# viaje. Así un toque tardío de «Sí» no lo anota y el barrido no se lo vuelve a ofrecer
# para ese mismo viaje (sí para otro que aparezca).
CLAVE_OFRECIDO = "ofrecido"

HORAS_PREGUNTA = procesador.HORAS_PREGUNTA_ABIERTA  # U7: 24 h
HORAS_FALTA_DATO = procesador.HORAS_FALTA_DATO  # U3: 6 h
DIAS_PARA_CREAR_VIAJE = textos.DIAS_PARA_CREAR_VIAJE  # U7: lo que se le prometió al conductor
# Un viaje que se cerró hace más que esto ya no se avisa: al estrenar el bot (o después de
# un apagón largo) no le debe llover al conductor una tanda de cierres viejos.
DIAS_AVISO_CIERRE = 3
HORA_RESUMEN = time(20, 0)  # U4: 8 p. m. hora de Colombia
MAX_POR_TAREA = 50  # lo que atiende cada tarea por barrido; lo demás, al minuto siguiente
MAX_PAGINAS = 20  # páginas de MAX_POR_TAREA que mira una tarea buscando qué atender
ERROR_VENCIDO = avisos.ERROR_VENCIDO  # entrada de la bandeja que ya no se debe mandar


# ================================================================ utilidades
def _utc(momento: datetime | None) -> datetime | None:
    """SQLite devuelve las fechas sin zona aunque se guardaron en UTC."""
    if momento is None:
        return None
    return momento if momento.tzinfo is not None else momento.replace(tzinfo=timezone.utc)


def _vivo(vinculo: TelegramVinculo | None, tipo: str) -> bool:
    return (
        vinculo is not None
        and vinculo.tipo == tipo
        and vinculo.deleted_at is None
        and vinculo.estado == VINCULO_ACTIVO
    )


class _Cliente:
    """El cliente de Telegram se abre solo si de verdad hay algo que mandar: la mayoría de
    los barridos no encuentran nada y no tienen por qué abrir conexiones."""

    def __init__(self) -> None:
        self._cliente: Any = None

    def __call__(self) -> Any:
        if self._cliente is None:
            self._cliente = procesador.nuevo_cliente()
        return self._cliente

    def cerrar(self) -> None:
        if self._cliente is not None:
            procesador._cerrar_cliente(self._cliente)
            self._cliente = None


def _quitar_marca(db: Session, modelo: Any, llave: Any) -> None:
    """Telegram falló por algo pasajero: la marca de «ya se mandó» se quita para que el
    próximo barrido lo intente otra vez."""
    fila = db.get(modelo, llave)
    if fila is not None:
        db.delete(fila)
        db.commit()


# ====================================================== U7: preguntas vencidas
def _limite_de(mensaje: TelegramMensaje) -> timedelta:
    clase = (mensaje.pregunta or {}).get("clase")
    return timedelta(hours=HORAS_FALTA_DATO if clase == PREGUNTA_FALTA_DATO else HORAS_PREGUNTA)


def _vencida(mensaje: TelegramMensaje, ahora: datetime) -> bool:
    """Las mismas horas que usan el procesador (U3) y el anotador para dejar de aceptar
    respuestas: lo que ya no se puede contestar es lo que se da por vencido."""
    return (_utc(mensaje.updated_at) or ahora) < ahora - _limite_de(mensaje)


def _lo_que_mando(mensaje: TelegramMensaje) -> str:
    """Lo que se le cita al dueño: el texto, lo que dijo en la nota de voz o, si fue una
    foto sin texto, que fue la foto del recibo."""
    if mensaje.texto and mensaje.texto.strip():
        return mensaje.texto
    if mensaje.transcripcion and mensaje.transcripcion.strip():
        return mensaje.transcripcion
    return textos.fuente_desc(mensaje.clase, None, None)


def _cerrar_bandeja_vieja(mensaje: TelegramMensaje) -> None:
    """Lo que nunca salió de la bandeja (la pregunta misma, si Telegram estuvo caído) ya no
    se manda: preguntar algo que se acaba de dar por vencido solo confunde."""
    lista = [dict(e) for e in (mensaje.avisos or [])]
    if any(e.get("message_id") is None and not e.get("error") for e in lista):
        for e in lista:
            if e.get("message_id") is None and not e.get("error"):
                e["error"] = ERROR_VENCIDO
        mensaje.avisos = lista
    mensaje.avisos_pendientes = False


def tarea_preguntas_vencidas(db: Session, ahora: datetime) -> None:
    """U7: las preguntas que nadie contestó a tiempo. El mensaje queda 'no_anotado'
    (`pregunta_vencida`), la pregunta pierde sus botones y el dueño se entera.

    Excepción: «¿Cambio almuerzo $23.000 por $32.000?» (U6). Si vence, el gasto sigue
    anotado con el valor de antes, así que no hay nada que avisar: decir «no quedó
    anotado» sería falso."""
    consulta = (
        select(TelegramMensaje)
        .where(
            TelegramMensaje.resultado == RESULTADO_PREGUNTA,
            TelegramMensaje.deleted_at.is_(None),
            TelegramMensaje.updated_at < ahora - timedelta(hours=min(HORAS_FALTA_DATO, HORAS_PREGUNTA)),
        )
        .order_by(TelegramMensaje.updated_at, TelegramMensaje.id)
    )
    # Si el bot está apagado para la empresa (o la suscripción está bloqueada), el
    # conductor no pudo contestar: no se le da por vencida mientras tanto. Esas (y las que
    # todavía no vencen) no ocupan los cupos: antes 50 de una empresa bloqueada tapaban
    # para siempre las de las demás.
    bloqueo: dict[uuid.UUID, bool] = {}
    vencidos: list[uuid.UUID] = []
    for pagina in range(MAX_PAGINAS):
        candidatos = db.scalars(consulta.offset(pagina * MAX_POR_TAREA).limit(MAX_POR_TAREA)).all()
        for m in candidatos:
            if m.empresa_id not in bloqueo:
                bloqueo[m.empresa_id] = bot_bloqueado(db, m.empresa_id)
            if _vencida(m, ahora) and not bloqueo[m.empresa_id]:
                vencidos.append(m.id)
        if len(vencidos) >= MAX_POR_TAREA or len(candidatos) < MAX_POR_TAREA:
            break
    vencidos = vencidos[:MAX_POR_TAREA]
    db.commit()
    cliente = _Cliente()
    try:
        for mensaje_id in vencidos:
            _vencer(db, cliente, mensaje_id, ahora)
    finally:
        cliente.cerrar()


def _vencer(db: Session, cliente: _Cliente, mensaje_id: uuid.UUID, ahora: datetime) -> None:
    previo = db.get(TelegramMensaje, mensaje_id)
    if previo is None:
        return
    vinculo_id = previo.vinculo_id
    db.commit()
    # Mismo orden de candados que el anotador (vínculo, luego mensaje): si el conductor
    # contesta justo ahora, uno de los dos espera y el otro ve lo que hizo el primero.
    vinculo = anotador._tomar_vinculo(db, vinculo_id)
    mensaje = anotador._tomar_mensaje(db, mensaje_id)
    if mensaje is None or mensaje.resultado != RESULTADO_PREGUNTA or not _vencida(mensaje, ahora):
        db.rollback()
        return
    pregunta = dict(mensaje.pregunta or {})
    es_cambio = pregunta.get("clase") == PREGUNTA_CAMBIAR_VALOR
    # «¿Me lo mandó dos veces?» sin contestar (y el mensaje no traía nada más), o el mismo
    # gasto ya quedó anotado con otro mensaje: no se anota otra vez, no se alarma al dueño
    # y no se le pide que lo mande (mandarlo otra vez lo dejaría doble).
    ya_estaba = _era_el_mismo_seguro(mensaje, pregunta) or _ya_quedo_con_otro(db, mensaje)
    mensaje.resultado = RESULTADO_NO_ANOTADO
    mensaje.motivo = MOTIVO_ERA_EL_MISMO if ya_estaba else MOTIVO_PREGUNTA_VENCIDA
    if vinculo is not None and vinculo.pregunta_pendiente_id == mensaje.id:
        vinculo.pregunta_pendiente_id = None
    _cerrar_bandeja_vieja(mensaje)
    marcar = textos.marca_vencida_sin_anotar_otra_vez if ya_estaba else textos.marca_vencida
    if not es_cambio and not ya_estaba:
        conductor = (vinculo.conductor_nombre if vinculo is not None else None) or "El conductor"
        texto = textos.aviso_dueno_pregunta_vencida(conductor, _lo_que_mando(mensaje))
        avisos.agregar(
            mensaje,
            avisos.avisos_de_accion(
                db, mensaje.empresa_id, texto,
                excluir_telegram_user_id=vinculo.telegram_user_id if vinculo is not None else None,
            ),
        )
        # Referencia propia: el mismo mensaje pudo dejar antes otra notificación (el
        # reenvío sin viaje que el dueño mandó a un viaje con [Anotar en #12]).
        avisos.notificar_usuarios(db, mensaje.empresa_id, texto, f"tg:{mensaje.id}:vencida")
    chat_id, pregunta_message_id = mensaje.chat_id, mensaje.respuesta_message_id
    db.commit()

    if pregunta_message_id is not None:
        try:
            texto_pregunta = str(pregunta.get("texto") or "")
            if es_cambio or not texto_pregunta:
                cliente().editar_botones(chat_id, pregunta_message_id, None)
            else:
                cliente().editar(chat_id, pregunta_message_id, marcar(texto_pregunta))
        except Exception as exc:  # noqa: BLE001 - quitar los botones es de mejor esfuerzo
            logger.info("Telegram: no se pudo marcar la pregunta vencida (%s)", type(exc).__name__)
    if mensaje.avisos_pendientes:
        avisos.entregar(db, cliente(), mensaje)


def _era_el_mismo_seguro(mensaje: TelegramMensaje, pregunta: dict) -> bool:
    """La pregunta vencida era «Eso ya lo anoté hace 3 minutos… ¿Me lo mandó dos veces?»
    (U10: el mismo conductor, hace poco, misma categoría y mismo concepto) y el mensaje
    traía UN solo gasto. Solo ahí callar es seguro.

    Las otras variantes («¿Lo anoto otra vez?», «¿Su peaje de vuelta es otro gasto?») son
    dudas de verdad; y si el mensaje traía otros gastos, esos no estaban en duda: darlo
    todo por «era el mismo» los perdería sin que nadie se entere (U7). Esa variante es la
    única cuyo «sí» es «era el mismo» (decision.paso_duplicado)."""
    if pregunta.get("clase") != PREGUNTA_DUPLICADO:
        return False
    si = next(
        (o for o in pregunta.get("opciones") or [] if isinstance(o, dict) and o.get("sentido") == SENTIDO_SI),
        None,
    )
    if si is None or si.get("valor") != RESP_MISMO:
        return False
    return len((mensaje.lectura or {}).get("gastos") or []) <= 1


def _ya_quedo_con_otro(db: Session, mensaje: TelegramMensaje) -> bool:
    """Otro mensaje del mismo conductor, mandado DESPUÉS, con la MISMA FOTO (mismo archivo
    de Telegram) y que sí quedó anotado: es el mismo recibo, mandado otra vez.

    El mismo texto no basta: «peaje 12500» dos veces son, muchas veces, dos peajes de la
    misma tarifa. Darlo por «era el mismo» callaba un gasto que nadie anotó; con la
    pregunta vencida el dueño se entera y lo revisa (U7)."""
    if not mensaje.archivo_unique_id:
        return False
    return db.scalar(
        select(TelegramMensaje.id)
        .where(
            TelegramMensaje.vinculo_id == mensaje.vinculo_id,
            TelegramMensaje.id != mensaje.id,
            TelegramMensaje.resultado == RESULTADO_ANOTADO,
            TelegramMensaje.created_at >= mensaje.created_at,
            TelegramMensaje.archivo_unique_id == mensaje.archivo_unique_id,
        )
        .limit(1)
    ) is not None


# ================================================== U7: gastos guardados sin viaje
def _guardados(db: Session, vinculo_id: uuid.UUID | None, desde: datetime) -> list[TelegramMensaje]:
    """Los mensajes que no se anotaron por no tener viaje y siguen esperando."""
    consulta = select(TelegramMensaje).where(
        TelegramMensaje.resultado == RESULTADO_REENVIADO,
        TelegramMensaje.motivo.in_(MOTIVOS_GUARDADOS),
        TelegramMensaje.deleted_at.is_(None),
        TelegramMensaje.lectura.is_not(None),
        TelegramMensaje.created_at >= desde,
    )
    if vinculo_id is not None:
        consulta = consulta.where(TelegramMensaje.vinculo_id == vinculo_id)
    return list(db.scalars(consulta.order_by(TelegramMensaje.created_at)).all())


def _clave_ofrecido(viaje_id: uuid.UUID) -> str:
    return f"{CLAVE_OFRECIDO}:{viaje_id.hex}"


def _espera_ese_viaje(mensaje: TelegramMensaje, viaje: Viaje, hasta: datetime | None = None) -> bool:
    """Si el mensaje puede ir en ese viaje (U7): llegó ANTES de que se creara el viaje y
    a lo sumo 7 días antes (lo que se le prometió), y el conductor no dijo ya que no.
    `hasta`: al contestar, solo cuentan los que existían cuando se le preguntó."""
    creado = _utc(viaje.created_at)
    llego = _utc(mensaje.created_at)
    if creado is None or llego is None or not llego < creado:
        return False
    if creado - llego > timedelta(days=DIAS_PARA_CREAR_VIAJE):
        return False
    if hasta is not None and llego > hasta:
        return False
    return _clave_ofrecido(viaje.id) not in (mensaje.respuestas or {})


def _valores_si_se_anota(
    db: Session, vinculo: TelegramVinculo, mensaje: TelegramMensaje, viaje: Viaje, empresa: str
) -> list[int]:
    """Los valores que quedarían anotados si el gasto va en ese viaje, para la pregunta
    («Tengo 2 gastos suyos sin anotar ($27.500)»), cuya cifra tiene que ser EXACTAMENTE
    la suma de lo que se va a anotar.

    Se le pregunta a `decidir()` (es pura: no escribe nada) con el viaje ya escogido y
    las preguntas que no cambian un valor dadas por contestadas (fecha, valor alto,
    duplicado). Así el valor es el ya verificado: «almuerzo 32» que el conductor confirmó
    como $32.000 cuenta $32.000 y no 32. Si ni así sale «anotar», el mensaje no se ofrece:
    se queda para el dueño, que ya tiene el aviso con sus botones."""
    lectura = mensaje.lectura or {}
    respuestas = {str(k): str(v) for k, v in (mensaje.respuestas or {}).items()}
    respuestas["viaje"] = viaje.id.hex
    for i in range(len(lectura.get("gastos") or [])):
        respuestas.setdefault(f"fecha:{i}", RESP_HOY)
        respuestas.setdefault(f"alto:{i}", RESP_SI)
        respuestas.setdefault(f"dup:{i}", RESP_OTRO)
    fecha = anotador._fecha_colombia(mensaje.fecha_mensaje)
    candidatos = anotador._candidatos(db, vinculo, contexto_conductor(vinculo), fecha, respuestas)
    anterior = db.get(TelegramMensaje, mensaje.continua_de_id) if mensaje.continua_de_id else None
    # Igual que el anotador: si era reenviado, esa fue su primera pregunta (A14).
    reenviado = "reenviado" in respuestas or (mensaje.pregunta or {}).get("clave") == "reenviado"
    decision = decidir(
        EntradaDecision(
            lectura=lectura,
            fuente=anotador._fuente(mensaje, anterior, reenviado),
            fecha_mensaje=fecha,
            momento_mensaje=_utc(mensaje.fecha_mensaje),
            vinculo_id=vinculo.id,
            candidatos=candidatos,
            gastos_vigentes=anotador._gastos_vigentes(db, [c.id for c in candidatos]),
            respuestas=respuestas,
            n_pregunta=mensaje.n_pregunta or 0,
            topes=Topes.desde_settings(),
            empresa=empresa,
        )
    )
    if isinstance(decision, Anotar) and decision.viaje.id == viaje.id:
        return [g.valor for g in decision.gastos]
    return []


def tarea_gastos_sin_anotar(db: Session, ahora: datetime) -> None:
    """U7: el viaje apareció y hay gastos del conductor guardados sin anotar. Se le
    pregunta UNA vez por viaje (marca en `telegram_avisos_viaje`):
    «Ya está creado el viaje #12 a Bogotá. Tengo 2 gastos suyos sin anotar ($27.500).
    ¿Los anoto ahí?» [Sí, anotarlos] [No].

    Si tiene varios viajes nuevos en curso, se le pregunta por el más reciente y los demás
    quedan marcados: dos preguntas iguales a la vez no le dejarían claro cuál contesta.
    Los gastos siguen guardados y el dueño puede anotarlos con los botones de su aviso."""
    guardados = _guardados(db, None, ahora - timedelta(days=DIAS_PARA_CREAR_VIAJE + 1))
    por_vinculo: dict[uuid.UUID, list[TelegramMensaje]] = defaultdict(list)
    for mensaje in guardados:
        por_vinculo[mensaje.vinculo_id].append(mensaje)
    cliente = _Cliente()
    try:
        # Cuentan para el cupo solo los conductores a los que sí se les preguntó: los que
        # no tienen viaje nuevo (o están bloqueados) no pueden tapar a los demás.
        ofrecidos = 0
        for vinculo_id, mensajes in list(por_vinculo.items())[: MAX_POR_TAREA * MAX_PAGINAS]:
            if ofrecidos >= MAX_POR_TAREA:
                break
            try:
                if _ofrecer(db, cliente, vinculo_id, mensajes, ahora):
                    ofrecidos += 1
            except Exception:  # noqa: BLE001 - un conductor raro no detiene a los demás
                db.rollback()
                logger.exception("Telegram: no se pudo ofrecer los gastos guardados")
    finally:
        cliente.cerrar()


def _ofrecer(
    db: Session,
    cliente: _Cliente,
    vinculo_id: uuid.UUID,
    mensajes: Sequence[TelegramMensaje],
    ahora: datetime,
) -> bool:
    """True si se le preguntó (o se intentó) «¿Los anoto ahí?»."""
    vinculo = db.get(TelegramVinculo, vinculo_id)
    if not _vivo(vinculo, VINCULO_CONDUCTOR):
        return False
    if bot_bloqueado(db, vinculo.empresa_id):
        return False  # se le pregunta cuando el bot vuelva a poder anotar (dentro de los 7 días)
    empresa = procesador._nombre_empresa(db, vinculo.empresa_id)
    viajes = sorted(viajes_en_curso_de(db, vinculo), key=lambda v: _utc(v.created_at), reverse=True)
    ofrecibles: list[tuple[Viaje, list[int]]] = []
    for viaje in viajes:
        if db.get(TelegramAvisoViaje, (viaje.id, AVISO_VIAJE_GASTOS_SIN_ANOTAR)) is not None:
            continue
        valores: list[int] = []
        for mensaje in mensajes:
            if _espera_ese_viaje(mensaje, viaje):
                valores.extend(_valores_si_se_anota(db, vinculo, mensaje, viaje, empresa))
        if valores:
            ofrecibles.append((viaje, valores))
    if not ofrecibles:
        db.rollback()
        return False
    viaje, valores = ofrecibles[0]
    for otro, _ in ofrecibles:
        db.add(
            TelegramAvisoViaje(
                viaje_id=otro.id, tipo=AVISO_VIAJE_GASTOS_SIN_ANOTAR,
                empresa_id=vinculo.empresa_id, enviado_en=ahora,
            )
        )
    ptxt = textos.pregunta_gastos_sin_anotar(viaje.numero, viaje.destino, valores)
    corto = anotador.corto(viaje.id)
    botones = [[
        {"text": ptxt.opciones[0], "callback_data": f"{PREFIJO_GASTOS_SIN_ANOTAR}:{corto}:{GS_SI}"},
        {"text": ptxt.opciones[1], "callback_data": f"{PREFIJO_GASTOS_SIN_ANOTAR}:{corto}:{GS_NO}"},
    ]]
    chat_id = vinculo.chat_id
    marcados = [otro.id for otro, _ in ofrecibles]
    db.commit()  # primero se guarda la marca y después se pregunta
    try:
        message_id = cliente().enviar(chat_id, ptxt.texto, botones=botones)
    except TelegramError as exc:
        if not exc.transitorio:
            logger.warning("Telegram: no salió la pregunta de gastos guardados (%s)", exc.codigo)
            return True
        logger.warning("Telegram: la pregunta de gastos guardados queda para otro barrido")
        for viaje_id in marcados:
            fila = db.get(TelegramAvisoViaje, (viaje_id, AVISO_VIAJE_GASTOS_SIN_ANOTAR))
            if fila is not None:
                db.delete(fila)
        db.commit()
        return True
    # Para que un «sí» escrito se conteste como reply a esta pregunta (U3).
    fila = db.get(TelegramAvisoViaje, (viaje.id, AVISO_VIAJE_GASTOS_SIN_ANOTAR))
    if fila is not None and isinstance(message_id, int):
        fila.message_id = message_id
        db.commit()
    return True


def atender_gastos_sin_anotar(db: Session, cliente: Any, cb: Any) -> Resultado:
    """El toque de [Sí, anotarlos] / [No] (U7). Solo lo puede tocar el conductor dueño de
    esos gastos; la autorización sale del Telegram que tocó, nunca del botón.

    Con «Sí» cada gasto guardado se anota con las MISMAS reglas que un mensaje nuevo
    (decidir con datos frescos y con candado): puede salir una pregunta por gasto, que le
    llega a él. Con «No» quedan como estaban, guardados para el dueño."""
    try:
        viaje_id = anotador.de_corto(cb.partes[1])
        sentido = cb.partes[2]
    except (IndexError, ValueError):
        return Resultado(textos.ya_quedo_resuelto())
    vinculo = db.scalars(
        select(TelegramVinculo).where(
            TelegramVinculo.tipo == VINCULO_CONDUCTOR,
            TelegramVinculo.telegram_user_id == cb.telegram_user_id,
            TelegramVinculo.deleted_at.is_(None),
            TelegramVinculo.estado == VINCULO_ACTIVO,
        )
    ).first()
    aviso = db.get(TelegramAvisoViaje, (viaje_id, AVISO_VIAJE_GASTOS_SIN_ANOTAR))
    viaje = db.get(Viaje, viaje_id)
    if (
        vinculo is None or aviso is None or viaje is None or viaje.deleted_at is not None
        or viaje.empresa_id != vinculo.empresa_id or sentido not in (GS_SI, GS_NO)
    ):
        return Resultado(textos.ya_quedo_resuelto())
    if bot_bloqueado(db, vinculo.empresa_id):  # A18 y bot apagado para la empresa
        return Resultado(textos.no_puedo_anotar_ahora(), alerta=True)
    hasta = _utc(aviso.enviado_en)
    pendientes = [
        m.id
        for m in _guardados(db, vinculo.id, (hasta or procesador._ahora()) - timedelta(days=DIAS_PARA_CREAR_VIAJE + 1))
        if _espera_ese_viaje(m, viaje, hasta)
    ]
    vinculo_id, numero = vinculo.id, viaje.numero
    conductor = vinculo.conductor_nombre or "El conductor"
    db.commit()
    if not pendientes:
        return Resultado(textos.ya_quedo_resuelto())

    if sentido == GS_NO:
        anotador._tomar_vinculo(db, vinculo_id)
        for mensaje_id in pendientes:
            mensaje = anotador._tomar_mensaje(db, mensaje_id)
            if mensaje is not None:
                mensaje.respuestas = {**(mensaje.respuestas or {}), _clave_ofrecido(viaje_id): "no"}
        db.commit()
        _marcar_respondida(cliente, cb, textos.BOTON_NO)
        return Resultado(textos.no_los_anote(len(pendientes)))

    etiqueta = textos.BOTON_SI_ANOTARLO if len(pendientes) == 1 else textos.BOTON_SI_ANOTARLOS
    _marcar_respondida(cliente, cb, etiqueta)
    for mensaje_id in pendientes:
        _anotar_guardado(db, cliente, cb, vinculo_id, mensaje_id, viaje_id, conductor, numero)
    return Resultado()


def hay_pregunta_de_guardados(db: Session, vinculo: TelegramVinculo, ahora: datetime) -> bool:
    """Si al conductor se le preguntó «¿Los anoto ahí?» en las últimas HORAS_PREGUNTA y
    todavía hay gastos guardados esperando esa respuesta."""
    return pregunta_de_guardados(db, vinculo, ahora) is not None


def pregunta_de_guardados(
    db: Session, vinculo: TelegramVinculo, ahora: datetime
) -> TelegramAvisoViaje | None:
    """La marca de la pregunta «¿Los anoto ahí?» que sigue abierta (≤ HORAS_PREGUNTA y con
    gastos guardados esperando esa respuesta), o None. Su `message_id` es el del mensaje
    con los botones. Un «sí» o «no» escrito no se le lee a Claude como un gasto nuevo: se
    le pide, como reply a esa pregunta, que toque el botón.

    Con varios viajes nuevos solo se le preguntó por uno (los demás quedan marcados sin
    mensaje): se prefiere la marca que sí tiene su mensaje."""
    sin_mensaje = None
    for viaje in viajes_en_curso_de(db, vinculo):
        aviso = db.get(TelegramAvisoViaje, (viaje.id, AVISO_VIAJE_GASTOS_SIN_ANOTAR))
        hasta = _utc(aviso.enviado_en) if aviso is not None else None
        if hasta is None or hasta < ahora - timedelta(hours=HORAS_PREGUNTA):
            continue
        desde = hasta - timedelta(days=DIAS_PARA_CREAR_VIAJE + 1)
        if any(_espera_ese_viaje(m, viaje, hasta) for m in _guardados(db, vinculo.id, desde)):
            if aviso.message_id is not None:
                return aviso
            sin_mensaje = sin_mensaje or aviso
    return sin_mensaje


def _marcar_respondida(cliente: Any, cb: Any, etiqueta: str) -> None:
    if cb.chat_id is None or cb.message_id is None:
        return
    try:
        cliente.editar(cb.chat_id, cb.message_id, textos.marca_respondio(cb.texto_mensaje, etiqueta))
    except Exception as exc:  # noqa: BLE001 - es de mejor esfuerzo
        logger.info("Telegram: no se pudo marcar la pregunta como respondida (%s)", type(exc).__name__)


def _anotar_guardado(
    db: Session,
    cliente: Any,
    cb: Any,
    vinculo_id: uuid.UUID,
    mensaje_id: uuid.UUID,
    viaje_id: uuid.UUID,
    conductor: str,
    numero: int,
) -> None:
    """Un gasto guardado, al viaje que el conductor aceptó. Es el mismo camino del
    [Anotar en #12] del dueño (U0): candado del vínculo y del mensaje, volver a decidir
    con datos frescos (A4), aplicar y, después del commit, mandar. Cada gasto en su
    propia transacción: si el servicio rechaza uno, los demás siguen."""
    previo = db.get(TelegramMensaje, mensaje_id)
    if previo is None:
        return
    archivo, archivo_tipo = anotador._archivo_de(cliente, previo.archivo_file_id)  # fuera de la transacción
    origen = anotador._origen(previo, cb.bot_id, cb.update_id)
    db.commit()
    caso = None
    try:
        vinculo = anotador._tomar_vinculo(db, vinculo_id)
        mensaje = anotador._tomar_mensaje(db, mensaje_id)
        if (
            not _vivo(vinculo, VINCULO_CONDUCTOR) or mensaje is None
            or mensaje.resultado != RESULTADO_REENVIADO or mensaje.motivo not in MOTIVOS_GUARDADOS
        ):
            db.rollback()
            return  # otro toque, o el dueño, ya lo resolvió
        viaje = db.scalars(
            select(Viaje).where(
                Viaje.id == viaje_id, Viaje.empresa_id == mensaje.empresa_id, Viaje.deleted_at.is_(None)
            )
        ).first()
        if viaje is None:
            db.rollback()
            return
        mensaje.respuestas = {**(mensaje.respuestas or {}), "viaje": viaje.id.hex}
        anterior = db.get(TelegramMensaje, mensaje.continua_de_id) if mensaje.continua_de_id else None
        caso = anotador._armar_caso(
            db, vinculo, mensaje, anterior=anterior, archivo=archivo, archivo_tipo=archivo_tipo
        )
        decision = anotador._por_la_misma_foto(db, caso, anotador._decidir(db, caso))  # A4
        if decision is not None:
            anotador._aplicar(db, caso, decision)
        # Los botones [Anotar en #…] del aviso al dueño ya no sirven. Se marcan ANTES del
        # commit, cuando las entradas nuevas (el aviso del gasto) todavía no tienen
        # message_id y por eso no se tocan, y se editan en Telegram después del commit
        # (nada de red con candados tomados); es lo mismo que hace el anotador en U0.
        caso.ediciones += avisos.marcar_entradas(
            mensaje, lambda t: textos.marca_pedido_por_conductor(t, conductor, numero),
            solo_rol=avisos.ROL_DUENO,
        )
        db.commit()
    except anotador.ERRORES_DEL_SERVICIO as exc:
        db.rollback()
        anotador._borrar_escritos(caso)
        anotador._rechazado(db, cliente, detalle=exc.detail, mensaje_id=mensaje_id, origen=origen)
        return
    except Exception:  # noqa: BLE001 - un gasto que falla no tumba los demás
        db.rollback()
        anotador._borrar_escritos(caso)
        logger.exception("Telegram: no se pudo anotar un gasto guardado")
        return
    avisos.aplicar_ediciones(cliente, caso.ediciones)
    avisos.entregar(db, cliente, caso.mensaje, origen)


# ========================================================== U9: viaje cerrado
def tarea_viajes_cerrados(db: Session, ahora: datetime) -> None:
    """U9: un viaje se finalizó en Lactis y el conductor vinculado no lo sabe. Se le
    mandan sus cuentas con las cifras de `ViaticosService.resumen` (las de la pantalla),
    una sola vez por viaje (`telegram_avisos_viaje`, tipo 'viaje_finalizado').

    Si el conductor se vinculó después de que se cerró el viaje, no se le avisa (sería lo
    primero que le llega y no lo pidió), pero el viaje queda marcado."""
    # Solo empresas con el bot encendido: las apagadas no se marcan (se les avisa si lo
    # encienden dentro de los días del aviso) y no pueden ocupar los cupos de las demás.
    con_conductores = [
        e for e in db.scalars(
            select(TelegramVinculo.empresa_id).distinct().where(
                TelegramVinculo.tipo == VINCULO_CONDUCTOR,
                TelegramVinculo.deleted_at.is_(None),
                TelegramVinculo.estado == VINCULO_ACTIVO,
            )
        ).all()
        if settings.telegram_empresa_habilitada(e)
    ]
    if not con_conductores:
        db.commit()
        return
    viajes = db.scalars(
        select(Viaje)
        .outerjoin(
            TelegramAvisoViaje,
            and_(TelegramAvisoViaje.viaje_id == Viaje.id, TelegramAvisoViaje.tipo == AVISO_VIAJE_FINALIZADO),
        )
        .where(
            Viaje.estado == ESTADO_VIAJE_FINALIZADO,
            Viaje.deleted_at.is_(None),
            Viaje.updated_at >= ahora - timedelta(days=DIAS_AVISO_CIERRE),
            TelegramAvisoViaje.viaje_id.is_(None),
            Viaje.empresa_id.in_(con_conductores),
        )
        .order_by(Viaje.updated_at)
        .limit(MAX_POR_TAREA)
    ).all()
    ids = [v.id for v in viajes]
    db.commit()
    cliente = _Cliente()
    try:
        for viaje_id in ids:
            try:
                _avisar_cierre(db, cliente, viaje_id, ahora)
            except Exception:  # noqa: BLE001 - un viaje raro no detiene a los demás
                db.rollback()
                logger.exception("Telegram: no se pudo avisar el cierre de un viaje")
    finally:
        cliente.cerrar()


def _avisar_cierre(db: Session, cliente: _Cliente, viaje_id: uuid.UUID, ahora: datetime) -> None:
    viaje = db.get(Viaje, viaje_id)
    if viaje is None or viaje.estado != ESTADO_VIAJE_FINALIZADO:
        return
    if not settings.telegram_empresa_habilitada(viaje.empresa_id):
        return
    vinculo_id = vinculo_del_viaje(viaje.conductor_nombre, pares_conductores_activos(db, viaje.empresa_id))
    vinculo = db.get(TelegramVinculo, vinculo_id) if vinculo_id is not None else None
    if not _vivo(vinculo, VINCULO_CONDUCTOR):
        # Nadie a quien avisarle: el viaje queda marcado. Si el conductor se vincula
        # después, igual no se le avisaría (se vinculó después del cierre), y sin la marca
        # estos viajes volvían en cada barrido y tapaban los cupos de los demás.
        db.add(TelegramAvisoViaje(
            viaje_id=viaje.id, tipo=AVISO_VIAJE_FINALIZADO, empresa_id=viaje.empresa_id, enviado_en=ahora
        ))
        db.commit()
        return
    marca = TelegramAvisoViaje(
        viaje_id=viaje.id, tipo=AVISO_VIAJE_FINALIZADO, empresa_id=viaje.empresa_id, enviado_en=ahora
    )
    db.add(marca)
    cerrado = _utc(viaje.updated_at)
    vinculado = _utc(vinculo.vinculado_en)
    if cerrado is not None and vinculado is not None and vinculado > cerrado:
        db.commit()
        return
    resumen = ViaticosService(db, contexto_conductor(vinculo)).resumen(viaje.id)
    texto = textos.viaje_cerrado_conductor(
        viaje.numero, resumen, procesador._nombre_empresa(db, viaje.empresa_id)
    )
    chat_id = vinculo.chat_id
    db.commit()  # primero la marca, después el mensaje
    try:
        cliente().enviar(chat_id, texto)
    except TelegramError as exc:
        if exc.transitorio:
            logger.warning("Telegram: el aviso de viaje cerrado queda para otro barrido")
            _quitar_marca(db, TelegramAvisoViaje, (viaje_id, AVISO_VIAJE_FINALIZADO))
        else:
            logger.warning("Telegram: no salió el aviso de viaje cerrado (%s)", exc.codigo)


# ======================================================== U4: resumen diario
def texto_resumen(db: Session, empresa_id: uuid.UUID, dia: date) -> str | None:
    """«Hoy en el viaje #12 Pedro anotó 3 gastos por $207.500. Le quedan $88.000.», una
    línea por viaje (y por conductor, si dos mandaron al mismo viaje). Cuenta lo que llegó
    por Telegram ese día (hora de Colombia) y sigue vigente: lo deshecho no cuenta. El
    saldo es el de la pantalla de viáticos en este momento. None si hoy no hubo nada."""
    inicio = procesador.inicio_del_dia_colombia(dia)
    fin = inicio + timedelta(days=1)
    gastos = db.scalars(
        select(VehiculoGasto)
        .where(
            VehiculoGasto.empresa_id == empresa_id,
            VehiculoGasto.origen == ORIGEN_GASTO_TELEGRAM,
            VehiculoGasto.deleted_at.is_(None),
            VehiculoGasto.viaje_id.is_not(None),
            VehiculoGasto.created_at >= inicio - timedelta(days=1),
            VehiculoGasto.created_at < fin + timedelta(days=1),
        )
        .order_by(VehiculoGasto.created_at)
    ).all()
    grupos: dict[tuple[uuid.UUID, str], list] = defaultdict(list)
    for gasto in gastos:
        creado = _utc(gasto.created_at)
        if creado is not None and inicio <= creado < fin:  # el corte fino, con la zona bien
            grupos[(gasto.viaje_id, gasto.reportado_por or "el conductor")].append(gasto.valor)
    if not grupos:
        return None
    servicio = ViaticosService(db, contexto_del_bot(empresa_id))
    resumenes: dict[uuid.UUID, Any] = {}
    lineas = []
    for (viaje_id, conductor), valores in sorted(
        grupos.items(), key=lambda par: (_numero(db, par[0][0]), par[0][1])
    ):
        if viaje_id not in resumenes:
            resumenes[viaje_id] = servicio.resumen(viaje_id)
        resumen = resumenes[viaje_id]
        lineas.append(textos.linea_resumen_diario(conductor, resumen.numero, valores, resumen))
    return textos.resumen_diario(lineas)


def _numero(db: Session, viaje_id: uuid.UUID) -> int:
    viaje = db.get(Viaje, viaje_id)
    return viaje.numero if viaje is not None else 0


def tarea_resumen_diario(db: Session, ahora: datetime) -> None:
    """U4: desde las 8 p. m. hora de Colombia, un mensaje por dueño que pidió el resumen
    y todavía no lo recibió hoy (`ultimo_resumen_dia`). Si hoy no se anotó nada, no se le
    escribe (no hay nada que decir), pero el día queda marcado.

    Va con sonido: es UNO al día y es justamente el aviso que el dueño escogió recibir.
    Si el barrido no corre entre las 8 p. m. y la medianoche, ese día no hay resumen (no se
    manda a la madrugada uno de ayer)."""
    local = textos.a_colombia(ahora)
    if local.time() < HORA_RESUMEN:
        return
    hoy = local.date()
    duenos = db.scalars(
        select(TelegramVinculo).where(
            # Los invitados a los avisos también pueden recibir el resumen.
            TelegramVinculo.tipo.in_((VINCULO_USUARIO, VINCULO_INVITADO)),
            TelegramVinculo.deleted_at.is_(None),
            TelegramVinculo.estado == VINCULO_ACTIVO,
            TelegramVinculo.avisos_modo == AVISOS_RESUMEN,
            or_(TelegramVinculo.ultimo_resumen_dia.is_(None), TelegramVinculo.ultimo_resumen_dia < hoy),
        )
    ).all()
    por_empresa: dict[uuid.UUID, list[uuid.UUID]] = defaultdict(list)
    for dueno in duenos:
        por_empresa[dueno.empresa_id].append(dueno.id)
    db.commit()
    cliente = _Cliente()
    try:
        for empresa_id, ids in por_empresa.items():
            try:
                _resumir_empresa(db, cliente, empresa_id, ids, hoy)
            except Exception:  # noqa: BLE001 - una empresa rara no detiene a las demás
                db.rollback()
                logger.exception("Telegram: no se pudo mandar el resumen diario")
    finally:
        cliente.cerrar()


def _resumir_empresa(
    db: Session, cliente: _Cliente, empresa_id: uuid.UUID, ids: Sequence[uuid.UUID], hoy: date
) -> None:
    if not settings.telegram_empresa_habilitada(empresa_id):
        return
    # duenos_para_avisar revisa que cada uno siga pudiendo ver transporte (y da de baja a
    # quien ya no): el resumen trae plata y nombres.
    con_acceso = {d.id for d in duenos_para_avisar(db, empresa_id, "consultar")}
    # Los invitados no tienen usuario que revisar: reciben mientras estén activos.
    con_acceso |= {i.id for i in invitados_para_avisar(db, empresa_id)}
    db.commit()
    texto = texto_resumen(db, empresa_id, hoy)
    for vinculo_id in ids:
        if vinculo_id not in con_acceso:
            continue
        vinculo = db.get(TelegramVinculo, vinculo_id)
        if vinculo is None or vinculo.ultimo_resumen_dia is not None and vinculo.ultimo_resumen_dia >= hoy:
            continue
        anterior = vinculo.ultimo_resumen_dia
        vinculo.ultimo_resumen_dia = hoy
        chat_id = vinculo.chat_id
        db.commit()  # primero la marca, después el mensaje
        if texto is None:
            continue
        try:
            cliente().enviar(chat_id, texto)
        except TelegramError as exc:
            if not exc.transitorio:
                logger.warning("Telegram: no salió el resumen diario (%s)", exc.codigo)
                continue
            logger.warning("Telegram: el resumen diario queda para otro barrido")
            vinculo = db.get(TelegramVinculo, vinculo_id)
            if vinculo is not None:
                vinculo.ultimo_resumen_dia = anterior
                db.commit()


# Las tareas que este archivo le agrega al barrido (procesador.tareas_barrido), en orden:
# primero lo que cierra preguntas viejas, después lo que hace preguntas nuevas.
TAREAS = (
    tarea_preguntas_vencidas,
    tarea_gastos_sin_anotar,
    tarea_viajes_cerrados,
    tarea_resumen_diario,
)
