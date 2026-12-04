"""Los HECHOS de plata de la turbo: de dónde salen la caja, las deudas y las series.

La caja no se guarda: se reconstruye sumando lo que ya existe. Cada cosa que mueve
plata (un abono de un cliente, un gasto, el pago del conductor, un mantenimiento, un
documento, un movimiento de la cuenta, un ajuste para cuadrar con el banco) se convierte
en un `Hecho` con su fecha, y TODO lo demás —caja al corte, deuda por contraparte, flujo
del período, gráficas— se calcula sobre esa MISMA lista. Así no hay dos consultas que puedan contar distinto, y los
desgloses suman exacto la cifra grande por construcción.

Los criterios de "qué cuenta" (no borrado, no anulado, viaje vivo) se IMPORTAN de los
repositorios que ya alimentan el resumen de rentabilidad: son los mismos y no se copian,
para que la caja y el resumen nunca discutan sobre qué es un gasto válido.
"""
import uuid
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from sqlalchemy import select

from app.common.repository import BaseRepository
from app.modules.transporte.models import (
    CONTRAPARTE_DEL_PAGADOR,
    CONTRAPARTE_QUESERA,
    CONTRAPARTES_CON_NOMBRE,
    ESTADO_SERVICIO_INTERNO,
    PAGADOR_CAJA,
    AbonoFlete,
    MovimientoTurbo,
    VehiculoDocumento,
    VehiculoGasto,
    VehiculoMantenimiento,
    Viaje,
    ViajeServicio,
)
from app.modules.transporte.repository import (
    VehiculoDocumentoRepository,
    VehiculoGastoRepository,
    VehiculoMantenimientoRepository,
    ViajeRepository,
    ViajeServicioRepository,
)

# "0.00" y no "0": una suma vacía (un vehículo sin movimientos) tiene que salir con los
# mismos dos decimales que el resto de la plata, no como un "0" suelto en el JSON.
CERO = Decimal("0.00")

# Tipos de hecho. Los de movimiento reusan los nombres de `MOV_*`.
HECHO_COBRO = "cobro"
HECHO_EGRESO = "egreso"

# Rubros de un egreso que no son una categoría de gasto
RUBRO_PAGO_CONDUCTOR = "pago_conductor"
RUBRO_MANTENIMIENTO = "mantenimiento"
RUBRO_DOCUMENTO = "documento"
RUBROS_NO_GASTO = (RUBRO_PAGO_CONDUCTOR, RUBRO_MANTENIMIENTO, RUBRO_DOCUMENTO)


@dataclass(frozen=True)
class Hecho:
    """Algo que movió (o debe) plata de la turbo un día concreto."""

    fecha: date
    # 'cobro' | 'egreso' | 'prestamo' | 'pago' | 'aporte' | 'retiro' | 'ajuste_entra' |
    # 'ajuste_sale' (los dos últimos: lo que se anotó para cuadrar con el banco)
    tipo: str
    valor: Decimal
    vehiculo_id: uuid.UUID
    # Egreso: categoría de gasto, o 'pago_conductor' / 'mantenimiento' / 'documento'
    rubro: str = ""
    # Egreso: quién puso la plata ('caja', 'conductor', 'quesera', o 'proveedor' si
    # quedó fiado)
    pagador: str = PAGADOR_CAJA
    # A quién se le debe: el prestamista de un préstamo, el que recibe un pago, o el
    # que puso la plata (o fió) un egreso que no pagó la caja. Null en lo demás. (Un
    # movimiento siempre trae la suya: un aporte o retiro dice 'quesera' y un ajuste
    # 'ninguna', pero en ellos no se mira porque no tocan ninguna deuda.)
    contraparte: str | None = None
    # Solo del chofer o del proveedor (una deuda por nombre)
    nombre: str | None = None
    # Solo en los cobros: de qué flete son (para la cartera al corte)
    servicio_id: uuid.UUID | None = None


class MovimientoTurboRepository(BaseRepository[MovimientoTurbo]):
    model = MovimientoTurbo
    search_fields = ("concepto", "contraparte_nombre")
    default_order_by = "fecha"


