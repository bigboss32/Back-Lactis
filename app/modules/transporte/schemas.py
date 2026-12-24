import uuid
from datetime import date
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BeforeValidator, Field, ValidationInfo, field_validator

from app.common.schemas import BaseSchema, TenantRead, a_dos_decimales

Sentido = Literal["ida", "regreso"]
TipoCobro = Literal["por_kilo", "precio_fijo"]
# Unidad de un producto del flete; 'fijo' es un valor acordado (cantidad 1)
UnidadLinea = Literal["kg", "caja", "bulto", "unidad", "fijo"]
CategoriaGastoVehiculo = Literal[
    "combustible",
    "peajes",
    "viaticos",
    "cargue_descargue",
    "lavada",
    "parqueadero",
    "multa",
    "cuota_turbo",
    "otros",
]
TipoDocumento = Literal["soat", "tecnomecanica", "seguro", "impuesto", "otro"]
TipoMantenimiento = Literal["preventivo", "correctivo"]
# Quién puso la plata de un egreso: la caja de la turbo (lo de siempre), el chofer
# de su bolsillo, la quesera directamente, o nadie todavía porque quedó fiado con un
# proveedor ('proveedor': la bomba, el taller…). Ver `PagadoPorMixin`.
Pagador = Literal["caja", "conductor", "quesera", "proveedor"]

# LA PLATA, LOS KILOS Y LA TARIFA ENTRAN CON LA FORMA DE SU COLUMNA: Numeric(14, 2) la
# plata, Numeric(12, 2) los kilos y la tarifa. Sin esto:
#   · un tercer decimal se guardaba redondeado, pero el servicio multiplicaba el CRUDO:
#     10,005 kg × $1.000 se guardaba "10,01 kg" y "$10.005", y el renglón no da;
#   · una cifra que no cabe (un cero de más) llegaba hasta el INSERT y en Postgres
#     reventaba con 22003: un 500 en vez de un mensaje.
# Igual que el abono y las líneas de abajo, con `a_dos_decimales`; el `Field` va ANTES
# del `BeforeValidator` a propósito (lo explica ese docstring).
PlataPositiva = Annotated[
    Decimal,
    Field(gt=0, max_digits=14, decimal_places=2),
    BeforeValidator(a_dos_decimales),
]
PlataNoNegativa = Annotated[
    Decimal,
    Field(ge=0, max_digits=14, decimal_places=2),
    BeforeValidator(a_dos_decimales),
]
KilosPositivos = Annotated[
    Decimal,
    Field(gt=0, max_digits=12, decimal_places=2),
    BeforeValidator(a_dos_decimales),
]
TarifaKilo = Annotated[
    Decimal,
    Field(ge=0, max_digits=12, decimal_places=2),
    BeforeValidator(a_dos_decimales),
]


# ------------------------------------------------------------------ vehículos
class VehiculoCreate(BaseSchema):
    placa: str = Field(min_length=3, max_length=10)
    nombre: str | None = Field(default=None, max_length=80)
    marca: str | None = Field(default=None, max_length=80)
    linea: str | None = Field(default=None, max_length=80)
    anio: int | None = Field(default=None, ge=1950, le=2100)
    capacidad_kg: KilosPositivos | None = None
    tarifa_kilo: TarifaKilo = Decimal("0")
    odometro_actual: Decimal = Field(default=Decimal("0"), ge=0)
    observaciones: str | None = Field(default=None, max_length=500)
    # Desde qué fecha de salida el pago del conductor se le queda debiendo (no sale de la
    # caja al salir el viaje); null = sale de la caja el día de salida, como siempre
    pago_conductor_se_debe_desde: date | None = None
    # La cuota mensual de la turbo: vencimiento de la primera cuota que vigila Lactis (su
    # día es el de cada mes) y cuánto se paga. Null: no hay cuota
    cuota_desde: date | None = None
    cuota_valor: PlataPositiva | None = None


class VehiculoUpdate(BaseSchema):
    placa: str | None = Field(default=None, min_length=3, max_length=10)
    nombre: str | None = Field(default=None, max_length=80)
    marca: str | None = Field(default=None, max_length=80)
    linea: str | None = Field(default=None, max_length=80)
    anio: int | None = Field(default=None, ge=1950, le=2100)
    capacidad_kg: KilosPositivos | None = None
    tarifa_kilo: TarifaKilo | None = None
    # La corrección MANUAL del odómetro va por aquí (el flujo normal solo sube)
    odometro_actual: Decimal | None = Field(default=None, ge=0)
    observaciones: str | None = Field(default=None, max_length=500)
    pago_conductor_se_debe_desde: date | None = None
    cuota_desde: date | None = None
    cuota_valor: PlataPositiva | None = None
    estado: str | None = None


