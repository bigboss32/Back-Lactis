"""Vínculos del bot de Telegram: códigos, vincular, desvincular, sugerencias de nombres,
contextos y paywall.

QUÉ ES UN VÍNCULO. Un Telegram puede ser de dos cosas en una empresa:
- un CONDUCTOR, identificado por su nombre (en transporte el conductor es solo el
  texto del viaje). Manda gastos y el bot los anota en su viaje en curso. Nace activo.
- un USUARIO de Lactis (el dueño), que recibe los avisos con el botón Deshacer. Nace
  PENDIENTE y queda activo solo cuando él confirma en Lactis que ese Telegram es suyo:
  así quien vio el enlace por encima del hombro no se queda con los avisos.

CÓMO SE VINCULA. El dueño genera un código en la página; en la base queda SOLO su
SHA-256 (un código mete plata en los libros). El conductor abre el enlace
`t.me/<bot>?start=<código>` y el procesador del bot llama `canjear_codigo`. El código
del conductor vence a las TELEGRAM_CODIGO_HORAS; el propio del dueño, a los 30 minutos.

LOS AVISOS POR TELEGRAM NO SE MANDAN DESDE AQUÍ ADENTRO. Toda función que cambia un
vínculo devuelve la lista de `AvisoTelegram` que hay que mandar, y quien la llama los
manda DESPUÉS del commit (el router con `mandar_avisos` en segundo plano; el procesador
con su propio cliente). Si se mandaran antes, un rollback dejaría a un conductor leyendo
«quedó desvinculado» de algo que no pasó.

AUTORÍA. En la web, la del usuario que hace la petición. En el canje no hay usuario: la
auditoría queda a nombre de quien generó el código (`codigo.created_by`) con
`ip='telegram'`, porque es él quien autorizó ese vínculo.
"""
from __future__ import annotations

import hashlib
import io
import logging
import re
import secrets
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from sqlalchemy import case, or_, select
from sqlalchemy.orm import Session

from app.common.repository import BaseRepository
from app.common.service import BaseService, serialize_entity
from app.core.config import settings
from app.core.context import RequestContext
from app.core.deps import bloqueo_de_suscripcion
from app.core.exceptions import BusinessError, NotFoundError
from app.core.permissions import ROL_SUPERADMIN
from app.modules.telegram.models import (
    AVISOS_NINGUNO,
    BAJA_DESVINCULADO,
    BAJA_REEMPLAZADO,
    BAJA_SIN_CONFIRMAR,
    BAJA_USUARIO_SIN_ACCESO,
    VINCULO_ACTIVO,
    VINCULO_CONDUCTOR,
    VINCULO_INVITADO,
    VINCULO_PENDIENTE,
    VINCULO_USUARIO,
    TelegramCodigo,
    TelegramVinculo,
)
from app.modules.telegram import textos
from app.modules.telegram.nombres import clave_conductor, coincide_flexible, vinculo_del_viaje
from app.modules.telegram.schemas import (
    InvitadoRead,
    MiVinculoRead,
    SugerenciaConductor,
    SugerenciasConductoresTransporte,
    TelegramCodigoCreado,
    TelegramCodigoRead,
    TelegramEstado,
    TelegramVinculoRead,
    ViajeEnCursoCorto,
)
from app.modules.transporte.caja_repository import clave_de_nombre, normalizar_nombre
from app.modules.transporte.models import ESTADO_VIAJE_EN_CURSO, Viaje

logger = logging.getLogger("lactis.telegram.vinculos")

# El código propio del dueño vence rápido: él lo abre en su celular en ese momento.
MINUTOS_CODIGO_PROPIO = 30
# Y el vínculo que nace de ese código tiene el mismo plazo para que lo confirme en Lactis.
MINUTOS_CONFIRMAR_PROPIO = 30
# Más enlaces sin usar que esto no tiene sentido y llena la tabla de basura.
MAX_CODIGOS_PENDIENTES = 20
# Invitados a los avisos por empresa (los que ya reciben más las invitaciones sin usar):
# los avisos llevan plata y nombres, y cada uno es un mensaje más por gasto.
MAX_INVITADOS = 10

# El parámetro `start` de Telegram solo admite [A-Za-z0-9_-], hasta 64 caracteres.
# `token_urlsafe(16)` da 22 de esos (128 bits).
_FORMA_CODIGO = re.compile(r"[A-Za-z0-9_-]{16,64}")
_CODIGO_EN_ENLACE = re.compile(r"start=([A-Za-z0-9_-]{22})(?![A-Za-z0-9_-])")
_CODIGO_SUELTO = re.compile(r"(?<![A-Za-z0-9_-])([A-Za-z0-9_-]{22})(?![A-Za-z0-9_-])")

# Resultado de canjear un código (ResultadoCanje.resultado)
CANJE_CONDUCTOR = "conductor"  # quedó vinculado un conductor (activo)
CANJE_USUARIO_PENDIENTE = "usuario_pendiente"  # el dueño tiene que confirmar en Lactis
CANJE_INVALIDO = "invalido"  # no existe, ya se usó, venció, lo anularon o no aplica
CANJE_OTRA_EMPRESA = "otra_empresa"  # ese Telegram ya es conductor de otra empresa
CANJE_YA_VINCULADO = "ya_vinculado"  # el conductor abrió otra vez SU enlace ya usado
CANJE_BOT_APAGADO = "bot_apagado"  # el bot no está activo para la empresa del enlace
CANJE_INVITADO = "invitado"  # quedó invitado a los avisos (activo)
CANJE_YA_RECIBE = "ya_recibe"  # ese Telegram ya recibe los avisos de esa empresa

# ------------------------------------------------------------------------ textos
# Los textos viven en textos.py (una sola fuente).


def nombre_en_telegram(telegram_usuario: str | None, telegram_nombre: str | None) -> str:
    """«@usuario» si tiene usuario de Telegram; si no, el nombre que puso en Telegram."""
    if telegram_usuario:
        return f"@{telegram_usuario}"
    return telegram_nombre or "sin nombre en Telegram"


# --------------------------------------------------------------- avisos y canje
@dataclass(frozen=True)
class AvisoTelegram:
    """Un mensaje que hay que mandar por el bot DESPUÉS del commit.

    `botones` va en la forma del cliente: filas de {"text", "callback_data" | "url"}.
    `con_sonido=False` es para lo informativo; lo que pide que alguien haga algo va
    con sonido (U4).
    """

    chat_id: int
    texto: str
    con_sonido: bool = True
    botones: list[list[dict]] | None = None


@dataclass
class ResultadoCanje:
    """Lo que pasó al canjear un código, para que el procesador conteste.

    - `respuesta`: lo que se le contesta a quien abrió el enlace.
    - `teclado_fijo`: si a esa respuesta hay que ponerle el teclado fijo del conductor
      («Cuánto me queda» / «Lo de hoy», U8).
    - `avisos`: lo que hay que mandarles a otros (dueños vinculados, el Telegram viejo).
    """

    resultado: str
    respuesta: str
    vinculo_id: uuid.UUID | None = None
    empresa_id: uuid.UUID | None = None
    teclado_fijo: bool = False
    avisos: list[AvisoTelegram] = field(default_factory=list)


# ------------------------------------------------------------------- utilidades
def _ahora() -> datetime:
    return datetime.now(timezone.utc)


def _utc(momento: datetime) -> datetime:
    """SQLite devuelve las fechas sin zona aunque se guardaron en UTC: se la pone para
    poder compararlas con la hora de ahora sin que reviente."""
    return momento if momento.tzinfo is not None else momento.replace(tzinfo=timezone.utc)


def hash_codigo(codigo: str) -> str:
    return hashlib.sha256(codigo.encode("utf-8")).hexdigest()


