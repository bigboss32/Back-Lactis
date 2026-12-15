"""Contrato de la caja y las deudas de la turbo, y del análisis del tablero.

Toda cifra de aquí sale de UNA sola lista de hechos (ver `caja_service.py`), así
que los desgloses suman EXACTO la cifra grande:

    caja_final   = caja_inicial + entradas.total - salidas.total
                   (los ajustes para cuadrar con el banco y los viáticos entregados y
                   devueltos van dentro de los dos totales)
    saldo(deuda) = prestado + gastos_pagados + pago_viajes + devolvio - pagado - le_presto
    total_deuda = Σ saldos > 0;  total_le_deben = Σ -saldos < 0
    posicion_neta = caja + por_cobrar + viaticos_en_poder + total_le_deben - total_deuda
    viaticos_en_poder = Σ viaticos_por_viaje[].por_devolver
    egresos_por_pagador.total = caja + conductor + quesera + proveedor + viaticos
                                + pago_debido
                              = gastos + conductores + mantenimientos + documentos
                                del resumen de rentabilidad (mismo período)
"""
import uuid
from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import Field, model_validator

from app.common.schemas import BaseSchema, TenantRead

# Los que se registran a mano. Los ajustes para cuadrar con el banco ('ajuste_entra',
# 'ajuste_sale') NO están aquí a propósito: solo los crea POST /caja/cuadre, que calcula
# la diferencia con lo que dice Lactis.
# 'prestamo_dado': la turbo le presta a alguien; 'devolucion': esa persona le devuelve.
TipoMovimiento = Literal[
    "prestamo", "pago", "aporte", "retiro", "prestamo_dado", "devolucion"
]
# 'proveedor' = a quien se le quedó debiendo un egreso (lo fiado): solo recibe pagos.
# 'ninguna' (la de los ajustes) tampoco está: nadie la escoge.
# 'persona': cualquier otra, por su nombre.
Contraparte = Literal["quesera", "conductor", "admin", "proveedor", "persona"]
Granularidad = Literal["dia", "semana", "mes"]


# ----------------------------------------------------------------- movimientos
class MovimientoCreate(BaseSchema):
    vehiculo_id: uuid.UUID
    fecha: date
    tipo: TipoMovimiento
    # Solo cuenta en préstamo y pago. Aporte y retiro son siempre de la quesera. A un
    # proveedor solo se le hace pago (de lo que se le quedó debiendo).
    contraparte: Contraparte = "quesera"
    # Obligatorio cuando la contraparte es un chofer o un proveedor.
    contraparte_nombre: str | None = Field(default=None, max_length=150)
    valor: Decimal = Field(gt=0, max_digits=14, decimal_places=2)
    metodo: str = Field(default="efectivo", max_length=30)
    concepto: str | None = Field(default=None, max_length=300)

    @model_validator(mode="after")
    def _contraparte_coherente(self) -> "MovimientoCreate":
        # El proveedor lo rechaza el servicio (`MovimientoTurboService.crear`) con su
        # propio mensaje: un error de este validador sale como "Datos de entrada
        # inválidos" (no es de un campo) y el usuario no sabría qué corregir.
        if self.tipo in ("aporte", "retiro") and self.contraparte not in ("quesera", "proveedor"):
            raise ValueError("Un aporte o un retiro siempre es de la quesera")
        return self


class MovimientoRead(TenantRead):
    vehiculo_id: uuid.UUID
    vehiculo_placa: str | None
    vehiculo_nombre: str | None
    fecha: date
    # 'prestamo' | 'pago' | 'aporte' | 'retiro' | 'ajuste_entra' | 'ajuste_sale'
    tipo: str
    contraparte: str  # la de un ajuste es 'ninguna' (no es de nadie)
    contraparte_nombre: str | None
    valor: Decimal
    metodo: str  # el de un ajuste es 'ajuste'
    concepto: str | None