class VehiculoRead(TenantRead):
    placa: str
    nombre: str | None
    marca: str | None
    linea: str | None
    anio: int | None
    capacidad_kg: Decimal | None
    tarifa_kilo: Decimal
    odometro_actual: Decimal
    observaciones: str | None
    pago_conductor_se_debe_desde: date | None = None
    cuota_desde: date | None = None
    cuota_valor: Decimal | None = None


# --------------------------------------------------------------------- abonos
# El abono entra con los dos decimales de la columna (Numeric(14, 2)): con más, la base
# guarda el redondeado pero la cartera y la caja sumarían el crudo, y las cuentas
# quedarían unos centavos desfasadas según el motor. Ver `a_dos_decimales`. El `Field`
# va ANTES del `BeforeValidator` a propósito (lo explica ese docstring).
ValorDeAbono = Annotated[
    Decimal,
    Field(gt=0, max_digits=14, decimal_places=2),
    BeforeValidator(a_dos_decimales),
]


class AbonoFleteCreate(BaseSchema):
    fecha: date
    valor: ValorDeAbono
    metodo: str = Field(default="efectivo", max_length=30)
    referencia: str | None = Field(default=None, max_length=100)
    observaciones: str | None = Field(default=None, max_length=300)


class AbonoFleteRead(BaseSchema):
    id: uuid.UUID
    fecha: date
    valor: Decimal
    metodo: str
    referencia: str | None
    observaciones: str | None


# ------------------------------------------------------------------ servicios
# Cantidad y precio de un producto entran con los dos decimales de su columna
# (Numeric(12, 2) y Numeric(14, 2)), igual que el abono: así lo guardado, lo validado y
# lo multiplicado son el MISMO número, y `valor = cantidad × precio` se puede rehacer a
# mano desde lo que muestra la pantalla. Ver `a_dos_decimales` (el `Field` va ANTES del
# `BeforeValidator`, a propósito). Un 0,004 se redondea a 0,00 y lo rechaza el `gt=0`.
CantidadDeLinea = Annotated[
    Decimal,
    Field(gt=0, max_digits=12, decimal_places=2),
    BeforeValidator(a_dos_decimales),
]
PrecioDeLinea = Annotated[
    Decimal,
    Field(gt=0, max_digits=14, decimal_places=2),
    BeforeValidator(a_dos_decimales),
]

# Un flete lleva de 1 a 20 productos
MAX_LINEAS_SERVICIO = 20


class LineaServicioIn(BaseSchema):
    """Un producto del flete. Para unidad 'fijo' la cantidad es 1 y el precio es el
    valor acordado; el valor de la línea lo calcula el servidor."""

    descripcion: str = Field(min_length=2, max_length=120)
    unidad: UnidadLinea = "kg"
    cantidad: CantidadDeLinea = Decimal("1")
    precio_unitario: PrecioDeLinea


class LineaServicioRead(BaseSchema):
    id: uuid.UUID
    orden: int
    descripcion: str
    unidad: str
    cantidad: Decimal
    precio_unitario: Decimal
    valor: Decimal


class ViajeServicioCreate(BaseSchema):
    sentido: Sentido = "ida"
    tipo_cobro: TipoCobro = "por_kilo"
    # Queso propio de la quesera: se valora a tarifa por kilo, sin cliente y
    # sin cartera (el servicio queda en estado "interno")
    es_interno: bool = False
    cliente_id: uuid.UUID | None = None
    cliente_nombre: str | None = Field(default=None, max_length=150)
    # VARIOS PRODUCTOS: si vienen, el servidor deriva de ellos el tipo de cobro, los
    # kilos, la tarifa, el valor total y la descripción, e IGNORA lo que el payload
    # traiga en esos campos. Va antes de `descripcion` porque esa se valida con él.
    lineas: list[LineaServicioIn] | None = Field(
        default=None, min_length=1, max_length=MAX_LINEAS_SERVICIO
    )
    # Obligatoria SOLO sin `lineas` (con ellas se arma sola con los productos)
    descripcion: str | None = Field(
        default=None, min_length=2, max_length=200, validate_default=True
    )
    kilos: KilosPositivos | None = None
    # Sin tarifa se toma la base del vehículo
    tarifa_kilo: TarifaKilo | None = None
    # Solo para precio fijo (en por_kilo lo calcula el servicio)
    valor_total: PlataPositiva | None = None
    observaciones: str | None = Field(default=None, max_length=500)
    # Pago inmediato: crea el abono automático y deja el servicio pagado
    pagado_de_contado: bool = False

    @field_validator("descripcion")
    @classmethod
    def _descripcion_si_no_hay_lineas(cls, valor: str | None, info: ValidationInfo) -> str | None:
        if valor is None and not info.data.get("lineas"):
            raise ValueError("La descripción es obligatoria")
        return valor


