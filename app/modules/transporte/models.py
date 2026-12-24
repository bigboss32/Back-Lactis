"""Transporte de carga ("la turbo"): el negocio paralelo del camión de la quesera.

Se transporta queso propio (ingreso "interno" valorado a tarifa por kilo, para
medir la rentabilidad real del viaje) y carga de terceros (por kilo o a precio
fijo) con cartera y abonos por servicio. Los egresos del vehículo van aparte de
la tabla `gastos` del ERP: gastos por viaje o generales, mantenimientos y
documentos legales (SOAT, tecnomecánica...) con fecha de vencimiento.

Este libro es INDEPENDIENTE del contable de la quesera, como el precedente del
módulo `reventa`: contabilidad/estado de resultados no leen estas tablas.
"""
import uuid
from datetime import date
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    ForeignKey,
    Integer,
    Numeric,
    String,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.common.models import AuditMixin, TenantMixin
from app.core.database import Base

CERO = Decimal("0")
# La plata nueva (los viáticos) sale SIEMPRE con sus dos decimales: una suma vacía es
# "0.00" en el JSON, nunca "0" ni "-0".
CERO_PLATA = Decimal("0.00")

# Ciclo de vida del viaje (columna estado del AuditMixin)
ESTADO_VIAJE_EN_CURSO = "en_curso"
ESTADO_VIAJE_FINALIZADO = "finalizado"
ESTADO_VIAJE_ANULADO = "anulado"

# Estado de pago del servicio de flete (columna estado del AuditMixin).
# "interno" es el queso propio: no genera cartera ni recibe abonos.
ESTADO_SERVICIO_PENDIENTE = "pendiente"
ESTADO_SERVICIO_PARCIAL = "parcial"
ESTADO_SERVICIO_PAGADA = "pagada"
ESTADO_SERVICIO_ANULADA = "anulada"
ESTADO_SERVICIO_INTERNO = "interno"

SENTIDO_IDA = "ida"
SENTIDO_REGRESO = "regreso"

COBRO_POR_KILO = "por_kilo"
COBRO_PRECIO_FIJO = "precio_fijo"

# Unidades de un producto (línea) del flete. 'fijo' es un valor acordado que no
# se mide en nada: la cantidad es 1 y el precio es el valor.
UNIDAD_KG = "kg"
UNIDAD_CAJA = "caja"
UNIDAD_BULTO = "bulto"
UNIDAD_UNIDAD = "unidad"
UNIDAD_FIJO = "fijo"
UNIDADES_LINEA = (UNIDAD_KG, UNIDAD_CAJA, UNIDAD_BULTO, UNIDAD_UNIDAD, UNIDAD_FIJO)

METODO_EFECTIVO = "efectivo"

# QUIÉN PUSO LA PLATA de un egreso del vehículo (gasto, mantenimiento, documento).
# "caja" es lo de siempre: salió del efectivo de la turbo. Los otros no salieron de
# la caja: el chofer que pagó de su bolsillo, la quesera que pagó directo, o un
# proveedor (la bomba, el taller…) al que se le quedó DEBIENDO: el gasto fiado, que
# nadie ha pagado todavía. El egreso cuenta igual en la utilidad (el gasto existe, lo
# haya pagado quien lo haya pagado, o aunque no lo haya pagado nadie), pero NO sale
# de la caja de la turbo: la turbo queda DEBIÉNDOLE a quien lo puso o a quien le fió,
# hasta que le pague (`MOV_PAGO`).
PAGADOR_CAJA = "caja"
PAGADOR_CONDUCTOR = "conductor"
PAGADOR_QUESERA = "quesera"
# "proveedor" y no "fiado": es a quién se le debe, como los otros. Cabe en los 10
# caracteres de la columna, así que no hace falta tocar el esquema.
PAGADOR_PROVEEDOR = "proveedor"
PAGADORES = (PAGADOR_CAJA, PAGADOR_CONDUCTOR, PAGADOR_QUESERA, PAGADOR_PROVEEDOR)
# Los que necesitan un nombre para saber a quién se le debe (el chofer, el proveedor):
# no tienen directorio, así que se agrupan por el nombre escrito.
PAGADORES_CON_NOMBRE = (PAGADOR_CONDUCTOR, PAGADOR_PROVEEDOR)
# El gasto que se pagó con los VIÁTICOS que la caja le entregó al conductor del viaje
# (ver `ViajeViatico`). NO está en `PAGADORES`: nadie lo escoge en el formulario de un
# gasto, un mantenimiento o un documento; solo lo pone «Viáticos del viaje». Cabe en los
# 10 caracteres de la columna, así que `vehiculo_gastos` no cambia de forma. No sale de la
# caja ese día (ya salió con la entrega) y no le deja deuda a nadie por sí solo.
PAGADOR_VIATICOS = "viaticos"
CATEGORIA_VIATICOS = "viaticos"  # la misma de `CATEGORIAS_GASTO`