def enlace_de(codigo: str) -> str:
    return f"https://t.me/{settings.TELEGRAM_BOT_USERNAME.lstrip('@')}?start={codigo}"


def qr_svg_de(enlace: str) -> str | None:
    """El QR del enlace como documento SVG (con xmlns, para usarlo en un <img> con data
    URI) y fondo blanco, para que se pueda escanear aunque la página esté en modo oscuro.

    segno se importa aquí adentro: si faltara, la app arranca igual y solo se pierde el
    QR (el enlace sigue sirviendo).
    """
    try:
        import segno
    except ImportError:  # pragma: no cover - segno está en requirements
        logger.warning("segno no está instalado: el código sale sin QR")
        return None
    buffer = io.BytesIO()
    segno.make(enlace, error="m").save(
        buffer, kind="svg", scale=4, border=2, xmldecl=False,
        svgclass=None, lineclass=None, light="#fff",
    )
    return buffer.getvalue().decode("ascii")


def codigo_en_texto(texto: str | None) -> str | None:
    """Un código de vinculación metido en un texto: el enlace completo pegado o el
    código suelto (22 caracteres). Sirve para el desconocido que, en vez de tocar el
    enlace, lo pega en el chat (U2). Solo dice si HAY algo con forma de código: si sirve
    o no lo decide `canjear_codigo`."""
    if not texto:
        return None
    encontrado = _CODIGO_EN_ENLACE.search(texto) or _CODIGO_SUELTO.search(texto)
    return encontrado.group(1) if encontrado else None


def _nombre_empresa(db: Session, empresa_id: uuid.UUID) -> str:
    from app.modules.empresas.models import Empresa

    empresa = db.get(Empresa, empresa_id)
    return empresa.nombre if empresa is not None else "la empresa"


# ------------------------------------------------------- permisos y contextos
def es_superadmin(usuario) -> bool:
    """Igual que en `get_context`: tiene el rol global de Administrador General."""
    return any(
        asignacion.empresa_id is None
        and asignacion.rol is not None
        and asignacion.rol.nombre == ROL_SUPERADMIN
        for asignacion in usuario.asignaciones
    )


def usuario_con_acceso(usuario, empresa_id: uuid.UUID, accion: str = "consultar") -> bool:
    """Si el usuario puede hoy `transporte:<accion>` en esa empresa: activo, no
    bloqueado, no borrado y con el permiso en sus roles DE ESA empresa (o superadmin).
    Se revisa en cada envío y no solo al vincular: un empleado al que le quitan el
    acceso no puede seguir viendo los gastos por Telegram."""
    if usuario is None or usuario.deleted_at is not None:
        return False
    if usuario.estado != "activo" or usuario.bloqueado:
        return False
    if es_superadmin(usuario):
        return True
    return any(
        permiso.modulo == "transporte" and permiso.accion == accion
        for rol in usuario.roles_en(empresa_id)
        for permiso in rol.permisos
    )


def contexto_conductor(vinculo: TelegramVinculo) -> RequestContext:
    """El contexto con el que el bot anota y deshace lo que manda un conductor.

    Solo lo que el bot necesita (crear y eliminar en transporte) y NUNCA superadmin:
    `system_context()` lo es, y con él un mensaje de Telegram podría tocar cualquier
    empresa. La autoría queda con el id del vínculo.
    """
    return RequestContext(
        user=None,
        user_id=vinculo.id,
        empresa_id=vinculo.empresa_id,
        empresa_ids=frozenset({vinculo.empresa_id}),
        roles=["telegram"],
        permisos={("transporte", "crear"), ("transporte", "eliminar")},
        is_superadmin=False,
        ip="telegram",
    )


def contexto_de_usuario(usuario, empresa_id: uuid.UUID) -> RequestContext:
    """El contexto de un dueño que actúa desde Telegram (Deshacer, Desvincular), armado
    como `get_context`: sus roles y permisos reales en ESA empresa."""
    roles = usuario.roles_en(empresa_id)
    return RequestContext(
        user=usuario,
        user_id=usuario.id,
        empresa_id=empresa_id,
        sucursal_id=usuario.sucursal_id,
        empresa_ids=usuario.empresas_ids,
        roles=[rol.nombre for rol in roles],
        permisos={(permiso.modulo, permiso.accion) for rol in roles for permiso in rol.permisos},
        is_superadmin=es_superadmin(usuario),
        ip="telegram",
    )


def contexto_del_bot(empresa_id: uuid.UUID, user_id: uuid.UUID | None = None) -> RequestContext:
    """Para lo que hace el bot sin que nadie lo pida en ese momento (canje, barrido):
    sin permisos propios; la autoría es de quien se indique."""
    return RequestContext(
        user_id=user_id,
        empresa_id=empresa_id,
        empresa_ids=frozenset({empresa_id}),
        roles=["telegram"],
        ip="telegram",
    )


def suscripcion_bloqueada(db: Session, empresa_id: uuid.UUID) -> bool:
    """El mismo paywall de la web (`bloqueo_de_suscripcion`): si la empresa no puede
    entrar a Lactis, el bot tampoco anota. Una empresa que no existe cuenta como
    bloqueada."""
    return bloqueo_de_suscripcion(db, empresa_id) is not None


def bot_bloqueado(db: Session, empresa_id: uuid.UUID) -> bool:
    """El bot no puede mover plata de esa empresa: está apagado para ella
    (TELEGRAM_EMPRESAS_HABILITADAS) o la suscripción está bloqueada (A18). Vale para los
    mensajes, los botones y el barrido por igual."""
    return not settings.telegram_empresa_habilitada(empresa_id) or suscripcion_bloqueada(db, empresa_id)


# ------------------------------------------------------------- repositorios
class TelegramVinculoRepository(BaseRepository[TelegramVinculo]):
    model = TelegramVinculo
    default_order_by = "vinculado_en"


class TelegramCodigoRepository(BaseRepository[TelegramCodigo]):
    model = TelegramCodigo


# ------------------------------------------------------- viajes del conductor
def pares_conductores_activos(
    db: Session, empresa_id: uuid.UUID
) -> list[tuple[uuid.UUID, str | None]]:
    filas = db.execute(
        select(TelegramVinculo.id, TelegramVinculo.conductor_nombre).where(
            TelegramVinculo.empresa_id == empresa_id,
            TelegramVinculo.tipo == VINCULO_CONDUCTOR,
            TelegramVinculo.deleted_at.is_(None),
        )
    ).all()
    return [(fila.id, fila.conductor_nombre) for fila in filas]


def viajes_de(
    db: Session, vinculo: TelegramVinculo, estados: Iterable[str] = (ESTADO_VIAJE_EN_CURSO,)
) -> list[Viaje]:
    """Los viajes de la empresa del vínculo, en esos estados, que son de ese conductor
    según la regla de `nombres.py`. Ordenados por salida (el más viejo primero).

    Un vínculo que no es de conductor o ya se dio de baja no tiene viajes: el bot no
    debe anotar nada a su nombre.
    """
    if vinculo.tipo != VINCULO_CONDUCTOR or vinculo.deleted_at is not None:
        return []
    pares = pares_conductores_activos(db, vinculo.empresa_id)
    filas = db.execute(
        select(Viaje.id, Viaje.conductor_nombre).where(
            Viaje.empresa_id == vinculo.empresa_id,
            Viaje.deleted_at.is_(None),
            Viaje.estado.in_(tuple(estados)),
        )
    ).all()
    ids = [fila.id for fila in filas if vinculo_del_viaje(fila.conductor_nombre, pares) == vinculo.id]
    if not ids:
        return []
    return list(
        db.scalars(
            select(Viaje).where(Viaje.id.in_(ids)).order_by(Viaje.fecha_salida, Viaje.numero)
        ).all()
    )


