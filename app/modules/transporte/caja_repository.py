"""Los HECHOS de plata de la turbo: de dónde salen la caja, las deudas y las series.

La caja no se guarda: se reconstruye sumando lo que ya existe. Cada cosa que mueve
plata (un abono de un cliente, un gasto, el pago del conductor —lo que se le adelantó, el
día del adelanto, y el resto, el día de salida—, un mantenimiento, un
documento, un movimiento de la cuenta, un ajuste para cuadrar con el banco) se convierte
en un `Hecho` con su fecha, y TODO lo demás —caja al corte, deuda por contraparte, flujo
del período, gráficas— se calcula sobre esa MISMA lista. Así no hay dos consultas que puedan contar distinto, y los
desgloses suman exacto la cifra grande por construcción.

Los criterios de "qué cuenta" (no borrado, no anulado, viaje vivo) se IMPORTAN de los
repositorios que ya alimentan el resumen de rentabilidad: son los mismos y no se copian,
para que la caja y el resumen nunca discutan sobre qué es un gasto válido.

LOS VIÁTICOS DEL VIAJE: la entrega sale de la caja y la devolución vuelve a entrar (dos
hechos más, de `viaje_viaticos`); los gastos pagados con ellos son egresos con pagador
'viaticos' (no salen de la caja: ya salieron con la entrega). Lo que el conductor pone de
más NO se guarda: `lo_que_puso_de_mas` lo saca, por viaje y por día, de esos mismos
hechos (se debe desde el día en que lo gastado pasa lo entregado, y una entrega posterior
lo cubre primero).
"""
import unicodedata
import uuid
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from sqlalchemy import select

