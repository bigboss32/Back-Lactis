"""Notificaciones y generación de alertas de negocio:
stock bajo, proveedores sin liquidar, pagos pendientes y usuarios bloqueados.
"""
import uuid
from datetime import date, timedelta

from sqlalchemy import select

from app.common.service import BaseService
from app.core.config import settings
from app.core.fechas import hoy_colombia
from app.core.pagination import PageParams
from app.modules.empresas.models import Empresa
from app.modules.inventario.repository import ProductoRepository
from app.modules.notificaciones.models import (
    TIPO_CUOTA_TURBO,
    TIPO_PAGOS_PENDIENTES,
    TIPO_SIN_LIQUIDAR,
    TIPO_STOCK_BAJO,
    TIPO_SUSCRIPCION_POR_VENCER,
    TIPO_USUARIO_BLOQUEADO,
    Notificacion,
)
from app.modules.notificaciones.repository import NotificacionRepository
from app.modules.recepcion.models import RecepcionLeche
from app.modules.suscripcion.estado import (
    ESTADO_GRACIA,
    ESTADO_POR_VENCER,
    estado_suscripcion,
)
from app.modules.transporte.service import TransporteReporteService
from app.modules.usuarios.models import Usuario
from app.modules.ventas.models import Venta
from app.utils.export import pesos

DIAS_VENCIMIENTO_CARTERA = 30
DIAS_SIN_LIQUIDAR = 20


