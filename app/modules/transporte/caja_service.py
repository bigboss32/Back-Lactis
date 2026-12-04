"""La caja de la turbo y lo que debe: cuánto efectivo debería haber, a quién se le debe
y cómo ha ido cambiando.

TODO sale de la lista de hechos de `caja_repository.py` (cobros, egresos y movimientos),
así que los desgloses suman exacto la cifra grande:

    caja      = cobros + préstamos + aportes + ajustes que entran
                - egresos pagados con la caja - pagos - retiros - ajustes que salen
    deuda(c)  = préstamos de c + gastos que c puso de su bolsillo (o que le quedaron
                debiendo, si c es un proveedor: lo fiado) - pagos a c
    posición  = caja + por cobrar - deuda total

SUPUESTOS que conviene saber (están dichos también en la pantalla):
  · Lo que no se marca como pagado por el chofer o por la quesera, ni como fiado
    (quedó debiendo a un proveedor), salió de la caja.
  · El pago del conductor sale de la caja el día que sale el viaje.
  · La caja es "lo que debería haber" según lo registrado: si el efectivo real es otro,
    falta registrar algo (un préstamo, un retiro, un gasto) o, si no se sabe qué fue, se
    puede "Cuadrar con el banco": la diferencia queda anotada aparte como un ajuste que
    solo mueve la caja (no cambia la utilidad de los viajes ni las deudas).
"""
import unicodedata
import uuid
from collections import defaultdict
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from pydantic import BaseModel
from sqlalchemy import select

from app.common.service import BaseService
from app.core.exceptions import BusinessError
from app.core.fechas import hoy_colombia
from app.core.pagination import PageParams
from app.modules.transporte.caja_repository import (
    HECHO_COBRO,
    HECHO_EGRESO,
    RUBRO_DOCUMENTO,
    RUBRO_MANTENIMIENTO,
    RUBRO_PAGO_CONDUCTOR,
    CajaRepository,
    Hecho,
    MovimientoTurboRepository,
)
from app.modules.transporte.caja_schemas import (
    CajaTurbo,
    CuadreCajaCreate,
    CuadreCajaRead,
    DeudaTurbo,
    EgresosPorPagador,
    EntradasCaja,
    EstadoCajaTurbo,
    MovimientoRead,
    PuntoCajaTurbo,
    SalidasCaja,
)
from app.modules.transporte.models import (
    CONTRAPARTE_ADMIN,
    CONTRAPARTE_CONDUCTOR,
    CONTRAPARTE_NINGUNA,
    CONTRAPARTE_PROVEEDOR,
    CONTRAPARTE_QUESERA,
    CONTRAPARTES_CON_NOMBRE,
    METODO_AJUSTE,
    MOV_AJUSTE_ENTRA,
    MOV_AJUSTE_SALE,
    MOV_APORTE,
    MOV_PAGO,
    MOV_PRESTAMO,
    MOV_RETIRO,
    PAGADOR_CAJA,
    PAGADOR_CONDUCTOR,
    PAGADOR_PROVEEDOR,
    PAGADOR_QUESERA,
    TIPO_FILTRO_AJUSTES,
    TIPOS_AJUSTE,
    MovimientoTurbo,
    Vehiculo,
)
from app.modules.transporte.repository import VehiculoRepository
from app.utils.export import pesos

# "0.00" y no "0": una suma vacía (un vehículo sin movimientos) tiene que salir con los
# mismos dos decimales que el resto de la plata, no como un "0" suelto en el JSON.
CERO = Decimal("0.00")

# Hasta cuántos años abarca una consulta: lo que sobra no es un reporte, es un descuido
# (un `desde` en el año 1 armaría una serie de miles de tramos).
MAX_ANIOS_DE_RANGO = 20
# Y entre qué años: una fecha como 9999-12-31 desbordaría el calendario al armar el
# último tramo (un 500), y ninguna turbo tiene historia de antes de 1900 ni de después
# de 2100. Es un error del que digita, y se le dice como tal.
ANIO_MINIMO = 1900
ANIO_MAXIMO = 2100
# Cuántos días tiene que durar el rango para pasar de tramos de un día a semanas, y de
# semanas a meses: con el mes en curso (el filtro por defecto) la gráfica sale por día.
MAX_DIAS_POR_DIA = 45
MAX_DIAS_POR_SEMANA = 200

SIN_NOMBRE = "(sin nombre)"

# Lo que le dice el servidor a quien intenta prestar, aportar o retirar con un proveedor
MENSAJE_PROVEEDOR_SOLO_PAGO = "A un proveedor solo se le paga lo que se le quedó debiendo"