# ------------------------------------------------------ cuadrar con el banco
class CuadreCajaCreate(BaseSchema):
    """"En el banco hay $Y": la diferencia con lo que dice Lactis se anota como un ajuste
    que deja la caja de ESE vehículo, al cierre de `fecha`, en `saldo_real`."""

    vehiculo_id: uuid.UUID
    fecha: date  # no puede ser futura
    saldo_real: Decimal = Field(ge=0, max_digits=14, decimal_places=2)
    # Lo que la pantalla le mostró al usuario como caja de Lactis a esa fecha. Si en el
    # servidor ya es otra cifra (alguien registró algo mientras tanto), no se guarda: la
    # diferencia que el usuario aprobó ya no sería la que se anotaría.
    caja_vista: Decimal = Field(max_digits=20, decimal_places=2)
    concepto: str | None = Field(default=None, max_length=300)


class CuadreCajaRead(BaseSchema):
    """Lo que quedó: el ajuste anotado y las cifras con las que se calculó.
        diferencia   = saldo_real - caja_antes  (+ entra a la caja, - sale)
        caja_despues = caja_antes + diferencia = saldo_real"""

    movimiento: MovimientoRead
    caja_antes: Decimal
    saldo_real: Decimal
    diferencia: Decimal
    caja_despues: Decimal


# ---------------------------------------------------------------------- deudas
class DeudaTurbo(BaseSchema):
    """Lo que la turbo le debe a UNA contraparte: la quesera, el administrador, un chofer
    por su nombre, un proveedor por su nombre (lo que se le quedó debiendo: lo fiado), o
    el conductor de UN viaje por lo que puso de su bolsillo en los viáticos
    (`contraparte='viaticos'`, una fila por viaje: se le paga con una entrega en
    «Viáticos del viaje», nunca con un pago suelto). `saldo` negativo = la turbo le pagó
    de más (queda a favor de ella); la de viáticos nunca es negativa."""

    contraparte: str  # 'quesera' | 'conductor' | 'admin' | 'proveedor' | 'viaticos'
    # Del chofer o del proveedor (en la de viáticos, el conductor del viaje); null para la
    # quesera y el administrador
    nombre: str | None
    prestado: Decimal  # préstamos recibidos de esa contraparte (un proveedor: siempre 0)
    # Egresos que esa contraparte puso de su bolsillo; de un proveedor, los que le
    # quedaron debiendo (fiados); en la de viáticos, lo que el conductor puso de más
    gastos_pagados: Decimal
    # Lo que la turbo ya le devolvió (o le pagó de lo fiado); en la de viáticos, lo que
    # una entrega posterior le cubrió
    pagado: Decimal
    # Solo de un chofer: el pago de sus viajes que se le quedó debiendo (su vehículo
    # dice desde qué fecha no sale de la caja al salir el viaje)
    pago_viajes: Decimal = Decimal("0.00")
    # Lo que la turbo LE prestó a esa contraparte, y lo que ella ya le devolvió
    le_presto: Decimal = Decimal("0.00")
    devolvio: Decimal = Decimal("0.00")
    # prestado + gastos_pagados + pago_viajes + devolvio - pagado - le_presto.
    # Negativo: esa contraparte le debe a la turbo (lo que se le prestó, o lo que se le
    # pagó de más).
    saldo: Decimal
    # Solo en la de viáticos: de qué viaje es
    viaje_id: uuid.UUID | None = None
    viaje_numero: int | None = None


class ViaticosEnPoder(BaseSchema):
    """Plata de viáticos que el conductor de un viaje tiene sin gastar al corte, según lo
    anotado (entregado - gastado - devuelto, si es mayor que 0). Sigue siendo de la turbo."""

    viaje_id: uuid.UUID
    viaje_numero: int | None
    conductor: str | None
    por_devolver: Decimal


