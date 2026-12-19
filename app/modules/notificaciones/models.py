import uuid

from sqlalchemy import Boolean, String, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.common.models import AuditMixin, TenantMixin
from app.core.database import Base

TIPO_STOCK_BAJO = "stock_bajo"
TIPO_SIN_LIQUIDAR = "proveedores_sin_liquidar"
TIPO_PAGOS_PENDIENTES = "pagos_pendientes"
TIPO_USUARIO_BLOQUEADO = "usuario_bloqueado"
TIPO_SUSCRIPCION_POR_VENCER = "suscripcion_por_vencer"
# La cuota mensual de la turbo por vencer o sin pagar (ver transporte `_alertas_de_cuota`)
TIPO_CUOTA_TURBO = "cuota_turbo"
# Respaldo en la campanita de lo que el bot de Telegram necesita que el dueño haga
# (reenvíos, preguntas vencidas, fin de viaje, cambio de Telegram): por si el aviso por
# Telegram no le llegó. Una por usuario, nunca para toda la empresa.
TIPO_TELEGRAM_GASTO = "telegram_gasto"


class Notificacion(TenantMixin, AuditMixin, Base):
    __tablename__ = "notificaciones"

    # usuario_id nulo = notificación para toda la empresa
    usuario_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, index=True)
    tipo: Mapped[str] = mapped_column(String(50), index=True)
    titulo: Mapped[str] = mapped_column(String(200), nullable=False)
    mensaje: Mapped[str] = mapped_column(String(500), nullable=False)
    referencia: Mapped[str | None] = mapped_column(String(200))  # clave de dedupe
    leida: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false", index=True)
