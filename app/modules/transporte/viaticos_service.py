"""«Viáticos del viaje»: la plata que la caja de la turbo le entrega al conductor de un
viaje, en qué la gasta y lo que devuelve.

LO QUE PIDIÓ EL DUEÑO: al salir se le entrega plata al conductor (sale de la caja de la
turbo ese día), se anota en qué se gastó, uno a uno, y al final se ve si sobró (la
devuelve y vuelve a la caja) o si el conductor puso de su bolsillo (la turbo le debe).

CÓMO SE GUARDA:
  · las ENTREGAS y las DEVOLUCIONES, en `viaje_viaticos` (`ViajeViatico`);
  · los GASTOS, en `vehiculo_gastos` con pagado_por='viaticos' y categoría 'viaticos': así
    cuentan solos en la utilidad del viaje, el resumen, la dona y la caja;
  · lo que el conductor puso de más NO se guarda: se calcula (`lo_que_puso_de_mas`). Es
    una fila por VIAJE en «Lo que debe la turbo», y se le paga con una ENTREGA más (que
    primero cubre lo que él puso), nunca con un pago suelto.

LAS REGLAS:
  · nada con fecha futura (es plata que ya se movió);
  · sin conductor no hay viáticos (a él se le entregan);
  · con el viaje EN CURSO o FINALIZADO se puede todo (el conductor rinde cuentas al volver,
    que es cuando se finaliza); con el viaje ANULADO, nada;
  · lo que sobra de un viaje se puede PASAR a otro posterior del mismo conductor en la
    misma turbo: una devolución en uno y una entrega en el otro, con el mismo
    `traspaso_id`, el mismo día y el mismo valor. Se registran y se borran juntas;
  · una devolución nunca deja, en ningún día con devoluciones, devuelto más de lo que el
    conductor tenía sin gastar ese día; borrar una entrega tampoco (`_primer_dia_de_mas`).
    Los gastos no pasan por esta regla: un gasto anotado tarde, con fecha anterior a una
    devolución, puede dejar que el conductor haya puesto de más (la turbo se lo debe).

Toda escritura toma la cuenta del vehículo (`bloquear_cuenta`, un SELECT ... FOR UPDATE de
`vehiculos` SIN JOIN) y relee el viaje después de esperarla.
"""
import uuid
from collections.abc import Iterable
from datetime import date
from decimal import Decimal
from typing import Any

from fastapi import UploadFile
from sqlalchemy import select

from app.common.repository import BaseRepository
from app.common.service import BaseService
from app.core.exceptions import BusinessError, ConflictError, ForbiddenError, NotFoundError
from app.core.fechas import hoy_colombia
from app.modules.transporte.caja_repository import clave_de_nombre
from app.modules.transporte.caja_service import bloquear_cuenta, normalizar_nombre
from app.modules.transporte.models import (
    CATEGORIA_VIATICOS,
    CERO_PLATA,
    ESTADO_VIAJE_ANULADO,
    PAGADOR_VIATICOS,
    TIPO_VIATICO_DEVOLUCION,
    TIPO_VIATICO_ENTREGA,
    VehiculoGasto,
    Viaje,
    ViajeViatico,
)
from app.modules.transporte.repository import ViajeRepository
from app.modules.transporte.schemas import VehiculoGastoRead
from app.modules.transporte.service import VehiculoGastoService
from app.modules.transporte.viaticos_schemas import (
    ViajeParaTraspaso,
    ViaticoGastoCreate,
    ViaticoGastoUpdate,
    ViaticoMovimientoCreate,
    ViaticoMovimientoRead,
    ViaticosDelViaje,
    ViaticoTraspasoCreate,
)
from app.utils.export import pesos

