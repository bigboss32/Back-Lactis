"""Transporte ("la turbo"): viajes con fletes de terceros y queso propio,
cartera con abonos por servicio, gastos del vehículo, mantenimientos y
documentos legales con alertas. Libro independiente de contabilidad.
"""
import calendar
import uuid
from contextlib import AbstractContextManager, nullcontext
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from fastapi import UploadFile
from pydantic import BaseModel
from sqlalchemy import select

from app.common.service import BaseService, serialize_entity
from app.core.exceptions import BusinessError, ConflictError, NotFoundError
from app.core.fechas import hoy_colombia
from app.core.pagination import PageParams
from app.modules.clientes.models import Cliente
from app.modules.clientes.repository import ClienteRepository
from app.modules.empresas.models import Empresa
from app.modules.transporte.caja_repository import (
    HECHO_EGRESO,
    RUBRO_DOCUMENTO,
    RUBRO_MANTENIMIENTO,
    RUBROS_NO_GASTO,
    CajaRepository,
)
from app.modules.transporte.caja_service import (
    bloquear_cuenta,
    normalizar_nombre,
    sin_dejar_deudas_en_negativo,
)
from app.modules.transporte.models import (
    CATEGORIA_CUOTA,
    COBRO_POR_KILO,
    DIAS_AVISO_CUOTA,
    COBRO_PRECIO_FIJO,
    ESTADO_SERVICIO_ANULADA,
    ESTADO_SERVICIO_INTERNO,
    ESTADO_SERVICIO_PAGADA,
    ESTADO_SERVICIO_PARCIAL,
    ESTADO_SERVICIO_PENDIENTE,
    ESTADO_VIAJE_ANULADO,
    ESTADO_VIAJE_EN_CURSO,
    ESTADO_VIAJE_FINALIZADO,
    METODO_EFECTIVO,
    MOV_APORTE,
    MOV_PAGO,
    MOV_PRESTAMO,
    MOV_RETIRO,
    PAGADOR_CAJA,
    PAGADOR_CONDUCTOR,
    PAGADOR_PROVEEDOR,
    PAGADOR_VIATICOS,
    PAGADORES_CON_NOMBRE,
    TIPOS_AJUSTE,
    UNIDAD_KG,
    AbonoFlete,
    MovimientoTurbo,
    Vehiculo,
    VehiculoDocumento,
    VehiculoGasto,
    VehiculoMantenimiento,
    Viaje,
    ViajeServicio,
    ViajeServicioLinea,
)
from app.modules.transporte.repository import (
    VehiculoDocumentoRepository,
    VehiculoGastoRepository,
    VehiculoMantenimientoRepository,
    VehiculoRepository,
    ViajeRepository,
    ViajeServicioRepository,
)
from app.modules.transporte.schemas import (
    AbonoFleteRead,
    AlertaCuota,
    AlertaDocumento,
    AlertaMantenimiento,
    AlertasTransporte,
    CarteraFleteCliente,
    CarteraFleteDetalle,
    LineaServicioRead,
    ResumenTransporte,
    SerieMensualTransporte,
    ServicioCarteraRead,
)
from app.utils.export import pesos
from app.utils.files import save_upload

CERO = Decimal("0")
UNO = Decimal("1")
DOS_DECIMALES = Decimal("0.01")
# Lo que dice el abono que se crea solo cuando un servicio se registra pagado de contado.
# Es también cómo se lo reconoce si después corrigen la fecha de salida del viaje.
OBSERVACION_PAGO_DE_CONTADO = "Pago de contado"

# Lo máximo que cabe en cada columna (Numeric(14, 2) la plata, Numeric(12, 2) los kilos y
# la tarifa): con varias líneas la plata y los kilos se SUMAN, y una suma que no cabe
# reventaría en Postgres (22003) con un 500 en vez de decir qué pasó.
MAXIMO_PLATA = Decimal("999999999999.99")
MAXIMO_KILOS = Decimal("9999999999.99")
MAXIMO_DESCRIPCION_SERVICIO = 200
# Lo que cambiar el cobro de un servicio con varios productos NO puede traer: se edita
# desde la lista de productos (`lineas`), y esos campos los deriva el servidor.
CAMPOS_DE_COBRO_DEL_SERVICIO = ("tipo_cobro", "kilos", "tarifa_kilo", "valor_total", "descripcion")
# Lo que dice el servidor cuando falta a quién se le debe un egreso
MENSAJE_FALTA_CHOFER = (
    "Escriba el nombre del chofer que puso la plata: así se sabe a quién se le debe"
)
MENSAJE_FALTA_PROVEEDOR = (
    "Escriba a quién se le quedó debiendo (la bomba, el taller…): así se sabe a quién "
    "se le debe"
)
MENSAJE_ABONO_FUTURO = "La fecha del abono no puede ser futura"
# Los gastos pagados con los viáticos del conductor solo se tocan en «Viáticos del viaje»:
# allá están sus reglas (las fechas, lo que el conductor puso de más, el viaje finalizado)
MENSAJE_GASTO_DE_VIATICOS = (
    "Este gasto es de los viáticos del conductor: se corrige en «Viáticos del viaje»"
)
# Un viaje con viáticos (plata que de verdad se le entregó al conductor)
MENSAJE_VEHICULO_CON_VIATICOS = (
    "No se puede cambiar el vehículo de un viaje con viáticos anotados"
)
MENSAJE_QUITAR_CONDUCTOR_CON_VIATICOS = (
    "No se puede quitar el conductor: este viaje tiene viáticos anotados a su nombre"
)
MENSAJE_ELIMINAR_VIAJE_CON_VIATICOS = (
    "Este viaje tiene viáticos anotados (entregas, gastos o devoluciones): es plata que de "
    "verdad se movió. Elimínelos primero en «Viáticos del viaje»"
)


def mensaje_anular_con_gastos_de_viaticos(
    gastado: Decimal, sin_devolver: Decimal | None = None
) -> str:
    """`sin_devolver` = entregado - devuelto: lo que el conductor tendría en la mano si esos
    gastos se eliminan. Si es 0 (no se le entregó nada, o ya lo devolvió todo) no se le
    pide registrar una devolución que no existe."""
    devolucion = (
        " y registre la devolución de la plata"
        if sin_devolver is None or sin_devolver > CERO else ""
    )
    return (
        f"No se puede anular: este viaje tiene {pesos(gastado)} en gastos de viáticos. Si el "
        "viaje se hizo, aunque sea en parte, finalícelo en vez de anularlo. Si no se hizo, "
        f"elimine esos gastos en «Viáticos del viaje»{devolucion}"
    )


def mensaje_eliminar_viaje_anulado_con_viaticos(
    conductor: str, entregado: Decimal, pasado: Decimal = CERO
) -> str:
    """Un viaje ANULADO con viáticos no se puede eliminar, y sus viáticos ya no se tocan
    (el viaje anulado es de solo lectura): mandarlo a «Viáticos del viaje» sería un
    camino que el servidor siempre cierra."""
    if pasado > CERO:
        return (
            f"Este viaje está anulado, pero a {conductor} se le entregaron {pesos(entregado)} "
            f"de viáticos y {pesos(pasado)} pasaron a otro viaje. Por eso el viaje no se puede "
            "eliminar: esa cuenta quedaría sin explicación"
        )
    return (
        f"Este viaje está anulado, pero a {conductor} se le entregaron {pesos(entregado)} de "
        "viáticos y los devolvió: esa plata sí pasó por la caja en sus fechas. Por eso el "
        "viaje no se puede eliminar: la caja dejaría de mostrarla"
    )


def mensaje_anular_con_viaticos_sin_devolver(conductor: str, por_devolver: Decimal) -> str:
    return (
        f"No se puede anular: según lo anotado, {conductor} todavía tiene "
        f"{pesos(por_devolver)} de viáticos de este viaje. Registre primero la devolución "
        "en «Viáticos del viaje»"
    )
# Cómo se nombra cada movimiento de la cuenta en el mensaje de no poder borrar el vehículo
NOMBRES_DE_MOVIMIENTO = (
    (MOV_PRESTAMO, "préstamos"),
    (MOV_PAGO, "pagos"),
    (MOV_APORTE, "aportes"),
    (MOV_RETIRO, "retiros"),
)


def _enumerar(nombres: list[str]) -> str:
    """"préstamos", "préstamos y pagos", "préstamos, pagos y aportes"."""
    if len(nombres) <= 1:
        return "".join(nombres)
    return ", ".join(nombres[:-1]) + " y " + nombres[-1]


def _buscar_cliente(
    db, empresa_id: uuid.UUID, cliente_id: uuid.UUID, *, incluir_eliminados: bool = False
) -> Cliente:
    """El cliente del directorio, SIEMPRE de esta empresa (aísla el tenant). Con
    `incluir_eliminados` se encuentra también uno que borraron del directorio: el que un
    flete ya tenía guardado sigue siendo su cliente, y sin esto ese flete no se podía
    corregir ni abrir su detalle en la cartera (un 404 «Cliente no encontrado» siempre)."""
    cliente = db.scalars(
        ClienteRepository(db, empresa_id)
        .base_query(incluir_eliminados=incluir_eliminados)
        .where(Cliente.id == cliente_id)
    ).first()
    if cliente is None:
        raise NotFoundError("Cliente no encontrado")
    return cliente


def _bloquear_fletes(db, empresa_id: uuid.UUID, *criterios: Any) -> list[ViajeServicio]:
    """Relee los fletes con SELECT ... FOR UPDATE antes de mirar o tocar su `abonado`.

    Sin esto dos abonos a la vez sobre el mismo flete (dos pestañas, el dueño y el chofer)
    se pisan: los dos leen el `abonado` viejo, los dos pasan la guardia del saldo, quedan
    DOS filas de abono y el `abonado` dice uno solo. La caja suma las filas y la cartera la
    columna: el cobro sale doble en la caja y la cartera dice que no se debe nada. Lo mismo
    entre un abono y la edición, la anulación o el borrado que miran `abonado` para dejarse
    hacer: el segundo espera al primero y decide con lo que el primero dejó.

    Los mismos dos detalles de `_bloquear` en reventa: `populate_existing` (sin él
    SQLAlchemy devuelve el objeto que ya tenía en memoria, con los valores de ANTES de
    esperar el candado) y que las relaciones del flete sean selectin y no joined (con un
    LEFT JOIN de por medio Postgres rechaza el FOR UPDATE con 0A000). En orden de id, para
    que dos que toman varios no se esperen el uno al otro para siempre. SQLite descarta el
    FOR UPDATE en silencio: la suite no delata nada de esto."""
    return list(
        db.scalars(
            select(ViajeServicio)
            .where(
                ViajeServicio.empresa_id == empresa_id,
                ViajeServicio.deleted_at.is_(None),
                *criterios,
            )
            .order_by(ViajeServicio.id)
            .execution_options(populate_existing=True)
            .with_for_update()
        ).all()
    )