# La plata de viáticos entre la caja y el conductor de un viaje (`ViajeViatico.tipo`)
TIPO_VIATICO_ENTREGA = "entrega"  # la caja le entrega plata al conductor
TIPO_VIATICO_DEVOLUCION = "devolucion"  # el conductor devuelve lo que no gastó
TIPOS_VIATICO = (TIPO_VIATICO_ENTREGA, TIPO_VIATICO_DEVOLUCION)

# Movimientos de la cuenta de la turbo (plata que entra o sale de su caja sin ser
# un flete ni un gasto): ver `MovimientoTurbo`.
MOV_PRESTAMO = "prestamo"  # entra a la caja; la turbo queda debiendo
MOV_PAGO = "pago"  # sale de la caja; baja lo que la turbo debe
MOV_APORTE = "aporte"  # entra a la caja; NO se devuelve (no es deuda)
MOV_RETIRO = "retiro"  # sale de la caja; utilidades que se lleva la quesera
# Al revés: la turbo le PRESTA a alguien (sale de la caja) y esa persona le queda
# debiendo; con un chofer, se le descuenta de lo que la turbo le debe a él (su pago, lo
# que puso de su bolsillo). Cuando devuelve la plata, vuelve a entrar.
MOV_PRESTAMO_DADO = "prestamo_dado"  # sale de la caja; esa persona le debe a la turbo
MOV_DEVOLUCION = "devolucion"  # entra a la caja; baja lo que esa persona le debe
TIPOS_MOVIMIENTO = (
    MOV_PRESTAMO, MOV_PAGO, MOV_APORTE, MOV_RETIRO, MOV_PRESTAMO_DADO, MOV_DEVOLUCION,
)
# Los que mueven una deuda llevan contraparte; aporte y retiro son siempre de la quesera.
TIPOS_CON_DEUDA = (MOV_PRESTAMO, MOV_PAGO, MOV_PRESTAMO_DADO, MOV_DEVOLUCION)
# AJUSTES PARA CUADRAR CON EL BANCO: cuando lo que hay de verdad en el banco no es lo que
# dice la caja de Lactis (p. ej. al recibir la turbo con datos de otra persona), la
# diferencia se anota aparte para que la caja quede en lo real. SOLO mueven la caja: no
# son de nadie (no tocan ninguna deuda) y no son un ingreso ni un gasto (no tocan la
# utilidad de los viajes). No se registran por el POST de movimientos de siempre, sino
# con "Cuadrar con el banco" (`MovimientoTurboService.cuadrar`), que calcula la diferencia.
MOV_AJUSTE_ENTRA = "ajuste_entra"  # en el banco había MÁS de lo que decía Lactis: entra
MOV_AJUSTE_SALE = "ajuste_sale"  # en el banco había MENOS: sale de la caja
TIPOS_AJUSTE = (MOV_AJUSTE_ENTRA, MOV_AJUSTE_SALE)
# Lo que se manda en el filtro "Qué fue" para traer los dos ajustes juntos
TIPO_FILTRO_AJUSTES = "ajuste"
# Cómo se anota el "método" de un ajuste: no es efectivo ni transferencia, es un cuadre
METODO_AJUSTE = "ajuste"

CONTRAPARTE_QUESERA = "quesera"
CONTRAPARTE_CONDUCTOR = "conductor"
# El administrador del negocio, cuando presta de su bolsillo: una sola cuenta, sin nombre (como la
# quesera). Se guarda "admin" y no "administrador" porque la columna es de 10 caracteres y la
# migración que la creó ya está aplicada en producción: no hace falta tocar el esquema.
CONTRAPARTE_ADMIN = "admin"
# El proveedor al que se le quedó debiendo un egreso (lo fiado): una deuda por nombre, como
# el chofer. A él solo se le PAGA: no le presta plata a la turbo ni le aporta ni le retira.
CONTRAPARTE_PROVEEDOR = "proveedor"
# Cualquier otra persona, por su nombre (sin directorio, como el chofer): a quien la
# turbo le presta plata, o quien le presta a ella.
CONTRAPARTE_PERSONA = "persona"
CONTRAPARTES = (
    CONTRAPARTE_QUESERA, CONTRAPARTE_CONDUCTOR, CONTRAPARTE_ADMIN, CONTRAPARTE_PROVEEDOR,
    CONTRAPARTE_PERSONA,
)
# Las que son una deuda por nombre (sin directorio): cada chofer, cada proveedor y cada
# otra persona
CONTRAPARTES_CON_NOMBRE = (CONTRAPARTE_CONDUCTOR, CONTRAPARTE_PROVEEDOR, CONTRAPARTE_PERSONA)
# La de un ajuste para cuadrar con el banco: no es de nadie. NO está en `CONTRAPARTES`
# (nadie la escoge al registrar un movimiento) y ninguna deuda se arma con ella.
CONTRAPARTE_NINGUNA = "ninguna"
# SOLO DE LECTURA: la fila de «Lo que debe la turbo» con lo que el conductor de UN viaje
# puso de su bolsillo en viáticos (gastó más de lo que se le entregó). Es una fila por
# VIAJE, no por nombre: no se mezcla con lo que se le debe al chofer por otras cosas, y
# se paga entregándole esa plata en «Viáticos del viaje» (una entrega más), nunca con un
# pago suelto. NO está en `CONTRAPARTES` ni en el Literal de los movimientos: nadie la
# escoge, y ningún movimiento la toca.
CONTRAPARTE_VIATICOS = "viaticos"
# A quién le debe la turbo un egreso que NO pagó la caja, según quién lo puso
CONTRAPARTE_DEL_PAGADOR = {
    PAGADOR_CONDUCTOR: CONTRAPARTE_CONDUCTOR,
    PAGADOR_QUESERA: CONTRAPARTE_QUESERA,
    PAGADOR_PROVEEDOR: CONTRAPARTE_PROVEEDOR,
}

