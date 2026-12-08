"""El Deshacer de Telegram (diseño §1.7 y enmienda A6).

POR QUÉ EN DOS TOQUES: el botón queda justo debajo del gasto y en el celular se toca sin
querer. El primer toque solo cambia el botón por «¿Seguro? Toque otra vez» (sin mover
plata); el segundo es el que quita.

QUIÉN PUEDE:
- El conductor que lo mandó, mientras la plata no se haya movido con esas cifras: vínculo
  activo, suscripción al día, ≤48 h desde que se anotó, viaje en curso, nadie lo editó en
  Lactis y no hubo entregas ni devoluciones del viaje después (A6). Si no, se le dice que
  lo corrija el dueño en Lactis.
- Un dueño vinculado de la misma empresa que hoy tenga `transporte:eliminar` (o sea
  superadmin), con la suscripción al día.
- Nadie más. La autorización sale del `telegram_user_id` del toque más la base, nunca de
  lo que diga el botón.

QUÉ HACE: cada gasto vigente del mensaje se quita por `ViaticosService.eliminar_gasto` (la
auditoría «eliminar» queda a nombre del conductor o del usuario), el mensaje queda
'deshecho' y la confirmación del conductor y los avisos del dueño se editan con
«DESHECHO por …», sin botones.
"""
from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import AppException
from app.core.logging_config import get_logger
from app.modules.telegram import anotador, avisos, procesador, textos
from app.modules.telegram.cliente import TelegramError
from app.modules.telegram.models import (
    RESULTADO_ANOTADO,
    RESULTADO_DESHECHO,
    VINCULO_ACTIVO,
    VINCULO_CONDUCTOR,
    VINCULO_USUARIO,
    TelegramMensaje,
    TelegramUpdate,
    TelegramVinculo,
)
from app.modules.telegram.vinculos_service import (
    bot_bloqueado,
    contexto_conductor,
    contexto_de_usuario,
    es_superadmin,
    usuario_con_acceso,
)
from app.modules.transporte.models import ESTADO_VIAJE_FINALIZADO, Viaje
from app.modules.transporte.viaticos_service import ViaticosService

logger = get_logger("telegram.deshacer")

Respuesta = procesador.RespuestaCallback


class _Actor:
    """Quién tocó y con qué contexto se quita (para la auditoría)."""

    def __init__(self, nombre: str, ctx: Any, es_conductor: bool) -> None:
        self.nombre = nombre
        self.ctx = ctx
        self.es_conductor = es_conductor


def _dueno(db: Session, telegram_user_id: int, empresa_id: uuid.UUID):
    """El usuario de Lactis detrás de un vínculo de dueño ACTIVO en esa empresa, si
    hoy puede eliminar en transporte."""
    from app.modules.usuarios.models import Usuario

    vinculo = db.scalars(
        select(TelegramVinculo).where(
            TelegramVinculo.tipo == VINCULO_USUARIO,
            TelegramVinculo.telegram_user_id == telegram_user_id,
            TelegramVinculo.empresa_id == empresa_id,
            TelegramVinculo.deleted_at.is_(None),
            TelegramVinculo.estado == VINCULO_ACTIVO,
        )
    ).first()
    usuario = db.get(Usuario, vinculo.usuario_id) if vinculo is not None else None
    if usuario is None or usuario.deleted_at is not None:
        return None
    if es_superadmin(usuario) or usuario_con_acceso(usuario, empresa_id, "eliminar"):
        return usuario
    return None


