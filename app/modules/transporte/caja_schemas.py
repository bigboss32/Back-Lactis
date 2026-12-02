"""Contrato de la caja y las deudas de la turbo, y del análisis del tablero.

Toda cifra de aquí sale de UNA sola lista de hechos (ver `caja_service.py`), así
que los desgloses suman EXACTO la cifra grande:

    caja_final   = caja_inicial + entradas.total - salidas.total
    saldo(deuda) = prestado + gastos_pagados - pagado
    posicion_neta = caja + por_cobrar - total_deuda
    egresos_por_pagador.total = gastos + conductores + mantenimientos + documentos
                                del resumen de rentabilidad (mismo período)
"""
import uuid
from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import Field, model_validator

from app.common.schemas import BaseSchema, TenantRead

TipoMovimiento = Literal["prestamo", "pago", "aporte", "retiro"]
Contraparte = Literal["quesera", "conductor", "admin"]
Granularidad = Literal["dia", "semana", "mes"]


# ----------------------------------------------------------------- movimientos
class MovimientoCreate(BaseSchema):
    vehiculo_id: uuid.UUID
    fecha: date
    tipo: TipoMovimiento
    # Solo cuenta en préstamo y pago. Aporte y retiro son siempre de la quesera.
    contraparte: Contraparte = "quesera"
    # Obligatorio cuando la contraparte es un chofer.
    contraparte_nombre: str | None = Field(default=None, max_length=150)
    valor: Decimal = Field(gt=0, max_digits=14, decimal_places=2)
    metodo: str = Field(default="efectivo", max_length=30)
    concepto: str | None = Field(default=None, max_length=300)

    @model_validator(mode="after")
    def _contraparte_coherente(self) -> "MovimientoCreate":
        if self.tipo in ("aporte", "retiro") and self.contraparte != "quesera":
            raise ValueError("Un aporte o un retiro siempre es de la quesera")
        return self


class MovimientoRead(TenantRead):
    vehiculo_id: uuid.UUID
    vehiculo_placa: str | None
    vehiculo_nombre: str | None
    fecha: date
    tipo: str
    contraparte: str
    contraparte_nombre: str | None
    valor: Decimal
    metodo: str
    concepto: str | None


# ---------------------------------------------------------------------- deudas
class DeudaTurbo(BaseSchema):
    """Lo que la turbo le debe a UNA contraparte: la quesera, el administrador, o un chofer
    por su nombre. `saldo` negativo = la turbo le pagó de más (queda a favor de ella)."""

    contraparte: str  # 'quesera' | 'conductor' | 'admin'
    nombre: str | None  # null para la quesera y el administrador
    prestado: Decimal  # préstamos recibidos de esa contraparte
    gastos_pagados: Decimal  # gastos que esa contraparte puso de su bolsillo
    pagado: Decimal  # lo que la turbo ya le devolvió
    saldo: Decimal  # prestado + gastos_pagados - pagado


class EstadoCajaTurbo(BaseSchema):
    """Cómo está la turbo AL CORTE (`hasta`): efectivo, deudas y cartera. Sin
    `hasta` (null) cuenta TODO lo registrado, sin importar la fecha: es la misma
    pregunta que se hace el servidor al validar un pago ("¿cuánto debe en total?")."""

    hasta: date | None
    vehiculo_id: uuid.UUID | None
    caja: Decimal  # efectivo que debería haber en la caja de la turbo
    deudas: list[DeudaTurbo] = []
    total_deuda: Decimal  # suma de los saldos de `deudas`
    por_cobrar: Decimal  # cartera de fletes al corte
    posicion_neta: Decimal  # caja + por_cobrar - total_deuda


# ------------------------------------------------------------ flujo del período
class EntradasCaja(BaseSchema):
    cobros_fletes: Decimal  # abonos de clientes (incluye lo pagado de contado)
    prestamos: Decimal
    aportes: Decimal
    total: Decimal


class SalidasCaja(BaseSchema):
    """Lo que SALIÓ de la caja. Los cuatro primeros son los egresos del vehículo
    que pagó la caja; los otros dos mueven plata entre la turbo y la quesera."""

    gastos: Decimal
    pago_conductores: Decimal
    mantenimientos: Decimal
    documentos: Decimal
    pagos_deudas: Decimal  # devoluciones a la quesera y reintegros a choferes
    retiros: Decimal
    total: Decimal


class EgresosPorPagador(BaseSchema):
    """Todos los egresos del vehículo del período según quién puso la plata. Suma
    lo mismo que gastos + conductores + mantenimientos + documentos del resumen."""

    caja: Decimal
    conductor: Decimal
    quesera: Decimal
    total: Decimal


class PuntoCajaTurbo(BaseSchema):
    """Un tramo del tiempo (día, semana o mes) para las gráficas."""

    periodo: date  # primer día del tramo (lunes en semanas, día 1 en meses)
    entradas: Decimal
    salidas: Decimal
    saldo: Decimal  # caja al cierre del tramo
    deuda: Decimal  # deuda total de la turbo al cierre del tramo
    # Egresos del vehículo del tramo por rubro (categorías de gasto más
    # 'pago_conductor', 'mantenimiento' y 'documento'), sin importar quién pagó.
    egresos_por_rubro: dict[str, Decimal] = {}


class CajaTurbo(BaseSchema):
    desde: date
    hasta: date
    vehiculo_id: uuid.UUID | None
    granularidad: Granularidad
    caja_inicial: Decimal  # caja al cierre del día anterior a `desde`
    entradas: EntradasCaja
    salidas: SalidasCaja
    variacion: Decimal  # entradas.total - salidas.total
    caja_final: Decimal  # caja_inicial + variacion (= estado.caja)
    egresos_por_pagador: EgresosPorPagador
    estado: EstadoCajaTurbo
    serie: list[PuntoCajaTurbo] = []


# -------------------------------------------------------------------- análisis
class ViajeAnalisis(BaseSchema):
    viaje_id: uuid.UUID
    numero: int
    fecha_salida: date
    origen: str
    destino: str
    conductor_nombre: str | None
    vehiculo_placa: str | None
    estado: str
    kilos: Decimal  # terceros + queso propio
    kilometros: Decimal | None  # null si falta algún odómetro
    ingresos_terceros: Decimal
    ingresos_internos: Decimal
    total_ingresos: Decimal
    total_gastos_viaje: Decimal  # incluye el pago del conductor
    utilidad: Decimal
    total_cobrado: Decimal
    saldo_cartera: Decimal
    caja_del_viaje: Decimal


class ClienteAnalisis(BaseSchema):
    """Fletes del período por cliente. El queso propio va en una sola fila
    (`es_interno`): es un valor de referencia, no se cobra."""

    cliente_id: uuid.UUID | None
    cliente_nombre: str
    es_interno: bool
    servicios: int
    kilos: Decimal
    facturado: Decimal
    abonado: Decimal
    saldo: Decimal


class AnalisisTransporte(BaseSchema):
    """Los viajes que SALIERON en el período (los anulados no cuentan) y los
    clientes de sus fletes. La suma de `facturado` es el total de ingresos del
    resumen de rentabilidad."""

    desde: date
    hasta: date
    vehiculo_id: uuid.UUID | None
    viajes: list[ViajeAnalisis] = []
    clientes: list[ClienteAnalisis] = []