def _contraparte_del_egreso(pagador: str, nombre: str | None) -> tuple[str | None, str | None]:
    """A quién le queda debiendo la turbo un egreso, y con qué nombre: el chofer que lo
    pagó y el proveedor que lo fió, por su nombre; la quesera, sin nombre. Lo que pagó la
    caja no se le debe a nadie. Un pagador que no se conozca se trata como la quesera,
    que es como se trataba todo lo que no fuera la caja ni el chofer."""
    if pagador == PAGADOR_CAJA:
        return None, None
    contraparte = CONTRAPARTE_DEL_PAGADOR.get(pagador, CONTRAPARTE_QUESERA)
    return contraparte, (nombre if contraparte in CONTRAPARTES_CON_NOMBRE else None)


class CajaRepository:
    """Lee los hechos de plata de la turbo de UNA empresa, hasta una fecha."""

    def __init__(self, db, empresa_id: uuid.UUID):
        self.db = db
        self.empresa_id = empresa_id
        self.servicios = ViajeServicioRepository(db, empresa_id)
        self.viajes = ViajeRepository(db, empresa_id)
        self.gastos = VehiculoGastoRepository(db, empresa_id)
        self.mantenimientos = VehiculoMantenimientoRepository(db, empresa_id)
        self.documentos = VehiculoDocumentoRepository(db, empresa_id)

    def hechos(self, hasta: date | None, vehiculo_id: uuid.UUID | None = None) -> list[Hecho]:
        """Todos los hechos con fecha <= `hasta` (sin `hasta`: todos), del vehículo o
        de todos. Sin ordenar: quien los use los ordena como necesite."""
        hechos: list[Hecho] = []
        hechos += self._cobros(hasta, vehiculo_id)
        hechos += self._gastos(hasta, vehiculo_id)
        hechos += self._pago_conductores(hasta, vehiculo_id)
        hechos += self._mantenimientos(hasta, vehiculo_id)
        hechos += self._documentos(hasta, vehiculo_id)
        hechos += self._movimientos(hasta, vehiculo_id)
        return hechos

    # ------------------------------------------------------------------ cobros
    def _cobros(self, hasta: date | None, vehiculo_id: uuid.UUID | None) -> list[Hecho]:
        """Abonos de clientes a fletes vivos. El queso propio (interno) no cobra
        nada, así que no hay abonos suyos que contar."""
        criterios = [
            *self.servicios._criterios_vigentes(vehiculo_id),
            ViajeServicio.estado != ESTADO_SERVICIO_INTERNO,
            AbonoFlete.deleted_at.is_(None),
        ]
        if hasta is not None:
            criterios.append(AbonoFlete.fecha <= hasta)
        filas = self.db.execute(
            select(AbonoFlete.fecha, AbonoFlete.valor, ViajeServicio.id, Viaje.vehiculo_id)
            .join(ViajeServicio, ViajeServicio.id == AbonoFlete.servicio_id)
            .join(Viaje, Viaje.id == ViajeServicio.viaje_id)
            .where(*criterios)
        ).all()
        return [
            Hecho(
                fecha=f[0], tipo=HECHO_COBRO, valor=Decimal(f[1]),
                vehiculo_id=f[3], servicio_id=f[2],
            )
            for f in filas
        ]

    def servicios_por_cobrar(
        self, hasta: date | None, vehiculo_id: uuid.UUID | None = None
    ) -> list[tuple[uuid.UUID, Decimal]]:
        """(id, valor total) de los fletes de terceros vivos de viajes que salieron
        hasta `hasta`: la cartera AL CORTE sale de restarles sus abonos de esa fecha."""
        criterios = [
            *self.servicios._criterios_vigentes(vehiculo_id),
            ViajeServicio.estado != ESTADO_SERVICIO_INTERNO,
        ]
        if hasta is not None:
            criterios.append(Viaje.fecha_salida <= hasta)
        filas = self.db.execute(
            select(ViajeServicio.id, ViajeServicio.valor_total)
            .join(Viaje, Viaje.id == ViajeServicio.viaje_id)
            .where(*criterios)
        ).all()
        return [(f[0], Decimal(f[1])) for f in filas]

    # ----------------------------------------------------------------- egresos
    def _gastos(self, hasta: date | None, vehiculo_id: uuid.UUID | None) -> list[Hecho]:
        criterios = self.gastos._criterios_reporte(date.min, hasta or date.max, vehiculo_id)
        filas = self.db.execute(
            select(
                VehiculoGasto.fecha, VehiculoGasto.valor, VehiculoGasto.vehiculo_id,
                VehiculoGasto.categoria, VehiculoGasto.pagado_por,
                VehiculoGasto.pagado_por_nombre,
            )
            .outerjoin(Viaje, Viaje.id == VehiculoGasto.viaje_id)
            .where(*criterios)
        ).all()
        return [self._egreso(f[0], f[1], f[2], f[3], f[4], f[5]) for f in filas]

    def _pago_conductores(self, hasta: date | None, vehiculo_id: uuid.UUID | None) -> list[Hecho]:
        """El pago del conductor sale de la caja el día que sale el viaje (es la
        misma fecha que usa la utilidad); un viaje anulado no cuenta."""
        criterios = [*self.viajes._vigentes(vehiculo_id), Viaje.pago_conductor > 0]
        if hasta is not None:
            criterios.append(Viaje.fecha_salida <= hasta)
        filas = self.db.execute(
            select(Viaje.fecha_salida, Viaje.pago_conductor, Viaje.vehiculo_id).where(*criterios)
        ).all()
        return [
            self._egreso(f[0], f[1], f[2], RUBRO_PAGO_CONDUCTOR, PAGADOR_CAJA, None)
            for f in filas
        ]

    def _mantenimientos(self, hasta: date | None, vehiculo_id: uuid.UUID | None) -> list[Hecho]:
        criterios = [*self.mantenimientos._vigentes(vehiculo_id), VehiculoMantenimiento.valor > 0]
        if hasta is not None:
            criterios.append(VehiculoMantenimiento.fecha <= hasta)
        filas = self.db.execute(
            select(
                VehiculoMantenimiento.fecha, VehiculoMantenimiento.valor,
                VehiculoMantenimiento.vehiculo_id, VehiculoMantenimiento.pagado_por,
                VehiculoMantenimiento.pagado_por_nombre,
            ).where(*criterios)
        ).all()
        return [
            self._egreso(f[0], f[1], f[2], RUBRO_MANTENIMIENTO, f[3], f[4]) for f in filas
        ]

    def _documentos(self, hasta: date | None, vehiculo_id: uuid.UUID | None) -> list[Hecho]:
        """Los documentos cuentan por su fecha de EXPEDICIÓN, igual que en el resumen
        de rentabilidad; uno sin fecha de expedición no tiene día en que salir plata."""
        criterios = [
            *self.documentos._vigentes(vehiculo_id),
            VehiculoDocumento.valor > 0,
            VehiculoDocumento.fecha_expedicion.is_not(None),
        ]
        if hasta is not None:
            criterios.append(VehiculoDocumento.fecha_expedicion <= hasta)
        filas = self.db.execute(
            select(
                VehiculoDocumento.fecha_expedicion, VehiculoDocumento.valor,
                VehiculoDocumento.vehiculo_id, VehiculoDocumento.pagado_por,
                VehiculoDocumento.pagado_por_nombre,
            ).where(*criterios)
        ).all()
        return [self._egreso(f[0], f[1], f[2], RUBRO_DOCUMENTO, f[3], f[4]) for f in filas]

    @staticmethod
    def _egreso(
        fecha: date, valor, vehiculo_id: uuid.UUID, rubro: str, pagador: str,
        nombre: str | None,
    ) -> Hecho:
        contraparte, quien = _contraparte_del_egreso(pagador, nombre)
        return Hecho(
            fecha=fecha, tipo=HECHO_EGRESO, valor=Decimal(valor), vehiculo_id=vehiculo_id,
            rubro=rubro, pagador=pagador, contraparte=contraparte, nombre=quien,
        )

    # ------------------------------------------------------------- movimientos
    def _movimientos(self, hasta: date | None, vehiculo_id: uuid.UUID | None) -> list[Hecho]:
        criterios = [
            MovimientoTurbo.empresa_id == self.empresa_id,
            MovimientoTurbo.deleted_at.is_(None),
        ]
        if vehiculo_id is not None:
            criterios.append(MovimientoTurbo.vehiculo_id == vehiculo_id)
        if hasta is not None:
            criterios.append(MovimientoTurbo.fecha <= hasta)
        filas = self.db.execute(
            select(
                MovimientoTurbo.fecha, MovimientoTurbo.tipo, MovimientoTurbo.valor,
                MovimientoTurbo.vehiculo_id, MovimientoTurbo.contraparte,
                MovimientoTurbo.contraparte_nombre,
            ).where(*criterios)
        ).all()
        return [
            Hecho(
                fecha=f[0], tipo=f[1], valor=Decimal(f[2]), vehiculo_id=f[3],
                contraparte=f[4], nombre=f[5],
            )
            for f in filas
        ]
