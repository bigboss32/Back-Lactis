from decimal import Decimal
from typing import Any

from app.common.service import BaseService
from app.core.exceptions import BusinessError, ConflictError
from app.modules.clientes.models import Cliente
from app.modules.clientes.repository import ClienteRepository
from app.utils.export import pesos


class ClienteService(BaseService[Cliente]):
    repository_cls = ClienteRepository
    modulo = "clientes"

    def validar_crear(self, data: dict[str, Any]) -> None:
        if data.get("documento") and self.repo.exists_where(Cliente.documento == data["documento"]):
            raise ConflictError(f"Ya existe un cliente con documento {data['documento']}")

    def validar_actualizar(self, obj: Cliente, data: dict[str, Any]) -> None:
        if data.get("documento") and self.repo.exists_where(
            Cliente.documento == data["documento"], exclude_id=obj.id
        ):
            raise ConflictError(f"Ya existe un cliente con documento {data['documento']}")

    def validar_eliminar(self, obj: Cliente) -> None:
        """Un cliente que todavía debe fletes de la turbo no se borra: la cartera lo seguía
        listando con su saldo, pero su detalle (donde se le abona) y la edición de esos
        fletes respondían siempre «Cliente no encontrado». Los mismos fletes que cuenta la
        cartera (pendientes o con abono parcial, de un viaje vivo y no anulado)."""
        # Import local: transporte ya importa de clientes, y así no se cruzan al cargar
        from app.modules.transporte.repository import ViajeServicioRepository

        pendientes = ViajeServicioRepository(self.db, self.ctx.empresa_id).pendientes_de_cliente(
            cliente_id=obj.id
        )
        if pendientes:
            saldo = sum((servicio.saldo for servicio in pendientes), Decimal("0"))
            if len(pendientes) == 1:
                fletes, que_hacer = "un flete", "Cóbrelo o páselo"
            else:
                fletes, que_hacer = f"{len(pendientes)} fletes", "Cóbrelos o páselos"
            raise BusinessError(
                f"No se puede eliminar a {obj.nombre}: debe {pesos(saldo)} de {fletes} de la "
                f"turbo (cartera de fletes). {que_hacer} a otro cliente primero"
            )