def _estado_pago(valor_total: Decimal, abonado: Decimal) -> str:
    if abonado <= CERO:
        return ESTADO_SERVICIO_PENDIENTE
    return ESTADO_SERVICIO_PAGADA if abonado >= valor_total else ESTADO_SERVICIO_PARCIAL


def _resolver_pagador(
    data: dict[str, Any],
    actual: Any = None,
    conductor_del_viaje: str | None = None,
) -> None:
    """Deja en `data` quién puso la plata de un egreso, ya validado y normalizado.

    Sin `actual` (crear) lo no dicho es 'caja'. Con `actual` (editar) lo no dicho
    conserva lo guardado, y si la edición no toca ninguno de los dos campos no se
    mete nada: un cliente que no sabe de esto no puede borrar el pagador por descuido.

    Si pagó el chofer hace falta su nombre (de ahí se sabe a quién se le debe): el que
    escriban, o el conductor del viaje cuando el gasto es de un viaje. Si quedó fiado
    ('proveedor') hace falta a quién se le quedó debiendo, y ese nombre lo tienen que
    escribir: el conductor del viaje NO es el proveedor. Si pagó la caja o la quesera,
    el nombre no aplica y se limpia.

    Al editar, el nombre guardado solo se conserva si el pagador sigue siendo el mismo:
    pasar un gasto del chofer a fiado no puede dejar al chofer como el proveedor.
    """
    if actual is not None and "pagado_por" not in data and "pagado_por_nombre" not in data:
        return
    pagador = data.get("pagado_por") if "pagado_por" in data else (
        actual.pagado_por if actual is not None else PAGADOR_CAJA
    )
    pagador = pagador or PAGADOR_CAJA
    if pagador in PAGADORES_CON_NOMBRE:
        if "pagado_por_nombre" in data:
            nombre = data.get("pagado_por_nombre")
        elif actual is not None and (actual.pagado_por or PAGADOR_CAJA) == pagador:
            nombre = actual.pagado_por_nombre
        else:
            nombre = None
        nombre = normalizar_nombre(nombre)
        if pagador == PAGADOR_CONDUCTOR:
            nombre = nombre or normalizar_nombre(conductor_del_viaje)
        if not nombre:
            raise BusinessError(
                MENSAJE_FALTA_CHOFER if pagador == PAGADOR_CONDUCTOR else MENSAJE_FALTA_PROVEEDOR
            )
        data["pagado_por_nombre"] = nombre
    else:
        data["pagado_por_nombre"] = None
    data["pagado_por"] = pagador


def _puso_otro(egreso: Any) -> bool:
    """El egreso lo pagó el chofer o la quesera, o quedó fiado con un proveedor (y por
    eso la turbo les debe)."""
    return (egreso.pagado_por or PAGADOR_CAJA) != PAGADOR_CAJA


def _cuidar_deuda(
    db, ctx, egreso: Any, *vehiculo_ids: uuid.UUID | None
) -> AbstractContextManager[None]:
    """Cambiar o borrar un egreso que puso otro (o que quedó fiado) puede dejar a la turbo
    habiéndole pagado de más a esa persona o a ese proveedor: se vigila (ver
    `sin_dejar_deudas_en_negativo`). Uno pagado por la caja no toca ninguna deuda, y ahí
    no se gasta ni una consulta."""
    if not _puso_otro(egreso):
        return nullcontext()
    return sin_dejar_deudas_en_negativo(db, ctx, egreso.vehiculo_id, *vehiculo_ids)


def _actualizar_odometro(vehiculo: Vehiculo, odometro: Decimal | None) -> None:
    """El odómetro del vehículo solo SUBE: al finalizar un viaje o registrar un
    mantenimiento/gasto con odómetro mayor. Un dato menor no lo baja (sería un
    registro viejo); la corrección manual va por el PUT del vehículo."""
    if odometro is not None and Decimal(odometro) > Decimal(vehiculo.odometro_actual or CERO):
        vehiculo.odometro_actual = Decimal(odometro)


class VehiculoService(BaseService[Vehiculo]):
    repository_cls = VehiculoRepository
    modulo = "transporte"

    @staticmethod
    def _normalizar_placa(data: dict[str, Any]) -> dict[str, Any]:
        """La placa se guarda sin espacios y en mayúsculas: "abc 123" y
        "ABC123" son el mismo vehículo y deben chocar con la restricción."""
        if data.get("placa"):
            data["placa"] = "".join(data["placa"].split()).upper()
        return data

    def crear(self, payload: Any) -> Vehiculo:
        data = self._normalizar_placa(payload.model_dump(exclude_unset=True))
        if self.repo.exists_where(Vehiculo.placa == data["placa"]):
            raise ConflictError(f"Ya existe un vehículo con la placa {data['placa']}")
        return super().crear(data)

    def actualizar(self, entity_id: uuid.UUID, payload: Any) -> Vehiculo:
        data = payload.model_dump(exclude_unset=True) if not isinstance(payload, dict) else dict(payload)
        data = self._normalizar_placa(data)
        if data.get("placa") and self.repo.exists_where(
            Vehiculo.placa == data["placa"], exclude_id=entity_id
        ):
            raise ConflictError(f"Ya existe un vehículo con la placa {data['placa']}")
        if "pago_conductor_se_debe_desde" in data:
            vehiculo = self.repo.get_or_fail(entity_id)
            if data["pago_conductor_se_debe_desde"] != vehiculo.pago_conductor_se_debe_desde:
                # Mover la fecha cambia qué pagos de viajes se le deben al conductor: si
                # ya se le pagaron, no pueden dejar de debérsele
                with sin_dejar_deudas_en_negativo(self.db, self.ctx, entity_id):
                    return super().actualizar(entity_id, data)
        return super().actualizar(entity_id, data)

    def validar_eliminar(self, obj: Vehiculo) -> None:
        if ViajeRepository(self.db, self.ctx.empresa_id).exists_where(
            Viaje.vehiculo_id == obj.id
        ):
            raise BusinessError(
                "No se puede eliminar un vehículo con viajes registrados"
            )
        tipos_vivos = set(
            self.db.scalars(
                select(MovimientoTurbo.tipo)
                .where(
                    MovimientoTurbo.empresa_id == self.ctx.empresa_id,
                    MovimientoTurbo.vehiculo_id == obj.id,
                    MovimientoTurbo.deleted_at.is_(None),
                )
                .distinct()
            )
        )
        if tipos_vivos:
            # El mensaje nombra SOLO lo que la cuenta tiene: decirle "préstamos o pagos" a
            # un vehículo que solo tiene un aporte (o un retiro, o ajustes) lo manda a buscar
            # movimientos que no existen.
            nombres = [nombre for tipo, nombre in NOMBRES_DE_MOVIMIENTO if tipo in tipos_vivos]
            if tipos_vivos & set(TIPOS_AJUSTE):
                nombres.append("ajustes para cuadrar con el banco")
            que = "esos ajustes" if tipos_vivos <= set(TIPOS_AJUSTE) else "esos movimientos"
            raise BusinessError(
                f"No se puede eliminar un vehículo con {_enumerar(nombres) or 'movimientos'} "
                f"en su cuenta; elimine primero {que}"
            )
        # Un gasto general (sin viaje), un mantenimiento o un documento es plata que salió
        # (o que la turbo debe): borrar el vehículo la haría desaparecer de la cuenta del
        # vehículo pero NO de la cuenta de todos los vehículos ni del resumen, y nadie
        # sabría por qué no cuadra. Da igual quién lo pagó; si lo puso otro o quedó fiado,
        # el mensaje dice además que esa plata se debe.
        egresos = [
            hecho
            for hecho in CajaRepository(self.db, self.ctx.empresa_id).hechos(None, obj.id)
            if hecho.tipo == HECHO_EGRESO
        ]
        if any(hecho.pagador != PAGADOR_CAJA for hecho in egresos):
            raise BusinessError(
                "No se puede eliminar un vehículo con gastos, mantenimientos o documentos "
                "que pagó el chofer o la quesera, o que quedaron fiados: la turbo debe esa "
                "plata. Elimine primero esos registros"
            )
        if egresos:
            rubros = {hecho.rubro for hecho in egresos}
            clases = [
                clase
                for clase, hay in (
                    ("gastos", any(rubro not in RUBROS_NO_GASTO for rubro in rubros)),
                    ("mantenimientos", RUBRO_MANTENIMIENTO in rubros),
                    ("documentos", RUBRO_DOCUMENTO in rubros),
                )
                if hay
            ]
            # Pasarlos a otro vehículo solo se ofrece si la pantalla lo permite: un
            # mantenimiento o un documento se edita con su vehículo; un gasto general no.
            como = (
                "Elimine primero esos registros"
                if "gastos" in clases
                else "Elimine primero esos registros o páselos a otro vehículo"
            )
            raise BusinessError(
                f"No se puede eliminar un vehículo con {_enumerar(clases) or 'egresos'} "
                "pagados por la caja: esa plata seguiría contando en la caja y en el resumen "
                f"de todos los vehículos sin un vehículo que la explique. {como}"
            )