def _quien(
    db: Session, mensaje: TelegramMensaje, telegram_user_id: int
) -> tuple[_Actor | None, Respuesta | None]:
    """(actor, None) si puede deshacer; (None, la alerta que se le muestra) si no."""
    vinculo = db.get(TelegramVinculo, mensaje.vinculo_id)
    if (
        vinculo is not None
        and vinculo.tipo == VINCULO_CONDUCTOR
        and vinculo.telegram_user_id == telegram_user_id
    ):
        if anotador.es_mensaje_de_flete(mensaje):
            flete = anotador.flete_del_mensaje(db, mensaje)
            no_puede = anotador.conductor_no_puede_tocar_flete(db, vinculo, mensaje, flete)
        else:
            gastos = anotador._gastos_del_mensaje(db, mensaje.id)
            no_puede = anotador.conductor_no_puede_tocar(db, vinculo, mensaje, gastos)
        if not no_puede:
            return _Actor(vinculo.conductor_nombre or "el conductor", contexto_conductor(vinculo), True), None
        # Como conductor ya no puede (más de 48 h, viaje cerrado…), pero si ese mismo
        # Telegram es dueño con permiso de eliminar, lo quita como dueño.
        if _dueno(db, telegram_user_id, mensaje.empresa_id) is None:
            return None, Respuesta(textos.conductor_no_puede_deshacer(), alerta=True)
    usuario = _dueno(db, telegram_user_id, mensaje.empresa_id)
    if usuario is None:
        return None, Respuesta(textos.no_puede_deshacer(), alerta=True)
    if bot_bloqueado(db, mensaje.empresa_id):
        return None, Respuesta(textos.no_puedo_anotar_ahora(), alerta=True)
    return _Actor(usuario.nombre_completo, contexto_de_usuario(usuario, mensaje.empresa_id), False), None


def _teclado_del_toque(db: Session, cb: Any) -> list[list[dict]] | None:
    """Los botones que tenía el mensaje tocado, como llegaron en el update (Telegram los
    manda con el toque). Así el primer toque cambia solo ESE botón y deja los demás
    ([Ver en Lactis] o las otras filas de la lista de U6)."""
    fila = db.get(TelegramUpdate, (cb.bot_id, cb.update_id))
    payload = (fila.payload if fila is not None else None) or {}
    teclado = (((payload.get("callback_query") or {}).get("message") or {}).get("reply_markup") or {})
    filas = teclado.get("inline_keyboard")
    if not isinstance(filas, list):
        return None
    return [[dict(b) for b in f if isinstance(b, dict)] for f in filas if isinstance(f, list)]


def _editar_botones(cliente: Any, cb: Any, botones: list[list[dict]] | None) -> None:
    if cb.chat_id is None or cb.message_id is None:
        return
    try:
        cliente.editar_botones(cb.chat_id, cb.message_id, botones or None)
    except TelegramError as exc:
        logger.info("Telegram: no se pudieron cambiar los botones (%s)", exc.codigo)


def _primer_toque(db: Session, cliente: Any, cb: Any, mensaje: TelegramMensaje) -> Respuesta:
    """[Deshacer] → [¿Seguro? Toque otra vez]. No mueve plata."""
    seguro = {
        "text": textos.BOTON_DESHACER_SEGURO,
        "callback_data": f"{avisos.PREFIJO_DESHACER_SEGURO}:{mensaje.id.hex}",
    }
    teclado = _teclado_del_toque(db, cb)
    if teclado is None:
        teclado = [[seguro]]
    else:
        teclado = [[seguro if b.get("callback_data") == cb.data else b for b in f] for f in teclado]
    _editar_botones(cliente, cb, teclado)
    return Respuesta()


def _quitar_fila_de_la_lista(db: Session, cliente: Any, cb: Any, mensaje_id: uuid.UUID) -> None:
    """Si el toque vino de la lista de /deshacer (U6), esa fila sale de la lista; los
    otros botones se quedan para quitar otro."""
    teclado = _teclado_del_toque(db, cb)
    if teclado is None:
        return
    propios = {
        f"{avisos.PREFIJO_DESHACER}:{mensaje_id.hex}",
        f"{avisos.PREFIJO_DESHACER_SEGURO}:{mensaje_id.hex}",
    }
    resto = [f for f in teclado if all(b.get("callback_data") not in propios for b in f)]
    _editar_botones(cliente, cb, resto)


