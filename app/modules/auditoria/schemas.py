import uuid
from datetime import datetime
from typing import Any

from app.common.schemas import BaseSchema


class AuditoriaRead(BaseSchema):
    id: uuid.UUID
    created_at: datetime
    empresa_id: uuid.UUID | None
    usuario_id: uuid.UUID | None
    ip: str | None
    modulo: str
    accion: str
    entidad: str
    entidad_id: uuid.UUID | None
    antes: dict[str, Any] | None
    despues: dict[str, Any] | None
    # Quién lo hizo, legible (A16): el nombre del usuario o, si lo hizo un conductor
    # desde Telegram (usuario_id es el id de su vínculo), «Pedro Pérez (Telegram)».
    usuario_nombre: str | None = None


class LoginAuditRead(BaseSchema):
    id: uuid.UUID
    created_at: datetime
    usuario_id: uuid.UUID | None
    username_intentado: str | None
    exito: bool
    motivo: str | None
    ip: str | None
    user_agent: str | None