class ViajeService(BaseService[Viaje]):
    repository_cls = ViajeRepository
    modulo = "transporte"

    def _vehiculos(self) -> VehiculoRepository:
        return VehiculoRepository(self.db, self.ctx.empresa_id)

    @staticmethod
    def _validar_coherencia(
        fecha_salida: date,
        fecha_regreso: date | None,
        odometro_salida: Decimal | None,
        odometro_regreso: Decimal | None,
    ) -> None:
        if fecha_regreso is not None and fecha_regreso < fecha_salida:
            raise BusinessError("La fecha de regreso no puede ser anterior a la de salida")
        if (
            odometro_salida is not None
            and odometro_regreso is not None
            and Decimal(odometro_regreso) < Decimal(odometro_salida)
        ):
            raise BusinessError("El odómetro de regreso no puede ser menor que el de salida")

    def crear(self, payload: Any) -> Viaje:
        data = payload.model_dump(exclude_unset=True)
        self._vehiculos().get_or_fail(data["vehiculo_id"])
        # Serializa la numeración por empresa, igual que ventas: sin esto dos viajes creados
        # a la vez leen el mismo max(numero) y el segundo revienta en el índice único
        # (uq_viaje_numero) con un 500, y el viaje que se digitó no queda guardado.
        # FOR NO KEY UPDATE (key_share=True): choca consigo mismo y con el de ventas, así que
        # la numeración sigue en fila, pero NO con el FOR KEY SHARE que toma cualquier INSERT
        # con empresa_id: un pago o un cuadre que ya bloqueó el vehículo no queda trancado
        # en un ciclo con la creación del viaje.
        self.db.execute(
            select(Empresa.id)
            .where(Empresa.id == self.ctx.empresa_id)
            .with_for_update(key_share=True)
        )
        data["numero"] = self.repo.siguiente_numero()
        data["estado"] = ESTADO_VIAJE_EN_CURSO
        return super().crear(data)

    def actualizar(self, entity_id: uuid.UUID, payload: Any) -> Viaje:
        viaje = self.repo.get_or_fail(entity_id)
        if viaje.estado == ESTADO_VIAJE_ANULADO:
            raise BusinessError("No se puede modificar un viaje anulado")
        if viaje.estado == ESTADO_VIAJE_FINALIZADO:
            raise BusinessError("El viaje está finalizado: reábralo para corregirlo")
        data = payload.model_dump(exclude_unset=True) if not isinstance(payload, dict) else dict(payload)
        cambia_vehiculo = bool(data.get("vehiculo_id")) and data["vehiculo_id"] != viaje.vehiculo_id
        if cambia_vehiculo:
            self._vehiculos().get_or_fail(data["vehiculo_id"])
        if cambia_vehiculo or "conductor_nombre" in data:
            # Los viáticos se miran con la cuenta tomada y el viaje releído: una entrega que
            # llega a la vez no se muda con el viaje a la caja de otro vehículo (ni queda a
            # nombre de nadie)
            bloquear_cuenta(self.db, self.ctx, [viaje.vehiculo_id, data.get("vehiculo_id")])
            viaje = self._releer(entity_id)
        if cambia_vehiculo:
            if viaje.gastos_vigentes:
                raise BusinessError(
                    "No se puede cambiar el vehículo de un viaje con gastos registrados"
                )
            if viaje.viaticos_vigentes:
                raise BusinessError(MENSAJE_VEHICULO_CON_VIATICOS)
        if (
            "conductor_nombre" in data
            and not normalizar_nombre(data["conductor_nombre"])
            and viaje.tiene_viaticos
        ):
            # Cambiarlo por otro sí se puede: lo de los viáticos pasa a su nombre
            raise BusinessError(MENSAJE_QUITAR_CONDUCTOR_CON_VIATICOS)
        self._validar_coherencia(
            data.get("fecha_salida") or viaje.fecha_salida,
            data["fecha_regreso"] if "fecha_regreso" in data else viaje.fecha_regreso,
            data["odometro_salida"] if "odometro_salida" in data else viaje.odometro_salida,
            data["odometro_regreso"] if "odometro_regreso" in data else viaje.odometro_regreso,
        )
        salida_anterior = viaje.fecha_salida
        with self._cuidar_pago_debido(viaje, data):
            viaje = super().actualizar(entity_id, data)
        if viaje.fecha_salida != salida_anterior:
            self._mover_pagos_de_contado(viaje, salida_anterior)
        return viaje

    def _cuidar_pago_debido(
        self, viaje: Viaje, data: dict[str, Any]
    ) -> AbstractContextManager[None]:
        """Cambiar el pago, el conductor, la fecha de salida o el vehículo de un viaje
        cuyo pago se le queda debiendo al conductor (o que pasa a debérsele) mueve esa
        deuda: si ya se le pagó, no puede quedar en negativo."""
        campos = ("pago_conductor", "conductor_nombre", "fecha_salida", "vehiculo_id")
        if not any(c in data for c in campos):
            return nullcontext()
        vehiculos = {viaje.vehiculo_id, data.get("vehiculo_id") or viaje.vehiculo_id}
        if not any(
            self._vehiculos().get_or_fail(v).pago_conductor_se_debe_desde is not None
            for v in vehiculos
        ):
            return nullcontext()
        return sin_dejar_deudas_en_negativo(self.db, self.ctx, *vehiculos)

    def _releer(self, viaje_id: uuid.UUID) -> Viaje:
        """El viaje como quedó en la base DESPUÉS de esperar la cuenta (`bloquear_cuenta`):
        `populate_existing` hace que lo que ya estaba en memoria (también sus gastos y sus
        viáticos) se vuelva a leer. Si lo borraron mientras tanto, no existe."""
        viaje = self.db.scalars(
            self.repo.base_query()
            .where(Viaje.id == viaje_id)
            .execution_options(populate_existing=True)
        ).one_or_none()
        if viaje is None:
            raise NotFoundError("Viaje no encontrado")
        return viaje

    @staticmethod
    def _mover_pagos_de_contado(viaje: Viaje, salida_anterior: date) -> None:
        """El pago de contado se registra el día que sale el viaje: si corrigen esa
        fecha, el cobro se va con ella. Sin esto la plata de la caja quedaba en el día
        equivocado (el flete se cobró el día que salió, no el que se había digitado mal).
        Solo se mueven los pagos de contado que seguían en la fecha vieja: un abono
        digitado a mano por otra fecha se respeta."""
        for servicio in viaje.servicios_vigentes:
            for abono in servicio.abonos:
                if (
                    abono.observaciones == OBSERVACION_PAGO_DE_CONTADO
                    and abono.fecha == salida_anterior
                    and abono.deleted_at is None
                ):
                    abono.fecha = viaje.fecha_salida

    # Lo fija `eliminar` mientras dura un borrado confirmado "con sus abonos"; el resto del
    # tiempo (y por omisión) un viaje con plata recibida NO se borra.
    _eliminar_con_abonos = False

    @staticmethod
    def _cobrado_de(viaje: Viaje) -> Decimal:
        return sum((Decimal(s.abonado) for s in viaje.servicios_vigentes), CERO)

    def validar_eliminar(self, obj: Viaje) -> None:
        if obj.tiene_viaticos:
            # Ni con la confirmación de los abonos: las entregas y devoluciones fueron
            # plata de la caja, y borrar el viaje las sacaría de la cuenta
            if obj.estado == ESTADO_VIAJE_ANULADO:
                raise BusinessError(
                    mensaje_eliminar_viaje_anulado_con_viaticos(
                        normalizar_nombre(obj.conductor_nombre) or "el conductor",
                        obj.viaticos_entregados,
                        obj.viaticos_pasados,
                    )
                )
            raise BusinessError(MENSAJE_ELIMINAR_VIAJE_CON_VIATICOS)
        if not self._eliminar_con_abonos and self._cobrado_de(obj) > CERO:
            raise BusinessError(
                f"Este viaje tiene {pesos(self._cobrado_de(obj))} cobrados en abonos: es plata "
                "recibida y no se borra por descuido. Elimine primero los abonos, o elimine "
                "el viaje confirmando que se borran también sus abonos"
            )

    def eliminar(self, entity_id: uuid.UUID, con_abonos: bool = False) -> None:
        """Borra el viaje (queda inactivo, no se pierde de la base). Con abonos solo si se
        pide expresamente (`con_abonos`): ese cobro deja de contar en la caja y en la cartera,
        porque todo lo de plata ignora los viajes borrados, y queda anotado en la auditoría."""
        viaje = self.repo.get_or_fail(entity_id)
        # Lo cobrado se lee con los fletes tomados: un abono que llega a la vez no se cuela
        # entre esta lectura y el borrado (ver `_bloquear_fletes`).
        _bloquear_fletes(self.db, self.ctx.empresa_id, ViajeServicio.viaje_id == viaje.id)
        # Y los viáticos con la cuenta tomada (fletes, luego cuenta: el mismo orden de
        # `_cuidar_deudas`): una entrega que llega a la vez no se cuela entre la lectura y
        # el borrado
        bloquear_cuenta(self.db, self.ctx, [viaje.vehiculo_id])
        viaje = self._releer(entity_id)
        cobrado = self._cobrado_de(viaje)
        self._eliminar_con_abonos = con_abonos
        try:
            with self._cuidar_deudas(viaje):
                super().eliminar(entity_id)
        finally:
            self._eliminar_con_abonos = False
        if con_abonos and cobrado > CERO:
            self._audit("editar", viaje.id, None, {"eliminado_con_abonos_por": float(cobrado)})

    def _cuidar_deudas(self, viaje: Viaje) -> AbstractContextManager[None]:
        """Anular o borrar el viaje saca de la cuenta los gastos que puso el chofer o la
        quesera, o que quedaron fiados con un proveedor, y el pago del conductor si se le
        quedó debiendo: si ya se les había pagado, la deuda quedaría en negativo."""
        if any(_puso_otro(g) for g in viaje.gastos_vigentes) or (
            viaje.pago_conductor_se_debe and (viaje.pago_conductor or CERO) > CERO
        ):
            return sin_dejar_deudas_en_negativo(self.db, self.ctx, viaje.vehiculo_id)
        return nullcontext()

    def finalizar(self, viaje_id: uuid.UUID, payload: Any) -> Viaje:
        viaje = self.repo.get_or_fail(viaje_id)
        if viaje.estado != ESTADO_VIAJE_EN_CURSO:
            raise BusinessError("Solo se puede finalizar un viaje en curso")
        # Sin fecha, la de HOY en Colombia: el servidor corre en UTC y desde las 7 p. m.
        # su `date.today()` ya es mañana (el viaje quedaba con un regreso que no ha pasado)
        fecha_regreso = payload.fecha_regreso or hoy_colombia()
        self._validar_coherencia(
            viaje.fecha_salida, fecha_regreso, viaje.odometro_salida, payload.odometro_regreso
        )
        antes = {"estado": viaje.estado}
        viaje.fecha_regreso = fecha_regreso
        if payload.odometro_regreso is not None:
            viaje.odometro_regreso = Decimal(payload.odometro_regreso)
            _actualizar_odometro(viaje.vehiculo, viaje.odometro_regreso)
        viaje.estado = ESTADO_VIAJE_FINALIZADO
        viaje.updated_by = self.ctx.user_id
        self.db.flush()
        self._audit("editar", viaje.id, antes, {"estado": viaje.estado})
        return viaje

    def reabrir(self, viaje_id: uuid.UUID) -> Viaje:
        """Volver a en curso para corregir servicios o gastos de un viaje
        finalizado (los abonos nunca se bloquean: la cartera se cobra después)."""
        viaje = self.repo.get_or_fail(viaje_id)
        if viaje.estado != ESTADO_VIAJE_FINALIZADO:
            raise BusinessError("Solo se puede reabrir un viaje finalizado")
        antes = {"estado": viaje.estado}
        viaje.estado = ESTADO_VIAJE_EN_CURSO
        viaje.updated_by = self.ctx.user_id
        self.db.flush()
        self._audit("editar", viaje.id, antes, {"estado": viaje.estado})
        return viaje

    def anular(self, viaje_id: uuid.UUID) -> Viaje:
        """Anula el viaje y sus servicios en cascada. Exige cero abonos: si hay
        plata recibida hay que devolverla (eliminar los abonos) primero."""
        viaje = self.repo.get_or_fail(viaje_id)
        if viaje.estado == ESTADO_VIAJE_ANULADO:
            raise BusinessError("El viaje ya está anulado")
        # Los abonos se miran con los fletes tomados (ver `_bloquear_fletes`)
        _bloquear_fletes(self.db, self.ctx.empresa_id, ViajeServicio.viaje_id == viaje.id)
        if any(Decimal(s.abonado) > CERO for s in viaje.servicios_vigentes):
            raise BusinessError("No se puede anular un viaje con abonos registrados")
        # Los viáticos, con la cuenta tomada y el viaje releído (fletes, luego cuenta). Sus
        # entregas y devoluciones SIGUEN en la caja después de anular: fueron plata de
        # verdad. Por eso no se anula con gastos de viáticos (si el viaje se hizo, se
        # finaliza) ni con plata que el conductor todavía tiene.
        bloquear_cuenta(self.db, self.ctx, [viaje.vehiculo_id])
        viaje = self._releer(viaje_id)
        if viaje.viaticos_gastados > CERO:
            raise BusinessError(
                mensaje_anular_con_gastos_de_viaticos(
                    viaje.viaticos_gastados,
                    viaje.viaticos_entregados - viaje.viaticos_devueltos,
                )
            )
        if viaje.viaticos_por_devolver > CERO:
            raise BusinessError(
                mensaje_anular_con_viaticos_sin_devolver(
                    normalizar_nombre(viaje.conductor_nombre) or "el conductor",
                    viaje.viaticos_por_devolver,
                )
            )
        antes = {"estado": viaje.estado}
        with self._cuidar_deudas(viaje):
            for servicio in viaje.servicios_vigentes:
                if servicio.estado != ESTADO_SERVICIO_ANULADA:
                    servicio.estado = ESTADO_SERVICIO_ANULADA
                    servicio.updated_by = self.ctx.user_id
            viaje.estado = ESTADO_VIAJE_ANULADO
            viaje.updated_by = self.ctx.user_id
            self.db.flush()
        self._audit("editar", viaje.id, antes, {"estado": viaje.estado})
        return viaje

    def listar_filtrado(
        self, params: PageParams, *, search: str | None, estado: str | None,
        vehiculo_id: uuid.UUID | None, desde: date | None, hasta: date | None,
    ) -> tuple[list[Viaje], int]:
        extra = []
        if desde:
            extra.append(Viaje.fecha_salida >= desde)
        if hasta:
            extra.append(Viaje.fecha_salida <= hasta)
        return self.repo.list_paginated(
            params, search=search, estado=estado,
            filters={"vehiculo_id": vehiculo_id}, extra_criteria=extra,
        )