def viajes_en_curso_de(db: Session, vinculo: TelegramVinculo) -> list[Viaje]:
    """Los viajes en curso del conductor del vínculo (0, 1 o varios)."""
    return viajes_de(db, vinculo, (ESTADO_VIAJE_EN_CURSO,))


def _viajes_en_curso_por_vinculo(
    db: Session, empresa_id: uuid.UUID
) -> dict[uuid.UUID, list[ViajeEnCursoCorto]]:
    """Para la página: los viajes en curso de cada vínculo, el más reciente primero, en
    dos consultas para toda la tabla (y sin cargar los gastos de cada viaje)."""
    pares = pares_conductores_activos(db, empresa_id)
    filas = db.execute(
        select(
            Viaje.id, Viaje.numero, Viaje.destino, Viaje.fecha_salida, Viaje.conductor_nombre
        )
        .where(
            Viaje.empresa_id == empresa_id,
            Viaje.deleted_at.is_(None),
            Viaje.estado == ESTADO_VIAJE_EN_CURSO,
        )
        .order_by(Viaje.fecha_salida.desc(), Viaje.numero.desc())
    ).all()
    resultado: dict[uuid.UUID, list[ViajeEnCursoCorto]] = {}
    for fila in filas:
        dueno = vinculo_del_viaje(fila.conductor_nombre, pares)
        if dueno is not None:
            resultado.setdefault(dueno, []).append(
                ViajeEnCursoCorto(
                    id=fila.id, numero=fila.numero, destino=fila.destino,
                    fecha_salida=fila.fecha_salida,
                )
            )
    return resultado


def _nombres_de_viajes(db: Session, empresa_id: uuid.UUID) -> list[str]:
    """Los nombres de conductor de los viajes de la empresa (anulados incluidos, como
    en ventas: un nombre ya usado sigue siendo una buena sugerencia), del viaje más
    reciente al más viejo."""
    return [
        nombre
        for nombre in db.scalars(
            select(Viaje.conductor_nombre)
            .where(
                Viaje.empresa_id == empresa_id,
                Viaje.deleted_at.is_(None),
                Viaje.conductor_nombre.is_not(None),
            )
            .order_by(Viaje.fecha_salida.desc(), Viaje.numero.desc())
        ).all()
        if normalizar_nombre(nombre)
    ]


# ------------------------------------------------------------------- dueños
def _notificar_segun_permiso(
    db: Session, empresa_id: uuid.UUID, texto_de: Callable[[bool], str], referencia: str
) -> None:
    """A15 con el texto de cada usuario: `texto_de(puede_desvincular)`, según si ese
    usuario puede `transporte:eliminar`. Una notificación por usuario que consulta
    transporte (`referencia` + «:{usuario_id}», que evita repetirla si el mensaje se
    reprocesa), igual que `avisos.notificar_usuarios`. No hace commit."""
    from app.modules.notificaciones.models import TIPO_TELEGRAM_GASTO, Notificacion
    from app.modules.telegram.avisos import usuarios_que_consultan

    for usuario in usuarios_que_consultan(db, empresa_id):
        ref = f"{referencia}:{usuario.id}"[:200]
        ya = db.scalar(
            select(Notificacion.id).where(
                Notificacion.empresa_id == empresa_id, Notificacion.referencia == ref
            )
        )
        if ya is not None:
            continue
        titulo, cuerpo = textos.notificacion_de_aviso(
            texto_de(usuario_con_acceso(usuario, empresa_id, "eliminar"))
        )
        db.add(
            Notificacion(
                empresa_id=empresa_id, usuario_id=usuario.id, tipo=TIPO_TELEGRAM_GASTO,
                titulo=titulo, mensaje=cuerpo, referencia=ref,
            )
        )


def duenos_para_avisar(
    db: Session, empresa_id: uuid.UUID, accion: str = "consultar"
) -> list[TelegramVinculo]:
    """Los vínculos de dueño ACTIVOS de la empresa cuyo usuario hoy puede
    `transporte:<accion>`.

    Ojo, tiene un efecto a propósito: el vínculo de un usuario que ya ni siquiera puede
    CONSULTAR transporte (lo bloquearon, lo borraron, le quitaron el rol) se da de baja
    con motivo 'usuario_sin_acceso', para no volver a mandarle nada. No hace commit.
    Los pendientes no reciben nada: todavía no se sabe si ese Telegram es suyo.
    """
    from app.modules.usuarios.models import Usuario

    vinculos = db.scalars(
        select(TelegramVinculo).where(
            TelegramVinculo.empresa_id == empresa_id,
            TelegramVinculo.tipo == VINCULO_USUARIO,
            TelegramVinculo.deleted_at.is_(None),
            TelegramVinculo.estado == VINCULO_ACTIVO,
        )
    ).all()
    servicio = TelegramVinculoService(db, contexto_del_bot(empresa_id))
    resultado: list[TelegramVinculo] = []
    for vinculo in vinculos:
        usuario = db.get(Usuario, vinculo.usuario_id)
        if not usuario_con_acceso(usuario, empresa_id, "consultar"):
            servicio.dar_de_baja(vinculo, BAJA_USUARIO_SIN_ACCESO)
            continue
        if accion == "consultar" or usuario_con_acceso(usuario, empresa_id, accion):
            resultado.append(vinculo)
    return resultado


def invitados_para_avisar(db: Session, empresa_id: uuid.UUID) -> list[TelegramVinculo]:
    """Los invitados ACTIVOS de la empresa: reciben los avisos de los gastos anotados, sin
    botones (no tienen usuario de Lactis: cualquier botón se lo rechazaría el servidor)."""
    return list(
        db.scalars(
            select(TelegramVinculo)
            .where(
                TelegramVinculo.empresa_id == empresa_id,
                TelegramVinculo.tipo == VINCULO_INVITADO,
                TelegramVinculo.deleted_at.is_(None),
                TelegramVinculo.estado == VINCULO_ACTIVO,
            )
            .order_by(TelegramVinculo.vinculado_en)
        ).all()
    )


def _telegram_ya_recibe(
    db: Session, empresa_id: uuid.UUID, telegram_user_id: int
) -> TelegramVinculo | None:
    """El vínculo con el que ese Telegram YA recibe los avisos de la empresa (como usuario
    de Lactis o como invitado), si lo hay: dos vínculos le mandarían cada aviso dos veces."""
    return db.scalars(
        select(TelegramVinculo).where(
            TelegramVinculo.empresa_id == empresa_id,
            TelegramVinculo.telegram_user_id == telegram_user_id,
            TelegramVinculo.tipo.in_((VINCULO_USUARIO, VINCULO_INVITADO)),
            TelegramVinculo.deleted_at.is_(None),
            TelegramVinculo.estado == VINCULO_ACTIVO,
        )
    ).first()


def _texto_ya_recibe(vinculo: TelegramVinculo, empresa: str) -> str:
    """«Ya recibe los avisos», salvo que ese vínculo los tenga apagados."""
    if vinculo.avisos_modo == AVISOS_NINGUNO:
        return textos.ya_vinculado_sin_avisos(empresa, vinculo.tipo == VINCULO_USUARIO)
    return textos.ya_recibe_avisos(empresa)