class NotificacionService(BaseService[Notificacion]):
    repository_cls = NotificacionRepository
    modulo = "notificaciones"

    def listar_para_usuario(
        self, params: PageParams, *, solo_no_leidas: bool = False
    ) -> tuple[list[Notificacion], int]:
        extra = [
            (Notificacion.usuario_id == self.ctx.user_id) | (Notificacion.usuario_id.is_(None))
        ]
        if solo_no_leidas:
            extra.append(Notificacion.leida.is_(False))
        return self.repo.list_paginated(params, extra_criteria=extra)

    def marcar_leida(self, entity_id: uuid.UUID) -> Notificacion:
        notificacion = self.repo.get_or_fail(entity_id)
        notificacion.leida = True
        self.db.flush()
        return notificacion

    def marcar_todas_leidas(self) -> int:
        items, _ = self.listar_para_usuario(PageParams(page=1, page_size=200), solo_no_leidas=True)
        for n in items:
            n.leida = True
        self.db.flush()
        return len(items)

    def _emitir(self, tipo: str, titulo: str, mensaje: str, referencia: str) -> bool:
        if self.repo.existe_pendiente(tipo, referencia):
            return False
        self.db.add(
            Notificacion(
                empresa_id=self.ctx.empresa_id,
                tipo=tipo,
                titulo=titulo,
                mensaje=mensaje,
                referencia=referencia,
                created_by=self.ctx.user_id,
            )
        )
        return True

    def generar_alertas(self) -> dict[str, int]:
        contadores = {
            TIPO_STOCK_BAJO: self._alertas_stock_bajo(),
            TIPO_SIN_LIQUIDAR: self._alertas_sin_liquidar(),
            TIPO_PAGOS_PENDIENTES: self._alertas_pagos_pendientes(),
            TIPO_USUARIO_BLOQUEADO: self._alertas_usuarios_bloqueados(),
            TIPO_SUSCRIPCION_POR_VENCER: self._alertas_suscripcion(),
            TIPO_CUOTA_TURBO: self._alertas_cuota_turbo(),
        }
        self.db.flush()
        return contadores

    def _alertas_stock_bajo(self) -> int:
        productos_repo = ProductoRepository(self.db, self.ctx.empresa_id)
        stocks = productos_repo.stock_por_producto()
        emitidas = 0
        for producto in productos_repo.all(estado="activo"):
            stock = stocks.get(producto.id, 0)
            if producto.stock_minimo and stock < producto.stock_minimo:
                emitidas += self._emitir(
                    TIPO_STOCK_BAJO,
                    f"Stock bajo: {producto.nombre}",
                    f"Quedan {stock} {producto.unidad} (mínimo {producto.stock_minimo})",
                    f"producto:{producto.id}",
                )
        return emitidas

    def _alertas_sin_liquidar(self) -> int:
        """Proveedores con leche vieja sin liquidar.

        SOLO LOS DÍAS ACTIVOS, y sin ese filtro la alerta no se apagaba nunca: un
        día apagado no entra en ninguna liquidación —sale de los dos comprobantes a
        propósito—, así que su `liquidacion_id` se queda en nulo para siempre y la
        alerta seguía diciendo "hay recepciones de hace más de N días sin liquidar"
        de algo que jamás va a liquidarse. La única salida era volver a prender el
        día y pagarlo, o sea que la alerta empujaba a cobrar leche que la quesera
        había decidido no contar. Una alerta que no se puede apagar es una alerta
        que el dueño aprende a ignorar, y con ella las demás.
        """
        limite = date.today() - timedelta(days=DIAS_SIN_LIQUIDAR)
        stmt = (
            select(RecepcionLeche.proveedor_id)
            .where(
                RecepcionLeche.empresa_id == self.ctx.empresa_id,
                RecepcionLeche.deleted_at.is_(None),
                RecepcionLeche.estado == "activo",
                RecepcionLeche.liquidacion_id.is_(None),
                RecepcionLeche.fecha <= limite,
            )
            .distinct()
        )
        emitidas = 0
        for (proveedor_id,) in self.db.execute(stmt).all():
            emitidas += self._emitir(
                TIPO_SIN_LIQUIDAR,
                "Proveedor con recepciones sin liquidar",
                f"Hay recepciones de hace más de {DIAS_SIN_LIQUIDAR} días sin liquidación",
                f"proveedor:{proveedor_id}",
            )
        return emitidas

    def _alertas_pagos_pendientes(self) -> int:
        limite = date.today() - timedelta(days=DIAS_VENCIMIENTO_CARTERA)
        stmt = select(Venta).where(
            Venta.empresa_id == self.ctx.empresa_id,
            Venta.deleted_at.is_(None),
            Venta.estado.in_(["pendiente", "parcial"]),
            Venta.fecha <= limite,
        )
        emitidas = 0
        for venta in self.db.scalars(stmt).all():
            emitidas += self._emitir(
                TIPO_PAGOS_PENDIENTES,
                f"Venta #{venta.numero} con saldo vencido",
                # Plata en pesos colombianos y fecha en dd/mm/aaaa: la alerta la lee
                # el dueño, no un sistema.
                f"Saldo {pesos(venta.saldo)} pendiente desde "
                f"{venta.fecha.strftime('%d/%m/%Y')}",
                f"venta:{venta.id}",
            )
        return emitidas

    def _alertas_usuarios_bloqueados(self) -> int:
        stmt = select(Usuario).where(
            Usuario.empresa_id == self.ctx.empresa_id,
            Usuario.deleted_at.is_(None),
            Usuario.bloqueado.is_(True),
        )
        emitidas = 0
        for usuario in self.db.scalars(stmt).all():
            emitidas += self._emitir(
                TIPO_USUARIO_BLOQUEADO,
                f"Usuario bloqueado: {usuario.username}",
                f"{usuario.nombre_completo} está bloqueado por intentos fallidos",
                f"usuario:{usuario.id}",
            )
        return emitidas

    def _alertas_suscripcion(self) -> int:
        """Avisa cuando la suscripción de la empresa activa está por vencer o
        ya en gracia (bloqueada no: ahí el paywall habla solo). La referencia
        lleva el límite vigente: al pagar cambia la fecha y el aviso del
        siguiente periodo vuelve a salir sin desduplicarse con el anterior."""
        empresa = self.db.get(Empresa, self.ctx.empresa_id)
        if empresa is None or empresa.deleted_at is not None or empresa.exenta:
            return 0
        resultado = estado_suscripcion(
            exenta=empresa.exenta,
            pagada_hasta=empresa.pagada_hasta,
            creada=empresa.created_at.date(),
            hoy=date.today(),
            dias_aviso=settings.SUSCRIPCION_DIAS_AVISO,
            dias_gracia=settings.SUSCRIPCION_DIAS_GRACIA,
            dias_prueba=settings.SUSCRIPCION_DIAS_PRUEBA,
        )
        if resultado.estado not in (ESTADO_POR_VENCER, ESTADO_GRACIA):
            return 0
        if resultado.estado == ESTADO_POR_VENCER:
            titulo = "Suscripción por vencer"
            mensaje = (
                f"La suscripción vence el {resultado.limite.strftime('%d/%m/%Y')} "
                f"({resultado.dias_restantes} día(s)). Verifique su método de pago"
            )
        else:
            titulo = "Suscripción vencida"
            mensaje = (
                f"La suscripción venció el {resultado.limite.strftime('%d/%m/%Y')}; "
                f"quedan {settings.SUSCRIPCION_DIAS_GRACIA + resultado.dias_restantes} día(s) "
                "de gracia antes del bloqueo"
            )
        return self._emitir(
            TIPO_SUSCRIPCION_POR_VENCER,
            titulo,
            mensaje,
            f"suscripcion:{empresa.id}:{resultado.limite}",
        )

    def _alertas_cuota_turbo(self) -> int:
        """La cuota mensual de la turbo por vencer o sin pagar: la misma regla del aviso de
        «Mantenimiento». La referencia lleva el vencimiento que falta: el del mes siguiente
        vuelve a salir sin desduplicarse con este."""
        alertas = TransporteReporteService(self.db, self.ctx)._alertas_de_cuota(
            hoy_colombia(), None
        )
        emitidas = 0
        for alerta in alertas:
            vence = alerta.fecha_vencimiento.strftime("%d/%m/%Y")
            nombre = alerta.vehiculo_nombre or alerta.vehiculo_placa
            if alerta.estado == "vencido":
                titulo = f"Cuota de {nombre} sin pagar"
                mensaje = f"Venció el {vence}"
            else:
                titulo = f"Cuota de {nombre} por vencer"
                mensaje = f"Vence el {vence}"
            if alerta.valor_cuota is not None:
                mensaje += f" ({pesos(alerta.valor_cuota)})"
            if alerta.cuotas_sin_pagar > 1:
                mensaje += f". Faltan {alerta.cuotas_sin_pagar} cuotas por pagar"
            emitidas += self._emitir(
                TIPO_CUOTA_TURBO, titulo, mensaje,
                f"cuota_turbo:{alerta.vehiculo_id}:{alerta.fecha_vencimiento}",
            )
        return emitidas