# Categorías de gasto del vehículo. NO incluyen los documentos legales a
# propósito: el SOAT y compañía tienen tabla propia y suman en el resumen como
# bucket aparte (`total_documentos`), así no se cuentan dos veces.
CATEGORIAS_GASTO = (
    "combustible",
    "peajes",
    "viaticos",
    "cargue_descargue",
    "lavada",
    "parqueadero",
    "multa",
    "cuota_turbo",
    "otros",
)
# LA CUOTA MENSUAL DE LA TURBO (la del crédito con que se compró): un gasto GENERAL del
# vehículo, nunca de un viaje. Suma en la utilidad del mes y baja la caja como cualquier
# gasto; el vehículo dice desde cuándo y por cuánto se paga (`Vehiculo.cuota_desde`) y las
# alertas avisan cuando un mes se queda sin pagar.
CATEGORIA_CUOTA = "cuota_turbo"
# Días antes del vencimiento en que la cuota del mes empieza a sonar en la campana
DIAS_AVISO_CUOTA = 5

TIPOS_DOCUMENTO = ("soat", "tecnomecanica", "seguro", "impuesto", "otro")

# De dónde salió un gasto del vehículo: anotado a mano en Lactis o por el bot de
# Telegram con lo que mandó el conductor. Todo lo de antes del bot es 'lactis'.
ORIGEN_GASTO_LACTIS = "lactis"
ORIGEN_GASTO_TELEGRAM = "telegram"
ORIGENES_GASTO = (ORIGEN_GASTO_LACTIS, ORIGEN_GASTO_TELEGRAM)

MANTENIMIENTO_PREVENTIVO = "preventivo"
MANTENIMIENTO_CORRECTIVO = "correctivo"


class PagadoPorMixin:
    """Quién puso la plata de un egreso. Lo llevan los tres egresos del vehículo
    (gasto, mantenimiento y documento): el default 'caja' deja TODO lo que ya
    existía exactamente como estaba (salió de la caja de la turbo)."""

    pagado_por: Mapped[str] = mapped_column(
        String(10), default=PAGADOR_CAJA, server_default=PAGADOR_CAJA, nullable=False
    )
    # Solo cuando pagó el chofer o quedó fiado ('proveedor'): a quién se le debe. Es
    # texto (ni los choferes ni los proveedores tienen directorio) y se agrupa sin
    # mayúsculas ni espacios de sobra.
    pagado_por_nombre: Mapped[str | None] = mapped_column(String(150))


class Vehiculo(TenantMixin, AuditMixin, Base):
    __tablename__ = "vehiculos"
    __table_args__ = (UniqueConstraint("empresa_id", "placa", name="uq_vehiculo_placa"),)

    placa: Mapped[str] = mapped_column(String(10), nullable=False)
    # Alias con el que lo llaman en la quesera ("La Turbo")
    nombre: Mapped[str | None] = mapped_column(String(80))
    marca: Mapped[str | None] = mapped_column(String(80))
    linea: Mapped[str | None] = mapped_column(String(80))
    anio: Mapped[int | None] = mapped_column(Integer)
    capacidad_kg: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    # Tarifa base que se cobra por kilo transportado; editable en cada servicio
    tarifa_kilo: Mapped[Decimal] = mapped_column(Numeric(12, 2), default=CERO)
    # Solo SUBE: al finalizar un viaje o registrar mantenimiento/gasto con
    # odómetro mayor. La corrección manual va por el PUT del vehículo.
    odometro_actual: Mapped[Decimal] = mapped_column(Numeric(12, 2), default=CERO)
    observaciones: Mapped[str | None] = mapped_column(String(500))
    # Desde esta fecha (de salida del viaje) el pago del conductor NO sale de la caja el
    # día de salida: se le queda debiendo (sale en «Lo que debe la turbo», a su nombre) y
    # baja la caja cuando se le paga, p. ej. todo el mes de una vez. Null: como siempre,
    # sale de la caja el día de salida. La utilidad del viaje es la misma en los dos casos.
    pago_conductor_se_debe_desde: Mapped[date | None] = mapped_column(Date)
    # LA CUOTA MENSUAL (ver `CATEGORIA_CUOTA`). `cuota_desde` es el vencimiento de la
    # primera cuota que vigila Lactis: su DÍA es el del vencimiento de cada mes (el 31 cae
    # el último día de los meses cortos). Null: no hay cuota y nada avisa. `cuota_valor`
    # es lo que se paga cada mes; solo propone la cifra al pagar (puede cambiar).
    cuota_desde: Mapped[date | None] = mapped_column(Date)
    cuota_valor: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))

    def pago_conductor_se_debe(self, fecha_salida: date | None) -> bool:
        desde = self.pago_conductor_se_debe_desde
        return desde is not None and fecha_salida is not None and fecha_salida >= desde


