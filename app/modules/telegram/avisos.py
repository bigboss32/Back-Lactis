"""Lo que el bot manda por un mensaje de un conductor: la confirmación o la pregunta al
conductor, los avisos a los dueños y las notificaciones de Lactis que los respaldan.

POR QUÉ UNA «BANDEJA DE SALIDA» (`telegram_mensajes.avisos`): todo lo que hay que mandar
por un mensaje se escribe en esa lista DENTRO de la misma transacción que anota la plata,
y se manda después del commit. Así:
- si Telegram falla después de anotar, la plata ya quedó y lo que falta por mandar sigue
  escrito: el barrido lo reintenta (`tarea_avisos_pendientes`) sin volver a anotar nada;
- si el update se reprocesa, cada envío que ya salió tiene su `message_id` y no se repite;
- el Deshacer sabe qué mensajes editar (y con qué texto) en el chat del conductor y en el
  de cada dueño, porque quedaron guardados aquí.

Cada entrada de la lista es un dict:
    {"rol": "conductor" | "dueno", "clave": "confirmacion" | "pregunta" | "respuesta" |
     "aviso", "chat_id", "texto", "botones", "silencioso", "responder_a", "vinculo_id",
     "message_id" (None mientras no sale), "error" (código de Telegram si no se pudo, o
     'vencido' si pasaron HORAS_REINTENTO_AVISOS sin salir), "creada" (hora ISO en UTC)}
Las llaves `chat_id`, `message_id` y `vinculo_id` son las que el procesador ya documentó.

Avisos al dueño (U4): un gasto anotado va SIN sonido, en dos líneas y solo a quien lo
pidió así (`avisos_modo='cada_gasto'`); lo que pide que él haga algo («Necesito que haga
algo: …») va CON sonido y a todos, siempre. A15: lo que pide acción además deja una
notificación en Lactis a CADA usuario con `transporte:consultar` en la empresa (nunca una
para toda la empresa), por si el aviso de Telegram no le llegó.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.logging_config import get_logger
from app.modules.telegram import habla, textos
from app.modules.telegram.cliente import TelegramError
from app.modules.telegram.models import (
    AVISOS_CADA_GASTO,
    CLASE_VOZ,
    TelegramMensaje,
    TelegramUpdate,
)
from app.modules.telegram.vinculos_service import (
    duenos_para_avisar,
    invitados_para_avisar,
    usuario_con_acceso,
)

logger = get_logger("telegram.avisos")

ROL_CONDUCTOR = "conductor"
ROL_DUENO = "dueno"

CLAVE_CONFIRMACION = "confirmacion"  # «Anotado: …» con [Deshacer] [Ver en Lactis]
CLAVE_PREGUNTA = "pregunta"  # una pregunta con o sin botones
CLAVE_RESPUESTA = "respuesta"  # cualquier otra respuesta al conductor
CLAVE_AVISO = "aviso"  # lo que le llega al dueño
# El aviso al dueño de un gasto que quedó fiado: aparte, porque su botón [Anotar fiado]
# lo marca solo a él (ni el «Deshacer» del conductor ni otro aviso del mismo mensaje).
CLAVE_AVISO_FIADO = "aviso_fiado"
# La copia del mensaje del conductor (la foto del recibo) que va antes del aviso al
# dueño: sin texto propio, nunca se edita.
CLAVE_COPIA = "copia"

# El barrido reintenta lo que no salió solo por este tiempo: un «Anotado» que llega dos
# días tarde ya confunde más de lo que ayuda (la plata quedó anotada igual). La edad se
# mide con la hora en que se escribió cada entrada («creada»), que no se mueve: cada
# intento fallido hace commit y mueve `updated_at`, y medir con eso no cortaba nunca.
HORAS_REINTENTO_AVISOS = 24
ERROR_VENCIDO = "vencido"  # entrada de la bandeja que ya no se debe mandar
MAX_MENSAJES_POR_BARRIDO = 20
# El barrido no toca lo que se guardó hace menos de esto (lo está mandando su hilo).
MINUTOS_ANTES_DEL_BARRIDO = 2
# Una entrada reservada («enviando») hace más de esto es de un proceso que murió.
MINUTOS_RESERVA_ENVIO = 5

# Prefijos de los botones (callback_data ≤ 64 bytes: «dz2:» + 32 hex = 36).
PREFIJO_DESHACER = "dz"
PREFIJO_DESHACER_SEGURO = "dz2"
PREFIJO_PREGUNTA = "pq"
PREFIJO_ANOTAR_EN_VIAJE = "av"
PREFIJO_ANOTAR_FIADO = "af"  # [Anotar fiado en #12]: el dueño anota lo fiado en ese viaje


# ================================================================ bandeja de salida
def entrada(
    rol: str,
    chat_id: int,
    texto: str,
    *,
    clave: str = CLAVE_AVISO,
    botones: list[list[dict]] | None = None,
    silencioso: bool = False,
    responder_a: int | None = None,
    vinculo_id: uuid.UUID | str | None = None,
) -> dict[str, Any]:
    """Una entrada de la bandeja (todavía sin mandar)."""
    return {
        "rol": rol,
        "clave": clave,
        "chat_id": chat_id,
        "texto": str(texto),
        "botones": botones,
        "silencioso": silencioso,
        "responder_a": responder_a,
        "vinculo_id": str(vinculo_id) if vinculo_id is not None else None,
        "message_id": None,
        "error": None,
        "creada": datetime.now(timezone.utc).isoformat(),
    }


def copia(
    rol: str,
    chat_id: int,
    de_chat_id: int,
    de_message_id: int,
    *,
    silencioso: bool = False,
    vinculo_id: uuid.UUID | str | None = None,
) -> dict[str, Any]:
    """Una entrada que copia el mensaje del conductor (copyMessage) en vez de escribir."""
    e = entrada(rol, chat_id, "", clave=CLAVE_COPIA, silencioso=silencioso, vinculo_id=vinculo_id)
    e["copiar_de"] = [int(de_chat_id), int(de_message_id)]
    return e


def agregar(mensaje: TelegramMensaje, entradas: list[dict[str, Any]]) -> None:
    """Suma entradas a la bandeja del mensaje. Lista NUEVA: SQLAlchemy no ve los cambios
    hechos adentro de una lista JSON."""
    if not entradas:
        return
    mensaje.avisos = [*(mensaje.avisos or []), *entradas]
    mensaje.avisos_pendientes = True


def entregar(
    db: Session, cliente: Any, mensaje: TelegramMensaje, origen: Any = None, *, ahora: datetime | None = None
) -> bool:
    """Manda lo que falta de la bandeja y hace commit. Devuelve True si todo salió.

    NUNCA lanza: se llama después del commit que movió la plata y un error aquí haría que
    el procesador reintentara el update. Un error pasajero de Telegram deja
    `avisos_pendientes` para el barrido; uno definitivo (el conductor bloqueó el bot, el
    chat ya no existe) queda anotado en la entrada y no se reintenta.

    `origen` (bot_id, update_id): el update al que esto contesta, para marcarlo
    `respondido` en cuanto le sale algo al conductor (así el procesador no le dice «no
    pude leer» a quien ya recibió su respuesta).

    Lo que lleva más de HORAS_REINTENTO_AVISOS sin salir no se manda: queda 'vencido'.
    `ahora` (el barrido) es la hora con que se mide esa edad; por defecto, la de ya."""
    try:
        return _entregar(db, cliente, mensaje, origen, ahora)
    except Exception:  # noqa: BLE001 - después del commit nada puede tumbar el update
        logger.exception("Telegram: falló la entrega de los avisos del mensaje %s", mensaje.id)
        try:
            db.rollback()
        except Exception:  # noqa: BLE001
            pass
        return False


def _releer(db: Session, mensaje: TelegramMensaje) -> TelegramMensaje | None:
    """La fila con candado y con lo que de verdad hay en la base: el objeto que trae el
    hilo puede estar viejo (expire_on_commit=False) si otro hilo ya mandó algo."""
    return db.scalars(
        select(TelegramMensaje)
        .where(TelegramMensaje.id == mensaje.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).first()


def _por_mandar(e: dict[str, Any], ahora: datetime) -> bool:
    """Le falta salir y nadie la está mandando ahora (una reserva de más de
    MINUTOS_RESERVA_ENVIO es de un proceso que murió a mitad del envío)."""
    if e.get("message_id") is not None or e.get("error"):
        return False
    reservada = e.get("enviando")
    if not reservada:
        return True
    try:
        desde = datetime.fromisoformat(reservada)
    except (TypeError, ValueError):
        return True
    return desde < ahora - timedelta(minutes=MINUTOS_RESERVA_ENVIO)


def _marcar_respondido(db: Session, origen: Any, mensaje: TelegramMensaje) -> None:
    for o in (origen, mensaje):
        if o is None:
            continue
        fila = db.get(TelegramUpdate, (o.bot_id, o.update_id))
        if fila is not None:
            fila.respondido = True


def _vieja(e: dict[str, Any], mensaje: TelegramMensaje, limite: datetime) -> bool:
    """La entrada se escribió antes de `limite`. Sin «creada» (bandejas de antes) cuenta
    la hora del mensaje, que tampoco se mueve."""
    creada: datetime | None = None
    try:
        creada = datetime.fromisoformat(e["creada"]) if e.get("creada") else None
    except (TypeError, ValueError):
        creada = None
    if creada is None:
        creada = mensaje.created_at
    if creada is None:
        return False
    if creada.tzinfo is None:
        creada = creada.replace(tzinfo=timezone.utc)
    return creada < limite


def _entregar(
    db: Session, cliente: Any, mensaje: TelegramMensaje, origen: Any, momento: datetime | None = None
) -> bool:
    """Cada entrada se RESERVA antes de mandarla (marca «enviando» con la hora, en su
    propio commit) y su message_id se guarda apenas sale. Así el barrido, o el mismo
    update reprocesado, nunca manda la misma entrada dos veces aunque corra a la vez, y
    ningún candado se tiene mientras se espera a Telegram."""
    db.commit()
    al_conductor = False
    # La respuesta en voz: solo si lo que se contesta es una nota de voz (el origen, no
    # el mensaje: un toque de botón sobre una pregunta de voz no se contesta en voz), y
    # una sola por entrega (la primera respuesta al conductor).
    hablar = getattr(origen, "clase", None) == CLASE_VOZ
    i = 0
    while True:
        fila = _releer(db, mensaje)
        if fila is None:  # pragma: no cover - el mensaje no se borra
            db.rollback()
            return True
        lista = [dict(e) for e in (fila.avisos or [])]
        ahora = datetime.now(timezone.utc)
        limite = max(ahora, momento or ahora) - timedelta(hours=HORAS_REINTENTO_AVISOS)
        vencio = False
        while i < len(lista):
            if not _por_mandar(lista[i], ahora):
                i += 1
            elif _vieja(lista[i], fila, limite):
                # Un «Anotado» o una alarma de hace días ya no ayuda: no sale.
                lista[i]["error"] = ERROR_VENCIDO
                lista[i].pop("enviando", None)
                vencio = True
                i += 1
            else:
                break
        if vencio:
            fila.avisos = lista
        if i >= len(lista):
            fila.avisos_pendientes = any(
                e.get("message_id") is None and not e.get("error") for e in lista
            )
            if al_conductor:
                _marcar_respondido(db, origen, fila)
            db.commit()
            return not fila.avisos_pendientes
        e = lista[i]
        e["enviando"] = ahora.isoformat()
        fila.avisos = lista
        db.commit()  # reservada: ya nadie más la manda

        message_id = error = None
        pendiente = False
        try:
            if e.get("copiar_de"):
                message_id = _copiar(cliente, e)
            else:
                message_id = cliente.enviar(
                    e["chat_id"], e["texto"], botones=e.get("botones"),
                    responder_a=e.get("responder_a"), silencioso=bool(e.get("silencioso")),
                )
        except TelegramError as exc:
            if exc.transitorio:
                pendiente = True
                logger.warning("Telegram: un aviso quedó pendiente (%s)", exc.codigo or "red")
            else:
                error = str(exc.codigo)
                logger.warning("Telegram: un aviso no se pudo mandar (%s)", exc.codigo)

        fila = _releer(db, mensaje)
        if fila is None:  # pragma: no cover
            db.rollback()
            return True
        lista = [dict(x) for x in (fila.avisos or [])]
        if i < len(lista):
            nueva = lista[i]
            nueva.pop("enviando", None)
            if message_id is not None:
                nueva["message_id"] = message_id
            elif error is not None:
                nueva["error"] = error
            fila.avisos = lista
            if message_id is not None and nueva.get("rol") == ROL_CONDUCTOR:
                al_conductor = True
                if nueva.get("clave") in (CLAVE_CONFIRMACION, CLAVE_PREGUNTA):
                    fila.respuesta_message_id = message_id
        if pendiente:
            # Lo que sigue también fallaría casi seguro: lo retoma el barrido.
            fila.avisos_pendientes = True
            if al_conductor:
                _marcar_respondido(db, origen, fila)
            db.commit()
            return False
        empresa_id, fila_vinculo = fila.empresa_id, fila.vinculo_id
        db.commit()
        if (
            hablar and message_id is not None and e.get("rol") == ROL_CONDUCTOR
            and e.get("clave") in (CLAVE_CONFIRMACION, CLAVE_PREGUNTA, CLAVE_RESPUESTA)
        ):
            hablar = False
            habla.responder_en_voz(
                db, cliente, empresa_id=empresa_id, chat_id=e["chat_id"], texto=e["texto"],
                vinculo_id=e.get("vinculo_id") or fila_vinculo,
            )
        i += 1


def _copiar(cliente: Any, e: dict[str, Any]) -> int:
    """La foto del conductor en el chat del dueño. Si no se puede por algo que no es de
    la red (el conductor la borró, un cliente sin copyMessage), queda el error en la
    entrada y el aviso de texto, que va después, sale igual: la foto nunca se lleva el
    aviso por delante."""
    de_chat_id, de_message_id = e["copiar_de"]
    try:
        return cliente.copiar(e["chat_id"], de_chat_id, de_message_id, silencioso=bool(e.get("silencioso")))
    except TelegramError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise TelegramError("copyMessage", 400, type(exc).__name__) from exc


def tarea_avisos_pendientes(db: Session, ahora: datetime) -> None:
    """Tarea del barrido (A11): vuelve a intentar lo que no salió por un error pasajero de
    Telegram. Solo lo de las últimas 24 h, medidas por entrada (`_vieja`): lo de antes se
    marca 'vencido' y no sale."""
    from app.modules.telegram import procesador

    mensajes = db.scalars(
        select(TelegramMensaje)
        .where(
            TelegramMensaje.avisos_pendientes.is_(True),
            # Lo recién guardado lo está mandando el hilo que lo anotó: no se le compite.
            TelegramMensaje.updated_at < ahora - timedelta(minutes=MINUTOS_ANTES_DEL_BARRIDO),
        )
        .order_by(TelegramMensaje.updated_at)
        .limit(MAX_MENSAJES_POR_BARRIDO)
    ).all()
    if not mensajes:
        return
    cliente = procesador.nuevo_cliente()
    try:
        for mensaje in mensajes:
            entregar(db, cliente, mensaje, ahora=ahora)
    finally:
        procesador._cerrar_cliente(cliente)


def marcar_entradas(
    mensaje: TelegramMensaje,
    nuevo_texto: Any,
    *,
    solo_rol: str | None = None,
    quitar_botones: bool = True,
    claves: tuple[str, ...] = (CLAVE_CONFIRMACION, CLAVE_AVISO),
) -> list[dict[str, Any]]:
    """Cambia en la bandeja el texto de cada mensaje ya enviado (y, si `quitar_botones`,
    le quita los botones) SIN llamar a Telegram, y devuelve las ediciones que hay que
    hacer en Telegram DESPUÉS del commit (`aplicar_ediciones`): nada de red con candados
    tomados. `nuevo_texto` recibe el texto viejo y devuelve el nuevo."""
    lista = [dict(e) for e in (mensaje.avisos or [])]
    ediciones = []
    for e in lista:
        if e.get("message_id") is None or e.get("clave") not in claves:
            continue
        if solo_rol is not None and e.get("rol") != solo_rol:
            continue
        e["texto"] = nuevo_texto(e["texto"])
        e["botones"] = None if quitar_botones else e.get("botones")
        ediciones.append(
            {"chat_id": e["chat_id"], "message_id": e["message_id"], "texto": e["texto"],
             "botones": e["botones"]}
        )
    if ediciones:
        mensaje.avisos = lista
    return ediciones


def aplicar_ediciones(cliente: Any, ediciones: list[dict[str, Any]]) -> None:
    """Las ediciones de `marcar_entradas`, ya sin candados. Un error de Telegram no
    detiene las demás (el texto ya quedó guardado en la bandeja)."""
    for e in ediciones:
        try:
            cliente.editar(e["chat_id"], e["message_id"], e["texto"], botones=e["botones"])
        except TelegramError as exc:
            logger.info("Telegram: no se pudo editar un aviso (%s)", exc.codigo)


def editar_entradas(
    cliente: Any,
    mensaje: TelegramMensaje,
    nuevo_texto: Any,
    *,
    solo_rol: str | None = None,
    quitar_botones: bool = True,
) -> list[dict[str, Any]]:
    """Marca y edita de una vez, para quien ya no tiene candados tomados, y devuelve la
    lista actualizada para guardarla. Al cambiar un valor (U6) los botones se quedan: el
    gasto sigue anotado y se puede deshacer."""
    ediciones = marcar_entradas(mensaje, nuevo_texto, solo_rol=solo_rol, quitar_botones=quitar_botones)
    aplicar_ediciones(cliente, ediciones)
    return list(mensaje.avisos or [])


# ===================================================================== botones
def boton_ver(viaje_id: uuid.UUID | str) -> dict[str, str]:
    """[Ver en Lactis]: la pantalla de viáticos del viaje (todo gasto del bot va ahí)."""
    return {
        "text": textos.BOTON_VER_EN_LACTIS,
        "url": textos.enlace_ver_en_lactis(settings.LACTIS_FRONT_URL, viaje_id),
    }


def boton_ver_viaje(viaje_id: uuid.UUID | str) -> dict[str, str]:
    """[Ver en Lactis] a la pantalla del viaje (donde están sus fletes)."""
    return {
        "text": textos.BOTON_VER_EN_LACTIS,
        "url": textos.enlace_ver_viaje(settings.LACTIS_FRONT_URL, viaje_id),
    }


def boton_deshacer(mensaje_id: uuid.UUID) -> dict[str, str]:
    return {"text": textos.BOTON_DESHACER, "callback_data": f"{PREFIJO_DESHACER}:{mensaje_id.hex}"}


def botones_confirmacion(mensaje_id: uuid.UUID, viaje_id: uuid.UUID) -> list[list[dict]]:
    """[Deshacer] [Ver en Lactis] (U5)."""
    return [[boton_deshacer(mensaje_id), boton_ver(viaje_id)]]


def callback_pregunta(mensaje_id: uuid.UUID, n: int, indice: int) -> str:
    """`pq:{mensaje}:{n}:{opción}` (A5): el número de la pregunta viaja en el botón para
    que un toque viejo (o doble) no conteste una pregunta nueva."""
    return f"{PREFIJO_PREGUNTA}:{mensaje_id.hex}:{n}:{indice}"


# ================================================================ dueños (U4)
def _usuario(db: Session, usuario_id: uuid.UUID | None):
    from app.modules.usuarios.models import Usuario

    return db.get(Usuario, usuario_id) if usuario_id is not None else None


def avisos_de_gasto(
    db: Session,
    empresa_id: uuid.UUID,
    texto: str,
    *,
    mensaje_id: uuid.UUID,
    viaje_id: uuid.UUID,
    excluir_telegram_user_id: int | None,
    modos: tuple[str, ...] = (AVISOS_CADA_GASTO,),
    ver: Any = None,
) -> list[dict[str, Any]]:
    """El aviso de un gasto anotado (U4): sin sonido, solo a los dueños que lo pidieron
    uno por uno ('cada_gasto'), con [Deshacer] solo si ese usuario puede eliminar en
    transporte, y [Ver en Lactis]. El dueño que maneja su propio camión no se avisa a sí
    mismo. Un flete usa otros `modos` (el resumen de las 8 p. m. no trae fletes) y su
    propio botón `ver` (la pantalla del viaje)."""
    ver = ver or boton_ver
    resultado = []
    for dueno in duenos_para_avisar(db, empresa_id, "consultar"):
        if excluir_telegram_user_id is not None and dueno.telegram_user_id == excluir_telegram_user_id:
            continue
        if dueno.avisos_modo not in modos:
            continue  # 'resumen' le llega a las 8 p. m.; 'ninguno', nunca
        fila = [ver(viaje_id)]
        if usuario_con_acceso(_usuario(db, dueno.usuario_id), empresa_id, "eliminar"):
            fila.insert(0, boton_deshacer(mensaje_id))
        resultado.append(
            entrada(ROL_DUENO, dueno.chat_id, texto, botones=[fila], silencioso=True,
                    vinculo_id=dueno.id)
        )
    # Los invitados (sin usuario de Lactis): el mismo aviso, SIN botones. [Deshacer] y
    # [Ver en Lactis] se los rechazaría el servidor: no tienen con qué entrar.
    ya = {e["chat_id"] for e in resultado}
    for invitado in invitados_para_avisar(db, empresa_id):
        if excluir_telegram_user_id is not None and invitado.telegram_user_id == excluir_telegram_user_id:
            continue
        if invitado.avisos_modo not in modos or invitado.chat_id in ya:
            continue
        resultado.append(
            entrada(ROL_DUENO, invitado.chat_id, texto, botones=None, silencioso=True,
                    vinculo_id=invitado.id)
        )
    return resultado


def avisos_de_accion(
    db: Session,
    empresa_id: uuid.UUID,
    texto: str,
    *,
    botones: list[list[dict]] | None = None,
    excluir_telegram_user_id: int | None = None,
    botones_si_puede: tuple[str, ...] = (),
    texto_sin_botones: str | None = None,
    silencioso: bool = False,
    copiar_de: tuple[int, int] | None = None,
    clave: str = CLAVE_AVISO,
) -> list[dict[str, Any]]:
    """Lo que pide que el dueño haga algo (U4): con sonido y a todos los dueños activos,
    sin importar `avisos_modo`.

    `botones_si_puede`: los botones solo van a quien hoy puede alguna de esas acciones de
    transporte (o es superadmin); los demás reciben `texto_sin_botones`, sin botones. Un
    botón que el servidor siempre le rechazaría no se manda.

    `copiar_de` (chat, mensaje): el mensaje del conductor (la foto del recibo) va copiado
    justo antes del aviso, para que el dueño vea lo que tiene que anotar."""
    resultado = []
    for dueno in duenos_para_avisar(db, empresa_id, "consultar"):
        if excluir_telegram_user_id is not None and dueno.telegram_user_id == excluir_telegram_user_id:
            continue
        sus_botones, su_texto = botones, texto
        if botones and botones_si_puede:
            usuario = _usuario(db, dueno.usuario_id)
            if not any(usuario_con_acceso(usuario, empresa_id, a) for a in botones_si_puede):
                sus_botones, su_texto = None, texto_sin_botones or texto
        if copiar_de is not None:
            resultado.append(
                copia(ROL_DUENO, dueno.chat_id, *copiar_de, silencioso=silencioso, vinculo_id=dueno.id)
            )
        resultado.append(
            entrada(ROL_DUENO, dueno.chat_id, su_texto, clave=clave, botones=sus_botones,
                    silencioso=silencioso, vinculo_id=dueno.id)
        )
    return resultado


# ============================================================ notificaciones (A15)
def usuarios_que_consultan(db: Session, empresa_id: uuid.UUID) -> list:
    """Los usuarios con un rol EN esa empresa que hoy pueden ver transporte (activos, no
    bloqueados ni borrados). El superadmin no entra: no es de la empresa y le llegarían
    las notificaciones de todas."""
    from app.modules.usuarios.models import Usuario, UsuarioRol

    usuarios = db.scalars(
        select(Usuario)
        .join(UsuarioRol, UsuarioRol.usuario_id == Usuario.id)
        .where(UsuarioRol.empresa_id == empresa_id)
        .distinct()
    ).all()
    return [u for u in usuarios if usuario_con_acceso(u, empresa_id, "consultar")]


def notificar_usuarios(
    db: Session,
    empresa_id: uuid.UUID,
    texto: str,
    referencia: str,
    *,
    autor_id: uuid.UUID | None = None,
) -> int:
    """A15: una notificación de Lactis por usuario (`referencia` + «:{usuario_id}», que
    también evita repetirla si el mensaje se reprocesa). No hace commit. Devuelve cuántas
    creó."""
    from app.modules.notificaciones.models import TIPO_TELEGRAM_GASTO, Notificacion

    titulo, cuerpo = textos.notificacion_de_aviso(texto)
    creadas = 0
    for usuario in usuarios_que_consultan(db, empresa_id):
        ref = f"{referencia}:{usuario.id}"[:200]
        ya = db.scalar(
            select(Notificacion.id).where(
                Notificacion.empresa_id == empresa_id, Notificacion.referencia == ref
            )
        )
        if ya is not None:
            continue
        db.add(
            Notificacion(
                empresa_id=empresa_id,
                usuario_id=usuario.id,
                tipo=TIPO_TELEGRAM_GASTO,
                titulo=titulo,
                mensaje=cuerpo,
                referencia=ref,
                created_by=autor_id,
                updated_by=autor_id,
            )
        )
        creadas += 1
    return creadas
