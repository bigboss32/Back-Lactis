"""Análisis del tablero de transporte: cada viaje del período y cada cliente de sus fletes.

Usa los MISMOS criterios y las mismas propiedades de `Viaje` que el listado de viajes y
el resumen de rentabilidad, así que no hay cifra nueva que pueda discrepar: la suma de lo
facturado a los clientes (queso propio incluido) es el total de ingresos del resumen, y
la utilidad de cada viaje es la que ya muestra el listado.
"""
import uuid
from datetime import date
from decimal import Decimal

from sqlalchemy import select

from app.modules.transporte.caja_schemas import (
    AnalisisTransporte,
    ClienteAnalisis,
    ViajeAnalisis,
)
from app.modules.transporte.caja_service import validar_rango_de_fechas
from app.modules.transporte.models import ESTADO_SERVICIO_ANULADA, Viaje
from app.modules.transporte.repository import VehiculoRepository, ViajeRepository

CERO = Decimal("0.00")
CLIENTE_INTERNO = "Queso propio"


class AnalisisTransporteService:
    def __init__(self, db, ctx):
        self.db = db
        self.ctx = ctx
        self.viajes = ViajeRepository(db, ctx.empresa_id)
        self.vehiculos = VehiculoRepository(db, ctx.empresa_id)

    def analisis(
        self, desde: date, hasta: date, vehiculo_id: uuid.UUID | None = None
    ) -> AnalisisTransporte:
        validar_rango_de_fechas(desde, hasta)
        if vehiculo_id is not None:
            self.vehiculos.get_or_fail(vehiculo_id)

        viajes = list(
            self.db.scalars(
                select(Viaje)
                .where(*self.viajes._vigentes(vehiculo_id), Viaje.fecha_salida.between(desde, hasta))
                .order_by(Viaje.fecha_salida, Viaje.numero)
            ).all()
        )
        return AnalisisTransporte(
            desde=desde, hasta=hasta, vehiculo_id=vehiculo_id,
            viajes=[self._viaje(v) for v in viajes],
            clientes=self._clientes(viajes),
        )

    @staticmethod
    def _viaje(viaje: Viaje) -> ViajeAnalisis:
        servicios = [s for s in viaje.servicios_vigentes if s.estado != ESTADO_SERVICIO_ANULADA]
        both = viaje.odometro_salida is not None and viaje.odometro_regreso is not None
        return ViajeAnalisis(
            viaje_id=viaje.id, numero=viaje.numero, fecha_salida=viaje.fecha_salida,
            origen=viaje.origen, destino=viaje.destino,
            conductor_nombre=viaje.conductor_nombre, vehiculo_placa=viaje.vehiculo_placa,
            estado=viaje.estado,
            kilos=sum((s.kilos or CERO for s in servicios), CERO),
            kilometros=(viaje.odometro_regreso - viaje.odometro_salida) if both else None,
            ingresos_terceros=viaje.ingresos_terceros,
            ingresos_internos=viaje.ingresos_internos,
            total_ingresos=viaje.total_ingresos,
            total_gastos_viaje=viaje.total_gastos_viaje, utilidad=viaje.utilidad,
            total_cobrado=viaje.total_cobrado, saldo_cartera=viaje.saldo_cartera,
            caja_del_viaje=viaje.caja_del_viaje,
        )

    @staticmethod
    def _clientes(viajes: list[Viaje]) -> list[ClienteAnalisis]:
        """Un cliente del directorio es uno (por id); un ocasional se agrupa por su
        nombre sin mayúsculas ni espacios de sobra, como en la cartera; y todo el queso
        propio va junto en su propia fila."""
        filas: dict[tuple, dict] = {}
        for viaje in viajes:
            for s in viaje.servicios_vigentes:
                if s.estado == ESTADO_SERVICIO_ANULADA:
                    continue
                if s.es_interno:
                    llave, nombre, cliente_id = ("interno",), CLIENTE_INTERNO, None
                elif s.cliente_id:
                    llave, nombre, cliente_id = ("id", s.cliente_id), s.cliente_nombre, s.cliente_id
                else:
                    llave = ("nombre", " ".join((s.cliente_nombre or "").split()).casefold())
                    nombre, cliente_id = s.cliente_nombre, None
                fila = filas.setdefault(
                    llave,
                    {
                        "cliente_id": cliente_id,
                        "cliente_nombre": " ".join((nombre or "Sin nombre").split()),
                        "es_interno": s.es_interno,
                        "servicios": 0, "kilos": CERO, "facturado": CERO,
                        "abonado": CERO, "saldo": CERO,
                    },
                )
                fila["servicios"] += 1
                fila["kilos"] += s.kilos or CERO
                fila["facturado"] += s.valor_total
                fila["abonado"] += CERO if s.es_interno else s.abonado
                fila["saldo"] += s.saldo
        clientes = [ClienteAnalisis(**fila) for fila in filas.values()]
        # Los clientes de verdad por lo facturado; el queso propio al final
        clientes.sort(key=lambda c: (c.es_interno, -c.facturado, c.cliente_nombre))
        return clientes