class ViajeServicioUpdate(BaseSchema):
    sentido: Sentido | None = None
    tipo_cobro: TipoCobro | None = None
    es_interno: bool | None = None
    cliente_id: uuid.UUID | None = None
    cliente_nombre: str | None = Field(default=None, max_length=150)
    descripcion: str | None = Field(default=None, min_length=2, max_length=200)
    kilos: KilosPositivos | None = None
    tarifa_kilo: TarifaKilo | None = None
    valor_total: PlataPositiva | None = None
    # Si viene, REEMPLAZA todos los productos del flete (ver `ViajeServicioCreate`)
    lineas: list[LineaServicioIn] | None = Field(
        default=None, min_length=1, max_length=MAX_LINEAS_SERVICIO
    )
    observaciones: str | None = Field(default=None, max_length=500)


class ViajeServicioRead(TenantRead):
    viaje_id: uuid.UUID
    sentido: str
    tipo_cobro: str
    es_interno: bool
    cliente_id: uuid.UUID | None
    cliente_nombre: str | None
    descripcion: str
    kilos: Decimal | None
    tarifa_kilo: Decimal | None
    valor_total: Decimal
    abonado: Decimal
    saldo: Decimal
    observaciones: str | None
    abonos: list[AbonoFleteRead] = []
    # Los productos del flete (vacío en los de antes: por kilo o a precio fijo)
    lineas: list[LineaServicioRead] = []


# --------------------------------------------------------------------- viajes
class ViajeCreate(BaseSchema):
    vehiculo_id: uuid.UUID
    fecha_salida: date
    origen: str = Field(min_length=2, max_length=120)
    destino: str = Field(min_length=2, max_length=120)
    conductor_nombre: str | None = Field(default=None, max_length=150)
    pago_conductor: PlataNoNegativa = Decimal("0")
    odometro_salida: Decimal | None = Field(default=None, ge=0)
    observaciones: str | None = Field(default=None, max_length=500)


class ViajeUpdate(BaseSchema):
    vehiculo_id: uuid.UUID | None = None
    fecha_salida: date | None = None
    fecha_regreso: date | None = None
    origen: str | None = Field(default=None, min_length=2, max_length=120)
    destino: str | None = Field(default=None, min_length=2, max_length=120)
    conductor_nombre: str | None = Field(default=None, max_length=150)
    pago_conductor: PlataNoNegativa | None = None
    odometro_salida: Decimal | None = Field(default=None, ge=0)
    odometro_regreso: Decimal | None = Field(default=None, ge=0)
    observaciones: str | None = Field(default=None, max_length=500)


class ViajeFinalizar(BaseSchema):
    """Cerrar el viaje: sin fecha de regreso se toma hoy; el odómetro de
    regreso actualiza el del vehículo (solo sube)."""

    fecha_regreso: date | None = None
    odometro_regreso: Decimal | None = Field(default=None, ge=0)