# Cuadrar con el banco
CENTAVO = Decimal("0.01")
# Lo que cabe en la columna `valor` (Numeric(14, 2)) de un movimiento
MAXIMO_VALOR_MOVIMIENTO = Decimal("999999999999.99")
MENSAJE_CUADRE_FUTURO = "La fecha del cuadre no puede ser futura"
MENSAJE_AJUSTE_SOLO_CON_CUADRE = (
    "Un ajuste para cuadrar con el banco se registra con «Cuadrar con el banco»"
)


def mensaje_cuadre_posterior(fecha_posterior: date) -> str:
    """Lo que se le dice a quien cuadra un día anterior a otro cuadre ya guardado (la
    pantalla dice lo mismo antes de dejarlo guardar)."""
    return (
        f"Ya hay un cuadre con el banco del {fecha_posterior.strftime('%d/%m/%Y')}. Si "
        "anota este, la caja de ese día dejará de cuadrar. Elimine primero ese ajuste o "
        "cuadre con una fecha igual o posterior"
    )


# ----------------------------------------------------------------- nombres y tramos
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


def validar_rango_de_fechas(desde: date, hasta: date) -> None:
    """Las reglas de cualquier consulta por rango de la turbo (caja y análisis)."""
    if desde > hasta:
        raise BusinessError("La fecha 'desde' no puede ser posterior a 'hasta'")
    if desde.year < ANIO_MINIMO or hasta.year > ANIO_MAXIMO:
        raise BusinessError(
            f"Las fechas deben estar entre los años {ANIO_MINIMO} y {ANIO_MAXIMO}"
        )
    if (hasta - desde).days > 366 * MAX_ANIOS_DE_RANGO:
        raise BusinessError(f"El rango no puede pasar de {MAX_ANIOS_DE_RANGO} años")


def granularidad_para(desde: date, hasta: date) -> str:
    dias = (hasta - desde).days + 1
    if dias <= MAX_DIAS_POR_DIA:
        return "dia"
    if dias <= MAX_DIAS_POR_SEMANA:
        return "semana"
    return "mes"


def inicio_del_tramo(fecha: date, granularidad: str) -> date:
    """Primer día del tramo que contiene `fecha`: ella misma, el lunes, o el día 1."""
    if granularidad == "dia":
        return fecha
    if granularidad == "semana":
        return fecha - timedelta(days=fecha.weekday())
    return fecha.replace(day=1)


def siguiente_tramo(inicio: date, granularidad: str) -> date:
    if granularidad == "dia":
        return inicio + timedelta(days=1)
    if granularidad == "semana":
        return inicio + timedelta(days=7)
    return date(inicio.year + 1, 1, 1) if inicio.month == 12 else date(
        inicio.year, inicio.month + 1, 1
    )


# --------------------------------------------------------- qué hace cada hecho
def efecto_en_caja(hecho: Hecho) -> Decimal:
    """Cuánto sube (+) o baja (−) el efectivo de la turbo."""
    if hecho.tipo in (HECHO_COBRO, MOV_PRESTAMO, MOV_APORTE, MOV_AJUSTE_ENTRA):
        return hecho.valor
    if hecho.tipo in (MOV_PAGO, MOV_RETIRO, MOV_AJUSTE_SALE):
        return -hecho.valor
    if hecho.tipo == HECHO_EGRESO:
        # Lo que pagó el chofer o la quesera, o quedó fiado con un proveedor, no sale
        # de la caja: se queda debiendo
        return -hecho.valor if hecho.pagador == PAGADOR_CAJA else CERO
    raise ValueError(f"tipo de hecho desconocido: {hecho.tipo}")


def efecto_en_deuda(hecho: Hecho) -> Decimal:
    """Cuánto sube (+) o baja (−) lo que la turbo debe, sea a quien sea. Un aporte, un
    retiro o un ajuste para cuadrar con el banco no dejan deuda con nadie: 0."""
    if hecho.tipo == MOV_PRESTAMO:
        return hecho.valor
    if hecho.tipo == MOV_PAGO:
        return -hecho.valor
    if hecho.tipo == HECHO_EGRESO and hecho.pagador != PAGADOR_CAJA:
        return hecho.valor
    return CERO