class Viaje(TenantMixin, AuditMixin, Base):
    __tablename__ = "viajes"
    __table_args__ = (UniqueConstraint("empresa_id", "numero", name="uq_viaje_numero"),)

    numero: Mapped[int] = mapped_column(Integer, nullable=False)  # consecutivo por empresa
    vehiculo_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("vehiculos.id"), index=True)
    fecha_salida: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    fecha_regreso: Mapped[date | None] = mapped_column(Date)
    origen: Mapped[str] = mapped_column(String(120), nullable=False)
    destino: Mapped[str] = mapped_column(String(120), nullable=False)
    # El conductor se paga por viaje (monto digitado); cuenta como gasto del viaje
    conductor_nombre: Mapped[str | None] = mapped_column(String(150))
    pago_conductor: Mapped[Decimal] = mapped_column(Numeric(14, 2), default=CERO)
    odometro_salida: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    odometro_regreso: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    observaciones: Mapped[str | None] = mapped_column(String(500))

    vehiculo: Mapped[Vehiculo] = relationship(lazy="joined")
    servicios: Mapped[list["ViajeServicio"]] = relationship(
        back_populates="viaje", lazy="selectin", cascade="all, delete-orphan",
        order_by="ViajeServicio.created_at",
    )
    gastos: Mapped[list["VehiculoGasto"]] = relationship(
        back_populates="viaje", lazy="selectin", order_by="VehiculoGasto.fecha",
    )
    # Entregas y devoluciones de viáticos. selectin, como `gastos`: el listado de viajes
    # calcula los viáticos de cada fila sin una consulta por viaje.
    viaticos: Mapped[list["ViajeViatico"]] = relationship(
        back_populates="viaje", lazy="selectin", order_by="ViajeViatico.fecha",
    )

    # ------------------------------------------------- totales SIEMPRE calculados
    # No se desnormalizan a propósito: solo valor_total/abonado del servicio se
    # persisten (patrón de los abonos existentes) y el resto sale de sumar.
    @property
    def servicios_vigentes(self) -> list["ViajeServicio"]:
        return [s for s in self.servicios if s.deleted_at is None]

    @property
    def gastos_vigentes(self) -> list["VehiculoGasto"]:
        return [g for g in self.gastos if g.deleted_at is None]

    @property
    def ingresos_internos(self) -> Decimal:
        """Queso propio valorado a tarifa: mide rentabilidad, no genera cartera."""
        return sum(
            (s.valor_total for s in self.servicios_vigentes
             if s.estado == ESTADO_SERVICIO_INTERNO),
            CERO,
        )

    @property
    def total_ingresos(self) -> Decimal:
        """Terceros + interno; los servicios anulados no cuentan."""
        return sum(
            (s.valor_total for s in self.servicios_vigentes
             if s.estado != ESTADO_SERVICIO_ANULADA),
            CERO,
        )

    @property
    def ingresos_terceros(self) -> Decimal:
        return self.total_ingresos - self.ingresos_internos

    @property
    def total_gastos_viaje(self) -> Decimal:
        """Gastos registrados al viaje MÁS el pago del conductor, los haya pagado quien
        los haya pagado (también los fiados, que todavía no pagó nadie)."""
        return sum((g.valor for g in self.gastos_vigentes), CERO) + (
            self.pago_conductor or CERO
        )

    @property
    def utilidad(self) -> Decimal:
        return self.total_ingresos - self.total_gastos_viaje

    @property
    def saldo_cartera(self) -> Decimal:
        """Lo que los terceros todavía deben de este viaje."""
        return sum(
            (s.saldo for s in self.servicios_vigentes
             if s.estado in (ESTADO_SERVICIO_PENDIENTE, ESTADO_SERVICIO_PARCIAL)),
            CERO,
        )

    # ------------------------------------------- la plata del viaje (caja vs. utilidad)
    # La utilidad dice si el viaje fue buen negocio; esto dice qué pasó con el
    # EFECTIVO: cuánto se cobró de verdad y de quién salió cada gasto (o a quién se le
    # quedó debiendo). Los SEIS pedazos suman el total de gastos del viaje:
    #   total_gastos_viaje = pago_conductor + gastos_pagados_caja
    #                        + puesto_por_conductor + puesto_por_quesera
    #                        + puesto_por_proveedor + viaticos_gastados
    @property
    def total_cobrado(self) -> Decimal:
        """Plata que ya entró por los fletes de terceros (el queso propio no
        entra: es un valor de referencia)."""
        return sum(
            (s.abonado for s in self.servicios_vigentes
             if s.estado not in (ESTADO_SERVICIO_ANULADA, ESTADO_SERVICIO_INTERNO)),
            CERO,
        )

    def _gastos_pagados_por(self, pagador: str) -> Decimal:
        return sum((g.valor for g in self.gastos_vigentes if g.pagado_por == pagador), CERO)

    @property
    def gastos_pagados_caja(self) -> Decimal:
        return self._gastos_pagados_por(PAGADOR_CAJA)

    @property
    def puesto_por_conductor(self) -> Decimal:
        """Gastos del viaje que el chofer pagó de su bolsillo: la turbo se los debe."""
        return self._gastos_pagados_por(PAGADOR_CONDUCTOR)

    @property
    def puesto_por_quesera(self) -> Decimal:
        return self._gastos_pagados_por(PAGADOR_QUESERA)

    @property
    def puesto_por_proveedor(self) -> Decimal:
        """Gastos del viaje que se quedaron debiendo (fiados en la bomba, el taller…):
        nadie los ha pagado todavía y la turbo se los debe a ese proveedor."""
        return self._gastos_pagados_por(PAGADOR_PROVEEDOR)

    @property
    def pago_conductor_se_debe(self) -> bool:
        """El pago de este conductor no salió de la caja al salir el viaje: se le queda
        debiendo (su vehículo lo dice desde una fecha, ver
        `Vehiculo.pago_conductor_se_debe_desde`) hasta que se le pague."""
        return self.vehiculo is not None and self.vehiculo.pago_conductor_se_debe(
            self.fecha_salida
        )

    @property
    def pago_conductor_de_caja(self) -> Decimal:
        """Lo que del pago del conductor salió de la caja el día de salida: todo, o nada
        si se le queda debiendo."""
        if self.pago_conductor_se_debe:
            return CERO
        return self.pago_conductor or CERO

    @property
    def caja_del_viaje(self) -> Decimal:
        """Lo que el viaje le dejó (o le quitó) a la caja: lo cobrado menos lo que
        salió de la caja (gastos pagados con ella, el pago del conductor si no se le
        quedó debiendo, y los viáticos que se le entregaron) más lo que el conductor
        devolvió de esos viáticos. Lo que puso otro, quedó fiado o se le debe al conductor
        no sale de aquí. Puede ser negativo aunque la utilidad sea buena: es el cobro que
        falta.
            caja_del_viaje = total_cobrado - gastos_pagados_caja - pago_conductor_de_caja
                             - viaticos_entregados + viaticos_devueltos"""
        return (
            self.total_cobrado - self.gastos_pagados_caja - self.pago_conductor_de_caja
            - self.viaticos_entregados + self.viaticos_devueltos
        )

    # ------------------------------------------------------ los viáticos del viaje
    # La caja le ENTREGA plata al conductor (sale de la caja ese día), él anota en qué la
    # gastó (gastos del viaje con pagado_por='viaticos') y DEVUELVE lo que sobró (vuelve a
    # entrar). Nada se guarda: todo sale de sumar lo vivo.
    #   viaticos_saldo = entregados - gastados - devueltos
    #                  = viaticos_por_devolver - viaticos_puesto_de_mas
    @property
    def viaticos_vigentes(self) -> list["ViajeViatico"]:
        return [m for m in self.viaticos if m.deleted_at is None]

    def _viaticos_de(self, tipo: str) -> Decimal:
        return sum((m.valor for m in self.viaticos_vigentes if m.tipo == tipo), CERO_PLATA)

    @property
    def viaticos_entregados(self) -> Decimal:
        """Lo que la caja le ha entregado al conductor para los viáticos de este viaje."""
        return self._viaticos_de(TIPO_VIATICO_ENTREGA)

    @property
    def viaticos_devueltos(self) -> Decimal:
        """Lo que el conductor devolvió a la caja de esos viáticos."""
        return self._viaticos_de(TIPO_VIATICO_DEVOLUCION)

    @property
    def viaticos_recibidos(self) -> Decimal:
        """La parte de `viaticos_entregados` que venía de lo que sobró de otro viaje."""
        return sum(
            (m.valor for m in self.viaticos_vigentes
             if m.traspaso_id is not None and m.tipo == TIPO_VIATICO_ENTREGA),
            CERO_PLATA,
        )

    @property
    def viaticos_pasados(self) -> Decimal:
        """La parte de `viaticos_devueltos` que no volvió a la caja: pasó a otro viaje."""
        return sum(
            (m.valor for m in self.viaticos_vigentes
             if m.traspaso_id is not None and m.tipo == TIPO_VIATICO_DEVOLUCION),
            CERO_PLATA,
        )

    @property
    def viaticos_gastados(self) -> Decimal:
        """Gastos del viaje pagados con los viáticos (en qué se gastaron)."""
        return sum(
            (g.valor for g in self.gastos_vigentes if g.pagado_por == PAGADOR_VIATICOS),
            CERO_PLATA,
        )

    @property
    def viaticos_saldo(self) -> Decimal:
        """> 0: el conductor tiene esa plata sin gastar (es de la turbo). < 0: puso de
        su bolsillo. 0: cuadrado."""
        return self.viaticos_entregados - self.viaticos_gastados - self.viaticos_devueltos

    @property
    def viaticos_por_devolver(self) -> Decimal:
        # Ni max() ni -saldo cuando es cero: Decimal("-0.00") sale "-0.00" en el JSON
        saldo = self.viaticos_saldo
        return saldo if saldo > CERO else CERO_PLATA

    @property
    def viaticos_puesto_de_mas(self) -> Decimal:
        """Lo que el conductor puso de su bolsillo porque gastó más de lo que se le
        entregó (más lo que devolvió): la turbo se lo debe hasta que se le entregue."""
        saldo = self.viaticos_saldo
        return -saldo if saldo < CERO else CERO_PLATA

    @property
    def tiene_viaticos(self) -> bool:
        """Tiene entregas, devoluciones o gastos de viáticos vivos."""
        return bool(self.viaticos_vigentes) or any(
            g.pagado_por == PAGADOR_VIATICOS for g in self.gastos_vigentes
        )

    # Para las listas: la placa y el alias sin otra vuelta a la base (lazy joined)
    @property
    def vehiculo_placa(self) -> str | None:
        return self.vehiculo.placa if self.vehiculo else None

    @property
    def vehiculo_nombre(self) -> str | None:
        return self.vehiculo.nombre if self.vehiculo else None