class ViajeRead(TenantRead):
    numero: int
    vehiculo_id: uuid.UUID
    vehiculo_placa: str | None
    vehiculo_nombre: str | None
    fecha_salida: date
    fecha_regreso: date | None
    origen: str
    destino: str
    conductor_nombre: str | None
    pago_conductor: Decimal
    odometro_salida: Decimal | None
    odometro_regreso: Decimal | None
    observaciones: str | None
    # Totales calculados por el backend (evita N+1 en el frontend)
    total_ingresos: Decimal
    ingresos_terceros: Decimal
    ingresos_internos: Decimal
    total_gastos_viaje: Decimal
    utilidad: Decimal
    saldo_cartera: Decimal
    # La plata del viaje, en efectivo: lo cobrado de verdad y de quién salió cada
    # gasto (o a quién se le quedó debiendo). Los SEIS pedazos:
    #   total_gastos_viaje = pago_conductor + gastos_pagados_caja + puesto_por_conductor
    #                        + puesto_por_quesera + puesto_por_proveedor + viaticos_gastados
    #   caja_del_viaje = total_cobrado - pago_conductor_de_caja - gastos_pagados_caja
    #                    - viaticos_entregados + viaticos_devueltos
    # El pago del conductor se le queda debiendo (no sale de la caja al salir el viaje):
    # lo dice su vehículo desde una fecha. Entonces pago_conductor_de_caja es 0.
    pago_conductor_se_debe: bool = False
    pago_conductor_de_caja: Decimal = Decimal("0.00")
    total_cobrado: Decimal
    gastos_pagados_caja: Decimal
    puesto_por_conductor: Decimal
    puesto_por_quesera: Decimal
    # Gastos del viaje que quedaron fiados (nadie los ha pagado; la turbo los debe)
    puesto_por_proveedor: Decimal
    caja_del_viaje: Decimal
    # Los viáticos del viaje (ver «Viáticos del viaje»):
    #   viaticos_saldo = viaticos_entregados - viaticos_gastados - viaticos_devueltos
    #                  = viaticos_por_devolver - viaticos_puesto_de_mas
    viaticos_entregados: Decimal  # lo que la caja le entregó al conductor
    viaticos_gastados: Decimal  # gastos del viaje pagados con esa plata
    viaticos_devueltos: Decimal  # lo que el conductor devolvió a la caja
    # Lo que pasó de un viaje a otro sin volver a la caja: ya va DENTRO de los de arriba
    viaticos_recibidos: Decimal = Decimal("0.00")  # parte de entregados
    viaticos_pasados: Decimal = Decimal("0.00")  # parte de devueltos
    viaticos_saldo: Decimal
    viaticos_por_devolver: Decimal  # lo que tiene sin gastar (si el saldo es > 0)
    viaticos_puesto_de_mas: Decimal  # lo que puso de su bolsillo (si el saldo es < 0)


# --------------------------------------------------------- gastos del vehículo
class ViajeGastoCreate(BaseSchema):
    """Atajo desde el detalle del viaje: el viaje y el vehículo los fija la ruta."""

    fecha: date
    categoria: CategoriaGastoVehiculo
    concepto: str | None = Field(default=None, max_length=200)
    valor: PlataPositiva
    odometro: Decimal | None = Field(default=None, ge=0)
    pagado_por: Pagador = "caja"
    # Solo si pagó el chofer o quedó fiado. Del chofer: en un gasto de viaje, sin
    # nombre se toma el conductor del viaje; en uno general (o sin conductor en el
    # viaje) el nombre es obligatorio. Fiado ('proveedor'): siempre obligatorio, es a
    # quién se le quedó debiendo (nunca se toma el conductor del viaje).
    pagado_por_nombre: str | None = Field(default=None, max_length=150)


class VehiculoGastoCreate(ViajeGastoCreate):
    vehiculo_id: uuid.UUID
    viaje_id: uuid.UUID | None = None  # nulo = gasto general del vehículo


class VehiculoGastoUpdate(BaseSchema):
    vehiculo_id: uuid.UUID | None = None
    viaje_id: uuid.UUID | None = None
    fecha: date | None = None
    categoria: CategoriaGastoVehiculo | None = None
    concepto: str | None = Field(default=None, max_length=200)
    valor: PlataPositiva | None = None
    odometro: Decimal | None = Field(default=None, ge=0)
    pagado_por: Pagador | None = None
    pagado_por_nombre: str | None = Field(default=None, max_length=150)


class VehiculoGastoRead(TenantRead):
    vehiculo_id: uuid.UUID
    viaje_id: uuid.UUID | None
    fecha: date
    categoria: str
    concepto: str | None
    valor: Decimal
    odometro: Decimal | None
    adjunto_url: str | None
    pagado_por: str
    pagado_por_nombre: str | None
    # De dónde salió: 'lactis' (a mano) o 'telegram' (lo anotó el bot con lo que mandó el
    # conductor). Con defaults para que un objeto armado a mano sin estos campos se lea igual.
    origen: str = "lactis"
    telegram_mensaje_id: uuid.UUID | None = None
    reportado_por: str | None = None  # el conductor que lo mandó por Telegram
    mensaje_original: str | None = None  # lo que mandó, tal cual («(nota de voz) …»)
    categoria_leida: str | None = None  # lo que leyó la IA: comida, combustible, peaje…