def atender(db: Session, cliente: Any, cb: Any) -> Respuesta:
    """`dz:{mensaje}` (primer toque) y `dz2:{mensaje}` (el que quita)."""
    try:
        mensaje_id = uuid.UUID(hex=cb.partes[1])
    except (IndexError, ValueError):
        return Respuesta(textos.ya_quedo_resuelto())
    mensaje = db.get(TelegramMensaje, mensaje_id)
    if mensaje is None:
        return Respuesta(textos.ya_quedo_resuelto())
    if mensaje.resultado == RESULTADO_DESHECHO:
        return Respuesta(textos.ya_estaba_deshecho())
    if mensaje.resultado != RESULTADO_ANOTADO:
        return Respuesta(textos.ya_quedo_resuelto())
    actor, negado = _quien(db, mensaje, cb.telegram_user_id)
    if actor is None:
        db.rollback()
        return negado
    if cb.prefijo == avisos.PREFIJO_DESHACER:
        db.rollback()
        return _primer_toque(db, cliente, cb, mensaje)
    vinculo_id = mensaje.vinculo_id
    db.commit()

    # El segundo toque: mismo orden de candados que el anotador (vínculo, luego mensaje),
    # y otra vez todas las reglas con los datos frescos.
    try:
        anotador._tomar_vinculo(db, vinculo_id)
        mensaje = anotador._tomar_mensaje(db, mensaje_id)
        if mensaje is None or mensaje.resultado == RESULTADO_DESHECHO:
            db.rollback()
            return Respuesta(textos.ya_estaba_deshecho())
        if mensaje.resultado != RESULTADO_ANOTADO:
            db.rollback()
            return Respuesta(textos.ya_quedo_resuelto())
        actor, negado = _quien(db, mensaje, cb.telegram_user_id)
        if actor is None:
            db.rollback()
            return negado
        if anotador.es_mensaje_de_flete(mensaje):
            return _deshacer_flete(db, cliente, cb, mensaje, actor)
        servicio = ViaticosService(db, actor.ctx)
        quitados = anotador._gastos_del_mensaje(db, mensaje.id)
        if not quitados:
            # Alguien ya los borró en Lactis: no hay nada que quitar, y «Listo, lo quité»
            # (con su nombre como quien deshizo) sería falso.
            mensaje.resultado = RESULTADO_DESHECHO
            mensaje.deshecho_en = anotador._ahora()
            mensaje.deshecho_por = "Lactis"
            mensaje.avisos_pendientes = False
            db.commit()
            mensaje.avisos = avisos.editar_entradas(cliente, mensaje, textos.marca_quitado_en_lactis)
            db.commit()
            return Respuesta(textos.ya_lo_quitaron_en_lactis())
        lista = [(g.concepto or "gasto", g.valor) for g in quitados]
        for gasto in quitados:
            servicio.eliminar_gasto(gasto.viaje_id, gasto.id)
        al_conductor = None
        if not actor.es_conductor and quitados:
            al_conductor = _aviso_al_conductor(db, servicio, mensaje, actor.nombre, quitados[0].viaje_id, lista)
        momento = anotador._ahora()
        mensaje.resultado = RESULTADO_DESHECHO
        mensaje.deshecho_en = momento
        mensaje.deshecho_por = actor.nombre[:150]
        if mensaje.avisos_pendientes:
            # Lo que no alcanzó a salir ya no sirve: diría «Anotado» de algo que se quitó.
            mensaje.avisos = [
                {**e, "error": "deshecho"} if e.get("message_id") is None and not e.get("error") else e
                for e in (mensaje.avisos or [])
            ]
            mensaje.avisos_pendientes = False
        db.commit()
    except AppException as exc:
        db.rollback()
        return Respuesta(textos.no_se_pudo_deshacer(exc.detail), alerta=True)

    enviados = {e.get("message_id") for e in (mensaje.avisos or [])}
    mensaje.avisos = avisos.editar_entradas(
        cliente, mensaje, lambda t: textos.marca_deshecho(t, actor.nombre, momento)
    )
    db.commit()
    if cb.message_id not in enviados:
        _quitar_fila_de_la_lista(db, cliente, cb, mensaje_id)
    if al_conductor is not None:
        # Otro le quitó plata: un mensaje nuevo, con sonido; editar el viejo no se nota.
        chat_id, texto = al_conductor
        try:
            cliente.enviar(chat_id, texto)
        except TelegramError as exc:
            logger.info("Telegram: no salió el aviso del Deshacer al conductor (%s)", exc.codigo)
    if actor.es_conductor:
        return Respuesta(textos.deshacer_listo_conductor())
    return Respuesta(textos.deshacer_listo())