class ViajeServicio(TenantMixin, AuditMixin, Base):
    """Un flete dentro del viaje: carga de un tercero (por kilo o a precio fijo)
    o queso propio de la quesera (es_interno)."""

    __tablename__ = "viaje_servicios"

    viaje_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("viajes.id", ondelete="CASCADE"), index=True
    )
    sentido: Mapped[str] = mapped_column(
        String(10), default=SENTIDO_IDA, server_default=SENTIDO_IDA
    )
    tipo_cobro: Mapped[str] = mapped_column(
        String(15), default=COBRO_POR_KILO, server_default=COBRO_POR_KILO
    )
    es_interno: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    # Cliente híbrido: FK al directorio o texto libre para ocasionales de
    # contado. El CRÉDITO exige cliente del directorio (lo valida el servicio).
    cliente_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("clientes.id"), index=True)
    cliente_nombre: Mapped[str | None] = mapped_column(String(150))
    descripcion: Mapped[str] = mapped_column(String(200), nullable=False)
    # Con varios productos (`lineas`), `kilos` es SOLO la suma de las líneas en 'kg' (nulo si
    # no hay ninguna): las cajas, bultos y unidades valen plata pero no son kilos. Es lo que
    # suman los kilos del resumen y del análisis.
    kilos: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    # Con varios productos solo hay tarifa cuando la ÚNICA línea es en kilos
    tarifa_kilo: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    valor_total: Mapped[Decimal] = mapped_column(Numeric(14, 2), default=CERO)
    abonado: Mapped[Decimal] = mapped_column(Numeric(14, 2), default=CERO)
    observaciones: Mapped[str | None] = mapped_column(String(500))

    viaje: Mapped[Viaje] = relationship(back_populates="servicios")
    abonos: Mapped[list["AbonoFlete"]] = relationship(
        back_populates="servicio", lazy="selectin", cascade="all, delete-orphan",
        order_by="AbonoFlete.fecha",
    )
    # Los productos del flete ("200 cajas de tomate + 30 kg de queso"). Un servicio
    # sin líneas (todos los de antes) se comporta exactamente como siempre; con
    # líneas, kilos/tarifa/valor_total/tipo_cobro/descripcion los DERIVA el servicio.
    lineas: Mapped[list["ViajeServicioLinea"]] = relationship(
        back_populates="servicio", lazy="selectin", cascade="all, delete-orphan",
        order_by="ViajeServicioLinea.orden",
    )

    @property
    def saldo(self) -> Decimal:
        # El interno no genera cartera y el anulado ya no se cobra
        if self.es_interno or self.estado == ESTADO_SERVICIO_ANULADA:
            return CERO
        return self.valor_total - self.abonado