class ViajeDetalleRead(ViajeRead):
    """El detalle del viaje ES el reporte de rentabilidad: servicios, gastos y
    los totales de arriba en una sola respuesta."""

    servicios: list[ViajeServicioRead] = []
    # Se lee de `gastos_vigentes` (propiedad del modelo): los gastos eliminados
    # con soft delete siguen colgados de la relación y no deben salir aquí.
    gastos: list[VehiculoGastoRead] = Field(default=[], validation_alias="gastos_vigentes")


# ------------------------------------------------------------- mantenimientos
class MantenimientoCreate(BaseSchema):
    vehiculo_id: uuid.UUID
    fecha: date
    tipo: TipoMantenimiento = "preventivo"
    descripcion: str = Field(min_length=2, max_length=200)
    taller: str | None = Field(default=None, max_length=150)
    odometro: Decimal | None = Field(default=None, ge=0)
    valor: PlataNoNegativa = Decimal("0")
    proximo_odometro: Decimal | None = Field(default=None, ge=0)
    proxima_fecha: date | None = None
    pagado_por: Pagador = "caja"
    # Obligatorio si pagó el chofer o quedó fiado ('proveedor'): a quién se le debe
    pagado_por_nombre: str | None = Field(default=None, max_length=150)


class MantenimientoUpdate(BaseSchema):
    vehiculo_id: uuid.UUID | None = None
    fecha: date | None = None
    tipo: TipoMantenimiento | None = None
    descripcion: str | None = Field(default=None, min_length=2, max_length=200)
    taller: str | None = Field(default=None, max_length=150)
    odometro: Decimal | None = Field(default=None, ge=0)
    valor: PlataNoNegativa | None = None
    proximo_odometro: Decimal | None = Field(default=None, ge=0)
    proxima_fecha: date | None = None
    pagado_por: Pagador | None = None
    pagado_por_nombre: str | None = Field(default=None, max_length=150)


class MantenimientoRead(TenantRead):
    vehiculo_id: uuid.UUID
    fecha: date
    tipo: str
    descripcion: str
    taller: str | None
    odometro: Decimal | None
    valor: Decimal
    proximo_odometro: Decimal | None
    proxima_fecha: date | None
    adjunto_url: str | None
    pagado_por: str
    pagado_por_nombre: str | None
    # Solo lo llena el listado: True si su «próximo» ya lo reemplazó otro más reciente del
    # mismo vehículo y tipo (las alertas ya no lo vigilan)
    reemplazado: bool = False


# ------------------------------------------------------------------ documentos
class DocumentoCreate(BaseSchema):
    """Renovar un documento es CREAR un registro nuevo: el histórico se conserva
    y las alertas solo miran el de vencimiento más reciente por (vehículo, tipo)."""

    vehiculo_id: uuid.UUID
    tipo: TipoDocumento
    descripcion: str | None = Field(default=None, max_length=200)
    numero: str | None = Field(default=None, max_length=50)
    fecha_expedicion: date | None = None
    fecha_vencimiento: date
    valor: PlataNoNegativa = Decimal("0")
    pagado_por: Pagador = "caja"
    # Obligatorio si pagó el chofer o quedó fiado ('proveedor'): a quién se le debe
    pagado_por_nombre: str | None = Field(default=None, max_length=150)


class DocumentoUpdate(BaseSchema):
    vehiculo_id: uuid.UUID | None = None
    tipo: TipoDocumento | None = None
    descripcion: str | None = Field(default=None, max_length=200)
    numero: str | None = Field(default=None, max_length=50)
    fecha_expedicion: date | None = None
    fecha_vencimiento: date | None = None
    valor: PlataNoNegativa | None = None
    pagado_por: Pagador | None = None
    pagado_por_nombre: str | None = Field(default=None, max_length=150)


class DocumentoRead(TenantRead):
    vehiculo_id: uuid.UUID
    tipo: str
    descripcion: str | None
    numero: str | None
    fecha_expedicion: date | None
    fecha_vencimiento: date
    valor: Decimal
    adjunto_url: str | None
    pagado_por: str
    pagado_por_nombre: str | None


# -------------------------------------------------------------------- cartera
class CarteraFleteCliente(BaseSchema):
    """Una fila de la cartera de fletes: cliente del directorio (cliente_id) u
    ocasional agrupado por nombre normalizado."""

    cliente_id: uuid.UUID | None
    cliente_nombre: str
    servicios_pendientes: int
    total_facturado: Decimal
    total_abonado: Decimal
    saldo: Decimal


