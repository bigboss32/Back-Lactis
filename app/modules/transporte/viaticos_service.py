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

from app.common.repository import BaseRepository
from app.common.service import BaseService
from app.core.exceptions import BusinessError, ConflictError, ForbiddenError, NotFoundError
from app.core.fechas import hoy_colombia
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
    ViaticoGastoCreate,
    ViaticoGastoUpdate,
    ViaticoMovimientoCreate,
    ViaticoMovimientoRead,
    ViaticosDelViaje,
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


def mensaje_devolucion_de_mas(conductor: str, dia: date, tenia: Decimal, valor: Decimal) -> str:
    """Lo que se dice cuando la devolución quedaría mayor que lo que el conductor tenía sin
    gastar el día `dia` (el primero que falla). `tenia` es lo de ANTES de esta devolución,
    al cierre de ese día y según lo anotado."""
    if tenia <= 0:
        return (
            f"No se puede devolver {pesos(valor)}: según lo anotado, al {_el_dia(dia)} "
            f"{conductor} no tenía viáticos sin gastar de este viaje"
        )
    return (
        f"No se puede devolver {pesos(valor)}: según lo anotado, al {_el_dia(dia)} "
        f"{conductor} tenía {pesos(tenia)} de viáticos sin gastar"
    )


def mensaje_entrega_que_deja_devuelto_de_mas(conductor: str, dia: date) -> str:
    return (
        f"No se puede eliminar esta entrega: sin ella, la devolución del {_el_dia(dia)} "
        f"sería mayor que lo que {conductor} tenía sin gastar. Elimine primero esa "
        "devolución"
    )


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


def tomar_viaje_con_cuenta(db, ctx, viajes: ViajeRepository, viaje_id: uuid.UUID) -> Viaje:
    """El viaje, con la cuenta de su vehículo tomada y releído DESPUÉS de esperarla. Lo
    usan los viáticos y los adelantos al conductor: los dos mueven la caja del vehículo.

    Nunca `select(Viaje).with_for_update()`: `Viaje.vehiculo` es lazy="joined" y
    Postgres rechaza un FOR UPDATE con LEFT JOIN (0A000). Se toma la fila del vehículo
    (sin JOIN), que es lo que comparten todas las cuentas de la turbo."""
    consulta = viajes.base_query().where(Viaje.id == viaje_id)
    vehiculo_id = db.scalar(consulta.with_only_columns(Viaje.vehiculo_id))
    if vehiculo_id is None:
        raise NotFoundError("Viaje no encontrado")
    bloquear_cuenta(db, ctx, [vehiculo_id])
    viaje = db.scalars(consulta.execution_options(populate_existing=True)).one_or_none()
    if viaje is None:  # lo borraron mientras se esperaba la cuenta
        raise NotFoundError("Viaje no encontrado")
    if viaje.vehiculo_id != vehiculo_id:
        raise ConflictError(MENSAJE_VIAJE_CAMBIO)
    return viaje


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
        return tomar_viaje_con_cuenta(self.db, self.ctx, self.viajes, viaje_id)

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
                    update={"motivo_para_no_eliminar": self._motivo_para_no_eliminar(viaje, m)}
                )
                for m in movimientos
            ],
            gastos=[VehiculoGastoRead.model_validate(g) for g in gastos],
            viaticos_como_gasto_normal=como_gasto_normal,
        )

    # ------------------------------------------------------ entregas y devoluciones
    def _registrar(self, viaje: Viaje, tipo: str, payload: ViaticoMovimientoCreate) -> ViajeViatico:
        movimiento = self.movimientos.crear({
            "viaje_id": viaje.id,
            "tipo": tipo,
            "fecha": payload.fecha,
            "valor": payload.valor,
            "concepto": normalizar_nombre(payload.concepto) or None,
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
        valor = Decimal(payload.valor)
        antes = _eventos(viaje)
        despues = [*antes, (payload.fecha, -valor)]
        dias = _dias_con_devolucion(viaje, payload.fecha) | {payload.fecha}
        falla = _primer_dia_de_mas(antes, despues, dias)
        if falla is not None:
            dia, saldo_antes = falla
            raise BusinessError(
                mensaje_devolucion_de_mas(
                    self._conductor(viaje), dia, max(saldo_antes, CERO_PLATA), valor
                )
            )
        return self._registrar(viaje, TIPO_VIATICO_DEVOLUCION, payload)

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
        antes = _eventos(viaje)
        despues = list(antes)
        despues.remove((movimiento.fecha, Decimal(movimiento.valor)))
        falla = _primer_dia_de_mas(antes, despues, _dias_con_devolucion(viaje, movimiento.fecha))
        if falla is None:
            return None
        return mensaje_entrega_que_deja_devuelto_de_mas(cls._conductor(viaje), falla[0])

    def eliminar_movimiento(self, viaje_id: uuid.UUID, movimiento_id: uuid.UUID) -> None:
        viaje = self._tomar_viaje(viaje_id)
        movimiento = self._movimiento_de(viaje, movimiento_id)
        self._exigir_no_anulado(viaje)
        motivo = self._motivo_para_no_eliminar(viaje, movimiento)
        if motivo is not None:
            raise BusinessError(motivo)
        self.movimientos.eliminar(movimiento.id)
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