def _llave_de_deuda(contraparte: str | None, nombre: str | None) -> tuple[str, str]:
    """Cada chofer y cada proveedor (lo fiado) es una deuda aparte, por su nombre; la
    quesera y el administrador, una cada uno, sin nombre. Un chofer y un proveedor con el
    mismo nombre son dos deudas distintas."""
    if contraparte in CONTRAPARTES_CON_NOMBRE:
        return contraparte, clave_de_nombre(nombre)
    if contraparte == CONTRAPARTE_ADMIN:
        return CONTRAPARTE_ADMIN, ""
    return CONTRAPARTE_QUESERA, ""


def deudas_de(hechos: list[Hecho]) -> list[DeudaTurbo]:
    """Una fila por contraparte con historia: la quesera, el administrador, y cada chofer
    y cada proveedor (lo fiado) por nombre. La más grande primero. `saldo` = prestado +
    gastos pagados (o fiados) - pagado."""
    acumulado: dict[tuple[str, str], dict[str, Any]] = {}
    for hecho in sorted(hechos, key=lambda h: h.fecha):
        if efecto_en_deuda(hecho) == CERO:
            continue
        llave = _llave_de_deuda(hecho.contraparte, hecho.nombre)
        fila = acumulado.setdefault(
            llave,
            {
                "contraparte": llave[0],
                # El nombre que escribieron la primera vez; la quesera y el
                # administrador no llevan
                "nombre": (normalizar_nombre(hecho.nombre) or SIN_NOMBRE)
                if llave[0] in CONTRAPARTES_CON_NOMBRE else None,
                "prestado": CERO, "gastos_pagados": CERO, "pagado": CERO,
            },
        )
        if hecho.tipo == MOV_PRESTAMO:
            fila["prestado"] += hecho.valor
        elif hecho.tipo == MOV_PAGO:
            fila["pagado"] += hecho.valor
        else:
            fila["gastos_pagados"] += hecho.valor
    deudas = [
        DeudaTurbo(**fila, saldo=fila["prestado"] + fila["gastos_pagados"] - fila["pagado"])
        for fila in acumulado.values()
    ]
    deudas.sort(key=lambda d: (-d.saldo, d.nombre or ""))
    return deudas


def saldo_con(deudas: list[DeudaTurbo], contraparte: str, nombre: str | None) -> Decimal:
    """Lo que la turbo debe a esa contraparte (0 si nunca le ha debido)."""
    llave = _llave_de_deuda(contraparte, nombre)
    for deuda in deudas:
        if _llave_de_deuda(deuda.contraparte, deuda.nombre) == llave:
            return deuda.saldo
    return CERO


def quien_es(contraparte: str, nombre: str | None) -> str:
    """Cómo se nombra a la contraparte en los mensajes: el chofer y el proveedor, por su
    nombre ("Yojan", "Bomba Texaco")."""
    if contraparte == CONTRAPARTE_QUESERA:
        return "la quesera"
    if contraparte == CONTRAPARTE_ADMIN:
        return "el administrador"
    return normalizar_nombre(nombre) or SIN_NOMBRE


def a_quien_es(contraparte: str, nombre: str | None) -> str:
    """Lo mismo con la "a" ya puesta, para las frases: "a la quesera", "al administrador"
    (la "a" y el "el" se juntan), "a Yojan", "a Bomba Texaco"."""
    if contraparte == CONTRAPARTE_ADMIN:
        return "al administrador"
    return f"a {quien_es(contraparte, nombre)}"