# --------------------------------------------------------------------- mensajes
MENSAJE_VIATICOS_SIN_CONDUCTOR = (
    "Este viaje no tiene conductor. Escriba primero quién maneja («Editar viaje»): a él "
    "se le entregan los viáticos"
)
MENSAJE_ENTREGA_FUTURA = "La fecha de la entrega no puede ser futura"
MENSAJE_GASTO_VIATICO_FUTURO = "La fecha del gasto no puede ser futura"
MENSAJE_DEVOLUCION_FUTURA = "La fecha de la devolución no puede ser futura"
MENSAJE_TRASPASO_FUTURO = "La fecha en que se pasó la plata no puede ser futura"
MENSAJE_TRASPASO_DESTINO_NO_ENCONTRADO = "El viaje al que se pasa la plata no existe"
MENSAJE_TRASPASO_OTRA_TURBO = (
    "Los viáticos solo se pueden pasar a otro viaje de la misma turbo"
)
MENSAJE_TRASPASO_OTRO_CONDUCTOR = (
    "Los viáticos solo se pueden pasar a otro viaje del mismo conductor: es quien tiene la "
    "plata"
)
MENSAJE_TRASPASO_NO_POSTERIOR = "Los viáticos solo se pueden pasar a un viaje posterior"
MENSAJE_FALTA_EN_QUE = "Escriba en qué se gastó (almuerzo, hotel, parqueadero…)"
MENSAJE_VIATICOS_VIAJE_ANULADO = "El viaje está anulado: sus viáticos ya no se modifican"
MENSAJE_VIAJE_CAMBIO = "El viaje cambió mientras se guardaba: intente de nuevo"
MENSAJE_MOVIMIENTO_NO_ENCONTRADO = "Movimiento de viáticos no encontrado"
MENSAJE_GASTO_NO_ENCONTRADO = "Gasto de viáticos no encontrado"
MENSAJE_FOTO_YA_SUBIDA = (
    "Este gasto ya tiene foto: para cambiarla se necesita permiso para editar"
)

# Lo único que el bot de Telegram puede agregar al gasto que anota (A16).
CAMPOS_DE_ORIGEN = frozenset(
    {"origen", "telegram_mensaje_id", "reportado_por", "mensaje_original", "categoria_leida"}
)


def _el_dia(fecha: date) -> str:
    return fecha.strftime("%d/%m/%Y")


def mensaje_devolucion_de_mas(
    conductor: str, dia: date, tenia: Decimal, valor: Decimal, verbo: str = "devolver"
) -> str:
    """Lo que se dice cuando la devolución quedaría mayor que lo que el conductor tenía sin
    gastar el día `dia` (el primero que falla). `tenia` es lo de ANTES de esta devolución,
    al cierre de ese día y según lo anotado."""
    if tenia <= 0:
        return (
            f"No se puede {verbo} {pesos(valor)}: según lo anotado, al {_el_dia(dia)} "
            f"{conductor} no tenía viáticos sin gastar de este viaje"
        )
    return (
        f"No se puede {verbo} {pesos(valor)}: según lo anotado, al {_el_dia(dia)} "
        f"{conductor} tenía {pesos(tenia)} de viáticos sin gastar"
    )


def mensaje_entrega_que_deja_devuelto_de_mas(conductor: str, dia: date) -> str:
    return (
        f"No se puede eliminar esta entrega: sin ella, la devolución del {_el_dia(dia)} "
        f"sería mayor que lo que {conductor} tenía sin gastar. Elimine primero esa "
        "devolución"
    )


def mensaje_traspaso_que_no_se_puede_quitar(
    conductor: str, dia: date, numero: int, salio_a_otro: bool
) -> str:
    """Quitar el traspaso le quita la entrega al viaje `numero`, que ya devolvió esa plata (o
    la pasó a otro viaje, si `salio_a_otro`) el día `dia`."""
    que = "lo que pasó a otro viaje" if salio_a_otro else "la devolución"
    eliminar = "ese paso" if salio_a_otro else "esa devolución"
    return (
        f"No se puede eliminar: en el viaje Nº {numero}, sin esta plata, {que} el "
        f"{_el_dia(dia)} sería mayor que lo que {conductor} tenía sin gastar. Elimine "
        f"primero {eliminar} en ese viaje"
    )


def mensaje_traspaso_con_viaje_anulado(numero: int) -> str:
    return f"El viaje Nº {numero} está anulado: sus viáticos ya no se modifican"