class ViajeServicioLinea(AuditMixin, Base):
    """Un producto de un servicio de flete: cantidad en una unidad, a un precio por
    unidad. `valor` = cantidad × precio_unitario redondeado a centavos, y el valor
    total del servicio es la suma exacta de los `valor` de sus líneas. Sin
    empresa_id, como `AbonoFlete`: el tenant viene del servicio padre."""

    __tablename__ = "viaje_servicio_lineas"

    servicio_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("viaje_servicios.id", ondelete="CASCADE"), index=True
    )
    orden: Mapped[int] = mapped_column(Integer, nullable=False)
    descripcion: Mapped[str] = mapped_column(String(120), nullable=False)
    unidad: Mapped[str] = mapped_column(String(10), nullable=False)
    cantidad: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    precio_unitario: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    valor: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)

    servicio: Mapped[ViajeServicio] = relationship(back_populates="lineas")


class AbonoFlete(AuditMixin, Base):
    """Abono de un tercero a su servicio de flete (sin empresa_id, como
    abonos_compra_queso: el tenant viene del servicio padre)."""

    __tablename__ = "abonos_flete"

    servicio_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("viaje_servicios.id", ondelete="CASCADE"), index=True
    )
    fecha: Mapped[date] = mapped_column(Date, nullable=False)
    valor: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    metodo: Mapped[str] = mapped_column(String(30), default=METODO_EFECTIVO)
    referencia: Mapped[str | None] = mapped_column(String(100))
    observaciones: Mapped[str | None] = mapped_column(String(300))

    servicio: Mapped[ViajeServicio] = relationship(back_populates="abonos")