from app.common.repository import BaseRepository
from app.modules.transporte.models import (
    CONTRAPARTE_DEL_PAGADOR,
    CONTRAPARTE_QUESERA,
    CONTRAPARTE_VIATICOS,
    CONTRAPARTES_CON_NOMBRE,
    ESTADO_SERVICIO_INTERNO,
    PAGADOR_CAJA,
    PAGADOR_VIATICOS,
    TIPO_VIATICO_ENTREGA,
    AbonoFlete,
    MovimientoTurbo,
    VehiculoDocumento,
    VehiculoGasto,
    VehiculoMantenimiento,
    Viaje,
    ViajeAdelantoConductor,
    ViajeServicio,
    ViajeViatico,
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

# Los hechos de los viáticos del viaje. Los dos primeros salen de `viaje_viaticos`; los dos
# últimos los calcula `lo_que_puso_de_mas` (no se guardan).
HECHO_VIATICOS_ENTREGA = "viaticos_entrega"  # sale de la caja hacia el conductor
HECHO_VIATICOS_DEVOLUCION = "viaticos_devolucion"  # vuelve a entrar a la caja
HECHO_VIATICOS_PUSO = "viaticos_puso"  # el conductor pone de su bolsillo: la turbo le debe
HECHO_VIATICOS_CUBIERTO = "viaticos_cubierto"  # una entrega cubre lo que él había puesto
HECHOS_VIATICOS_CALCULADOS = (HECHO_VIATICOS_PUSO, HECHO_VIATICOS_CUBIERTO)


# ----------------------------------------------------------------- nombres
def normalizar_nombre(nombre: str | None) -> str:
    """Sin espacios de sobra y con la tilde en una sola pieza: "  Yojan   Pérez " ->
    "Yojan Pérez".

    NFC porque la "é" se puede guardar de dos maneras (una letra, o la "e" más el acento
    suelto) que se ven IGUALES en pantalla pero no son iguales para el computador: un
    nombre pegado desde WhatsApp o un Mac llega a veces descompuesto, y sin esto el
    mismo chofer quedaría partido en dos deudas."""
    return " ".join(unicodedata.normalize("NFC", nombre or "").split())


def clave_de_nombre(nombre: str | None) -> str:
    """Con esto se agrupa el chofer (y el proveedor de lo fiado): "Yojan" y "yojan "
    son la misma persona, "Bomba Texaco" y "bomba  texaco" el mismo proveedor."""
    return normalizar_nombre(nombre).casefold()


@dataclass(frozen=True)
class Hecho:
    """Algo que movió (o debe) plata de la turbo un día concreto."""

    fecha: date
    # 'cobro' | 'egreso' | 'prestamo' | 'pago' | 'aporte' | 'retiro' | 'ajuste_entra' |
    # 'ajuste_sale' (los dos últimos: lo que se anotó para cuadrar con el banco) |
    # 'viaticos_entrega' | 'viaticos_devolucion' | 'viaticos_puso' | 'viaticos_cubierto'
    tipo: str
    valor: Decimal
    vehiculo_id: uuid.UUID
    # Egreso: categoría de gasto, o 'pago_conductor' / 'mantenimiento' / 'documento'
    rubro: str = ""
    # Egreso: quién puso la plata ('caja', 'conductor', 'quesera', 'proveedor' si
    # quedó fiado, o 'viaticos' si se pagó con los viáticos del conductor del viaje)
    pagador: str = PAGADOR_CAJA
    # A quién se le debe: el prestamista de un préstamo, el que recibe un pago, o el
    # que puso la plata (o fió) un egreso que no pagó la caja. Null en lo demás. (Un
    # movimiento siempre trae la suya: un aporte o retiro dice 'quesera' y un ajuste
    # 'ninguna', pero en ellos no se mira porque no tocan ninguna deuda.) Lo que el
    # conductor puso de más en viáticos es 'viaticos': una fila por VIAJE.
    contraparte: str | None = None
    # Del chofer o del proveedor (una deuda por nombre). En los hechos de viáticos
    # (entrega, devolución, gasto con pagador 'viaticos') es el conductor del viaje,
    # normalizado: ahí NO es una deuda, solo dice a nombre de quién va lo que ponga de más.
    nombre: str | None = None
    # Solo en los cobros: de qué flete son (para la cartera al corte)
    servicio_id: uuid.UUID | None = None
    # El viaje del hecho, cuando lo tiene (gastos de un viaje y viáticos): con él se
    # calcula, viaje por viaje, lo que el conductor puso de más.
    viaje_id: uuid.UUID | None = None
    viaje_numero: int | None = None


class MovimientoTurboRepository(BaseRepository[MovimientoTurbo]):
    model = MovimientoTurbo
    search_fields = ("concepto", "contraparte_nombre")
    default_order_by = "fecha"


def _contraparte_del_egreso(pagador: str, nombre: str | None) -> tuple[str | None, str | None]:
    """A quién le queda debiendo la turbo un egreso, y con qué nombre: el chofer que lo
    pagó y el proveedor que lo fió, por su nombre; la quesera, sin nombre. Lo que pagó la
    caja no se le debe a nadie, y lo que se pagó con los viáticos tampoco (la plata ya
    había salido de la caja con la entrega; si el conductor puso de más, eso lo calcula
    `lo_que_puso_de_mas`). Un pagador que no se conozca se trata como la quesera, que es
    como se trataba todo lo que no fuera la caja ni el chofer."""
    if pagador in (PAGADOR_CAJA, PAGADOR_VIATICOS):
        return None, None
    contraparte = CONTRAPARTE_DEL_PAGADOR.get(pagador, CONTRAPARTE_QUESERA)
    return contraparte, (nombre if contraparte in CONTRAPARTES_CON_NOMBRE else None)


def lo_que_puso_de_mas(hechos: Iterable[Hecho]) -> list[Hecho]:
    """Lo que el conductor de cada viaje puso de su bolsillo en viáticos, día por día.

    Por viaje y por día t, con lo acumulado hasta t (inclusive):
        E_t = max(0, gastado_t + devuelto_t - entregado_t)
    Emite la diferencia con el día anterior: si sube, 'viaticos_puso' (la turbo le debe
    al conductor desde ese día); si baja, 'viaticos_cubierto' (una entrega lo cubrió:
    G y R solo suman, así que E solo baja en un día con entregas).

    Solo depende de lo que pasó hasta cada día: es ESTABLE POR PREFIJO (la caja al corte,
    la serie y el flujo de cualquier rango dan lo mismo que la lista completa recortada) y
    no hace falta ordenar dentro del día. La suma de lo emitido es E del último día, que
    es `Viaje.viaticos_puesto_de_mas`; nunca es negativa."""
    dias: dict[uuid.UUID, dict[date, list[Decimal]]] = defaultdict(
        lambda: defaultdict(lambda: [Decimal("0.00"), Decimal("0.00")])
    )
    quien: dict[uuid.UUID, tuple[uuid.UUID, str | None, int | None]] = {}
    for hecho in hechos:
        if hecho.viaje_id is None:
            continue
        if hecho.tipo == HECHO_VIATICOS_ENTREGA:
            dias[hecho.viaje_id][hecho.fecha][0] += hecho.valor
        elif hecho.tipo == HECHO_VIATICOS_DEVOLUCION or (
            hecho.tipo == HECHO_EGRESO and hecho.pagador == PAGADOR_VIATICOS
        ):
            dias[hecho.viaje_id][hecho.fecha][1] += hecho.valor
        else:
            continue
        quien[hecho.viaje_id] = (hecho.vehiculo_id, hecho.nombre, hecho.viaje_numero)
    salida: list[Hecho] = []
    for viaje_id, por_dia in dias.items():
        vehiculo_id, nombre, numero = quien[viaje_id]
        neto = antes = Decimal("0.00")  # neto = gastado + devuelto - entregado
        for fecha in sorted(por_dia):
            entregado, sale = por_dia[fecha]
            neto += sale - entregado
            ahora = neto if neto > 0 else Decimal("0.00")
            cambio = ahora - antes
            if cambio != 0:
                salida.append(
                    Hecho(
                        fecha=fecha,
                        tipo=HECHO_VIATICOS_PUSO if cambio > 0 else HECHO_VIATICOS_CUBIERTO,
                        valor=abs(cambio), vehiculo_id=vehiculo_id,
                        contraparte=CONTRAPARTE_VIATICOS, nombre=nombre,
                        viaje_id=viaje_id, viaje_numero=numero,
                    )
                )
            antes = ahora
    return salida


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
        hechos += self._viaticos(hasta, vehiculo_id)
        # Al final y sobre la MISMA lista: lo que el conductor puso de más sale de las
        # entregas, devoluciones y gastos de viáticos que ya están en ella
        hechos += lo_que_puso_de_mas(hechos)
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
                VehiculoGasto.pagado_por_nombre, VehiculoGasto.viaje_id,
                Viaje.conductor_nombre, Viaje.numero,
            )
            .outerjoin(Viaje, Viaje.id == VehiculoGasto.viaje_id)
            .where(*criterios)
        ).all()
        return [
            self._egreso(
                f[0], f[1], f[2], f[3], f[4], f[5], viaje_id=f[6], conductor=f[7],
                viaje_numero=f[8],
            )
            for f in filas
        ]

    def _pago_conductores(self, hasta: date | None, vehiculo_id: uuid.UUID | None) -> list[Hecho]:
        """El pago del conductor sale de la caja el día que sale el viaje (es la
        misma fecha que usa la utilidad), MENOS lo que se le adelantó: cada adelanto salió
        el día en que se le dio. Los dos pedazos son del mismo rubro, así que en el flujo
        siguen sumando «Pago a conductores» y en total dan el pago del viaje. Un viaje
        anulado no cuenta (y uno con adelantos no se deja anular)."""
        criterios_viaje = [*self.viajes._vigentes(vehiculo_id), Viaje.pago_conductor > 0]
        # TODOS los adelantos vivos, sin corte: el resto del día de salida es el pago menos
        # todo lo adelantado, aunque algún adelanto sea posterior a `hasta`
        adelantos = self.db.execute(
            select(
                ViajeAdelantoConductor.viaje_id, ViajeAdelantoConductor.fecha,
                ViajeAdelantoConductor.valor, Viaje.vehiculo_id,
            )
            .join(Viaje, Viaje.id == ViajeAdelantoConductor.viaje_id)
            .where(
                *criterios_viaje,
                ViajeAdelantoConductor.empresa_id == self.empresa_id,
                ViajeAdelantoConductor.deleted_at.is_(None),
            )
        ).all()
        hechos: list[Hecho] = []
        adelantado: dict[uuid.UUID, Decimal] = defaultdict(lambda: CERO)
        for viaje_id, fecha, valor, vehiculo in adelantos:
            adelantado[viaje_id] += Decimal(valor)
            if hasta is None or fecha <= hasta:
                hechos.append(
                    self._egreso(fecha, valor, vehiculo, RUBRO_PAGO_CONDUCTOR, PAGADOR_CAJA, None)
                )
        criterios = list(criterios_viaje)
        if hasta is not None:
            criterios.append(Viaje.fecha_salida <= hasta)
        filas = self.db.execute(
            select(Viaje.id, Viaje.fecha_salida, Viaje.pago_conductor, Viaje.vehiculo_id)
            .where(*criterios)
        ).all()
        for viaje_id, salida, pago, vehiculo in filas:
            resto = Decimal(pago) - adelantado[viaje_id]
            if resto > 0:
                hechos.append(
                    self._egreso(salida, resto, vehiculo, RUBRO_PAGO_CONDUCTOR, PAGADOR_CAJA, None)
                )
        return hechos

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
        nombre: str | None, *, viaje_id: uuid.UUID | None = None,
        conductor: str | None = None, viaje_numero: int | None = None,
    ) -> Hecho:
        contraparte, quien = _contraparte_del_egreso(pagador, nombre)
        if pagador == PAGADOR_VIATICOS:
            # No es una deuda: dice a nombre de quién iría lo que el conductor ponga de más
            quien = normalizar_nombre(conductor)
        return Hecho(
            fecha=fecha, tipo=HECHO_EGRESO, valor=Decimal(valor), vehiculo_id=vehiculo_id,
            rubro=rubro, pagador=pagador, contraparte=contraparte, nombre=quien,
            viaje_id=viaje_id, viaje_numero=viaje_numero,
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

    # ---------------------------------------------------------------- viáticos
    def _viaticos(self, hasta: date | None, vehiculo_id: uuid.UUID | None) -> list[Hecho]:
        """Entregas y devoluciones de viáticos vivas de viajes vivos. SÍ cuentan las de
        un viaje ANULADO: fue plata que de verdad salió de la caja y volvió (anular un
        viaje con viáticos exige que no tenga gastos de viáticos ni plata sin devolver).
        Un viaje con viáticos no se puede borrar, así que el filtro de borrado es solo
        una precaución."""
        criterios = [
            ViajeViatico.empresa_id == self.empresa_id,
            ViajeViatico.deleted_at.is_(None),
            Viaje.deleted_at.is_(None),
        ]
        if vehiculo_id is not None:
            criterios.append(Viaje.vehiculo_id == vehiculo_id)
        if hasta is not None:
            criterios.append(ViajeViatico.fecha <= hasta)
        filas = self.db.execute(
            select(
                ViajeViatico.fecha, ViajeViatico.tipo, ViajeViatico.valor,
                ViajeViatico.viaje_id, Viaje.vehiculo_id, Viaje.conductor_nombre,
                Viaje.numero,
            )
            .join(Viaje, Viaje.id == ViajeViatico.viaje_id)
            .where(*criterios)
        ).all()
        return [
            Hecho(
                fecha=f[0],
                tipo=HECHO_VIATICOS_ENTREGA if f[1] == TIPO_VIATICO_ENTREGA
                else HECHO_VIATICOS_DEVOLUCION,
                valor=Decimal(f[2]), vehiculo_id=f[4], nombre=normalizar_nombre(f[5]),
                viaje_id=f[3], viaje_numero=f[6],
            )
            for f in filas
        ]