class ViajeServicioService(BaseService[ViajeServicio]):
    repository_cls = ViajeServicioRepository
    modulo = "transporte"

    def _viajes(self) -> ViajeRepository:
        return ViajeRepository(self.db, self.ctx.empresa_id)

    @staticmethod
    def _exigir_en_curso(viaje: Viaje) -> None:
        """Con el viaje finalizado se bloquea tocar servicios y gastos (se
        reabre para corregir); los abonos NO pasan por aquí a propósito."""
        if viaje.estado == ESTADO_VIAJE_ANULADO:
            raise BusinessError("El viaje está anulado")
        if viaje.estado == ESTADO_VIAJE_FINALIZADO:
            raise BusinessError(
                "El viaje está finalizado: reábralo para modificar sus servicios"
            )

    @staticmethod
    def _servicio_de(viaje: Viaje, servicio_id: uuid.UUID) -> ViajeServicio:
        servicio = next(
            (s for s in viaje.servicios_vigentes if s.id == servicio_id), None
        )
        if servicio is None:
            raise NotFoundError("Servicio no encontrado en este viaje")
        return servicio

    def _bloquear(self, servicio_id: uuid.UUID) -> ViajeServicio:
        """El flete releído y tomado (FOR UPDATE) hasta que termine la transacción: lo que
        se decida sobre su `abonado` se decide con lo último guardado (ver
        `_bloquear_fletes`). Si ya estaba en memoria, es ESE mismo objeto, refrescado."""
        fletes = _bloquear_fletes(self.db, self.ctx.empresa_id, ViajeServicio.id == servicio_id)
        if not fletes:
            raise NotFoundError("ViajeServicio no encontrado")
        return fletes[0]

    @staticmethod
    def _exigir_viaje_vivo(servicio: ViajeServicio, que_no: str) -> None:
        """Borrar un viaje no toca sus fletes, pero toda la plata (la caja, la cartera, el
        resumen) ignora los de un viaje borrado: un abono ahí era un cobro que la pantalla
        daba por guardado y que no aparecía en ninguna parte."""
        if servicio.viaje.deleted_at is not None:
            raise BusinessError(f"El viaje de este flete fue eliminado: {que_no}")

    # ------------------------------------------------- varios productos (líneas)
    def _serializar(self, servicio: ViajeServicio) -> dict[str, Any]:
        """Lo que se anota en la bitácora: las columnas del servicio y, SOLO si tiene
        productos, la lista de ellos. Así el cambio de líneas queda en el mismo renglón
        de la bitácora que el resto del servicio, y la de un servicio sin líneas es la
        de siempre (ni una llave de más)."""
        datos = serialize_entity(servicio)
        if servicio.lineas:
            datos["lineas"] = [
                {
                    "orden": linea.orden,
                    "descripcion": linea.descripcion,
                    "unidad": linea.unidad,
                    "cantidad": float(linea.cantidad),
                    "precio_unitario": float(linea.precio_unitario),
                    "valor": float(linea.valor),
                }
                for linea in servicio.lineas
            ]
        return datos

    @staticmethod
    def _descripcion_de_lineas(lineas: list[dict[str, Any]]) -> str:
        """Las descripciones DISTINTAS (sin repetir "Tomate" y "tomate") unidas con
        " + ", cortadas a 200 caracteres y con "…" al final si hubo que cortar."""
        vistas: set[str] = set()
        partes: list[str] = []
        for linea in lineas:
            descripcion = linea["descripcion"]
            if descripcion.casefold() not in vistas:
                vistas.add(descripcion.casefold())
                partes.append(descripcion)
        texto = " + ".join(partes)
        if len(texto) > MAXIMO_DESCRIPCION_SERVICIO:
            texto = texto[: MAXIMO_DESCRIPCION_SERVICIO - 1] + "…"
        return texto

    def _derivar_de_lineas(self, lineas: list[dict[str, Any]]) -> dict[str, Any]:
        """Del listado de productos sale TODO lo que el servicio guarda:

        - valor de cada línea = cantidad × precio, redondeado a centavos con el mismo
          `quantize` del servicio por kilo; el total es la suma EXACTA de esos valores
          (se suman los ya redondeados: lo que se ve en cada renglón es lo que se cobra);
        - kilos = suma de las cantidades de las líneas en 'kg' (nulo si no hay ninguna);
        - una sola línea y en kilos queda IDÉNTICA a un servicio por kilo de siempre
          (tipo_cobro 'por_kilo', con su tarifa); cualquier otra combinación es
          'precio_fijo' y sin tarifa por kilo.
        """
        # `model_dump(exclude_unset=True)` deja por fuera lo que el cliente no mandó de cada
        # línea (la unidad y la cantidad tienen valor por omisión): se completan aquí.
        lineas = [
            {
                "descripcion": linea["descripcion"],
                "unidad": linea.get("unidad", UNIDAD_KG),
                "cantidad": linea.get("cantidad", UNO),
                "precio_unitario": linea["precio_unitario"],
            }
            for linea in lineas
        ]
        armadas: list[ViajeServicioLinea] = []
        total = CERO
        kilos = CERO
        hay_kilos = False
        for orden, linea in enumerate(lineas, start=1):
            cantidad = Decimal(linea["cantidad"])
            precio = Decimal(linea["precio_unitario"])
            valor = (cantidad * precio).quantize(DOS_DECIMALES)
            if valor > MAXIMO_PLATA:
                raise BusinessError(
                    f"El valor de «{linea['descripcion']}» es demasiado grande: "
                    "revise la cantidad y el precio"
                )
            total += valor
            if linea["unidad"] == UNIDAD_KG:
                hay_kilos = True
                kilos += cantidad
            armadas.append(
                ViajeServicioLinea(
                    orden=orden, descripcion=linea["descripcion"], unidad=linea["unidad"],
                    cantidad=cantidad, precio_unitario=precio, valor=valor,
                    created_by=self.ctx.user_id, updated_by=self.ctx.user_id,
                )
            )
        if total <= CERO:
            raise BusinessError("El valor del flete debe ser mayor que cero")
        if total > MAXIMO_PLATA:
            raise BusinessError(
                "El valor total del flete es demasiado grande: revise las cantidades y los precios"
            )
        if hay_kilos and kilos > MAXIMO_KILOS:
            raise BusinessError("Los kilos del flete son demasiados: revise las cantidades")
        una_sola_en_kilos = len(lineas) == 1 and lineas[0]["unidad"] == UNIDAD_KG
        if una_sola_en_kilos and Decimal(lineas[0]["precio_unitario"]) > MAXIMO_KILOS:
            raise BusinessError("El precio por kilo es demasiado grande: revise el precio")
        return {
            "lineas": armadas,
            "valor_total": total,
            "kilos": kilos if hay_kilos else None,
            "tarifa_kilo": Decimal(lineas[0]["precio_unitario"]) if una_sola_en_kilos else None,
            "tipo_cobro": COBRO_POR_KILO if una_sola_en_kilos else COBRO_PRECIO_FIJO,
            "descripcion": self._descripcion_de_lineas(lineas),
        }

    def _resolver(
        self,
        data: dict[str, Any],
        viaje: Viaje,
        actual: ViajeServicio | None = None,
        de_contado: bool = False,
    ) -> dict[str, Any]:
        """Aplica las reglas del servicio y calcula el valor total. Con `actual`
        (edición) los campos que no vienen conservan el valor guardado."""

        def vigente(campo: str, defecto: Any = None) -> Any:
            if campo in data:
                return data[campo]
            if actual is not None:
                return getattr(actual, campo)
            return defecto

        es_interno = bool(vigente("es_interno", False))
        data["es_interno"] = es_interno
        # Un `lineas: null` explícito es lo mismo que no mandarlas
        lineas_nuevas = data.pop("lineas", None)
        lineas_guardadas = actual is not None and bool(actual.lineas)
        # Qué campos de cobro trajo el payload (ANTES de que más abajo se rellenen)
        cobro_enviado = [
            campo for campo in CAMPOS_DE_COBRO_DEL_SERVICIO if data.get(campo) is not None
        ]
        if es_interno and (lineas_nuevas is not None or lineas_guardadas):
            raise BusinessError(
                "El queso propio se registra por kilos: no lleva varios productos"
            )
        tipo_cobro = vigente("tipo_cobro", COBRO_POR_KILO)
        if es_interno:
            # Queso propio: se valora a tarifa por kilo para medir la
            # rentabilidad real del viaje, pero no es plata que entre.
            if de_contado:
                raise BusinessError(
                    "Un servicio interno (queso propio) no genera cobro: "
                    "no puede ir pagado de contado"
                )
            if data.get("cliente_id") or data.get("cliente_nombre"):
                raise BusinessError("Un servicio interno (queso propio) no lleva cliente")
            tipo_cobro = COBRO_POR_KILO
            data["cliente_id"] = None
            data["cliente_nombre"] = None
        data["tipo_cobro"] = tipo_cobro

        if lineas_nuevas is not None:
            # VARIOS PRODUCTOS: el servidor deriva el cobro; lo que el payload traiga en
            # tipo_cobro/kilos/tarifa_kilo/valor_total/descripcion se IGNORA.
            data.update(self._derivar_de_lineas(lineas_nuevas))
        elif lineas_guardadas:
            # Un servicio con productos no se edita por los campos de cobro: se cambian
            # sus productos. Una edición de solo cliente, sentido u observaciones sigue
            # valiendo y NO toca las líneas ni el cobro. (Un nulo no cambia nada.)
            if cobro_enviado:
                raise BusinessError(
                    "Este servicio tiene varios productos: edítelos desde la lista de productos"
                )
            for campo in CAMPOS_DE_COBRO_DEL_SERVICIO:
                data[campo] = getattr(actual, campo)
        elif tipo_cobro == COBRO_POR_KILO:
            kilos = vigente("kilos")
            if kilos is None or Decimal(kilos) <= CERO:
                raise BusinessError("Un servicio por kilo exige los kilos transportados")
            tarifa = vigente("tarifa_kilo")
            if tarifa is None:
                tarifa = viaje.vehiculo.tarifa_kilo
            if Decimal(tarifa) <= CERO:
                raise BusinessError(
                    "Defina la tarifa por kilo (el vehículo no tiene tarifa base)"
                )
            data["kilos"] = Decimal(kilos)
            data["tarifa_kilo"] = Decimal(tarifa)
            data["valor_total"] = (Decimal(kilos) * Decimal(tarifa)).quantize(DOS_DECIMALES)
            # Los kilos y la tarifa caben cada uno en su columna, pero el producto puede no
            # caber en la de la plata (un cero de más): en Postgres sería un 500 sin decir qué
            # cifra está mal. Igual que `_derivar_de_lineas`.
            if data["valor_total"] > MAXIMO_PLATA:
                raise BusinessError(
                    "El valor del flete es demasiado grande: revise los kilos y la tarifa"
                )
        else:
            valor_total = vigente("valor_total")
            if valor_total is None or Decimal(valor_total) <= CERO:
                raise BusinessError("Un servicio a precio fijo exige el valor acordado")
            data["valor_total"] = Decimal(valor_total)

        if not es_interno:
            cliente_id = vigente("cliente_id")
            cliente_nombre = vigente("cliente_nombre")
            if not cliente_id and not cliente_nombre:
                raise BusinessError(
                    "El servicio necesita un cliente: uno del directorio o el "
                    "nombre del ocasional"
                )
            if cliente_id:
                # Valida que exista Y que sea de esta empresa (aísla el tenant). El que el
                # flete ya tenía guardado se encuentra aunque después lo hayan borrado del
                # directorio: si no, ese flete no se podía corregir nunca más (ni sus
                # observaciones). Uno NUEVO sí tiene que estar vivo.
                cliente = _buscar_cliente(
                    self.db, self.ctx.empresa_id, cliente_id,
                    incluir_eliminados=actual is not None and cliente_id == actual.cliente_id,
                )
                # Se guarda el nombre como quedó en el directorio para mostrarlo
                # sin otra vuelta a la base
                if "cliente_id" in data and not data.get("cliente_nombre"):
                    data["cliente_nombre"] = cliente.nombre
            else:
                if "cliente_nombre" in data:
                    # Sin espacios de sobra: «Don  Pedro» y «Don Pedro» son el mismo
                    # ocasional y la cartera los agrupa por su nombre
                    data["cliente_nombre"] = normalizar_nombre(cliente_nombre)
                abonado = Decimal(actual.abonado) if actual is not None else CERO
                if not de_contado and Decimal(data["valor_total"]) > abonado:
                    raise BusinessError(
                        "Un servicio a crédito exige un cliente del directorio; "
                        "los ocasionales pagan de contado"
                    )
        return data

    # Igual que `BaseService.crear` / `actualizar`, salvo que la bitácora lleva también los
    # productos del flete (ver `_serializar`). Solo las usan `crear_en_viaje` y
    # `actualizar_en_viaje`.
    def crear(self, payload: BaseModel | dict[str, Any]) -> ViajeServicio:
        data = (
            payload.model_dump(exclude_unset=True)
            if isinstance(payload, BaseModel) else dict(payload)
        )
        self.validar_crear(data)
        servicio = self.repo.create(self._prepare_create_data(data))
        self._audit("crear", servicio.id, None, self._serializar(servicio))
        return servicio

    def actualizar(
        self, entity_id: uuid.UUID, payload: BaseModel | dict[str, Any]
    ) -> ViajeServicio:
        servicio = self.repo.get_or_fail(entity_id)
        data = (
            payload.model_dump(exclude_unset=True)
            if isinstance(payload, BaseModel) else dict(payload)
        )
        self.validar_actualizar(servicio, data)
        antes = self._serializar(servicio)
        data["updated_by"] = self.ctx.user_id
        servicio = self.repo.update(servicio, data)
        self._audit("editar", servicio.id, antes, self._serializar(servicio))
        return servicio

    def crear_en_viaje(self, viaje_id: uuid.UUID, payload: Any) -> ViajeServicio:
        viaje = self._viajes().get_or_fail(viaje_id)
        self._exigir_en_curso(viaje)
        data = payload.model_dump(exclude_unset=True)
        de_contado = data.pop("pagado_de_contado", False)
        data = self._resolver(data, viaje, de_contado=de_contado)
        data["viaje_id"] = viaje.id
        if data["es_interno"]:
            data["estado"] = ESTADO_SERVICIO_INTERNO
        elif de_contado:
            data["abonado"] = data["valor_total"]
            data["estado"] = ESTADO_SERVICIO_PAGADA
        else:
            data["estado"] = ESTADO_SERVICIO_PENDIENTE
        servicio = self.crear(data)
        if de_contado:
            servicio.abonos.append(
                AbonoFlete(
                    fecha=viaje.fecha_salida, valor=servicio.valor_total,
                    metodo=METODO_EFECTIVO, observaciones=OBSERVACION_PAGO_DE_CONTADO,
                    created_by=self.ctx.user_id,
                )
            )
            self.db.flush()
        return servicio

    def actualizar_en_viaje(
        self, viaje_id: uuid.UUID, servicio_id: uuid.UUID, payload: Any
    ) -> ViajeServicio:
        viaje = self._viajes().get_or_fail(viaje_id)
        self._exigir_en_curso(viaje)
        servicio = self._bloquear(self._servicio_de(viaje, servicio_id).id)
        if servicio.estado == ESTADO_SERVICIO_ANULADA:
            raise BusinessError("No se puede modificar un servicio anulado")
        data = payload.model_dump(exclude_unset=True)
        if (
            "es_interno" in data
            and bool(data["es_interno"]) != servicio.es_interno
            and Decimal(servicio.abonado) > CERO
        ):
            raise BusinessError(
                "No se puede cambiar entre interno y tercero un servicio con abonos"
            )
        data = self._resolver(data, viaje, actual=servicio)
        if Decimal(data["valor_total"]) < Decimal(servicio.abonado):
            raise BusinessError(
                f"El total no puede quedar por debajo de lo ya abonado "
                f"({pesos(servicio.abonado)}); elimine primero los abonos que sobren"
            )
        if data["es_interno"]:
            data["estado"] = ESTADO_SERVICIO_INTERNO
        else:
            data["estado"] = _estado_pago(data["valor_total"], servicio.abonado)
        return self.actualizar(servicio.id, data)

    def eliminar_en_viaje(self, viaje_id: uuid.UUID, servicio_id: uuid.UUID) -> None:
        viaje = self._viajes().get_or_fail(viaje_id)
        self._exigir_en_curso(viaje)
        servicio = self._bloquear(self._servicio_de(viaje, servicio_id).id)
        if Decimal(servicio.abonado) > CERO:
            raise BusinessError(
                "No se puede eliminar un servicio con abonos; "
                "elimine primero los abonos o anúlelo"
            )
        antes = self._serializar(servicio)
        # Se saca de la relación (el cascade delete-orphan borra la fila y sus líneas):
        # así los totales del viaje quedan al día en la misma respuesta.
        viaje.servicios.remove(servicio)
        self.db.flush()
        self._audit("eliminar", servicio.id, antes, None)

    def anular_en_viaje(self, viaje_id: uuid.UUID, servicio_id: uuid.UUID) -> ViajeServicio:
        viaje = self._viajes().get_or_fail(viaje_id)
        self._exigir_en_curso(viaje)
        servicio = self._bloquear(self._servicio_de(viaje, servicio_id).id)
        if servicio.estado == ESTADO_SERVICIO_ANULADA:
            raise BusinessError("El servicio ya está anulado")
        if Decimal(servicio.abonado) > CERO:
            raise BusinessError("No se puede anular un servicio con abonos registrados")
        antes = servicio.estado
        servicio.estado = ESTADO_SERVICIO_ANULADA
        servicio.updated_by = self.ctx.user_id
        self.db.flush()
        self._audit("editar", servicio.id, {"estado": antes}, {"estado": servicio.estado})
        return servicio

    # ----------------------------------------------------------------- abonos
    # SIEMPRE permitidos con el viaje finalizado: la cartera se cobra después.
    def registrar_abono(self, servicio_id: uuid.UUID, payload: Any) -> ViajeServicio:
        # Tomado: dos abonos a la vez no pasan los dos la guardia del saldo
        servicio = self._bloquear(servicio_id)
        self._exigir_viaje_vivo(servicio, "ya no recibe abonos")
        if servicio.estado == ESTADO_SERVICIO_ANULADA:
            raise BusinessError("El servicio está anulado")
        if servicio.es_interno:
            raise BusinessError(
                "Un servicio interno (queso propio) no genera cartera: no recibe abonos"
            )
        if servicio.viaje.estado == ESTADO_VIAJE_ANULADO:
            raise BusinessError("El viaje está anulado")
        # Un abono es plata que YA llegó: con fecha futura la cartera lo daba por cobrado
        # mientras la caja de hoy no lo tenía. "Hoy" es el de Colombia, no el del servidor.
        if payload.fecha > hoy_colombia():
            raise BusinessError(MENSAJE_ABONO_FUTURO)
        valor = Decimal(payload.valor)
        if valor > servicio.saldo:
            # pesos() y no "{:,.0f}": el formato con coma es gringo y
            # "$1,200,000" en Colombia se lee como un peso con veinte centavos.
            raise BusinessError(
                f"El abono ({pesos(valor)}) supera el saldo ({pesos(servicio.saldo)})"
            )
        # Se agrega A LA RELACIÓN, no con db.add(): la colección ya viene
        # cargada (lazy="selectin") y un db.add() suelto la dejaría
        # desactualizada, así que la respuesta saldría sin el abono.
        servicio.abonos.append(
            AbonoFlete(
                fecha=payload.fecha, valor=valor, metodo=payload.metodo,
                referencia=payload.referencia, observaciones=payload.observaciones,
                created_by=self.ctx.user_id,
            )
        )
        servicio.abonado += valor
        servicio.estado = _estado_pago(servicio.valor_total, servicio.abonado)
        servicio.updated_by = self.ctx.user_id
        self.db.flush()
        self._audit(
            "editar", servicio.id, None, {"abono": float(valor), "estado": servicio.estado}
        )
        return servicio

    def eliminar_abono(self, servicio_id: uuid.UUID, abono_id: uuid.UUID) -> ViajeServicio:
        """Elimina un abono mal registrado: baja el abonado y recalcula el estado."""
        servicio = self._bloquear(servicio_id)
        self._exigir_viaje_vivo(servicio, "sus abonos ya no se pueden eliminar")
        abono = next((a for a in servicio.abonos if a.id == abono_id), None)
        if abono is None:
            raise NotFoundError("Abono no encontrado")
        valor = Decimal(abono.valor)
        servicio.abonado = max(servicio.abonado - valor, CERO)
        servicio.estado = _estado_pago(servicio.valor_total, servicio.abonado)
        servicio.updated_by = self.ctx.user_id
        # Se saca de la relación (el cascade delete-orphan borra la fila): así
        # la colección en memoria queda igual que la base.
        servicio.abonos.remove(abono)
        self.db.flush()
        self._audit(
            "editar", servicio.id, None,
            {"abono_eliminado": float(valor), "estado": servicio.estado},
        )
        return servicio