def _deshacer_flete(db: Session, cliente: Any, cb: Any, mensaje: TelegramMensaje, actor: _Actor) -> Respuesta:
    """El segundo toque sobre un flete anotado por el bot (ya con los candados tomados y
    las reglas revisadas): se quita como en Lactis y se marcan los mensajes."""
    try:
        flete = anotador.flete_del_mensaje(db, mensaje)
        if flete is None:
            # Ya lo quitaron en Lactis: «Listo, lo quité» con su nombre sería falso.
            mensaje.resultado = RESULTADO_DESHECHO
            mensaje.deshecho_en = anotador._ahora()
            mensaje.deshecho_por = "Lactis"
            mensaje.avisos_pendientes = False
            db.commit()
            mensaje.avisos = avisos.editar_entradas(cliente, mensaje, textos.marca_quitado_en_lactis)
            db.commit()
            return Respuesta(textos.flete_ya_quitado_en_lactis())
        viaje = db.get(Viaje, flete.viaje_id)
        numero = viaje.numero if viaje is not None else 0
        quien_flete = flete.cliente_nombre
        total = flete.valor_total
        anotador.quitar_flete(db, actor.ctx, flete, mensaje.vinculo_id)
        al_conductor = None
        if not actor.es_conductor:
            vinculo = db.get(TelegramVinculo, mensaje.vinculo_id)
            if vinculo is not None and vinculo.tipo == VINCULO_CONDUCTOR and anotador._vinculo_vivo(vinculo):
                al_conductor = (
                    vinculo.chat_id,
                    textos.aviso_conductor_flete_deshecho(actor.nombre, numero, quien_flete, total),
                )
        momento = anotador._ahora()
        mensaje.resultado = RESULTADO_DESHECHO
        mensaje.deshecho_en = momento
        mensaje.deshecho_por = actor.nombre[:150]
        if mensaje.avisos_pendientes:
            mensaje.avisos = [
                {**e, "error": "deshecho"} if e.get("message_id") is None and not e.get("error") else e
                for e in (mensaje.avisos or [])
            ]
            mensaje.avisos_pendientes = False
        db.commit()
    except AppException as exc:
        db.rollback()
        return Respuesta(textos.no_se_pudo_deshacer(exc.detail), alerta=True)

    mensaje.avisos = avisos.editar_entradas(
        cliente, mensaje, lambda t: textos.marca_deshecho(t, actor.nombre, momento)
    )
    db.commit()
    if al_conductor is not None:
        chat_id, texto = al_conductor
        try:
            cliente.enviar(chat_id, texto)
        except TelegramError as exc:
            logger.info("Telegram: no salió el aviso del Deshacer al conductor (%s)", exc.codigo)
    if actor.es_conductor:
        return Respuesta(textos.deshacer_flete_listo_conductor())
    return Respuesta(textos.deshacer_listo())


def _aviso_al_conductor(
    db: Session, servicio: ViaticosService, mensaje: TelegramMensaje, quien: str,
    viaje_id: uuid.UUID, gastos: list[tuple[str, Any]],
) -> tuple[int, str] | None:
    """(chat, texto) del aviso al conductor cuando el dueño le quita un gasto suyo: lo
    quitado y cómo queda la cuenta, con las cifras de la pantalla (`resumen`)."""
    vinculo = db.get(TelegramVinculo, mensaje.vinculo_id)
    if vinculo is None or vinculo.tipo != VINCULO_CONDUCTOR or not anotador._vinculo_vivo(vinculo):
        return None
    viaje = db.get(Viaje, viaje_id)
    if viaje is None:
        return None
    saldo = servicio.resumen(viaje_id)
    empresa = procesador._nombre_empresa(db, mensaje.empresa_id)
    texto = textos.aviso_conductor_deshecho(
        quien, viaje.numero, gastos, saldo, empresa, viaje.estado == ESTADO_VIAJE_FINALIZADO
    )
    return vinculo.chat_id, texto