def dar_de_baja_pendientes_vencidos(db: Session, ahora: datetime | None = None) -> int:
    """Para el barrido (A8): los vínculos de dueño que nadie confirmó en
    MINUTOS_CONFIRMAR_PROPIO se dan de baja con motivo 'sin_confirmar'. Devuelve
    cuántos. No hace commit."""
    ahora = ahora or _ahora()
    limite = timedelta(minutes=MINUTOS_CONFIRMAR_PROPIO)
    pendientes = db.scalars(
        select(TelegramVinculo).where(
            TelegramVinculo.tipo == VINCULO_USUARIO,
            TelegramVinculo.deleted_at.is_(None),
            TelegramVinculo.estado == VINCULO_PENDIENTE,
        )
    ).all()
    cuantos = 0
    for vinculo in pendientes:
        if _utc(vinculo.vinculado_en) + limite < ahora:
            TelegramVinculoService(db, contexto_del_bot(vinculo.empresa_id)).dar_de_baja(
                vinculo, BAJA_SIN_CONFIRMAR
            )
            cuantos += 1
    return cuantos


# --------------------------------------------------------------------- códigos
class TelegramCodigoService(BaseService[TelegramCodigo]):
    repository_cls = TelegramCodigoRepository
    modulo = "transporte"

    def _exigir_bot_abierto(self) -> None:
        if not settings.telegram_configurado:
            raise BusinessError(
                "El bot de Telegram todavía no está configurado en el servidor.",
                code="telegram_no_configurado",
            )
        if not settings.telegram_empresa_habilitada(self.ctx.empresa_id):
            raise BusinessError(
                "El bot de Telegram no está activado para esta empresa.",
                code="telegram_no_habilitado",
            )

    def pendientes(self, tipo: str = VINCULO_CONDUCTOR) -> list[TelegramCodigo]:
        """Los códigos sin usar, sin anular y sin vencer, del que vence primero al
        último. El vencimiento se compara en Python por las fechas sin zona de SQLite."""
        ahora = _ahora()
        codigos = self.db.scalars(
            self.repo.base_query()
            .where(TelegramCodigo.tipo == tipo, TelegramCodigo.usado_en.is_(None))
            .order_by(TelegramCodigo.vence_en)
        ).all()
        return [codigo for codigo in codigos if _utc(codigo.vence_en) > ahora]

    def _anular(self, codigo: TelegramCodigo) -> None:
        antes = serialize_entity(codigo)
        self.repo.soft_delete(codigo, deleted_by=self.ctx.user_id)
        self._audit("eliminar", codigo.id, antes, serialize_entity(codigo))

    def _crear(self, datos: dict, vence_en: datetime) -> tuple[TelegramCodigo, str]:
        codigo = secrets.token_urlsafe(16)
        obj = self.repo.create(
            self._prepare_create_data({**datos, "codigo_hash": hash_codigo(codigo), "vence_en": vence_en})
        )
        self._audit("crear", obj.id, None, serialize_entity(obj))
        return obj, codigo

    def crear_para_conductor(self, conductor_nombre: str) -> TelegramCodigoCreado:
        """Código para vincular el Telegram de un conductor.

        El nombre se guarda con la escritura del viaje más reciente que tenga la misma
        clave (así el vínculo y el viaje coinciden aunque el dueño lo escriba distinto
        de mayúsculas). Un código nuevo ANULA los pendientes del mismo conductor: si el
        enlace se perdió, se genera otro y el viejo deja de servir.
        """
        self._exigir_bot_abierto()
        limpio = normalizar_nombre(conductor_nombre)
        if not limpio:
            raise BusinessError("Escriba el nombre del conductor.")
        clave = clave_conductor(limpio)
        nombre_vinculado = self.db.scalars(
            select(TelegramVinculo.conductor_nombre).where(
                TelegramVinculo.empresa_id == self.ctx.empresa_id,
                TelegramVinculo.tipo == VINCULO_CONDUCTOR,
                TelegramVinculo.conductor_clave == clave,
                TelegramVinculo.deleted_at.is_(None),
            )
        ).first()
        ya_vinculado = nombre_vinculado is not None
        nombres_viajes = _nombres_de_viajes(self.db, self.ctx.empresa_id)
        # Gana la escritura del viaje más reciente; si no hay viaje, la del vínculo que
        # ya tenga (para que el aviso de «cambió de Telegram» no lo renombre); si no, la
        # que escribió el dueño.
        canonico = next(
            (normalizar_nombre(n) for n in nombres_viajes if clave_conductor(n) == clave),
            nombre_vinculado or limpio,
        )
        tiene_viajes = any(
            clave_conductor(n) == clave or coincide_flexible(n, canonico) for n in nombres_viajes
        )
        for viejo in self.db.scalars(
            self.repo.base_query().where(
                TelegramCodigo.tipo == VINCULO_CONDUCTOR, TelegramCodigo.usado_en.is_(None)
            )
        ).all():
            if clave_conductor(viejo.conductor_nombre) == clave:
                self._anular(viejo)
        if len(self.pendientes()) >= MAX_CODIGOS_PENDIENTES:
            raise BusinessError(
                f"Ya hay {MAX_CODIGOS_PENDIENTES} enlaces sin usar. Anule alguno antes de "
                "generar otro.",
                code="demasiados_codigos",
            )
        obj, codigo = self._crear(
            {"tipo": VINCULO_CONDUCTOR, "conductor_nombre": canonico},
            _ahora() + timedelta(hours=settings.TELEGRAM_CODIGO_HORAS),
        )
        return self._creado(obj, codigo, tiene_viajes=tiene_viajes, ya_vinculado=ya_vinculado)

    def crear_mio(self) -> TelegramCodigoCreado:
        """Código para que el usuario que lo pide reciba los avisos en su Telegram.
        Vence a los MINUTOS_CODIGO_PROPIO y anula los propios anteriores."""
        self._exigir_bot_abierto()
        if self.ctx.user_id is None:  # pragma: no cover - toda petición web trae usuario
            raise BusinessError("No se pudo saber quién pide el código.")
        for viejo in self.db.scalars(
            self.repo.base_query().where(
                TelegramCodigo.tipo == VINCULO_USUARIO,
                TelegramCodigo.usuario_id == self.ctx.user_id,
                TelegramCodigo.usado_en.is_(None),
            )
        ).all():
            self._anular(viejo)
        obj, codigo = self._crear(
            {"tipo": VINCULO_USUARIO, "usuario_id": self.ctx.user_id},
            _ahora() + timedelta(minutes=MINUTOS_CODIGO_PROPIO),
        )
        return self._creado(obj, codigo, tiene_viajes=False, ya_vinculado=False)

    def crear_para_invitado(self, nombre: str) -> TelegramCodigoCreado:
        """Enlace para que alguien sin usuario de Lactis reciba los avisos de los gastos
        anotados. Vence como el del conductor (TELEGRAM_CODIGO_HORAS). Un enlace nuevo con
        el mismo nombre anula el anterior sin usar: si se perdió, se genera otro."""
        self._exigir_bot_abierto()
        limpio = " ".join(str(nombre or "").split())[:150]
        if not limpio:
            raise BusinessError("Escriba el nombre de la persona que va a recibir los avisos.")
        clave = clave_conductor(limpio)
        for viejo in self.pendientes(VINCULO_INVITADO):
            if clave_conductor(viejo.invitado_nombre) == clave:
                self._anular(viejo)
        ocupados = len(invitados_para_avisar(self.db, self.ctx.empresa_id)) + len(
            self.pendientes(VINCULO_INVITADO)
        )
        if ocupados >= MAX_INVITADOS:
            raise BusinessError(
                f"Ya hay {MAX_INVITADOS} personas invitadas a los avisos (contando los enlaces "
                "sin usar). Quite a alguien o anule un enlace antes de invitar a otra.",
                code="demasiados_invitados",
            )
        obj, codigo = self._crear(
            {"tipo": VINCULO_INVITADO, "invitado_nombre": limpio},
            _ahora() + timedelta(hours=settings.TELEGRAM_CODIGO_HORAS),
        )
        return self._creado(obj, codigo, tiene_viajes=False, ya_vinculado=False)

    def anular(self, codigo_id: uuid.UUID) -> None:
        codigo = self.repo.get_or_fail(codigo_id)
        if codigo.usado_en is not None:
            raise BusinessError(
                "Ese enlace ya se usó y no hay nada que anular. Si quiere quitarle el "
                "Telegram a esa persona, desvincúlela.",
                code="codigo_usado",
            )
        self._anular(codigo)

    @staticmethod
    def _creado(
        obj: TelegramCodigo, codigo: str, *, tiene_viajes: bool, ya_vinculado: bool
    ) -> TelegramCodigoCreado:
        enlace = enlace_de(codigo)
        return TelegramCodigoCreado(
            id=obj.id, tipo=obj.tipo, codigo=codigo, enlace=enlace, vence_en=obj.vence_en,
            conductor_nombre=obj.conductor_nombre, invitado_nombre=obj.invitado_nombre,
            tiene_viajes=tiene_viajes,
            ya_vinculado=ya_vinculado, qr_svg=qr_svg_de(enlace),
        )