MENSAJE_CUOTA_EN_VIAJE = (
    "La cuota de la turbo es un gasto general del vehículo: no va en un viaje"
)


def _vencimiento_en(anio: int, mes: int, dia: int) -> date:
    """El día `dia` de ese mes, o el último si el mes es más corto (la cuota del 31 vence
    el 28 o 29 de febrero y el 30 en los meses de 30)."""
    return date(anio, mes, min(dia, calendar.monthrange(anio, mes)[1]))


def vencimientos_de_cuota(desde: date, hasta: date) -> list[date]:
    """Los vencimientos de la cuota mensual que empezó en `desde` (incluido) y caen en o
    antes de `hasta`, del más viejo al más nuevo. Cada mes vence el día de `desde`."""
    fechas: list[date] = []
    anio, mes = desde.year, desde.month
    while True:
        vence = _vencimiento_en(anio, mes, desde.day)
        if vence > hasta:
            return fechas
        fechas.append(vence)
        anio, mes = (anio + 1, 1) if mes == 12 else (anio, mes + 1)


class VehiculoGastoService(BaseService[VehiculoGasto]):
    repository_cls = VehiculoGastoRepository
    modulo = "transporte"

    def _viaje_modificable(self, viaje_id: uuid.UUID | None) -> None:
        """Un gasto atado a un viaje solo se toca con el viaje en curso."""
        if viaje_id is None:
            return
        viaje = ViajeRepository(self.db, self.ctx.empresa_id).get(viaje_id)
        if viaje is None:
            return  # el viaje ya no existe: no puede bloquear la corrección
        if viaje.estado == ESTADO_VIAJE_ANULADO:
            raise BusinessError("El viaje está anulado")
        if viaje.estado == ESTADO_VIAJE_FINALIZADO:
            raise BusinessError(
                "El viaje está finalizado: reábralo para modificar sus gastos"
            )

    def _validar_relaciones(
        self, data: dict[str, Any], actual: VehiculoGasto | None = None
    ) -> Vehiculo:
        """Coherencia vehículo↔viaje: el gasto de un viaje es del mismo vehículo
        del viaje, y el viaje debe estar en curso."""
        vehiculo_id = data.get("vehiculo_id") or (actual.vehiculo_id if actual else None)
        viaje_id = data["viaje_id"] if "viaje_id" in data else (
            actual.viaje_id if actual else None
        )
        vehiculo = VehiculoRepository(self.db, self.ctx.empresa_id).get_or_fail(vehiculo_id)
        if viaje_id is not None:
            viaje = ViajeRepository(self.db, self.ctx.empresa_id).get_or_fail(viaje_id)
            if viaje.estado == ESTADO_VIAJE_ANULADO:
                raise BusinessError("El viaje está anulado")
            if viaje.estado == ESTADO_VIAJE_FINALIZADO:
                raise BusinessError(
                    "El viaje está finalizado: reábralo para modificar sus gastos"
                )
            if viaje.vehiculo_id != vehiculo.id:
                raise BusinessError("El gasto debe ser del mismo vehículo del viaje")
            categoria = data.get("categoria") or (actual.categoria if actual else None)
            if categoria == CATEGORIA_CUOTA:
                raise BusinessError(MENSAJE_CUOTA_EN_VIAJE)
        return vehiculo

    def _conductor_de(self, viaje_id: uuid.UUID | None) -> str | None:
        """El conductor del viaje del gasto: es quien se supone que puso la plata si
        el gasto es de un viaje, lo pagó el chofer y no dijeron otro nombre (para lo
        fiado no se usa: el conductor no es el proveedor)."""
        if viaje_id is None:
            return None
        viaje = ViajeRepository(self.db, self.ctx.empresa_id).get(viaje_id)
        return viaje.conductor_nombre if viaje is not None else None

    def crear(self, payload: Any) -> VehiculoGasto:
        data = payload.model_dump(exclude_unset=True)
        vehiculo = self._validar_relaciones(data)
        _resolver_pagador(data, conductor_del_viaje=self._conductor_de(data.get("viaje_id")))
        gasto = super().crear(data)
        _actualizar_odometro(vehiculo, gasto.odometro)
        return gasto

    def crear_en_viaje(self, viaje_id: uuid.UUID, payload: Any) -> VehiculoGasto:
        """Atajo desde el detalle del viaje: fija el viaje y su vehículo."""
        viaje = ViajeRepository(self.db, self.ctx.empresa_id).get_or_fail(viaje_id)
        data = payload.model_dump(exclude_unset=True)
        data["viaje_id"] = viaje.id
        data["vehiculo_id"] = viaje.vehiculo_id
        vehiculo = self._validar_relaciones(data)
        _resolver_pagador(data, conductor_del_viaje=viaje.conductor_nombre)
        gasto = super().crear(data)
        _actualizar_odometro(vehiculo, gasto.odometro)
        return gasto

    @staticmethod
    def _no_de_viaticos(gasto: VehiculoGasto) -> None:
        """Los endpoints de siempre (`/transporte/gastos/{id}`) no tocan un gasto pagado con
        los viáticos: ese se corrige en «Viáticos del viaje», con sus reglas."""
        if gasto.pagado_por == PAGADOR_VIATICOS:
            raise BusinessError(MENSAJE_GASTO_DE_VIATICOS)

    def actualizar(self, entity_id: uuid.UUID, payload: Any) -> VehiculoGasto:
        actual = self.repo.get_or_fail(entity_id)
        self._no_de_viaticos(actual)
        self._viaje_modificable(actual.viaje_id)
        data = payload.model_dump(exclude_unset=True) if not isinstance(payload, dict) else dict(payload)
        vehiculo = self._validar_relaciones(data, actual)
        _resolver_pagador(
            data, actual,
            conductor_del_viaje=self._conductor_de(
                data["viaje_id"] if "viaje_id" in data else actual.viaje_id
            ),
        )
        with _cuidar_deuda(self.db, self.ctx, actual, data.get("vehiculo_id")):
            gasto = super().actualizar(entity_id, data)
        _actualizar_odometro(vehiculo, gasto.odometro)
        return gasto

    def validar_eliminar(self, obj: VehiculoGasto) -> None:
        self._viaje_modificable(obj.viaje_id)

    def eliminar(self, entity_id: uuid.UUID) -> None:
        gasto = self.repo.get_or_fail(entity_id)
        self._no_de_viaticos(gasto)
        with _cuidar_deuda(self.db, self.ctx, gasto):
            super().eliminar(entity_id)

    # ---------------------------------------------- los de «Viáticos del viaje»
    # Solo los llama `ViaticosService`, que ya tomó la cuenta, releyó el viaje y validó
    # sus reglas (fecha, concepto, viaje no anulado). Van por `BaseService` para que la
    # auditoría sea la de cualquier gasto, sin `_resolver_pagador` (el pagador 'viaticos'
    # no se escoge) ni la regla del viaje finalizado de los gastos normales.
    def crear_de_viaticos(self, data: dict[str, Any]) -> VehiculoGasto:
        return super().crear(data)

    def actualizar_de_viaticos(self, gasto: VehiculoGasto, data: dict[str, Any]) -> VehiculoGasto:
        return super().actualizar(gasto.id, data)

    def eliminar_de_viaticos(self, gasto: VehiculoGasto) -> None:
        # Como `BaseService.eliminar`, sin `validar_eliminar` (que exige el viaje en curso)
        antes = serialize_entity(gasto)
        self.repo.soft_delete(gasto, deleted_by=self.ctx.user_id)
        self._audit("eliminar", gasto.id, antes, serialize_entity(gasto))

    def guardar_foto(self, gasto: VehiculoGasto, file: UploadFile) -> VehiculoGasto:
        """Guarda el soporte (factura, recibo) del gasto y lo deja en la auditoría."""
        gasto.adjunto_url = save_upload(
            file, empresa_id=self.ctx.empresa_id, subdir="transporte"
        )
        gasto.updated_by = self.ctx.user_id
        self.db.flush()
        self._audit("editar", gasto.id, None, {"adjunto_url": gasto.adjunto_url})
        return gasto

    def listar_de_viaje(self, viaje_id: uuid.UUID) -> list[VehiculoGasto]:
        viaje = ViajeRepository(self.db, self.ctx.empresa_id).get_or_fail(viaje_id)
        return viaje.gastos_vigentes

    def listar_filtrado(
        self, params: PageParams, *, search: str | None = None,
        vehiculo_id: uuid.UUID | None = None, viaje_id: uuid.UUID | None = None,
        categoria: str | None = None, desde: date | None = None,
        hasta: date | None = None, solo_generales: bool = False,
    ) -> tuple[list[VehiculoGasto], int]:
        extra = []
        if desde:
            extra.append(VehiculoGasto.fecha >= desde)
        if hasta:
            extra.append(VehiculoGasto.fecha <= hasta)
        if solo_generales:
            extra.append(VehiculoGasto.viaje_id.is_(None))
        return self.repo.list_paginated(
            params, search=search,
            filters={"vehiculo_id": vehiculo_id, "viaje_id": viaje_id, "categoria": categoria},
            extra_criteria=extra,
        )

    def adjuntar_archivo(self, entity_id: uuid.UUID, file: UploadFile) -> VehiculoGasto:
        gasto = self.repo.get_or_fail(entity_id)
        self._no_de_viaticos(gasto)
        return self.guardar_foto(gasto, file)