class EstadoCajaTurbo(BaseSchema):
    """Cómo está la turbo AL CORTE (`hasta`): efectivo, deudas, cartera y la plata de
    viáticos que tienen los conductores sin gastar. Sin `hasta` (null) cuenta TODO lo
    registrado, sin importar la fecha: es la misma pregunta que se hace el servidor al
    validar un pago ("¿cuánto debe en total?")."""

    hasta: date | None
    vehiculo_id: uuid.UUID | None
    caja: Decimal  # efectivo que debería haber en la caja de la turbo
    deudas: list[DeudaTurbo] = []
    total_deuda: Decimal  # suma de los saldos POSITIVOS de `deudas`: lo que debe la turbo
    # Lo que le deben a la turbo: suma de los saldos negativos de `deudas` (en positivo)
    total_le_deben: Decimal = Decimal("0.00")
    por_cobrar: Decimal  # cartera de fletes al corte
    # Viáticos entregados que los conductores todavía tienen sin gastar (según lo anotado):
    # salieron de la caja pero siguen siendo de la turbo
    viaticos_en_poder: Decimal
    # Quién la tiene y de qué viaje, por número de viaje (Σ por_devolver = viaticos_en_poder)
    viaticos_por_viaje: list[ViaticosEnPoder] = []
    # caja + por_cobrar + viaticos_en_poder + total_le_deben - total_deuda
    posicion_neta: Decimal


# ------------------------------------------------------------ flujo del período
class EntradasCaja(BaseSchema):
    cobros_fletes: Decimal  # abonos de clientes (incluye lo pagado de contado)
    prestamos: Decimal
    aportes: Decimal
    # Ajustes para cuadrar con el banco porque allá había MÁS de lo que decía Lactis
    ajustes: Decimal
    # Lo que los conductores devolvieron de los viáticos que se les entregaron
    viaticos_devueltos: Decimal
    # Lo que devolvieron de lo que la turbo les prestó
    prestamos_devueltos: Decimal = Decimal("0.00")
    # cobros_fletes + prestamos + aportes + ajustes + viaticos_devueltos
    # + prestamos_devueltos
    total: Decimal


class SalidasCaja(BaseSchema):
    """Lo que SALIÓ de la caja. Los cuatro primeros son los egresos del vehículo
    que pagó la caja; pagos y retiros mueven plata entre la turbo y quien le prestó o
    la quesera; los ajustes cuadran la caja con el banco (no son un gasto); los viáticos
    entregados salen el día que se le entregan al conductor (lo que él gaste con ellos ya
    no vuelve a salir)."""

    gastos: Decimal
    pago_conductores: Decimal
    mantenimientos: Decimal
    documentos: Decimal
    # Devoluciones a la quesera y al administrador, reintegros a choferes y pagos a
    # proveedores de lo que se les quedó debiendo
    pagos_deudas: Decimal
    retiros: Decimal
    # Ajustes para cuadrar con el banco porque allá había MENOS de lo que decía Lactis
    ajustes: Decimal
    # Plata entregada a los conductores para viáticos (también lo que se les pagó por lo
    # que pusieron de más: es una entrega)
    viaticos_entregados: Decimal
    # Lo que la turbo le prestó a alguien (el chofer, otra persona)
    prestamos_dados: Decimal = Decimal("0.00")
    total: Decimal  # la suma de todo lo de arriba


class EgresosPorPagador(BaseSchema):
    """Todos los egresos del vehículo del período según quién puso la plata (o a quién
    se le quedó debiendo: `proveedor`, lo fiado; o si se pagó con los viáticos del
    conductor: `viaticos`). Suma lo mismo que gastos + conductores + mantenimientos +
    documentos del resumen:
        total = caja + conductor + quesera + proveedor + viaticos + pago_debido"""

    caja: Decimal
    conductor: Decimal
    quesera: Decimal
    proveedor: Decimal  # lo que quedó fiado: no lo ha pagado nadie todavía
    # Gastos pagados con los viáticos (esa plata salió de la caja al entregarla; si el
    # conductor puso de más, eso está en lo que debe la turbo)
    viaticos: Decimal
    # El pago de los viajes que se le quedó debiendo al conductor (el vehículo le paga el
    # mes): ni salió de la caja ni lo puso él; está en lo que debe la turbo
    pago_debido: Decimal = Decimal("0.00")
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