# -------------------------------------------------------------------- vínculos
class TelegramVinculoService(BaseService[TelegramVinculo]):
    repository_cls = TelegramVinculoRepository
    modulo = "transporte"

    # ---------------------------------------------------------------- bajas
    def dar_de_baja(self, vinculo: TelegramVinculo, motivo: str) -> None:
        """Soft delete con su motivo y su auditoría. Lo ya anotado no se toca."""
        antes = serialize_entity(vinculo)
        vinculo.motivo_baja = motivo
        self.repo.soft_delete(vinculo, deleted_by=self.ctx.user_id)
        self._audit("eliminar", vinculo.id, antes, serialize_entity(vinculo))

    def desvincular(
        self, vinculo_id: uuid.UUID, motivo: str = BAJA_DESVINCULADO
    ) -> list[AvisoTelegram]:
        """El dueño quita un vínculo (página o botón Desvincular). Devuelve el aviso
        para el Telegram que se desvinculó; quien llama lo manda después del commit."""
        vinculo = self.repo.get_or_fail(vinculo_id)
        era_activo = vinculo.estado == VINCULO_ACTIVO
        self.dar_de_baja(vinculo, motivo)
        if vinculo.tipo == VINCULO_CONDUCTOR:
            return [AvisoTelegram(vinculo.chat_id, textos.conductor_desvinculado())]
        if era_activo:
            empresa = _nombre_empresa(self.db, vinculo.empresa_id)
            return [AvisoTelegram(vinculo.chat_id, textos.avisos_apagados(empresa))]
        return []

    # ------------------------------------------------------------ el propio
    def mi_vinculo(self) -> TelegramVinculo | None:
        if self.ctx.user_id is None:
            return None
        # Si hay uno pendiente (A8), es el que hay que confirmar o rechazar: el activo de
        # antes sigue trayendo los avisos mientras tanto.
        return self.db.scalars(
            self.repo.base_query()
            .where(
                TelegramVinculo.tipo == VINCULO_USUARIO,
                TelegramVinculo.usuario_id == self.ctx.user_id,
            )
            .order_by(case((TelegramVinculo.estado == VINCULO_PENDIENTE, 0), else_=1))
        ).first()

    def mi_vinculo_activo(self) -> TelegramVinculo | None:
        """El Telegram propio que HOY recibe los avisos, aunque haya un pendiente."""
        if self.ctx.user_id is None:
            return None
        return self.db.scalars(
            self.repo.base_query().where(
                TelegramVinculo.tipo == VINCULO_USUARIO,
                TelegramVinculo.usuario_id == self.ctx.user_id,
                TelegramVinculo.estado == VINCULO_ACTIVO,
            )
        ).first()

    def _mi_vinculo_o_404(self, vinculo_id: uuid.UUID | None = None) -> TelegramVinculo:
        """Sin `vinculo_id`: el pendiente si hay, si no el activo (como antes). Con
        `vinculo_id`: ESE vínculo, si es del usuario y sigue vigente. La página manda el id
        porque el pendiente y el activo conviven: «Dejar de recibir» es del activo y «No soy
        yo» del pendiente, y si el pendiente ya se cayó no se debe tocar el activo."""
        if vinculo_id is None:
            vinculo = self.mi_vinculo()
            if vinculo is None:
                raise NotFoundError("Usted no tiene un Telegram vinculado en esta empresa.")
            return vinculo
        vinculo = None
        if self.ctx.user_id is not None:
            vinculo = self.db.scalars(
                self.repo.base_query().where(
                    TelegramVinculo.id == vinculo_id,
                    TelegramVinculo.tipo == VINCULO_USUARIO,
                    TelegramVinculo.usuario_id == self.ctx.user_id,
                )
            ).first()
        if vinculo is None:
            raise NotFoundError(textos.mi_telegram_ya_no_esta())
        return vinculo

    def confirmar_mio(
        self, vinculo_id: uuid.UUID | None = None
    ) -> tuple[TelegramVinculo, list[AvisoTelegram]]:
        """«Sí, soy yo» (A8): el vínculo pendiente pasa a activo, le queda una
        notificación en Lactis y el bot se lo confirma por Telegram. Confirmar uno que
        ya está activo no hace nada (doble clic)."""
        from app.modules.notificaciones.models import TIPO_TELEGRAM_GASTO, Notificacion

        vinculo = self._mi_vinculo_o_404(vinculo_id)
        if vinculo.estado == VINCULO_ACTIVO:
            return vinculo, []
        if _utc(vinculo.vinculado_en) + timedelta(minutes=MINUTOS_CONFIRMAR_PROPIO) < _ahora():
            raise BusinessError(
                f"Pasaron más de {MINUTOS_CONFIRMAR_PROPIO} minutos y ya no se puede "
                "confirmar. Toque «Vincular mi Telegram» otra vez.",
                code="vinculo_vencido",
            )
        quien = nombre_en_telegram(vinculo.telegram_usuario, vinculo.telegram_nombre)
        empresa = _nombre_empresa(self.db, vinculo.empresa_id)
        avisos: list[AvisoTelegram] = []
        # Recién ahora se cae lo que este reemplaza: el Telegram de antes del usuario (se le
        # avisa a ese chat) y, si este Telegram traía los avisos de OTRO usuario de la
        # empresa, ese vínculo (al otro le queda la notificación en Lactis).
        for viejo in self.db.scalars(
            self.repo.base_query().where(
                TelegramVinculo.tipo == VINCULO_USUARIO,
                TelegramVinculo.estado == VINCULO_ACTIVO,
                TelegramVinculo.id != vinculo.id,
                or_(
                    TelegramVinculo.usuario_id == vinculo.usuario_id,
                    TelegramVinculo.telegram_user_id == vinculo.telegram_user_id,
                ),
            )
        ).all():
            self.dar_de_baja(viejo, BAJA_REEMPLAZADO)
            if viejo.usuario_id == vinculo.usuario_id:
                if viejo.chat_id != vinculo.chat_id:
                    avisos.append(AvisoTelegram(viejo.chat_id, textos.avisos_apagados(empresa)))
            elif viejo.usuario_id is not None:
                titulo, mensaje = textos.notificacion_avisos_a_otro(quien)
                self.db.add(
                    Notificacion(
                        empresa_id=vinculo.empresa_id, usuario_id=viejo.usuario_id,
                        tipo=TIPO_TELEGRAM_GASTO, titulo=titulo, mensaje=mensaje,
                        referencia=f"tg:vinculo:{viejo.id}:baja",
                        created_by=self.ctx.user_id, updated_by=self.ctx.user_id,
                    )
                )
        # Si ese Telegram estaba invitado a los avisos de la empresa, ahora los recibe como
        # usuario: el invitado sobra (le llegaría cada aviso dos veces).
        for invitado in self.db.scalars(
            self.repo.base_query().where(
                TelegramVinculo.tipo == VINCULO_INVITADO,
                TelegramVinculo.telegram_user_id == vinculo.telegram_user_id,
            )
        ).all():
            self.dar_de_baja(invitado, BAJA_REEMPLAZADO)
        self.db.flush()  # las bajas primero: el índice único de los activos
        antes = serialize_entity(vinculo)
        vinculo.estado = VINCULO_ACTIVO
        vinculo.updated_by = self.ctx.user_id
        self.db.flush()
        self._audit("editar", vinculo.id, antes, serialize_entity(vinculo))
        titulo, mensaje = textos.notificacion_vinculo_confirmado(quien)
        self.db.add(
            Notificacion(
                empresa_id=vinculo.empresa_id,
                usuario_id=self.ctx.user_id,
                tipo=TIPO_TELEGRAM_GASTO,
                titulo=titulo,
                mensaje=mensaje,
                referencia=f"tg:vinculo:{vinculo.id}",
                created_by=self.ctx.user_id,
                updated_by=self.ctx.user_id,
            )
        )
        self.db.flush()
        return vinculo, [AvisoTelegram(vinculo.chat_id, textos.dueno_confirmado()), *avisos]

    def desvincular_mio(self, vinculo_id: uuid.UUID | None = None) -> list[AvisoTelegram]:
        """«Dejar de recibir» (el activo) o «No soy yo» (el pendiente). Al Telegram solo
        se le avisa si estaba activo: si estaba pendiente puede ser de un extraño y no hay
        nada que decirle."""
        vinculo = self._mi_vinculo_o_404(vinculo_id)
        era_activo = vinculo.estado == VINCULO_ACTIVO
        self.dar_de_baja(vinculo, BAJA_DESVINCULADO)
        if not era_activo:
            return []
        empresa = _nombre_empresa(self.db, vinculo.empresa_id)
        return [AvisoTelegram(vinculo.chat_id, textos.avisos_apagados(empresa))]

    def cambiar_avisos_mios(self, avisos_modo: str) -> TelegramVinculo:
        """La preferencia va al Telegram que recibe (el activo) y también al pendiente, si
        lo hay: si lo confirma, no la pierde. Devuelve el activo (o el pendiente, si es el
        único)."""
        principal = self.mi_vinculo_activo() or self._mi_vinculo_o_404()
        suyos = {principal.id: principal}
        pendiente = self.mi_vinculo()
        if pendiente is not None:
            suyos[pendiente.id] = pendiente
        for vinculo in suyos.values():
            if vinculo.avisos_modo == avisos_modo:
                continue
            antes = serialize_entity(vinculo)
            vinculo.avisos_modo = avisos_modo
            vinculo.updated_by = self.ctx.user_id
            self.db.flush()
            self._audit("editar", vinculo.id, antes, serialize_entity(vinculo))
        return principal

    def cambiar_avisos_invitado(self, vinculo_id: uuid.UUID, avisos_modo: str) -> TelegramVinculo:
        """Cómo le llegan los avisos a un invitado (cada gasto, resumen o ninguno). Lo
        decide quien administra el bot: el invitado no tiene usuario de Lactis."""
        vinculo = self.repo.get_or_fail(vinculo_id)
        if vinculo.tipo != VINCULO_INVITADO:
            raise NotFoundError("Invitado no encontrado.")
        if vinculo.avisos_modo != avisos_modo:
            antes = serialize_entity(vinculo)
            vinculo.avisos_modo = avisos_modo
            vinculo.updated_by = self.ctx.user_id
            self.db.flush()
            self._audit("editar", vinculo.id, antes, serialize_entity(vinculo))
        return vinculo

    # ------------------------------------------------------------- la página
    def estado(self) -> TelegramEstado:
        vinculos = self.db.scalars(
            self.repo.base_query()
            .where(TelegramVinculo.tipo == VINCULO_CONDUCTOR)
            .order_by(TelegramVinculo.conductor_nombre)
        ).all()
        viajes = _viajes_en_curso_por_vinculo(self.db, self.ctx.empresa_id)
        filas = []
        for vinculo in vinculos:
            suyos = viajes.get(vinculo.id, [])
            fila = TelegramVinculoRead.model_validate(vinculo)
            fila.viaje_en_curso = suyos[0] if suyos else None
            fila.viajes_en_curso = len(suyos)
            filas.append(fila)
        mio = self.mi_vinculo()
        mi_vinculo = None
        if mio is not None:
            mi_vinculo = MiVinculoRead.model_validate(mio)
            if mio.estado == VINCULO_PENDIENTE:
                mi_vinculo.confirmar_antes_de = _utc(mio.vinculado_en) + timedelta(
                    minutes=MINUTOS_CONFIRMAR_PROPIO
                )
        # F16: el pendiente convive con el activo, que sigue trayendo los avisos. La página
        # necesita los dos.
        activo = mio if mio is not None and mio.estado == VINCULO_ACTIVO else self.mi_vinculo_activo()
        mi_vinculo_activo = MiVinculoRead.model_validate(activo) if activo is not None else None
        servicio_codigos = TelegramCodigoService(self.db, self.ctx)
        codigos = servicio_codigos.pendientes()
        invitados = [
            InvitadoRead.model_validate(v) for v in invitados_para_avisar(self.db, self.ctx.empresa_id)
        ]
        invitaciones = [
            TelegramCodigoRead.model_validate(c) for c in servicio_codigos.pendientes(VINCULO_INVITADO)
        ]
        return TelegramEstado(
            bot_configurado=settings.telegram_configurado,
            ia_configurada=settings.ia_configurada,
            voz_configurada=settings.voz_configurada,
            ia_servicio=textos.NOMBRE_SERVICIO.get(settings.ia_proveedor or ""),
            voz_servicio=textos.NOMBRE_SERVICIO.get(settings.voz_proveedor or ""),
            habla_servicio="ElevenLabs" if settings.habla_configurada else None,
            habilitado=settings.telegram_empresa_habilitada(self.ctx.empresa_id),
            bot_usuario=settings.TELEGRAM_BOT_USERNAME.lstrip("@") or None,
            mi_vinculo=mi_vinculo,
            mi_vinculo_activo=mi_vinculo_activo,
            vinculos=filas,
            codigos_pendientes=[TelegramCodigoRead.model_validate(c) for c in codigos],
            invitados=invitados,
            invitaciones_pendientes=invitaciones,
            max_invitados=MAX_INVITADOS,
            es_superadmin=self.ctx.is_superadmin,
        )

    def sugerencias(self) -> SugerenciasConductoresTransporte:
        """Nombres para autocompletar «Conductor»: los de los viajes y los vinculados
        aunque no tengan viajes, unidos por `clave_de_nombre` (la de la caja: «José» y «Jose»
        son dos escrituras y la caja las cuenta aparte, así que aquí no se juntan). Gana la escritura del
        viaje más reciente; si el nombre solo está en un vínculo, la del vínculo."""
        unicos: dict[str, SugerenciaConductor] = {}
        for nombre in _nombres_de_viajes(self.db, self.ctx.empresa_id):
            clave = clave_de_nombre(nombre)
            if clave not in unicos:
                unicos[clave] = SugerenciaConductor(
                    nombre=normalizar_nombre(nombre), tiene_viajes=True
                )
        for _vid, nombre in pares_conductores_activos(self.db, self.ctx.empresa_id):
            clave = clave_de_nombre(nombre)
            if not clave:
                continue
            if clave in unicos:
                unicos[clave].vinculado = True
            else:
                unicos[clave] = SugerenciaConductor(
                    nombre=normalizar_nombre(nombre), vinculado=True
                )
        return SugerenciasConductoresTransporte(
            conductores=[unicos[clave] for clave in sorted(unicos)]
        )

    # ---------------------------------------------------------------- canje
    def _crear_vinculo(self, datos: dict) -> TelegramVinculo:
        vinculo = self.repo.create(self._prepare_create_data(datos))
        self._audit("crear", vinculo.id, None, serialize_entity(vinculo))
        return vinculo

    def _canjear_conductor(
        self, codigo: TelegramCodigo, empresa_nombre: str, datos_telegram: dict, ahora: datetime
    ) -> ResultadoCanje:
        telegram_user_id = datos_telegram["telegram_user_id"]
        # ¿Este Telegram ya es conductor activo en alguna empresa?
        propio = self.db.scalars(
            select(TelegramVinculo).where(
                TelegramVinculo.tipo == VINCULO_CONDUCTOR,
                TelegramVinculo.telegram_user_id == telegram_user_id,
                TelegramVinculo.deleted_at.is_(None),
            )
        ).first()
        if propio is not None and propio.empresa_id != codigo.empresa_id:
            # El código NO se gasta: sigue sirviendo cuando el otro dueño lo suelte.
            return ResultadoCanje(CANJE_OTRA_EMPRESA, textos.conductor_de_otra_empresa())
        avisos: list[AvisoTelegram] = []
        if propio is not None:
            self.dar_de_baja(propio, BAJA_REEMPLAZADO)
        # ¿Ese conductor (por su nombre) ya tenía OTRO Telegram? Se cae el viejo (A7).
        clave = clave_conductor(codigo.conductor_nombre)
        anterior = self.db.scalars(
            self.repo.base_query().where(
                TelegramVinculo.tipo == VINCULO_CONDUCTOR, TelegramVinculo.conductor_clave == clave
            )
        ).first()
        cambio_de_telegram = anterior is not None
        if anterior is not None:
            self.dar_de_baja(anterior, BAJA_REEMPLAZADO)
            avisos.append(AvisoTelegram(anterior.chat_id, textos.ya_no_vinculado(empresa_nombre)))
        vinculo = self._crear_vinculo(
            {
                **datos_telegram,
                "tipo": VINCULO_CONDUCTOR,
                "conductor_nombre": codigo.conductor_nombre,
                "conductor_clave": clave,
                "estado": VINCULO_ACTIVO,
                "vinculado_en": ahora,
            }
        )
        codigo.usado_en = ahora
        codigo.vinculo_id = vinculo.id
        self.db.flush()

        from app.modules.usuarios.models import Usuario

        quien = nombre_en_telegram(vinculo.telegram_usuario, vinculo.telegram_nombre)

        def texto(puede_desvincular: bool) -> str:
            if cambio_de_telegram:
                return textos.aviso_dueno_telegram_cambio(vinculo.conductor_nombre, quien, puede_desvincular)
            return textos.aviso_dueno_conductor_vinculado(vinculo.conductor_nombre, quien, puede_desvincular)

        botones = [[{"text": textos.BOTON_DESVINCULAR, "callback_data": f"dv:{vinculo.id.hex}"}]]
        for dueno in duenos_para_avisar(self.db, codigo.empresa_id):
            # El dueño que maneja su propio camión no necesita que le cuenten que se
            # vinculó él mismo.
            if dueno.telegram_user_id == telegram_user_id:
                continue
            # [Desvincular] solo a quien puede desvincular: a los demás el botón siempre
            # les diría que no.
            usuario = self.db.get(Usuario, dueno.usuario_id) if dueno.usuario_id else None
            puede = usuario_con_acceso(usuario, codigo.empresa_id, "eliminar")
            avisos.append(
                AvisoTelegram(
                    dueno.chat_id, texto(puede), con_sonido=cambio_de_telegram,
                    botones=botones if puede else None,
                )
            )
        if cambio_de_telegram:
            # A15: lo que pide acción también queda en la campanita de Lactis, con el texto
            # de cada quien (como por Telegram): a quien puede desvincular no se le dice que
            # se lo pida a otro.
            _notificar_segun_permiso(self.db, codigo.empresa_id, texto, f"tg:vinculo:{vinculo.id}")
        return ResultadoCanje(
            CANJE_CONDUCTOR,
            textos.bienvenida_conductor(vinculo.conductor_nombre, empresa_nombre),
            vinculo_id=vinculo.id,
            empresa_id=codigo.empresa_id,
            teclado_fijo=True,
            avisos=avisos,
        )

    def _canjear_invitado(
        self, codigo: TelegramCodigo, empresa_nombre: str, datos_telegram: dict, ahora: datetime
    ) -> ResultadoCanje:
        """El invitado abre su enlace: desde ya recibe los avisos de los gastos anotados.
        A los dueños se les cuenta quién lo abrió, con [Desvincular] a quien puede (por si
        el enlace lo abrió otra persona)."""
        telegram_user_id = datos_telegram["telegram_user_id"]
        ya = _telegram_ya_recibe(self.db, codigo.empresa_id, telegram_user_id)
        if ya is not None:
            # El código NO se gasta: no se le quita a nadie y sigue sirviendo.
            return ResultadoCanje(CANJE_YA_RECIBE, _texto_ya_recibe(ya, empresa_nombre))
        vinculo = self._crear_vinculo(
            {
                **datos_telegram,
                "tipo": VINCULO_INVITADO,
                "invitado_nombre": codigo.invitado_nombre,
                "estado": VINCULO_ACTIVO,
                "vinculado_en": ahora,
            }
        )
        codigo.usado_en = ahora
        codigo.vinculo_id = vinculo.id
        self.db.flush()

        from app.modules.usuarios.models import Usuario

        quien = nombre_en_telegram(vinculo.telegram_usuario, vinculo.telegram_nombre)
        botones = [[{"text": textos.BOTON_DESVINCULAR, "callback_data": f"dv:{vinculo.id.hex}"}]]
        avisos: list[AvisoTelegram] = []
        for dueno in duenos_para_avisar(self.db, codigo.empresa_id):
            usuario = self.db.get(Usuario, dueno.usuario_id) if dueno.usuario_id else None
            puede = usuario_con_acceso(usuario, codigo.empresa_id, "eliminar")
            avisos.append(
                AvisoTelegram(
                    dueno.chat_id,
                    textos.aviso_dueno_invitado_vinculado(vinculo.invitado_nombre, quien, puede),
                    con_sonido=False,
                    botones=botones if puede else None,
                )
            )
        return ResultadoCanje(
            CANJE_INVITADO,
            textos.bienvenida_invitado(vinculo.invitado_nombre, empresa_nombre),
            vinculo_id=vinculo.id,
            empresa_id=codigo.empresa_id,
            avisos=avisos,
        )

    def _canjear_usuario(
        self, codigo: TelegramCodigo, datos_telegram: dict, ahora: datetime
    ) -> ResultadoCanje:
        from app.modules.usuarios.models import Usuario

        usuario = self.db.get(Usuario, codigo.usuario_id)
        if not usuario_con_acceso(usuario, codigo.empresa_id, "consultar"):
            return ResultadoCanje(CANJE_INVALIDO, textos.codigo_invalido())
        # Un usuario tiene un solo Telegram por empresa, y un Telegram recibe los avisos
        # de un solo usuario por empresa. Aquí solo se reemplazan los PENDIENTES: los
        # activos siguen hasta que este se confirme (`confirmar_mio`), así un enlace que
        # abrió otra persona no deja a nadie sin avisos.
        for viejo in self.db.scalars(
            self.repo.base_query().where(
                TelegramVinculo.tipo == VINCULO_USUARIO,
                TelegramVinculo.estado == VINCULO_PENDIENTE,
                or_(
                    TelegramVinculo.usuario_id == codigo.usuario_id,
                    TelegramVinculo.telegram_user_id == datos_telegram["telegram_user_id"],
                ),
            )
        ).all():
            self.dar_de_baja(viejo, BAJA_REEMPLAZADO)
        # Nace con la preferencia de avisos del Telegram que ya tenga: cambiar de celular no
        # la devuelve a la de fábrica.
        activo = self.db.scalars(
            self.repo.base_query().where(
                TelegramVinculo.tipo == VINCULO_USUARIO,
                TelegramVinculo.usuario_id == codigo.usuario_id,
                TelegramVinculo.estado == VINCULO_ACTIVO,
            )
        ).first()
        preferencia = {"avisos_modo": activo.avisos_modo} if activo is not None else {}
        vinculo = self._crear_vinculo(
            {
                **datos_telegram,
                **preferencia,
                "tipo": VINCULO_USUARIO,
                "usuario_id": codigo.usuario_id,
                "estado": VINCULO_PENDIENTE,
                "vinculado_en": ahora,
            }
        )
        codigo.usado_en = ahora
        codigo.vinculo_id = vinculo.id
        self.db.flush()
        return ResultadoCanje(
            CANJE_USUARIO_PENDIENTE,
            textos.dueno_falta_confirmar(),
            vinculo_id=vinculo.id,
            empresa_id=codigo.empresa_id,
        )