class VehiculoMantenimientoService(BaseService[VehiculoMantenimiento]):
    repository_cls = VehiculoMantenimientoRepository
    modulo = "transporte"

    def crear(self, payload: Any) -> VehiculoMantenimiento:
        data = payload.model_dump(exclude_unset=True)
        vehiculo = VehiculoRepository(self.db, self.ctx.empresa_id).get_or_fail(
            data["vehiculo_id"]
        )
        _resolver_pagador(data)
        mantenimiento = super().crear(data)
        _actualizar_odometro(vehiculo, mantenimiento.odometro)
        return mantenimiento

    def actualizar(self, entity_id: uuid.UUID, payload: Any) -> VehiculoMantenimiento:
        actual = self.repo.get_or_fail(entity_id)
        data = payload.model_dump(exclude_unset=True) if not isinstance(payload, dict) else dict(payload)
        vehiculo = VehiculoRepository(self.db, self.ctx.empresa_id).get_or_fail(
            data.get("vehiculo_id") or actual.vehiculo_id
        )
        _resolver_pagador(data, actual)
        with _cuidar_deuda(self.db, self.ctx, actual, data.get("vehiculo_id")):
            mantenimiento = super().actualizar(entity_id, data)
        _actualizar_odometro(vehiculo, mantenimiento.odometro)
        return mantenimiento

    def eliminar(self, entity_id: uuid.UUID) -> None:
        mantenimiento = self.repo.get_or_fail(entity_id)
        with _cuidar_deuda(self.db, self.ctx, mantenimiento):
            super().eliminar(entity_id)

    def listar_filtrado(
        self, params: PageParams, *, search: str | None = None,
        vehiculo_id: uuid.UUID | None = None, tipo: str | None = None,
        desde: date | None = None, hasta: date | None = None,
    ) -> tuple[list[VehiculoMantenimiento], int]:
        extra = []
        if desde:
            extra.append(VehiculoMantenimiento.fecha >= desde)
        if hasta:
            extra.append(VehiculoMantenimiento.fecha <= hasta)
        items, total = self.repo.list_paginated(
            params, search=search,
            filters={"vehiculo_id": vehiculo_id, "tipo": tipo}, extra_criteria=extra,
        )
        # Un «próximo» que ya se hizo (hay otro más reciente del mismo vehículo y tipo) no es
        # vigente ni vencido: la lista no le pone chip de urgencia. Se decide con TODOS los
        # registros, no con la página: el más reciente puede estar en otra o fuera del filtro.
        vigilados = {mant.id for mant in self.repo.vigilados(vehiculo_id)}
        for item in items:
            tiene_proximo = item.proxima_fecha is not None or item.proximo_odometro is not None
            item.reemplazado = tiene_proximo and item.id not in vigilados
        return items, total

    def adjuntar_archivo(self, entity_id: uuid.UUID, file: UploadFile) -> VehiculoMantenimiento:
        mantenimiento = self.repo.get_or_fail(entity_id)
        mantenimiento.adjunto_url = save_upload(
            file, empresa_id=self.ctx.empresa_id, subdir="transporte"
        )
        mantenimiento.updated_by = self.ctx.user_id
        self.db.flush()
        self._audit("editar", mantenimiento.id, None, {"adjunto_url": mantenimiento.adjunto_url})
        return mantenimiento