# --------------------------------------------------------------------- el servicio
class CajaTurboService:
    """Caja al corte, deudas, flujo de un período y series para las gráficas."""

    def __init__(self, db, ctx):
        self.db = db
        self.ctx = ctx
        self.repo = CajaRepository(db, ctx.empresa_id)
        self.vehiculos = VehiculoRepository(db, ctx.empresa_id)

    def _validar_vehiculo(self, vehiculo_id: uuid.UUID | None) -> None:
        if vehiculo_id is not None:
            self.vehiculos.get_or_fail(vehiculo_id)

    # ------------------------------------------------------------------ estado
    def _estado(
        self, hechos: list[Hecho], hasta: date | None, vehiculo_id: uuid.UUID | None
    ) -> EstadoCajaTurbo:
        caja = sum((efecto_en_caja(h) for h in hechos), CERO)
        deudas = deudas_de(hechos)
        total_deuda = sum((d.saldo for d in deudas), CERO)
        por_cobrar = self._por_cobrar(hechos, hasta, vehiculo_id)
        return EstadoCajaTurbo(
            hasta=hasta, vehiculo_id=vehiculo_id, caja=caja, deudas=deudas,
            total_deuda=total_deuda, por_cobrar=por_cobrar,
            posicion_neta=caja + por_cobrar - total_deuda,
        )

    def _por_cobrar(
        self, hechos: list[Hecho], hasta: date | None, vehiculo_id: uuid.UUID | None
    ) -> Decimal:
        """Cartera de fletes AL CORTE: lo facturado de los viajes que ya habían salido
        menos los abonos recibidos hasta esa fecha. Al día de hoy puede ser MENOS que la
        tarjeta 'por cobrar' del resumen y que la cartera: esas cuentan también los fletes
        de viajes con salida después de hoy (aquí entran cuando llega su fecha)."""
        abonado: dict[uuid.UUID, Decimal] = defaultdict(lambda: CERO)
        for hecho in hechos:
            if hecho.tipo == HECHO_COBRO and hecho.servicio_id is not None:
                abonado[hecho.servicio_id] += hecho.valor
        return sum(
            (
                valor - abonado.get(servicio_id, CERO)
                for servicio_id, valor in self.repo.servicios_por_cobrar(hasta, vehiculo_id)
            ),
            CERO,
        )

    def estado(
        self, hasta: date | None = None, vehiculo_id: uuid.UUID | None = None
    ) -> EstadoCajaTurbo:
        self._validar_vehiculo(vehiculo_id)
        return self._estado(self.repo.hechos(hasta, vehiculo_id), hasta, vehiculo_id)

    def deuda_con(
        self, vehiculo_id: uuid.UUID, contraparte: str, nombre: str | None
    ) -> Decimal:
        """Lo que la turbo de ESE vehículo debe hoy a esa contraparte, contando todo lo
        registrado sin importar la fecha: es lo que mira el guardia de los pagos."""
        return saldo_con(deudas_de(self.repo.hechos(None, vehiculo_id)), contraparte, nombre)

    # -------------------------------------------------------------------- caja
    def caja(self, desde: date, hasta: date, vehiculo_id: uuid.UUID | None = None) -> CajaTurbo:
        validar_rango_de_fechas(desde, hasta)
        self._validar_vehiculo(vehiculo_id)
        hechos = self.repo.hechos(hasta, vehiculo_id)
        granularidad = granularidad_para(desde, hasta)

        previos = [h for h in hechos if h.fecha < desde]
        del_periodo = [h for h in hechos if h.fecha >= desde]
        caja_inicial = sum((efecto_en_caja(h) for h in previos), CERO)
        deuda_inicial = sum((efecto_en_deuda(h) for h in previos), CERO)

        entradas, salidas, egresos = self._flujo(del_periodo)
        variacion = entradas.total - salidas.total
        return CajaTurbo(
            desde=desde, hasta=hasta, vehiculo_id=vehiculo_id, granularidad=granularidad,
            caja_inicial=caja_inicial, entradas=entradas, salidas=salidas,
            variacion=variacion, caja_final=caja_inicial + variacion,
            egresos_por_pagador=egresos,
            estado=self._estado(hechos, hasta, vehiculo_id),
            serie=self._serie(
                del_periodo, desde, hasta, granularidad, caja_inicial, deuda_inicial
            ),
        )

    @staticmethod
    def _flujo(
        hechos: list[Hecho],
    ) -> tuple[EntradasCaja, SalidasCaja, EgresosPorPagador]:
        cobros = prestamos = aportes = ajustes_entran = CERO
        gastos = pago_conductores = mantenimientos = documentos = CERO
        pagos = retiros = ajustes_salen = CERO
        por_pagador = {
            PAGADOR_CAJA: CERO, PAGADOR_CONDUCTOR: CERO, PAGADOR_QUESERA: CERO,
            PAGADOR_PROVEEDOR: CERO,
        }
        for h in hechos:
            if h.tipo == HECHO_COBRO:
                cobros += h.valor
            elif h.tipo == MOV_PRESTAMO:
                prestamos += h.valor
            elif h.tipo == MOV_APORTE:
                aportes += h.valor
            elif h.tipo == MOV_PAGO:
                pagos += h.valor
            elif h.tipo == MOV_RETIRO:
                retiros += h.valor
            elif h.tipo == MOV_AJUSTE_ENTRA:
                ajustes_entran += h.valor
            elif h.tipo == MOV_AJUSTE_SALE:
                ajustes_salen += h.valor
            elif h.tipo == HECHO_EGRESO:
                por_pagador[h.pagador] += h.valor
                if h.pagador != PAGADOR_CAJA:
                    continue  # lo puso otro o quedó fiado: no salió de la caja
                if h.rubro == RUBRO_PAGO_CONDUCTOR:
                    pago_conductores += h.valor
                elif h.rubro == RUBRO_MANTENIMIENTO:
                    mantenimientos += h.valor
                elif h.rubro == RUBRO_DOCUMENTO:
                    documentos += h.valor
                else:
                    gastos += h.valor
            else:
                # Un tipo que no se reparte en ningún renglón descuadraría los totales
                # contra la caja (que sí lo cuenta, o revienta, en `efecto_en_caja`)
                raise ValueError(f"tipo de hecho desconocido: {h.tipo}")
        return (
            EntradasCaja(
                cobros_fletes=cobros, prestamos=prestamos, aportes=aportes,
                ajustes=ajustes_entran,
                total=cobros + prestamos + aportes + ajustes_entran,
            ),
            SalidasCaja(
                gastos=gastos, pago_conductores=pago_conductores,
                mantenimientos=mantenimientos, documentos=documentos,
                pagos_deudas=pagos, retiros=retiros, ajustes=ajustes_salen,
                total=(
                    gastos + pago_conductores + mantenimientos + documentos + pagos
                    + retiros + ajustes_salen
                ),
            ),
            EgresosPorPagador(
                caja=por_pagador[PAGADOR_CAJA],
                conductor=por_pagador[PAGADOR_CONDUCTOR],
                quesera=por_pagador[PAGADOR_QUESERA],
                proveedor=por_pagador[PAGADOR_PROVEEDOR],
                total=sum(por_pagador.values(), CERO),
            ),
        )

    @staticmethod
    def _serie(
        hechos: list[Hecho], desde: date, hasta: date, granularidad: str,
        caja_inicial: Decimal, deuda_inicial: Decimal,
    ) -> list[PuntoCajaTurbo]:
        """Un punto por tramo, con los tramos vacíos incluidos (la gráfica necesita el
        eje completo). `saldo` y `deuda` son lo acumulado al cierre de cada tramo, así
        que el último punto es la caja y la deuda al corte."""
        tramos: list[date] = []
        tramo = inicio_del_tramo(desde, granularidad)
        while tramo <= hasta:
            tramos.append(tramo)
            tramo = siguiente_tramo(tramo, granularidad)

        entradas = {t: CERO for t in tramos}
        salidas = {t: CERO for t in tramos}
        cambio_deuda = {t: CERO for t in tramos}
        rubros: dict[date, dict[str, Decimal]] = {t: defaultdict(lambda: CERO) for t in tramos}
        for h in hechos:
            t = inicio_del_tramo(h.fecha, granularidad)
            efecto = efecto_en_caja(h)
            if efecto > CERO:
                entradas[t] += efecto
            elif efecto < CERO:
                salidas[t] -= efecto
            cambio_deuda[t] += efecto_en_deuda(h)
            if h.tipo == HECHO_EGRESO:
                rubros[t][h.rubro] += h.valor

        puntos: list[PuntoCajaTurbo] = []
        saldo, deuda = caja_inicial, deuda_inicial
        for t in tramos:
            saldo += entradas[t] - salidas[t]
            deuda += cambio_deuda[t]
            puntos.append(
                PuntoCajaTurbo(
                    periodo=t, entradas=entradas[t], salidas=salidas[t],
                    saldo=saldo, deuda=deuda, egresos_por_rubro=dict(rubros[t]),
                )
            )
        return puntos