class VehiculoGasto(TenantMixin, AuditMixin, PagadoPorMixin, Base):
    """Gasto del vehículo: de un viaje (viaje_id) o general (viaje_id nulo).

    Los campos de origen (`origen`, `telegram_mensaje_id`, `reportado_por`,
    `mensaje_original`, `categoria_leida`) son copias inmutables del momento en que el
    bot lo anotó: así la pantalla dice quién lo mandó y con qué palabras sin consultar
    otra tabla, y la auditoría «crear» ya los trae."""

    __tablename__ = "vehiculo_gastos"
    __table_args__ = (
        CheckConstraint("origen IN ('lactis','telegram')", name="ck_vehiculo_gastos_origen"),
    )

    vehiculo_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("vehiculos.id"), index=True)
    viaje_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("viajes.id"), index=True)
    fecha: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    categoria: Mapped[str] = mapped_column(String(30), nullable=False, index=True)
    concepto: Mapped[str | None] = mapped_column(String(200))
    valor: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    odometro: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    adjunto_url: Mapped[str | None] = mapped_column(String(300))
    # 'lactis' por defecto: los gastos de antes del bot quedan así por el server_default
    origen: Mapped[str] = mapped_column(
        String(10), default=ORIGEN_GASTO_LACTIS, server_default=ORIGEN_GASTO_LACTIS,
        nullable=False,
    )
    # El mensaje que lo trajo. Todos los gastos de un mismo mensaje se deshacen juntos.
    telegram_mensaje_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("telegram_mensajes.id"), index=True
    )
    reportado_por: Mapped[str | None] = mapped_column(String(150))  # el conductor del vínculo
    mensaje_original: Mapped[str | None] = mapped_column(String(1000))  # lo que mandó
    # Lo que leyó la IA (comida, combustible, peaje…; ver telegram.models.CATEGORIAS_LEIDAS).
    # Todo gasto del bot va por viáticos con categoria='viaticos': esta columna es la que
    # conserva en qué se fue la plata para los análisis. Solo la llena el bot.
    categoria_leida: Mapped[str | None] = mapped_column(String(30))

    viaje: Mapped[Viaje | None] = relationship(back_populates="gastos")


class ViajeViatico(TenantMixin, AuditMixin, Base):
    """Plata de viáticos entre la caja de la turbo y el conductor de UN viaje: lo que se
    le ENTREGA (sale de la caja ese día) y lo que DEVUELVE (vuelve a entrar). En qué se
    gastó cada peso son filas de `vehiculo_gastos` con pagado_por='viaticos'. Lo que el
    conductor puso de más NO se guarda: se calcula (ver `lo_que_puso_de_mas`).

    No se edita: se borra y se vuelve a registrar (como un abono). Borrado lógico. Sin
    vehiculo_id propio: es el del viaje, y a un viaje con viáticos no se le cambia el
    vehículo. Las listas se ordenan por (fecha, created_at, id)."""

    __tablename__ = "viaje_viaticos"
    __table_args__ = (
        CheckConstraint("valor > 0", name="ck_viaje_viaticos_valor_positivo"),
        CheckConstraint("tipo IN ('entrega', 'devolucion')", name="ck_viaje_viaticos_tipo"),
    )

    viaje_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("viajes.id"), index=True)
    tipo: Mapped[str] = mapped_column(String(12), nullable=False)
    fecha: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    valor: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    concepto: Mapped[str | None] = mapped_column(String(200))  # «en efectivo», «por Nequi»…
    # Lo que sobró de un viaje y el conductor se llevó para otro: DOS filas con el mismo
    # `traspaso_id`, la misma fecha y el mismo valor (una devolución en el viaje de donde
    # sale y una entrega en el que la recibe). Esa plata nunca volvió a la caja: las dos se
    # registran y se borran juntas, y no salen en lo que entró ni salió de la caja. Null en
    # una entrega o devolución de verdad.
    traspaso_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, index=True)

    viaje: Mapped[Viaje] = relationship(back_populates="viaticos")