class VehiculoDocumentoService(BaseService[VehiculoDocumento]):
    repository_cls = VehiculoDocumentoRepository
    modulo = "transporte"

    @staticmethod
    def _validar_fechas(expedicion: date | None, vencimiento: date | None) -> None:
        if expedicion is not None and vencimiento is not None and vencimiento < expedicion:
            raise BusinessError(
                "La fecha de vencimiento no puede ser anterior a la de expedición"
            )

    def crear(self, payload: Any) -> VehiculoDocumento:
        data = payload.model_dump(exclude_unset=True)
        VehiculoRepository(self.db, self.ctx.empresa_id).get_or_fail(data["vehiculo_id"])
        self._validar_fechas(data.get("fecha_expedicion"), data.get("fecha_vencimiento"))
        _resolver_pagador(data)
        self._exigir_expedicion_si_pago_otro(data)
        return super().crear(data)

    @staticmethod
    def _exigir_expedicion_si_pago_otro(
        data: dict[str, Any], actual: VehiculoDocumento | None = None
    ) -> None:
        """Un documento cuenta en la cuenta de la turbo el día de su EXPEDICIÓN; sin esa
        fecha no tiene día y desaparece de la cuenta. Si lo pagó el chofer o la quesera,
        o quedó fiado, eso haría desaparecer una deuda en silencio, así que en ese caso la
        fecha es obligatoria. (Uno pagado por la caja sin expedición sigue siendo válido:
        solo es una alerta de vencimiento, y no mueve ninguna deuda.)"""

        def vigente(campo: str) -> Any:
            if campo in data:
                return data[campo]
            return getattr(actual, campo) if actual is not None else None

        pagador = vigente("pagado_por") or PAGADOR_CAJA
        if (
            pagador != PAGADOR_CAJA
            and Decimal(vigente("valor") or CERO) > CERO
            and vigente("fecha_expedicion") is None
        ):
            if pagador == PAGADOR_PROVEEDOR:
                # Nadie lo ha pagado: decir "cuándo se pagó" sería falso
                raise BusinessError(
                    "Para anotar un documento fiado hace falta su fecha de expedición: "
                    "de ahí se sabe desde cuándo se debe"
                )
            raise BusinessError(
                "Para anotar quién puso la plata de un documento hace falta su fecha de "
                "expedición: de ahí se sabe cuándo se pagó"
            )

    def actualizar(self, entity_id: uuid.UUID, payload: Any) -> VehiculoDocumento:
        actual = self.repo.get_or_fail(entity_id)
        data = payload.model_dump(exclude_unset=True) if not isinstance(payload, dict) else dict(payload)
        if data.get("vehiculo_id"):
            VehiculoRepository(self.db, self.ctx.empresa_id).get_or_fail(data["vehiculo_id"])
        self._validar_fechas(
            data["fecha_expedicion"] if "fecha_expedicion" in data else actual.fecha_expedicion,
            data.get("fecha_vencimiento") or actual.fecha_vencimiento,
        )
        _resolver_pagador(data, actual)
        self._exigir_expedicion_si_pago_otro(data, actual)
        with _cuidar_deuda(self.db, self.ctx, actual, data.get("vehiculo_id")):
            return super().actualizar(entity_id, data)

    def eliminar(self, entity_id: uuid.UUID) -> None:
        documento = self.repo.get_or_fail(entity_id)
        with _cuidar_deuda(self.db, self.ctx, documento):
            super().eliminar(entity_id)

    def listar_filtrado(
        self, params: PageParams, *, search: str | None = None,
        vehiculo_id: uuid.UUID | None = None, tipo: str | None = None,
        desde: date | None = None, hasta: date | None = None,
    ) -> tuple[list[VehiculoDocumento], int]:
        """El rango de fechas filtra por VENCIMIENTO, que es lo que se busca."""
        extra = []
        if desde:
            extra.append(VehiculoDocumento.fecha_vencimiento >= desde)
        if hasta:
            extra.append(VehiculoDocumento.fecha_vencimiento <= hasta)
        return self.repo.list_paginated(
            params, search=search,
            filters={"vehiculo_id": vehiculo_id, "tipo": tipo}, extra_criteria=extra,
        )

    def adjuntar_archivo(self, entity_id: uuid.UUID, file: UploadFile) -> VehiculoDocumento:
        documento = self.repo.get_or_fail(entity_id)
        documento.adjunto_url = save_upload(
            file, empresa_id=self.ctx.empresa_id, subdir="transporte"
        )
        documento.updated_by = self.ctx.user_id
        self.db.flush()
        self._audit("editar", documento.id, None, {"adjunto_url": documento.adjunto_url})
        return documento