# ------------------------------------------------- que la deuda nunca quede en negativo
def bloquear_cuenta(db, ctx, vehiculo_ids: Iterable[uuid.UUID | None]) -> None:
    """Toma la fila del vehículo (SELECT ... FOR UPDATE) hasta que termine la transacción.

    POR QUÉ: "no se puede pagar más de lo que se debe" se verifica leyendo la deuda y
    DESPUÉS insertando el pago. Si dos pagos del mismo chofer llegan a la vez (dos
    pestañas, un doble clic), los dos leen la misma deuda, los dos pasan la guardia y
    entre los dos la dejan en negativo. Con esta fila tomada, el segundo espera a que el
    primero termine y entonces lee la deuda YA descontada.

    Se toma el vehículo y no una fila de la cuenta porque la cuenta no es una fila: se
    reconstruye de muchas tablas, y el vehículo es lo que todas tienen en común. Si se
    toman varios, siempre en el mismo orden, para que dos transacciones que cruzan los
    mismos vehículos no se esperen una a la otra para siempre. En SQLite (las pruebas) el
    FOR UPDATE no existe y se ignora: allí no hay concurrencia real que cuidar."""
    for vehiculo_id in sorted({v for v in vehiculo_ids if v is not None}, key=str):
        db.execute(
            select(Vehiculo.id)
            .where(Vehiculo.id == vehiculo_id, Vehiculo.empresa_id == ctx.empresa_id)
            .with_for_update()
        ).all()


