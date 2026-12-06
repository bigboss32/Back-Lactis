import uuid
from datetime import date, datetime, time, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.common.service import BaseService
from app.core.pagination import PageParams
from app.modules.auditoria.models import Auditoria
from app.modules.auditoria.repository import AuditoriaRepository
from app.modules.auditoria.schemas import AuditoriaRead


class AuditoriaService(BaseService[Auditoria]):
    repository_cls = AuditoriaRepository
    modulo = "auditoria"

    def listar_filtrado(
        self,
        params: PageParams,
        *,
        modulo: str | None = None,
        accion: str | None = None,
        usuario_id: uuid.UUID | None = None,
        desde: date | None = None,
        hasta: date | None = None,
    ) -> tuple[list[Auditoria], int]:
        extra = []
        if desde:
            extra.append(Auditoria.created_at >= datetime.combine(desde, time.min, tzinfo=timezone.utc))
        if hasta:
            extra.append(Auditoria.created_at <= datetime.combine(hasta, time.max, tzinfo=timezone.utc))
        return self.repo.list_paginated(
            params,
            filters={"modulo": modulo, "accion": accion, "usuario_id": usuario_id},
            extra_criteria=extra,
        )

    def con_autores(self, items: list[Auditoria]) -> list[AuditoriaRead]:
        """Los renglones con el nombre de quien hizo cada cosa (A16).

        `usuario_id` casi siempre es un Usuario. Lo que anota o deshace un conductor por
        Telegram queda con el id de su VÍNCULO (no hay un usuario «bot», diseño T7): si el
        id no es de un usuario, se busca en telegram_vinculos y se muestra
        «{conductor} (Telegram)». Dos consultas para toda la página, no una por renglón.
        """
        nombres = nombres_de_autores(self.db, {i.usuario_id for i in items if i.usuario_id})
        return [
            AuditoriaRead.model_validate(i).model_copy(
                update={"usuario_nombre": nombres.get(i.usuario_id) if i.usuario_id else None}
            )
            for i in items
        ]


def nombres_de_autores(db: Session, ids: set[uuid.UUID]) -> dict[uuid.UUID, str]:
    """{id: nombre legible} de los autores de la bitácora: usuarios y, si no, vínculos de
    Telegram. Un id que no es de ninguno (un usuario que ya no existe) no sale."""
    from app.modules.telegram.models import VINCULO_CONDUCTOR, TelegramVinculo
    from app.modules.usuarios.models import Usuario

    if not ids:
        return {}
    nombres: dict[uuid.UUID, str] = {
        u.id: u.nombre_completo
        for u in db.scalars(select(Usuario).where(Usuario.id.in_(list(ids)))).all()
    }
    faltan = [i for i in ids if i not in nombres]
    if not faltan:
        return nombres
    vinculos = db.scalars(select(TelegramVinculo).where(TelegramVinculo.id.in_(faltan))).all()
    duenos = {
        u.id: u.nombre_completo
        for u in db.scalars(
            select(Usuario).where(Usuario.id.in_([v.usuario_id for v in vinculos if v.usuario_id]))
        ).all()
    }
    for v in vinculos:
        if v.tipo == VINCULO_CONDUCTOR:
            quien = v.conductor_nombre or "Conductor"
        else:
            quien = duenos.get(v.usuario_id) or v.invitado_nombre or "Usuario"
        nombres[v.id] = f"{quien} (Telegram)"
    return nombres