class TransporteReporteService:
    """Cartera de fletes, resumen del período y alertas de vencimiento
    (independiente de contabilidad, como el resumen de reventa)."""

    def __init__(self, db, ctx):
        self.db = db
        self.ctx = ctx
        self.viajes = ViajeRepository(db, ctx.empresa_id)
        self.servicios = ViajeServicioRepository(db, ctx.empresa_id)
        self.gastos = VehiculoGastoRepository(db, ctx.empresa_id)
        self.mantenimientos = VehiculoMantenimientoRepository(db, ctx.empresa_id)
        self.documentos = VehiculoDocumentoRepository(db, ctx.empresa_id)
        self.vehiculos = VehiculoRepository(db, ctx.empresa_id)

    # ------------------------------------------------------------------ cartera
    def cartera(self) -> list[CarteraFleteCliente]:
        """Saldo por cliente (directorio y ocasionales), de mayor a menor."""
        filas = self.servicios.cartera_directorio() + self.servicios.cartera_ocasionales()
        resultado = [
            CarteraFleteCliente(
                cliente_id=fila[0],
                cliente_nombre=fila[1],
                servicios_pendientes=int(fila[2]),
                total_facturado=Decimal(fila[3]),
                total_abonado=Decimal(fila[4]),
                saldo=Decimal(fila[3]) - Decimal(fila[4]),
            )
            for fila in filas
        ]
        resultado.sort(key=lambda fila: fila.saldo, reverse=True)
        return resultado

    def cartera_detalle(
        self, cliente_id: uuid.UUID | None, cliente_nombre: str | None
    ) -> CarteraFleteDetalle:
        if cliente_id is None and not (cliente_nombre or "").strip():
            raise BusinessError("Indique el cliente: cliente_id o cliente_nombre")
        if cliente_id is not None:
            # Aunque lo hayan borrado del directorio: si todavía debe fletes, la cartera lo
            # lista, y su detalle tiene que abrir (es donde se le abona)
            cliente = _buscar_cliente(
                self.db, self.ctx.empresa_id, cliente_id, incluir_eliminados=True
            )
            nombre = cliente.nombre
        else:
            nombre = " ".join(cliente_nombre.split())
        servicios = self.servicios.pendientes_de_cliente(
            cliente_id=cliente_id, cliente_nombre=cliente_nombre
        )
        filas = [
            ServicioCarteraRead(
                id=s.id,
                viaje_id=s.viaje_id,
                viaje_numero=s.viaje.numero,
                viaje_fecha=s.viaje.fecha_salida,
                sentido=s.sentido,
                tipo_cobro=s.tipo_cobro,
                descripcion=s.descripcion,
                kilos=s.kilos,
                tarifa_kilo=s.tarifa_kilo,
                valor_total=s.valor_total,
                abonado=s.abonado,
                saldo=s.saldo,
                estado=s.estado,
                abonos=[AbonoFleteRead.model_validate(a) for a in s.abonos],
                lineas=[LineaServicioRead.model_validate(linea) for linea in s.lineas],
            )
            for s in servicios
        ]
        total_facturado = sum((f.valor_total for f in filas), CERO)
        total_abonado = sum((f.abonado for f in filas), CERO)
        return CarteraFleteDetalle(
            cliente_id=cliente_id,
            cliente_nombre=nombre,
            servicios=filas,
            total_facturado=total_facturado,
            total_abonado=total_abonado,
            saldo=total_facturado - total_abonado,
        )

    # ------------------------------------------------------------------ resumen
    @staticmethod
    def _meses(desde: date, hasta: date) -> list[str]:
        """Todos los meses del rango ("2026-07"), incluidos los sin movimiento:
        la gráfica necesita el eje completo."""
        meses: list[str] = []
        anio, mes = desde.year, desde.month
        while (anio, mes) <= (hasta.year, hasta.month):
            meses.append(f"{anio:04d}-{mes:02d}")
            anio, mes = (anio + 1, 1) if mes == 12 else (anio, mes + 1)
        return meses

    def _serie_mensual(
        self, desde: date, hasta: date, vehiculo_id: uuid.UUID | None
    ) -> list[SerieMensualTransporte]:
        """Ingresos y egresos por mes. Se agrupa en PYTHON a propósito:
        strftime (SQLite) y date_trunc (Postgres) no son portables y las
        pruebas corren en SQLite. Los egresos suman los mismos buckets de la
        utilidad neta, así la serie cuadra con la cifra grande."""
        ingresos: dict[str, Decimal] = {}
        egresos: dict[str, Decimal] = {}

        def acumular(bucket: dict[str, Decimal], filas: list[tuple[date, Decimal]]) -> None:
            for fecha, valor in filas:
                clave = f"{fecha.year:04d}-{fecha.month:02d}"
                bucket[clave] = bucket.get(clave, CERO) + valor

        acumular(ingresos, self.servicios.filas_para_serie(desde, hasta, vehiculo_id))
        acumular(egresos, self.gastos.filas_para_serie(desde, hasta, vehiculo_id))
        acumular(egresos, self.viajes.filas_para_serie(desde, hasta, vehiculo_id))
        acumular(egresos, self.mantenimientos.filas_para_serie(desde, hasta, vehiculo_id))
        acumular(egresos, self.documentos.filas_para_serie(desde, hasta, vehiculo_id))

        serie = []
        for mes in self._meses(desde, hasta):
            entrada = ingresos.get(mes, CERO)
            salida = egresos.get(mes, CERO)
            serie.append(
                SerieMensualTransporte(
                    mes=mes, ingresos=entrada, gastos=salida, utilidad=entrada - salida
                )
            )
        return serie

    def resumen(
        self, desde: date, hasta: date, vehiculo_id: uuid.UUID | None = None
    ) -> ResumenTransporte:
        if vehiculo_id is not None:
            self.vehiculos.get_or_fail(vehiculo_id)
        viajes_realizados, total_pago_conductores, kilometros = self.viajes.totales_periodo(
            desde, hasta, vehiculo_id
        )
        ingresos_terceros, ingresos_internos, kilos = self.servicios.ingresos_periodo(
            desde, hasta, vehiculo_id
        )
        ingresos_sin_kilos = self.servicios.ingresos_sin_kilos(desde, hasta, vehiculo_id)
        por_categoria = dict(self.gastos.por_categoria_periodo(desde, hasta, vehiculo_id))
        total_gastos = sum(por_categoria.values(), CERO)
        total_mantenimientos = self.mantenimientos.total_periodo(desde, hasta, vehiculo_id)
        total_documentos = self.documentos.total_periodo(desde, hasta, vehiculo_id)
        total_ingresos = ingresos_terceros + ingresos_internos
        utilidad_operativa = (
            total_ingresos - total_gastos - total_pago_conductores
        ).quantize(DOS_DECIMALES)
        utilidad_neta = (
            utilidad_operativa - total_mantenimientos - total_documentos
        ).quantize(DOS_DECIMALES)
        return ResumenTransporte(
            desde=desde,
            hasta=hasta,
            vehiculo_id=vehiculo_id,
            viajes_realizados=viajes_realizados,
            kilos_transportados=kilos,
            kilometros=kilometros,
            ingresos_terceros=ingresos_terceros,
            ingresos_internos=ingresos_internos,
            ingresos_sin_kilos=ingresos_sin_kilos,
            total_ingresos=total_ingresos,
            total_pago_conductores=total_pago_conductores,
            gastos_por_categoria=por_categoria,
            total_gastos=total_gastos,
            total_mantenimientos=total_mantenimientos,
            total_documentos=total_documentos,
            utilidad_operativa=utilidad_operativa,
            utilidad_neta=utilidad_neta,
            por_cobrar=self.servicios.por_cobrar(vehiculo_id),
            serie_mensual=self._serie_mensual(desde, hasta, vehiculo_id),
        )

    # ------------------------------------------------------------------ alertas
    def alertas(
        self, dias: int, umbral_km: Decimal, vehiculo_id: uuid.UUID | None = None
    ) -> AlertasTransporte:
        """Documentos por vencer/vencidos y mantenimientos próximos.

        De los documentos solo se evalúa EL DE VENCIMIENTO MÁS RECIENTE por
        (vehículo, tipo): la renovación es un registro nuevo y sin este filtro
        las vigencias viejas alertarían eternamente. Igual con el último
        mantenimiento por (vehículo, tipo) que anuncia el próximo.

        "Hoy" es el de Colombia: el servidor corre en UTC y desde las 7 p. m. su
        `date.today()` ya es mañana (un SOAT que vence hoy salía «vencido»).
        """
        hoy = hoy_colombia()

        documentos: list[AlertaDocumento] = []
        vistos: set[tuple[uuid.UUID, str]] = set()
        # Vienen del vencimiento más reciente al más viejo: el primero por
        # (vehículo, tipo) es el vigente y los demás son historia.
        for doc in self.documentos.todos_para_alertas(vehiculo_id):
            clave = (doc.vehiculo_id, doc.tipo)
            if clave in vistos:
                continue
            vistos.add(clave)
            restantes = (doc.fecha_vencimiento - hoy).days
            if restantes > dias:
                continue
            documentos.append(
                AlertaDocumento(
                    documento_id=doc.id,
                    vehiculo_id=doc.vehiculo_id,
                    vehiculo_placa=doc.vehiculo.placa,
                    vehiculo_nombre=doc.vehiculo.nombre,
                    tipo=doc.tipo,
                    descripcion=doc.descripcion,
                    numero=doc.numero,
                    fecha_vencimiento=doc.fecha_vencimiento,
                    dias_restantes=restantes,
                    estado="vencido" if restantes < 0 else "por_vencer",
                )
            )
        documentos.sort(key=lambda alerta: alerta.dias_restantes)

        mantenimientos: list[AlertaMantenimiento] = []
        for mant in self.mantenimientos.vigilados(vehiculo_id):
            dias_restantes = (
                (mant.proxima_fecha - hoy).days if mant.proxima_fecha is not None else None
            )
            km_restantes = (
                Decimal(mant.proximo_odometro) - Decimal(mant.vehiculo.odometro_actual or CERO)
                if mant.proximo_odometro is not None
                else None
            )
            por_fecha = dias_restantes is not None and dias_restantes <= dias
            por_kilometraje = km_restantes is not None and km_restantes <= Decimal(umbral_km)
            if not por_fecha and not por_kilometraje:
                continue
            vencido = (dias_restantes is not None and dias_restantes < 0) or (
                km_restantes is not None and km_restantes < CERO
            )
            mantenimientos.append(
                AlertaMantenimiento(
                    mantenimiento_id=mant.id,
                    vehiculo_id=mant.vehiculo_id,
                    vehiculo_placa=mant.vehiculo.placa,
                    vehiculo_nombre=mant.vehiculo.nombre,
                    tipo=mant.tipo,
                    descripcion=mant.descripcion,
                    fecha=mant.fecha,
                    proxima_fecha=mant.proxima_fecha,
                    proximo_odometro=mant.proximo_odometro,
                    dias_restantes=dias_restantes,
                    km_restantes=km_restantes,
                    estado="vencido" if vencido else "por_vencer",
                )
            )
        return AlertasTransporte(
            documentos=documentos, mantenimientos=mantenimientos,
            cuotas=self._alertas_de_cuota(hoy, vehiculo_id),
        )

    def _alertas_de_cuota(self, hoy: date, vehiculo_id: uuid.UUID | None) -> list[AlertaCuota]:
        """La cuota mensual de cada vehículo que la tiene: suena desde `DIAS_AVISO_CUOTA`
        días antes del vencimiento mientras no se haya pagado.

        Se CUENTA: las cuotas que ya vencieron (o vencen en esos días) desde `cuota_desde`
        contra los pagos anotados (gastos `cuota_turbo`) desde el primer día de ese mes. Si
        hay menos pagos que cuotas, faltan las más nuevas: la más vieja de las que faltan
        es la que hay que pagar primero. Así un mes pagado tarde, o dos cuotas de una vez,
        cuadran igual."""
        alertas: list[AlertaCuota] = []
        for vehiculo in self.vehiculos.con_cuota(vehiculo_id):
            desde = vehiculo.cuota_desde
            vencidas = vencimientos_de_cuota(desde, hoy + timedelta(days=DIAS_AVISO_CUOTA))
            pagadas = self.gastos.cuotas_pagadas(vehiculo.id, desde.replace(day=1))
            faltan = vencidas[pagadas:]
            if not faltan:
                continue
            restantes = (faltan[0] - hoy).days
            alertas.append(
                AlertaCuota(
                    vehiculo_id=vehiculo.id,
                    vehiculo_placa=vehiculo.placa,
                    vehiculo_nombre=vehiculo.nombre,
                    fecha_vencimiento=faltan[0],
                    dias_restantes=restantes,
                    cuotas_sin_pagar=len(faltan),
                    valor_cuota=vehiculo.cuota_valor,
                    estado="vencido" if restantes < 0 else "por_vencer",
                )
            )
        alertas.sort(key=lambda alerta: alerta.dias_restantes)
        return alertas