# ------------------------------------------------------------- la regla del día
Evento = tuple[date, Decimal]  # (fecha, cuánto mueve lo que el conductor tiene sin gastar)


def _saldo_al(eventos: Iterable[Evento], dia: date) -> Decimal:
    """S_t = entregado - gastado - devuelto, todo lo acumulado hasta `dia` inclusive."""
    return sum((valor for fecha, valor in eventos if fecha <= dia), CERO_PLATA)


def _primer_dia_de_mas(
    antes: list[Evento], despues: list[Evento], dias: Iterable[date]
) -> tuple[date, Decimal] | None:
    """El primer día de `dias` (los que tienen devoluciones) en que, con el cambio, lo
    devuelto pasaría lo que el conductor tenía: S_t(después) < min(S_t(antes), 0). Devuelve
    ese día y S_t de ANTES, o None si ningún día falla.

    Contra "antes" y no contra 0: un gasto anotado tarde (con fecha anterior a una
    devolución que ya era legítima) puede haber dejado S_t en negativo; eso no bloquea
    cambios que no lo empeoran."""
    for dia in sorted(set(dias)):
        saldo_antes = _saldo_al(antes, dia)
        if _saldo_al(despues, dia) < min(saldo_antes, CERO_PLATA):
            return dia, saldo_antes
    return None


def _eventos(viaje: Viaje) -> list[Evento]:
    eventos: list[Evento] = []
    for movimiento in viaje.viaticos_vigentes:
        signo = 1 if movimiento.tipo == TIPO_VIATICO_ENTREGA else -1
        eventos.append((movimiento.fecha, signo * Decimal(movimiento.valor)))
    for gasto in viaje.gastos_vigentes:
        if gasto.pagado_por == PAGADOR_VIATICOS:
            eventos.append((gasto.fecha, -Decimal(gasto.valor)))
    return eventos


def _dias_con_devolucion(viaje: Viaje, desde: date) -> set[date]:
    return {
        m.fecha for m in viaje.viaticos_vigentes
        if m.tipo == TIPO_VIATICO_DEVOLUCION and m.fecha >= desde
    }


def _orden(registro: Any) -> tuple:
    """(fecha, created_at, id): varias entregas o gastos del mismo día salen siempre en el
    mismo orden."""
    return (registro.fecha, str(registro.created_at or ""), str(registro.id))


# --------------------------------------------------------------------- servicios
class ViaticoMovimientoRepository(BaseRepository[ViajeViatico]):
    model = ViajeViatico
    search_fields = ("concepto",)
    default_order_by = "fecha"


class ViaticoMovimientoService(BaseService[ViajeViatico]):
    """Registrar y borrar entregas y devoluciones, con la auditoría de siempre. Las reglas
    están en `ViaticosService`: este no se usa solo."""

    repository_cls = ViaticoMovimientoRepository
    modulo = "transporte"