class ServicioCarteraRead(BaseSchema):
    """Un servicio con saldo dentro del detalle de cartera, con lo mínimo del
    viaje para poder ir a él desde la pantalla."""

    id: uuid.UUID
    viaje_id: uuid.UUID
    viaje_numero: int
    viaje_fecha: date
    sentido: str
    tipo_cobro: str
    descripcion: str
    kilos: Decimal | None
    tarifa_kilo: Decimal | None
    valor_total: Decimal
    abonado: Decimal
    saldo: Decimal
    estado: str
    abonos: list[AbonoFleteRead] = []
    lineas: list[LineaServicioRead] = []


class CarteraFleteDetalle(BaseSchema):
    cliente_id: uuid.UUID | None
    cliente_nombre: str
    servicios: list[ServicioCarteraRead] = []
    total_facturado: Decimal
    total_abonado: Decimal
    saldo: Decimal


# -------------------------------------------------------------------- resumen
class SerieMensualTransporte(BaseSchema):
    mes: str  # "2026-07"
    ingresos: Decimal
    gastos: Decimal
    utilidad: Decimal


class ResumenTransporte(BaseSchema):
    desde: date
    hasta: date
    vehiculo_id: uuid.UUID | None
    viajes_realizados: int
    kilos_transportados: Decimal  # terceros + queso propio
    kilometros: Decimal  # solo viajes con ambos odómetros
    ingresos_terceros: Decimal
    ingresos_internos: Decimal
    # Parte de `ingresos_terceros` que viene de servicios con al menos un producto que NO es
    # en kilos (cajas, bultos, unidades o valor fijo), o de un flete de los de antes a precio
    # fijo y sin kilos: su plata no tiene kilos que la expliquen.
    # Para que un indicador "por kilo" pueda excluirla. 0 si no hay servicios así.
    ingresos_sin_kilos: Decimal
    total_ingresos: Decimal
    total_pago_conductores: Decimal
    gastos_por_categoria: dict[str, Decimal] = {}
    total_gastos: Decimal  # suma de las categorías (sin documentos: bucket aparte)
    total_mantenimientos: Decimal
    total_documentos: Decimal  # por fecha de expedición
    # Operativa = ingresos - gastos - conductores; neta además resta
    # mantenimientos y documentos del período
    utilidad_operativa: Decimal
    utilidad_neta: Decimal
    # Cartera HISTÓRICA (lo que se debe hoy), como las tarjetas de reventa
    por_cobrar: Decimal
    serie_mensual: list[SerieMensualTransporte] = []


# -------------------------------------------------------------------- alertas
class AlertaDocumento(BaseSchema):
    documento_id: uuid.UUID
    vehiculo_id: uuid.UUID
    vehiculo_placa: str
    vehiculo_nombre: str | None
    tipo: str
    descripcion: str | None
    numero: str | None
    fecha_vencimiento: date
    dias_restantes: int  # negativo = ya vencido
    estado: str  # 'vencido' | 'por_vencer'


class AlertaMantenimiento(BaseSchema):
    mantenimiento_id: uuid.UUID
    vehiculo_id: uuid.UUID
    vehiculo_placa: str
    vehiculo_nombre: str | None
    tipo: str
    descripcion: str
    fecha: date  # cuándo se hizo el último
    proxima_fecha: date | None
    proximo_odometro: Decimal | None
    dias_restantes: int | None  # negativo = ya se pasó la fecha
    km_restantes: Decimal | None  # negativo = ya se pasó el odómetro
    estado: str  # 'vencido' | 'por_vencer'


class AlertaCuota(BaseSchema):
    """La cuota mensual de un vehículo que está por vencer o se quedó sin pagar."""

    vehiculo_id: uuid.UUID
    vehiculo_placa: str
    vehiculo_nombre: str | None
    # La más vieja de las que faltan: la que hay que pagar primero
    fecha_vencimiento: date
    dias_restantes: int  # negativo = ya se pasó
    # Cuántas cuotas faltan por pagar, contando la que está por vencer
    cuotas_sin_pagar: int
    valor_cuota: Decimal | None
    estado: str  # 'vencido' | 'por_vencer'


class AlertasTransporte(BaseSchema):
    documentos: list[AlertaDocumento] = []
    mantenimientos: list[AlertaMantenimiento] = []
    cuotas: list[AlertaCuota] = []