def canjear_codigo(
    db: Session,
    codigo: str,
    *,
    telegram_user_id: int,
    chat_id: int,
    telegram_usuario: str | None = None,
    telegram_nombre: str | None = None,
    ahora: datetime | None = None,
) -> ResultadoCanje:
    """`/start <código>` (o el código pegado en el chat): vincula ese Telegram.

    El código sirve si existe, no se usó, no se anuló, no venció, la empresa existe y
    el bot está activado para ella. La fila se toma con FOR UPDATE: dos canjes a la vez
    del mismo código no crean dos vínculos. Se marca `usado_en`, se crea el vínculo y se
    guarda `vinculo_id` en el código, todo en la transacción de quien llama.

    NO HACE COMMIT. Quien llama hace commit y DESPUÉS contesta `respuesta` (con el
    teclado fijo si `teclado_fijo`) y manda `avisos`. Si el commit falla (por ejemplo,
    dos canjes simultáneos chocan en un índice único), no se manda nada y el update se
    reintenta con los datos frescos.
    """
    ahora = ahora or _ahora()
    codigo = (codigo or "").strip()
    if not _FORMA_CODIGO.fullmatch(codigo):
        return ResultadoCanje(CANJE_INVALIDO, textos.codigo_invalido())
    fila = db.scalars(
        select(TelegramCodigo)
        .where(TelegramCodigo.codigo_hash == hash_codigo(codigo))
        .with_for_update()
    ).first()
    if fila is None or fila.deleted_at is not None:
        return ResultadoCanje(CANJE_INVALIDO, textos.codigo_invalido())

    from app.modules.empresas.models import Empresa

    empresa = db.get(Empresa, fila.empresa_id)
    if empresa is None or empresa.deleted_at is not None:
        return ResultadoCanje(CANJE_INVALIDO, textos.codigo_invalido())
    if not settings.telegram_empresa_habilitada(fila.empresa_id):
        # El enlace no tiene la culpa: decir «no sirve» no es el motivo real.
        return ResultadoCanje(CANJE_BOT_APAGADO, textos.bot_no_activo_empresa())
    if fila.usado_en is not None:
        # El conductor que ya quedó vinculado vuelve a abrir SU enlace («a ver si quedó»):
        # está vinculado, no hay que pedir otro.
        suyo = db.get(TelegramVinculo, fila.vinculo_id) if fila.vinculo_id else None
        if (
            suyo is not None and suyo.tipo == VINCULO_CONDUCTOR and suyo.deleted_at is None
            and suyo.estado == VINCULO_ACTIVO and suyo.telegram_user_id == telegram_user_id
        ):
            return ResultadoCanje(
                CANJE_YA_VINCULADO, textos.ya_vinculado_conductor(empresa.nombre),
                vinculo_id=suyo.id, empresa_id=suyo.empresa_id, teclado_fijo=True,
            )
        if (
            suyo is not None and suyo.tipo == VINCULO_USUARIO and suyo.deleted_at is None
            and suyo.estado == VINCULO_PENDIENTE and suyo.telegram_user_id == telegram_user_id
        ):
            # El dueño abre otra vez SU enlace (o el reintento de un canje cuya respuesta
            # no salió): sigue pendiente de confirmar, «ese enlace no sirve» sería falso.
            return ResultadoCanje(
                CANJE_USUARIO_PENDIENTE, textos.dueno_falta_confirmar(),
                vinculo_id=suyo.id, empresa_id=suyo.empresa_id,
            )
        if (
            suyo is not None and suyo.tipo == VINCULO_INVITADO and suyo.deleted_at is None
            and suyo.estado == VINCULO_ACTIVO and suyo.telegram_user_id == telegram_user_id
        ):
            # El invitado abre otra vez su enlace: ya recibe los avisos (o los tiene apagados).
            return ResultadoCanje(
                CANJE_YA_RECIBE, _texto_ya_recibe(suyo, empresa.nombre),
                vinculo_id=suyo.id, empresa_id=suyo.empresa_id,
            )
        return ResultadoCanje(CANJE_INVALIDO, textos.codigo_invalido())
    if _utc(fila.vence_en) <= ahora:
        return ResultadoCanje(CANJE_INVALIDO, textos.codigo_invalido())

    datos_telegram = {
        "telegram_user_id": telegram_user_id,
        "chat_id": chat_id,
        "telegram_usuario": (telegram_usuario or "").lstrip("@")[:64] or None,
        "telegram_nombre": " ".join((telegram_nombre or "").split())[:150] or None,
    }
    servicio = TelegramVinculoService(db, contexto_del_bot(fila.empresa_id, fila.created_by))
    if fila.tipo == VINCULO_CONDUCTOR:
        return servicio._canjear_conductor(fila, empresa.nombre, datos_telegram, ahora)
    if fila.tipo == VINCULO_INVITADO:
        return servicio._canjear_invitado(fila, empresa.nombre, datos_telegram, ahora)
    return servicio._canjear_usuario(fila, datos_telegram, ahora)