class VehiculoMantenimiento(TenantMixin, AuditMixin, PagadoPorMixin, Base):
    __tablename__ = "vehiculo_mantenimientos"

    vehiculo_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("vehiculos.id"), index=True)
    fecha: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    tipo: Mapped[str] = mapped_column(
        String(20), default=MANTENIMIENTO_PREVENTIVO, server_default=MANTENIMIENTO_PREVENTIVO
    )
    descripcion: Mapped[str] = mapped_column(String(200), nullable=False)
    taller: Mapped[str | None] = mapped_column(String(150))
    odometro: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    valor: Mapped[Decimal] = mapped_column(Numeric(14, 2), default=CERO)
    # Cuándo toca el próximo: por kilometraje, por fecha, o los dos
    proximo_odometro: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    proxima_fecha: Mapped[date | None] = mapped_column(Date)
    adjunto_url: Mapped[str | None] = mapped_column(String(300))

    vehiculo: Mapped[Vehiculo] = relationship(lazy="joined")


class VehiculoDocumento(TenantMixin, AuditMixin, PagadoPorMixin, Base):
    """Documento legal del vehículo. La renovación es un registro NUEVO (el
    histórico se conserva); las alertas solo evalúan el de vencimiento más
    reciente por (vehículo, tipo) para no alertar eternamente por vigencias
    viejas."""

    __tablename__ = "vehiculo_documentos"

    vehiculo_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("vehiculos.id"), index=True)
    tipo: Mapped[str] = mapped_column(String(20), nullable=False, index=True)
    descripcion: Mapped[str | None] = mapped_column(String(200))
    numero: Mapped[str | None] = mapped_column(String(50))
    fecha_expedicion: Mapped[date | None] = mapped_column(Date)
    fecha_vencimiento: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    # Lo que costó: va al resumen como bucket propio (total_documentos), nunca
    # como categoría de gasto, para no contarlo dos veces.
    valor: Mapped[Decimal] = mapped_column(Numeric(14, 2), default=CERO)
    adjunto_url: Mapped[str | None] = mapped_column(String(300))

    vehiculo: Mapped[Vehiculo] = relationship(lazy="joined")


class MovimientoTurbo(TenantMixin, AuditMixin, Base):
    """Plata que entra o sale de la caja de la turbo SIN ser un flete cobrado ni
    un gasto: lo que le presta o le aporta la quesera, lo que la turbo devuelve,
    lo que le reintegra al chofer, lo que le paga a un proveedor de lo que se le
    quedó debiendo (lo fiado) y lo que la quesera se lleva en utilidades.

    La caja y las deudas NO se guardan en ninguna columna: salen de sumar, junto
    con los cobros y los egresos, todos los movimientos vivos (ver
    `caja_service.py`). Por eso un movimiento no se edita —se borra y se vuelve a
    registrar, como un abono— y no hay un saldo que pueda quedar desactualizado.

    | tipo         | caja | deuda de la turbo con la contraparte |
    | prestamo     |  +   | sube                                  |
    | pago         |  −   | baja (nunca por debajo de cero)       |
    | aporte       |  +   | no cambia                             |
    | retiro       |  −   | no cambia                             |
    | ajuste_entra |  +   | no cambia (contraparte 'ninguna')     |
    | ajuste_sale  |  −   | no cambia (contraparte 'ninguna')     |

    A un proveedor ('proveedor') solo se le hace `pago`: él no le presta plata a la
    turbo, solo le fió un gasto (la deuda la sube el egreso fiado, no un préstamo).

    Los ajustes (`TIPOS_AJUSTE`) cuadran la caja con lo que de verdad hay en el banco;
    solo los crea "Cuadrar con el banco" y no cuentan en la utilidad de ningún viaje.
    """

    __tablename__ = "transporte_movimientos"

    # La caja es de cada vehículo: con una sola turbo da igual, con dos no se
    # mezclan los fondos.
    vehiculo_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("vehiculos.id"), index=True)
    fecha: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    tipo: Mapped[str] = mapped_column(String(15), nullable=False, index=True)
    contraparte: Mapped[str] = mapped_column(
        String(10), default=CONTRAPARTE_QUESERA, server_default=CONTRAPARTE_QUESERA,
        nullable=False,
    )
    # Solo cuando la contraparte es un chofer o un proveedor (no tienen directorio).
    contraparte_nombre: Mapped[str | None] = mapped_column(String(150))
    valor: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    metodo: Mapped[str] = mapped_column(String(30), default=METODO_EFECTIVO)
    concepto: Mapped[str | None] = mapped_column(String(300))

    vehiculo: Mapped[Vehiculo] = relationship(lazy="joined")

    @property
    def vehiculo_placa(self) -> str | None:
        return self.vehiculo.placa if self.vehiculo else None

    @property
    def vehiculo_nombre(self) -> str | None:
        return self.vehiculo.nombre if self.vehiculo else None