def _saldos(hechos: list[Hecho]) -> dict[tuple[str, str], DeudaTurbo]:
    return {_llave_de_deuda(d.contraparte, d.nombre): d for d in deudas_de(hechos)}


@contextmanager
def sin_dejar_deudas_en_negativo(
    db, ctx, *vehiculo_ids: uuid.UUID | None
) -> Iterator[None]:
    """Envuelve un cambio que puede BORRAR lo que se le debía a alguien (editar o borrar
    un gasto que puso el chofer o que quedó fiado con un proveedor, anular el viaje que
    lo tenía): si al terminar la turbo le habría pagado a esa persona (o a ese proveedor)
    más de lo que le debe, se rechaza.

    Sin esto el orden de las cosas decidía: pagarle al chofer los $50.000 del peaje y
    DESPUÉS borrar ese peaje dejaba una deuda de −$50.000 que nadie sabía explicar. Se
    mira DESPUÉS de aplicar el cambio (con un flush) porque el efecto de un viaje
    anulado o de un gasto cambiado de dueño sale mejor de la misma lista de hechos que
    usa todo lo demás que de una cuenta a mano; si se rechaza, el `get_db` revierte todo.

    Una deuda que YA estaba en negativo antes (de antes de existir esta regla) no
    bloquea los cambios que no la empeoran."""
    ids = sorted({v for v in vehiculo_ids if v is not None}, key=str)
    bloquear_cuenta(db, ctx, ids)
    repo = CajaRepository(db, ctx.empresa_id)
    antes = {vid: _saldos(repo.hechos(None, vid)) for vid in ids}
    yield
    db.flush()  # la sesión no hace autoflush: sin esto la consulta no vería el cambio
    for vid in ids:
        for llave, deuda in _saldos(repo.hechos(None, vid)).items():
            previo = antes[vid][llave].saldo if llave in antes[vid] else CERO
            if deuda.saldo < min(previo, CERO):
                quien = a_quien_es(deuda.contraparte, deuda.nombre)
                raise BusinessError(
                    f"No se puede hacer este cambio: {quien} la turbo ya le pagó "
                    f"{pesos(deuda.pagado)} y, sin esto, solo le quedaría debiendo "
                    f"{pesos(deuda.prestado + deuda.gastos_pagados)}. Elimine primero "
                    "los pagos que sobren"
                )