# ------------------------------------------------------------ mandar avisos
def _nuevo_cliente():
    """El cliente de Telegram, creado en cada envío (así las pruebas lo reemplazan) e
    importado aquí adentro para no amarrar este módulo al cliente."""
    from app.modules.telegram.cliente import TelegramClient

    return TelegramClient()


def mandar_avisos(avisos: list[AvisoTelegram]) -> None:
    """Manda los avisos por el bot, uno por uno. Para tareas en segundo plano del router,
    DESPUÉS del commit.

    Un aviso que falla no tumba los demás ni la petición (lo importante, el vínculo, ya
    quedó guardado), y en el log va solo el TIPO del error: el texto de un error de
    httpx puede traer la URL, y la URL lleva el token del bot.

    Cada aviso respeta su `con_sonido` (lo informativo, sin sonido), igual que en el
    procesador del bot.
    """
    if not avisos or not settings.telegram_configurado:
        return
    try:
        cliente = _nuevo_cliente()
    except Exception as exc:  # noqa: BLE001 - sin cliente no hay avisos, y no es grave
        logger.warning("No se pudo crear el cliente de Telegram (%s)", type(exc).__name__)
        return
    for aviso in avisos:
        try:
            cliente.enviar(
                aviso.chat_id, aviso.texto, botones=aviso.botones, silencioso=not aviso.con_sonido
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("No se pudo mandar un aviso de Telegram (%s)", type(exc).__name__)