class ViaticosService:
    """La pantalla «Viáticos del viaje»: el resumen y todas sus escrituras."""

    def __init__(self, db, ctx):
        self.db = db
        self.ctx = ctx
        self.viajes = ViajeRepository(db, ctx.empresa_id)
        self.movimientos = ViaticoMovimientoService(db, ctx)
        self.gastos = VehiculoGastoService(db, ctx)

    # --------------------------------------------------------------- el viaje
    def _tomar_viaje(self, viaje_id: uuid.UUID) -> Viaje:
        """El viaje, con la cuenta de su vehículo tomada y releído DESPUÉS de esperarla.

        Nunca `select(Viaje).with_for_update()`: `Viaje.vehiculo` es lazy="joined" y
        Postgres rechaza un FOR UPDATE con LEFT JOIN (0A000). Se toma la fila del vehículo
        (sin JOIN), que es lo que comparten todas las cuentas de la turbo."""
        consulta = self.viajes.base_query().where(Viaje.id == viaje_id)
        vehiculo_id = self.db.scalar(consulta.with_only_columns(Viaje.vehiculo_id))
        if vehiculo_id is None:
            raise NotFoundError("Viaje no encontrado")
        bloquear_cuenta(self.db, self.ctx, [vehiculo_id])
        viaje = self.db.scalars(
            consulta.execution_options(populate_existing=True)
        ).one_or_none()
        if viaje is None:  # lo borraron mientras se esperaba la cuenta
            raise NotFoundError("Viaje no encontrado")
        if viaje.vehiculo_id != vehiculo_id:
            raise ConflictError(MENSAJE_VIAJE_CAMBIO)
        return viaje

    @staticmethod
    def _conductor(viaje: Viaje) -> str:
        return normalizar_nombre(viaje.conductor_nombre) or "el conductor"

    @staticmethod
    def _exigir_no_anulado(viaje: Viaje) -> None:
        if viaje.estado == ESTADO_VIAJE_ANULADO:
            raise BusinessError(MENSAJE_VIATICOS_VIAJE_ANULADO)

    @staticmethod
    def _exigir_conductor(viaje: Viaje) -> None:
        if not normalizar_nombre(viaje.conductor_nombre):
            raise BusinessError(MENSAJE_VIATICOS_SIN_CONDUCTOR)

    @staticmethod
    def _exigir_no_futura(fecha: date, mensaje: str) -> None:
        # "Hoy" es el de Colombia: el servidor corre en UTC y desde las 7 p. m. ya es mañana
        if fecha > hoy_colombia():
            raise BusinessError(mensaje)

    @staticmethod
    def _movimiento_de(viaje: Viaje, movimiento_id: uuid.UUID) -> ViajeViatico:
        movimiento = next((m for m in viaje.viaticos_vigentes if m.id == movimiento_id), None)
        if movimiento is None:
            raise NotFoundError(MENSAJE_MOVIMIENTO_NO_ENCONTRADO)
        return movimiento

    @staticmethod
    def _gasto_de(viaje: Viaje, gasto_id: uuid.UUID) -> VehiculoGasto:
        gasto = next(
            (
                g for g in viaje.gastos_vigentes
                if g.id == gasto_id and g.pagado_por == PAGADOR_VIATICOS
            ),
            None,
        )
        if gasto is None:
            raise NotFoundError(MENSAJE_GASTO_NO_ENCONTRADO)
        return gasto

    # ---------------------------------------------------------------- resumen
    def resumen(self, viaje_id: uuid.UUID) -> ViaticosDelViaje:
        """Sin candado: solo lee. Todo sale de las propiedades del viaje."""
        viaje = self.viajes.get_or_fail(viaje_id)
        movimientos = sorted(viaje.viaticos_vigentes, key=_orden)
        otras = self._otras_mitades(viaje)
        gastos = sorted(
            (g for g in viaje.gastos_vigentes if g.pagado_por == PAGADOR_VIATICOS), key=_orden
        )
        como_gasto_normal = sum(
            (
                g.valor for g in viaje.gastos_vigentes
                if g.categoria == CATEGORIA_VIATICOS and g.pagado_por != PAGADOR_VIATICOS
            ),
            CERO_PLATA,
        )
        return ViaticosDelViaje(
            viaje_id=viaje.id, numero=viaje.numero, estado=viaje.estado,
            vehiculo_id=viaje.vehiculo_id, vehiculo_placa=viaje.vehiculo_placa,
            vehiculo_nombre=viaje.vehiculo_nombre, conductor_nombre=viaje.conductor_nombre,
            origen=viaje.origen, destino=viaje.destino, fecha_salida=viaje.fecha_salida,
            fecha_regreso=viaje.fecha_regreso,
            entregado=viaje.viaticos_entregados, gastado=viaje.viaticos_gastados,
            devuelto=viaje.viaticos_devueltos, saldo=viaje.viaticos_saldo,
            por_devolver=viaje.viaticos_por_devolver,
            puesto_de_mas=viaje.viaticos_puesto_de_mas,
            movimientos=[
                ViaticoMovimientoRead.model_validate(m).model_copy(
                    update=self._lo_del_traspaso(viaje, m, otras)
                    | {"motivo_para_no_eliminar": self._motivo(viaje, m, otras)}
                )
                for m in movimientos
            ],
            gastos=[VehiculoGastoRead.model_validate(g) for g in gastos],
            viaticos_como_gasto_normal=como_gasto_normal,
            recibido=viaje.viaticos_recibidos, pasado=viaje.viaticos_pasados,
            siguiente=self._siguiente(viaje), anterior=self._anterior(viaje),
        )

    # --------------------------------------------- pasar lo que sobró a otro viaje
    @staticmethod
    def _posicion(viaje: Viaje) -> tuple[date, int]:
        return (viaje.fecha_salida, viaje.numero)

    def _del_mismo_conductor(self, viaje: Viaje) -> list[Viaje]:
        """Los demás viajes sin anular de la misma turbo y el mismo conductor, en orden."""
        quien = clave_de_nombre(viaje.conductor_nombre)
        if viaje.estado == ESTADO_VIAJE_ANULADO or not quien:
            return []
        otros = self.db.scalars(
            self.viajes.base_query().where(
                Viaje.vehiculo_id == viaje.vehiculo_id,
                Viaje.id != viaje.id,
                Viaje.estado != ESTADO_VIAJE_ANULADO,
            )
        ).all()
        return sorted(
            (v for v in otros if clave_de_nombre(v.conductor_nombre) == quien),
            key=self._posicion,
        )

    @staticmethod
    def _para_traspaso(otro: Viaje, origen: Viaje, destino: Viaje) -> ViajeParaTraspaso:
        # Desde el último movimiento del origen lo que sobra es todo su saldo; y la plata
        # llega al destino el día en que sale, si ya salió
        ultimo = max((fecha for fecha, _ in _eventos(origen)), default=origen.fecha_salida)
        return ViajeParaTraspaso(
            viaje_id=otro.id, numero=otro.numero, origen=otro.origen, destino=otro.destino,
            fecha_salida=otro.fecha_salida, por_devolver=otro.viaticos_por_devolver,
            fecha_sugerida=min(hoy_colombia(), max(ultimo, destino.fecha_salida)),
        )

    def _siguiente(self, viaje: Viaje) -> ViajeParaTraspaso | None:
        for otro in self._del_mismo_conductor(viaje):
            if self._posicion(otro) > self._posicion(viaje):
                return self._para_traspaso(otro, viaje, otro)
        return None

    def _anterior(self, viaje: Viaje) -> ViajeParaTraspaso | None:
        for otro in reversed(self._del_mismo_conductor(viaje)):
            if (
                self._posicion(otro) < self._posicion(viaje)
                and otro.viaticos_por_devolver > CERO_PLATA
            ):
                return self._para_traspaso(otro, otro, viaje)
        return None

    def _otras_mitades(self, viaje: Viaje) -> dict[uuid.UUID, ViajeViatico]:
        """Por cada traspaso de este viaje, la fila que quedó en el otro."""
        ids = {m.traspaso_id for m in viaje.viaticos_vigentes if m.traspaso_id is not None}
        if not ids:
            return {}
        filas = self.db.scalars(
            select(ViajeViatico).where(
                ViajeViatico.empresa_id == self.ctx.empresa_id,
                ViajeViatico.traspaso_id.in_(ids),
                ViajeViatico.viaje_id != viaje.id,
                ViajeViatico.deleted_at.is_(None),
            )
        ).all()
        return {f.traspaso_id: f for f in filas}

    @staticmethod
    def _lo_del_traspaso(
        viaje: Viaje, movimiento: ViajeViatico, otras: dict[uuid.UUID, ViajeViatico]
    ) -> dict[str, Any]:
        otra = otras.get(movimiento.traspaso_id)
        if otra is None:
            return {}
        return {"traspaso_viaje_id": otra.viaje_id, "traspaso_viaje_numero": otra.viaje.numero}

    def traspasar(self, viaje_id: uuid.UUID, payload: ViaticoTraspasoCreate) -> ViajeViatico:
        """Lo que sobró de este viaje pasa a otro posterior del mismo conductor. Las dos
        mitades se guardan en la misma transacción, con la cuenta de la turbo tomada (es la
        misma para los dos viajes). La caja no cambia ningún día."""
        viaje = self._tomar_viaje(viaje_id)
        self._exigir_no_anulado(viaje)
        self._exigir_conductor(viaje)
        self._exigir_no_futura(payload.fecha, MENSAJE_TRASPASO_FUTURO)
        destino = self.db.scalars(
            self.viajes.base_query()
            .where(Viaje.id == payload.destino_viaje_id)
            .execution_options(populate_existing=True)
        ).one_or_none()
        if destino is None:
            raise NotFoundError(MENSAJE_TRASPASO_DESTINO_NO_ENCONTRADO)
        if destino.vehiculo_id != viaje.vehiculo_id:
            raise BusinessError(MENSAJE_TRASPASO_OTRA_TURBO)
        if destino.estado == ESTADO_VIAJE_ANULADO:
            raise BusinessError(mensaje_traspaso_con_viaje_anulado(destino.numero))
        if clave_de_nombre(destino.conductor_nombre) != clave_de_nombre(viaje.conductor_nombre):
            raise BusinessError(MENSAJE_TRASPASO_OTRO_CONDUCTOR)
        if self._posicion(destino) <= self._posicion(viaje):
            raise BusinessError(MENSAJE_TRASPASO_NO_POSTERIOR)
        self._exigir_que_alcance(viaje, payload, "pasar")
        traspaso_id = uuid.uuid4()
        sale = self._registrar(viaje, TIPO_VIATICO_DEVOLUCION, payload, traspaso_id)
        self._registrar(destino, TIPO_VIATICO_ENTREGA, payload, traspaso_id)
        return sale

    # ------------------------------------------------------ entregas y devoluciones
    def _registrar(
        self,
        viaje: Viaje,
        tipo: str,
        payload: ViaticoMovimientoCreate | ViaticoTraspasoCreate,
        traspaso_id: uuid.UUID | None = None,
    ) -> ViajeViatico:
        movimiento = self.movimientos.crear({
            "viaje_id": viaje.id,
            "tipo": tipo,
            "fecha": payload.fecha,
            "valor": payload.valor,
            "concepto": normalizar_nombre(payload.concepto) or None,
            "traspaso_id": traspaso_id,
        })
        self.db.expire(viaje, ["viaticos"])  # la colección ya cargada no lo trae
        return movimiento

    def entregar(self, viaje_id: uuid.UUID, payload: ViaticoMovimientoCreate) -> ViajeViatico:
        """Sale de la caja ese día. Si el conductor había puesto de su bolsillo, la entrega
        lo cubre primero (así se le paga lo que puso: con una entrega)."""
        viaje = self._tomar_viaje(viaje_id)
        self._exigir_no_anulado(viaje)
        self._exigir_conductor(viaje)
        self._exigir_no_futura(payload.fecha, MENSAJE_ENTREGA_FUTURA)
        return self._registrar(viaje, TIPO_VIATICO_ENTREGA, payload)

    def devolver(self, viaje_id: uuid.UUID, payload: ViaticoMovimientoCreate) -> ViajeViatico:
        """Vuelve a entrar a la caja ese día. Nunca más de lo que el conductor tenía sin
        gastar ese día, ni en ningún día posterior que ya tenga una devolución."""
        viaje = self._tomar_viaje(viaje_id)
        self._exigir_no_anulado(viaje)
        self._exigir_conductor(viaje)
        self._exigir_no_futura(payload.fecha, MENSAJE_DEVOLUCION_FUTURA)
        self._exigir_que_alcance(viaje, payload, "devolver")
        return self._registrar(viaje, TIPO_VIATICO_DEVOLUCION, payload)

    def _exigir_que_alcance(
        self, viaje: Viaje, payload: ViaticoMovimientoCreate | ViaticoTraspasoCreate, verbo: str
    ) -> None:
        valor = Decimal(payload.valor)
        antes = _eventos(viaje)
        despues = [*antes, (payload.fecha, -valor)]
        dias = _dias_con_devolucion(viaje, payload.fecha) | {payload.fecha}
        falla = _primer_dia_de_mas(antes, despues, dias)
        if falla is not None:
            dia, saldo_antes = falla
            raise BusinessError(
                mensaje_devolucion_de_mas(
                    self._conductor(viaje), dia, max(saldo_antes, CERO_PLATA), valor, verbo
                )
            )

    @classmethod
    def _motivo_para_no_eliminar(cls, viaje: Viaje, movimiento: ViajeViatico) -> str | None:
        """Por qué el servidor rechazaría borrar ESTE movimiento (el mismo texto), o None.
        Lo usa el DELETE y lo sirve el GET, para que la pantalla no ofrezca un botón que el
        servidor siempre rechaza: la regla de las entregas es por DÍA (E3) y no se deduce
        de los totales. Quitar una devolución solo sube lo que el conductor tiene."""
        if viaje.estado == ESTADO_VIAJE_ANULADO:
            return MENSAJE_VIATICOS_VIAJE_ANULADO
        if movimiento.tipo != TIPO_VIATICO_ENTREGA:
            return None
        falla = cls._dia_que_falla_sin(viaje, movimiento)
        if falla is None:
            return None
        if cls._solo_paso_a_otro(viaje, falla):
            return mensaje_traspaso_que_no_se_puede_quitar(
                cls._conductor(viaje), falla, viaje.numero, True
            )
        return mensaje_entrega_que_deja_devuelto_de_mas(cls._conductor(viaje), falla)

    @staticmethod
    def _solo_paso_a_otro(viaje: Viaje, dia: date) -> bool:
        """¿Lo que salió ese día fue todo a otro viaje (ninguna devolución a la caja)?"""
        return all(
            m.traspaso_id is not None for m in viaje.viaticos_vigentes
            if m.tipo == TIPO_VIATICO_DEVOLUCION and m.fecha == dia
        )

    @staticmethod
    def _dia_que_falla_sin(viaje: Viaje, movimiento: ViajeViatico) -> date | None:
        antes = _eventos(viaje)
        despues = list(antes)
        despues.remove((movimiento.fecha, Decimal(movimiento.valor)))
        falla = _primer_dia_de_mas(antes, despues, _dias_con_devolucion(viaje, movimiento.fecha))
        return None if falla is None else falla[0]

    @classmethod
    def _motivo(
        cls, viaje: Viaje, movimiento: ViajeViatico, otras: dict[uuid.UUID, ViajeViatico]
    ) -> str | None:
        """El motivo de un movimiento cualquiera. El de un traspaso mira los DOS viajes:
        quitarlo le quita la entrega al que recibió la plata."""
        otra = otras.get(movimiento.traspaso_id)
        if otra is None or viaje.estado == ESTADO_VIAJE_ANULADO:
            return cls._motivo_para_no_eliminar(viaje, movimiento)
        if otra.viaje.estado == ESTADO_VIAJE_ANULADO:
            return mensaje_traspaso_con_viaje_anulado(otra.viaje.numero)
        recibe, entrega = (
            (viaje, movimiento) if movimiento.tipo == TIPO_VIATICO_ENTREGA
            else (otra.viaje, otra)
        )
        dia = cls._dia_que_falla_sin(recibe, entrega)
        if dia is None:
            return None
        return mensaje_traspaso_que_no_se_puede_quitar(
            cls._conductor(recibe), dia, recibe.numero, cls._solo_paso_a_otro(recibe, dia)
        )

    def eliminar_movimiento(self, viaje_id: uuid.UUID, movimiento_id: uuid.UUID) -> None:
        viaje = self._tomar_viaje(viaje_id)
        movimiento = self._movimiento_de(viaje, movimiento_id)
        self._exigir_no_anulado(viaje)
        otras = self._otras_mitades(viaje)
        motivo = self._motivo(viaje, movimiento, otras)
        if motivo is not None:
            raise BusinessError(motivo)
        self.movimientos.eliminar(movimiento.id)
        otra = otras.get(movimiento.traspaso_id)
        if otra is not None:  # lo que pasó de un viaje a otro se quita en los dos
            self.movimientos.eliminar(otra.id)
            self.db.expire(otra.viaje, ["viaticos"])
        self.db.expire(viaje, ["viaticos"])

    # ------------------------------------------------------------------ gastos
    def anotar_gasto(
        self,
        viaje_id: uuid.UUID,
        payload: ViaticoGastoCreate,
        *,
        origen: dict[str, Any] | None = None,
    ) -> VehiculoGasto:
        """`origen` lo pasa el bot de Telegram (enmiendas A1 y A16): origen,
        telegram_mensaje_id, reportado_por, mensaje_original y categoria_leida. Va en el
        MISMO dict de creación para que la auditoría «crear» ya diga quién lo mandó y con
        qué palabras. Solo se aceptan esas cinco llaves: el bot no puede cambiar el
        pagador, la categoría ni el viaje."""
        viaje = self._tomar_viaje(viaje_id)
        self._exigir_no_anulado(viaje)
        self._exigir_conductor(viaje)
        self._exigir_no_futura(payload.fecha, MENSAJE_GASTO_VIATICO_FUTURO)
        concepto = normalizar_nombre(payload.concepto)
        if not concepto:
            raise BusinessError(MENSAJE_FALTA_EN_QUE)
        extra = {k: v for k, v in (origen or {}).items() if k in CAMPOS_DE_ORIGEN}
        gasto = self.gastos.crear_de_viaticos({
            "vehiculo_id": viaje.vehiculo_id,
            "viaje_id": viaje.id,
            "fecha": payload.fecha,
            "categoria": CATEGORIA_VIATICOS,
            "concepto": concepto,
            "valor": payload.valor,
            "pagado_por": PAGADOR_VIATICOS,
            "pagado_por_nombre": None,
            "odometro": None,
            **extra,
        })
        self.db.expire(viaje, ["gastos"])
        return gasto

    def corregir_gasto(
        self, viaje_id: uuid.UUID, gasto_id: uuid.UUID, payload: ViaticoGastoUpdate
    ) -> VehiculoGasto:
        """Solo la fecha, el concepto y el valor. Un nulo en la fecha o el valor no cambia
        nada; el concepto no puede quedar vacío."""
        viaje = self._tomar_viaje(viaje_id)
        gasto = self._gasto_de(viaje, gasto_id)
        self._exigir_no_anulado(viaje)
        enviado = payload.model_dump(exclude_unset=True)
        data: dict[str, Any] = {}
        if enviado.get("fecha") is not None:
            self._exigir_no_futura(enviado["fecha"], MENSAJE_GASTO_VIATICO_FUTURO)
            data["fecha"] = enviado["fecha"]
        if "concepto" in enviado:
            concepto = normalizar_nombre(enviado["concepto"])
            if not concepto:
                raise BusinessError(MENSAJE_FALTA_EN_QUE)
            data["concepto"] = concepto
        if enviado.get("valor") is not None:
            data["valor"] = enviado["valor"]
        gasto = self.gastos.actualizar_de_viaticos(gasto, data)
        self.db.expire(viaje, ["gastos"])
        return gasto

    def eliminar_gasto(self, viaje_id: uuid.UUID, gasto_id: uuid.UUID) -> None:
        viaje = self._tomar_viaje(viaje_id)
        gasto = self._gasto_de(viaje, gasto_id)
        self._exigir_no_anulado(viaje)
        self.gastos.eliminar_de_viaticos(gasto)
        self.db.expire(viaje, ["gastos"])

    def subir_foto(
        self, viaje_id: uuid.UUID, gasto_id: uuid.UUID, file: UploadFile
    ) -> VehiculoGasto:
        """Con permiso de crear se SUBE la foto de un gasto que no tiene; CAMBIAR una que ya
        está (el soporte que otro subió) pide editar, como el adjunto de siempre."""
        viaje = self._tomar_viaje(viaje_id)
        gasto = self._gasto_de(viaje, gasto_id)
        self._exigir_no_anulado(viaje)
        if gasto.adjunto_url and not self.ctx.tiene_permiso("transporte", "editar"):
            raise ForbiddenError(MENSAJE_FOTO_YA_SUBIDA)
        return self.gastos.guardar_foto(gasto, file)