# ----------------------------------------------------------------- movimientos
class MovimientoTurboService(BaseService[MovimientoTurbo]):
    """Registrar y borrar préstamos, pagos, aportes y retiros de la cuenta de la turbo, y
    cuadrar la caja con el banco (`cuadrar`). No se editan: se borra y se vuelve a
    registrar (como un abono). A un proveedor (lo fiado) solo se le registran pagos."""

    repository_cls = MovimientoTurboRepository
    modulo = "transporte"

    def _caja(self) -> CajaTurboService:
        return CajaTurboService(self.db, self.ctx)

    def crear(self, payload: BaseModel | dict[str, Any]) -> MovimientoTurbo:
        data = payload.model_dump() if isinstance(payload, BaseModel) else dict(payload)
        if data["tipo"] in TIPOS_AJUSTE:
            # El esquema de entrada ya no los deja pasar; esto cuida a quien llame con un
            # dict. Un ajuste sin la cuenta de la diferencia sería una cifra inventada.
            raise BusinessError(MENSAJE_AJUSTE_SOLO_CON_CUADRE)
        VehiculoRepository(self.db, self.ctx.empresa_id).get_or_fail(data["vehiculo_id"])

        data.setdefault("contraparte", CONTRAPARTE_QUESERA)
        if data["contraparte"] == CONTRAPARTE_PROVEEDOR and data["tipo"] != MOV_PAGO:
            # El proveedor no le presta plata a la turbo: le fió un gasto, y la deuda la
            # sube ese egreso fiado. Lo único que se le hace es pagarle.
            raise BusinessError(MENSAJE_PROVEEDOR_SOLO_PAGO)
        if data["tipo"] in (MOV_APORTE, MOV_RETIRO):
            # Son plata entre la quesera y la turbo, sin deuda de por medio
            data["contraparte"] = CONTRAPARTE_QUESERA
        if data["contraparte"] in CONTRAPARTES_CON_NOMBRE:
            nombre = normalizar_nombre(data.get("contraparte_nombre"))
            if not nombre:
                raise BusinessError(
                    "Escriba el nombre del chofer"
                    if data["contraparte"] == CONTRAPARTE_CONDUCTOR
                    else "Escriba a qué proveedor se le paga (la bomba, el taller…): así "
                    "se sabe qué deuda baja"
                )
            data["contraparte_nombre"] = nombre
        else:
            data["contraparte_nombre"] = None

        if data["tipo"] == MOV_PAGO:
            # Se toma la cuenta ANTES de leer la deuda: ver `bloquear_cuenta`
            bloquear_cuenta(self.db, self.ctx, [data["vehiculo_id"]])
            self._exigir_que_se_deba(data)
        return super().crear(data)

    def _exigir_que_se_deba(self, data: dict[str, Any]) -> None:
        """Un pago no puede superar lo que la turbo debe: pagar de más no es devolver
        una deuda, es otra cosa (un retiro o un aporte) y se registra como tal."""
        quien = a_quien_es(data["contraparte"], data["contraparte_nombre"])
        saldo = self._caja().deuda_con(
            data["vehiculo_id"], data["contraparte"], data["contraparte_nombre"]
        )
        if saldo <= CERO:
            raise BusinessError(f"La turbo no le debe nada {quien}")
        if Decimal(data["valor"]) > saldo:
            raise BusinessError(
                f"El pago ({pesos(data['valor'])}) supera lo que la turbo le debe "
                f"{quien} ({pesos(saldo)})"
            )

    # ------------------------------------------------------ cuadrar con el banco
    def cuadrar(self, payload: CuadreCajaCreate) -> CuadreCajaRead:
        """"En el banco hay $Y": la diferencia con la caja que dice Lactis (la de ESE
        vehículo al cierre de `fecha`, la MISMA cifra que da GET /caja/estado) se anota
        como un ajuste que deja la caja en lo real. Solo mueve la caja: no es un ingreso
        ni un gasto (la utilidad de los viajes no cambia) ni es de nadie (las deudas no
        cambian). Si después aparece de dónde salió la diferencia, se borra el ajuste y
        se registra lo que fue. No se cuadra un día anterior a otro cuadre ya guardado de
        la misma turbo: lo dejaría descuadrado (`_exigir_que_no_haya_cuadre_despues`)."""
        vehiculo_id, fecha = payload.vehiculo_id, payload.fecha
        VehiculoRepository(self.db, self.ctx.empresa_id).get_or_fail(vehiculo_id)
        # "Hoy" es el de Colombia: el servidor corre en UTC y de 7 p. m. a medianoche
        # ya está en mañana (dejaría pasar un cuadre con fecha de mañana)
        if fecha > hoy_colombia():
            raise BusinessError(MENSAJE_CUADRE_FUTURO)
        # Se toma la cuenta ANTES de leer la caja: dos "Guardar" seguidos (un doble clic,
        # dos pestañas) no pueden anotar dos veces la misma diferencia. El segundo espera
        # y encuentra la caja ya cuadrada, distinta de la que vio: se rechaza.
        bloquear_cuenta(self.db, self.ctx, [vehiculo_id])
        self._exigir_que_no_haya_cuadre_despues(vehiculo_id, fecha)
        caja = self._caja().estado(fecha, vehiculo_id).caja
        el_dia = fecha.strftime("%d/%m/%Y")
        if caja != payload.caja_vista:
            # Lo que el usuario aprobó fue una diferencia contra la cifra que vio: si la
            # caja ya es otra, ese ajuste no la dejaría en lo que hay en el banco
            raise BusinessError(
                f"La caja cambió mientras cuadraba: ahora Lactis dice {pesos(caja)} al "
                f"{el_dia}. Revise la diferencia y vuelva a guardar"
            )
        # Solo la forma ("250000.00" y no "250000"): las dos ya vienen en centavos
        caja = caja.quantize(CENTAVO)
        saldo_real = payload.saldo_real.quantize(CENTAVO)
        diferencia = saldo_real - caja
        if diferencia == CERO:
            raise BusinessError(
                f"La caja ya cuadra con el banco al {el_dia}: no hay nada que ajustar"
            )
        if abs(diferencia) > MAXIMO_VALOR_MOVIMIENTO:
            # No cabe en la columna: Postgres lo rechazaría con un error sin explicación
            raise BusinessError(
                f"La diferencia con el banco ({pesos(abs(diferencia))}) es demasiado grande "
                "para anotarla en un solo ajuste. Revise la cifra del banco"
            )
        concepto = payload.concepto or (
            f"Ajuste para cuadrar con el banco: en el banco había {pesos(saldo_real)} y "
            f"Lactis decía {pesos(caja)}"
        )
        # `super().crear` y no `self.crear`: ese es el de los movimientos a mano, que no
        # deja pasar un ajuste. La auditoría es la misma de cualquier movimiento.
        movimiento = super().crear({
            "vehiculo_id": vehiculo_id,
            "fecha": fecha,
            "tipo": MOV_AJUSTE_ENTRA if diferencia > CERO else MOV_AJUSTE_SALE,
            "contraparte": CONTRAPARTE_NINGUNA,
            "contraparte_nombre": None,
            "valor": abs(diferencia),
            "metodo": METODO_AJUSTE,
            "concepto": concepto,
        })
        return CuadreCajaRead(
            movimiento=MovimientoRead.model_validate(movimiento),
            caja_antes=caja,
            saldo_real=saldo_real,
            diferencia=diferencia,
            caja_despues=caja + diferencia,
        )

    def _exigir_que_no_haya_cuadre_despues(self, vehiculo_id: uuid.UUID, fecha: date) -> None:
        """Un cuadre con fecha ANTERIOR a otro ya guardado descuadraría ese otro: el ajuste
        nuevo corre la caja de todos los días siguientes, también la del día que ya se
        había dejado igual al banco. Cuadrar hoy y después el día en que se recibió la
        turbo restaba dos veces el mismo faltante, sin que nadie se enterara.

        Los ajustes del mismo día o de antes no estorban: la caja que se lee ya los
        incluye, y el nuevo se mide contra ella."""
        posterior = self.db.scalar(
            select(MovimientoTurbo.fecha)
            .where(
                MovimientoTurbo.empresa_id == self.ctx.empresa_id,
                MovimientoTurbo.vehiculo_id == vehiculo_id,
                MovimientoTurbo.tipo.in_(TIPOS_AJUSTE),
                MovimientoTurbo.deleted_at.is_(None),
                MovimientoTurbo.fecha > fecha,
            )
            .order_by(MovimientoTurbo.fecha.desc())
            .limit(1)
        )
        if posterior is not None:
            raise BusinessError(mensaje_cuadre_posterior(posterior))

    def validar_eliminar(self, obj: MovimientoTurbo) -> None:
        """Borrar un préstamo que ya se pagó dejaría la deuda en negativo: primero hay
        que borrar los pagos que sobran. Lo demás (también un ajuste para cuadrar con el
        banco, que no toca ninguna deuda) se borra sin más: la caja vuelve a quedar como
        estaba antes de él."""
        if obj.tipo != MOV_PRESTAMO:
            return
        bloquear_cuenta(self.db, self.ctx, [obj.vehiculo_id])
        quien = a_quien_es(obj.contraparte, obj.contraparte_nombre)
        saldo = self._caja().deuda_con(obj.vehiculo_id, obj.contraparte, obj.contraparte_nombre)
        if saldo - Decimal(obj.valor) < CERO:
            raise BusinessError(
                f"No se puede eliminar este préstamo: la turbo debe hoy {pesos(saldo)} "
                f"{quien}, menos que el préstamo ({pesos(obj.valor)}), porque ya hay pagos. "
                "Elimine primero los pagos que sobren"
            )

    def listar_filtrado(
        self, params: PageParams, *, search: str | None = None,
        vehiculo_id: uuid.UUID | None = None, tipo: str | None = None,
        contraparte: str | None = None, desde: date | None = None,
        hasta: date | None = None,
    ) -> tuple[list[MovimientoTurbo], int]:
        extra = []
        if desde:
            extra.append(MovimientoTurbo.fecha >= desde)
        if hasta:
            extra.append(MovimientoTurbo.fecha <= hasta)
        if tipo == TIPO_FILTRO_AJUSTES:
            # "Ajustes con el banco" en la pantalla: los que entran y los que salen
            extra.append(MovimientoTurbo.tipo.in_(TIPOS_AJUSTE))
            tipo = None
        return self.repo.list_paginated(
            params, search=search,
            filters={"vehiculo_id": vehiculo_id, "tipo": tipo, "contraparte": contraparte},
            extra_criteria=extra,
            # Varios movimientos del mismo día son comunes (pagos, un retiro, el ajuste
            # del cuadre): sin desempate, Postgres puede ordenarlos distinto en cada
            # página y uno saldría repetido mientras otro no sale nunca.
            order_by=(
                MovimientoTurbo.fecha.desc(),
                MovimientoTurbo.created_at.desc(),
                MovimientoTurbo.id.desc(),
            ),
        )
