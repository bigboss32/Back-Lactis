"""Contrato de «Viáticos del viaje»: la plata que la caja de la turbo le entrega al
conductor de un viaje, en qué la gastó y lo que devolvió.

    saldo = entregado - gastado - devuelto = por_devolver - puesto_de_mas
    Σ gastos[].valor = gastado
    Σ movimientos[tipo='entrega'].valor = entregado
    Σ movimientos[tipo='devolucion'].valor = devuelto
    recibido ⊂ entregado y pasado ⊂ devuelto: lo que pasó de un viaje a otro sin tocar la caja

Toda la plata sale con dos decimales ("0.00", nunca "0" ni "-0").
"""
import uuid
from datetime import date
from decimal import Decimal

from pydantic import Field

from app.common.schemas import BaseSchema, TenantRead
from app.modules.transporte.schemas import PlataPositiva, VehiculoGastoRead


class ViaticoMovimientoCreate(BaseSchema):
    """Una entrega (POST .../entregas) o una devolución (POST .../devoluciones): el tipo lo
    da la ruta. Pagarle al conductor lo que puso de su bolsillo también es una entrega."""

    fecha: date  # no puede ser futura (lo valida el servicio)
    valor: PlataPositiva
    concepto: str | None = Field(default=None, max_length=200)  # «en efectivo», «por Nequi»…


class ViaticoTraspasoCreate(BaseSchema):
    """Pasar lo que sobró de un viaje (el de la ruta) a otro del mismo conductor."""

    destino_viaje_id: uuid.UUID
    fecha: date  # no puede ser futura
    valor: PlataPositiva
    concepto: str | None = Field(default=None, max_length=200)


class ViaticoMovimientoRead(TenantRead):
    viaje_id: uuid.UUID
    tipo: str  # 'entrega' | 'devolucion'
    fecha: date
    valor: Decimal
    concepto: str | None
    # Solo en GET .../viaticos: si el servidor rechazaría borrar este movimiento, el mismo
    # mensaje que daría (la entrega sin la cual una devolución habría sido mayor que lo que
    # el conductor tenía ese día, o el viaje anulado); null si se puede borrar. Así la
    # pantalla deshabilita el botón con ese texto en vez de ofrecer uno que siempre falla.
    motivo_para_no_eliminar: str | None = None
    # Si no es null, esta plata pasó de un viaje a otro (no salió de la caja ni volvió).
    # `traspaso_viaje_*` es el OTRO viaje; solo viene en GET .../viaticos.
    traspaso_id: uuid.UUID | None = None
    traspaso_viaje_id: uuid.UUID | None = None
    traspaso_viaje_numero: int | None = None


class ViaticoGastoCreate(BaseSchema):
    fecha: date  # no puede ser futura
    # En qué se gastó (almuerzo, hotel, parqueadero…). Obligatorio: lo exige el servicio con
    # su mensaje (un error de validación diría solo "Datos de entrada inválidos").
    concepto: str | None = Field(default=None, max_length=200)
    valor: PlataPositiva


class ViaticoGastoUpdate(BaseSchema):
    """Solo se corrige la fecha, el concepto y el valor: el pagador, la categoría y el
    viaje de un gasto de viáticos no cambian."""

    fecha: date | None = None
    concepto: str | None = Field(default=None, max_length=200)
    valor: PlataPositiva | None = None


class ViajeParaTraspaso(BaseSchema):
    """El otro viaje al que se le pueden pasar los viáticos que sobraron, o del que se
    pueden traer."""

    viaje_id: uuid.UUID
    numero: int
    origen: str
    destino: str
    fecha_salida: date
    por_devolver: Decimal  # lo que el conductor tiene sin gastar de ESE viaje
    fecha_sugerida: date  # un día en que el servidor acepta pasar todo lo que sobró


class ViaticosDelViaje(BaseSchema):
    """Todo lo de la pantalla «Viáticos del viaje» en una respuesta, ya calculado:
        saldo = entregado - gastado - devuelto = por_devolver - puesto_de_mas
        Σ gastos[].valor = gastado; Σ entregas = entregado; Σ devoluciones = devuelto"""

    viaje_id: uuid.UUID
    numero: int
    estado: str  # en_curso | finalizado | anulado
    vehiculo_id: uuid.UUID
    vehiculo_placa: str | None
    vehiculo_nombre: str | None
    conductor_nombre: str | None
    origen: str
    destino: str
    fecha_salida: date
    fecha_regreso: date | None
    entregado: Decimal
    gastado: Decimal
    devuelto: Decimal
    saldo: Decimal
    por_devolver: Decimal  # lo que el conductor tiene sin gastar (saldo > 0)
    puesto_de_mas: Decimal  # lo que puso de su bolsillo (saldo < 0): la turbo se lo debe
    movimientos: list[ViaticoMovimientoRead] = []  # entregas y devoluciones, (fecha, created_at, id)
    gastos: list[VehiculoGastoRead] = []  # pagados con los viáticos, en el mismo orden
    # Gastos del viaje con categoría 'viaticos' anotados como gasto normal (pagados por la
    # caja, el chofer, la quesera o fiados): NO entran en esta cuenta; la pantalla los
    # menciona aparte si no son 0
    viaticos_como_gasto_normal: Decimal
    recibido: Decimal = Decimal("0.00")  # parte de `entregado` que venía de otro viaje
    pasado: Decimal = Decimal("0.00")  # parte de `devuelto` que se fue para otro viaje
    # El siguiente viaje del mismo conductor en la misma turbo (null si todavía no existe) y
    # el anterior más reciente en que le quedó plata (null si no hay)
    siguiente: ViajeParaTraspaso | None = None
    anterior: ViajeParaTraspaso | None = None
