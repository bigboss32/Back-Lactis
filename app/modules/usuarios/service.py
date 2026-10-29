import uuid
from datetime import datetime, timezone
from typing import Any

from fastapi import UploadFile
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from app.common.models import ESTADO_ACTIVO
from app.common.service import BaseService, serialize_entity
from app.core.exceptions import BusinessError, ConflictError, ForbiddenError, NotFoundError
from app.core.pagination import PageParams
from app.core.permissions import ROL_SUPERADMIN
from app.core.security import hash_password
from app.modules.empresas.models import Empresa
from app.modules.usuarios.models import (
    PasswordResetToken,
    Permiso,
    RefreshToken,
    Rol,
    Usuario,
    UsuarioRol,
)
from app.modules.usuarios.repository import PermisoRepository, RolRepository, UsuarioRepository
from app.utils.files import save_upload


class UsuarioService(BaseService[Usuario]):
    repository_cls = UsuarioRepository
    modulo = "usuarios"

    # Los usuarios se filtran por MEMBRESÍA en la empresa del contexto (salvo
    # superadmin sin header, que ve todos): ver UsuarioRepository.base_query.
    #
    # OJO: bloquear, restablecer la contraseña o editar los datos de un usuario
    # desde UNA empresa afecta su cuenta GLOBAL en todas sus empresas
    # (consecuencia del modelo de cuenta única).

    # Campos que se reescriben cuando una cuenta borrada se reutiliza: son los
    # datos del formulario de creación, no el historial de la cuenta.
    CAMPOS_REUTILIZABLES = (
        "nombre",
        "apellido",
        "documento",
        "correo",
        "telefono",
        "username",
        "empresa_id",
        "sucursal_id",
    )

    def _ocupados(
        self, data: dict[str, Any], exclude_id: uuid.UUID | None = None
    ) -> tuple[Usuario | None, Usuario | None]:
        """Las cuentas (vivas o borradas) que ya tienen ese correo y ese username.

        Se busca SIN el filtro de `base_query()`: el índice único de la base
        tampoco lo aplica. Devuelve (por correo, por username).
        """
        repo = UsuarioRepository(self.db)  # sin filtro tenant: unicidad global
        correo = data.get("correo")
        username = data.get("username")
        return (
            repo.correo_ocupado(correo, exclude_id=exclude_id) if correo else None,
            repo.username_ocupado(username, exclude_id=exclude_id) if username else None,
        )

    def _exigir_libres(
        self,
        por_correo: Usuario | None,
        por_username: Usuario | None,
        data: dict[str, Any],
    ) -> None:
        """Un duplicado VIVO es un 409 de siempre, y no se toca."""
        if por_username is not None and por_username.deleted_at is None:
            raise ConflictError(f"El username '{data.get('username')}' ya está en uso")
        if por_correo is not None and por_correo.deleted_at is None:
            raise ConflictError(f"El correo '{data.get('correo')}' ya está registrado")

    def _validar_unicos(self, data: dict[str, Any], exclude_id: uuid.UUID | None = None) -> None:
        por_correo, por_username = self._ocupados(data, exclude_id=exclude_id)
        self._exigir_libres(por_correo, por_username, data)
        # Al EDITAR no se resucita nada: reutilizar una cuenta borrada es una
        # decisión de la creación, no un efecto de cambiarle el correo a otro.
        for usuario, etiqueta, valor in (
            (por_username, "username", data.get("username")),
            (por_correo, "correo", data.get("correo")),
        ):
            if usuario is not None and usuario.deleted_at is not None:
                raise ConflictError(
                    f"El {etiqueta} '{valor}' pertenece a una cuenta que se borró. "
                    "Restaure esa cuenta o use otro dato."
                )

    def _cargar_roles(self, rol_ids: list[uuid.UUID], empresa_id: uuid.UUID | None) -> list[Rol]:
        """Carga los roles que se le van a colgar a un usuario EN una empresa.

        Solo son asignables las PLANTILLAS de sistema (empresa_id NULL, que son
        de toda la instalación) y los roles de ESA empresa. Un rol de la otra
        quesera se responde como si no existiera —404 y no 403— para no confirmar
        que existe: es el mismo criterio con el que ya se responde cuando alguien
        pregunta por un usuario ajeno.
        """
        if not rol_ids:
            return []
        roles = list(self.db.scalars(select(Rol).where(Rol.id.in_(rol_ids), Rol.deleted_at.is_(None))))
        if len(roles) != len(set(rol_ids)):
            raise NotFoundError("Uno o más roles no existen")
        if any(r.empresa_id is not None and r.empresa_id != empresa_id for r in roles):
            raise NotFoundError("Uno o más roles no existen")
        if any(r.nombre == ROL_SUPERADMIN for r in roles) and not self.ctx.is_superadmin:
            raise ForbiddenError("Solo un Administrador General puede asignar ese rol")
        return roles

    def _empresa_del_nuevo(self, data: dict[str, Any]) -> uuid.UUID | None:
        """Empresa donde nace la cuenta: un admin de empresa no elige, manda su
        contexto; el superadmin puede indicarla y, si no, cae en la activa."""
        if not self.ctx.is_superadmin:
            return self.ctx.empresa_id
        return data.get("empresa_id") or self.ctx.empresa_id

    def _cuenta_dormida(
        self,
        por_correo: Usuario | None,
        por_username: Usuario | None,
        empresa_id: uuid.UUID | None,
    ) -> Usuario | None:
        """La cuenta BORRADA que ocupa ese correo o ese username, si se puede reutilizar.

        El índice UNIQUE de la base no distingue borrados, así que esa fila sigue
        ocupando el dato: o se reutiliza, o el INSERT revienta con un 500 que no
        explica nada. Se reutiliza SOLO si es la misma cuenta por los dos datos
        (o por el que choque) y si la empresa tiene derecho a ella: un
        administrador no se queda con la cuenta borrada de otra quesera.
        """
        dormidas = {
            u.id: u
            for u in (por_correo, por_username)
            if u is not None and u.deleted_at is not None
        }
        if not dormidas:
            return None
        if len(dormidas) > 1:
            raise ConflictError(
                "El correo y el username pertenecen a DOS cuentas borradas distintas. "
                "Use un correo o un username libres."
            )
        dormida = next(iter(dormidas.values()))
        if not self.ctx.is_superadmin and dormida.empresa_id != empresa_id:
            etiqueta = "correo" if por_correo is dormida else "username"
            raise ConflictError(
                f"El {etiqueta} pertenece a una cuenta eliminada de otra empresa. "
                "Use otro dato o pida al Administrador General que la restaure."
            )
        return dormida

    def _quien_borro(self, usuario: Usuario) -> tuple[str | None, datetime | None]:
        """Quién eliminó la cuenta y cuándo, para poder decirlo al reactivarla.

        La respuesta sale de la BITÁCORA (el renglón 'eliminar' de esa cuenta),
        que es la fuente que no se pierde. Si la cuenta se borró antes de que
        existiera la bitácora, se cae a `updated_by`, que el soft delete deja
        apuntando a quien lo hizo.
        """
        from app.modules.auditoria.models import Auditoria

        fila = self.db.scalars(
            select(Auditoria)
            .where(
                Auditoria.entidad == Usuario.__name__,
                Auditoria.entidad_id == usuario.id,
                Auditoria.accion == "eliminar",
            )
            .order_by(Auditoria.created_at.desc())
            .limit(1)
        ).first()
        borrado_en = usuario.deleted_at or (fila.created_at if fila is not None else None)
        autor_id = fila.usuario_id if fila is not None else usuario.updated_by
        if autor_id is None:
            return None, borrado_en
        autor = self.db.scalars(select(Usuario).where(Usuario.id == autor_id)).first()
        return (autor.nombre_completo if autor is not None else None), borrado_en

    def _reemplazar_asignaciones(
        self, usuario: Usuario, roles: list[Rol], empresa_id: uuid.UUID | None
    ) -> None:
        """Deja al usuario EXACTAMENTE con esos roles, sin duplicados transitorios.

        Diff como en `asignar_roles`: se conservan las filas que siguen, se
        quitan las que sobran y se agregan solo las nuevas, para que los índices
        únicos de `usuario_roles` no vean pares repetidos dentro del mismo flush.
        """
        deseadas = {
            (None if rol.nombre == ROL_SUPERADMIN else empresa_id, rol.id): rol
            for rol in roles
        }
        for asignacion in list(usuario.asignaciones):
            clave = (asignacion.empresa_id, asignacion.rol_id)
            if clave in deseadas:
                deseadas.pop(clave)
            else:
                usuario.asignaciones.remove(asignacion)
        for (empresa, _), rol in deseadas.items():
            usuario.asignaciones.append(UsuarioRol(rol=rol, empresa_id=empresa))

    def _reactivar(
        self,
        usuario: Usuario,
        data: dict[str, Any],
        rol_ids: list[uuid.UUID],
        password: str,
    ) -> Usuario:
        """Reutiliza la fila de una cuenta borrada para la cuenta que se está creando.

        Es la única salida honesta: el UNIQUE de correo/username no distingue
        borrados, así que esa fila no se puede dejar atrás. Se reescriben los
        datos del formulario, la contraseña y los roles (la cuenta es nueva para
        todos los efectos), se revocan los refresh tokens y los enlaces de
        recuperación que hubieran quedado vivos —si no, las sesiones de la
        cuenta borrada volverían a servir— y se registra en la bitácora como
        'restaurar', con quién la había eliminado y cuándo.
        """
        antes = serialize_entity(usuario)
        antes.pop("hashed_password", None)
        eliminado_por, eliminado_en = self._quien_borro(usuario)
        antes["eliminado_por"] = eliminado_por

        usuario.deleted_at = None
        usuario.estado = ESTADO_ACTIVO
        usuario.bloqueado = False
        usuario.intentos_fallidos = 0
        usuario.ultimo_acceso = None
        for campo in self.CAMPOS_REUTILIZABLES:
            if campo in data:
                setattr(usuario, campo, data[campo])
        usuario.hashed_password = hash_password(password)
        usuario.updated_by = self.ctx.user_id
        self._reemplazar_asignaciones(
            usuario, self._cargar_roles(rol_ids, usuario.empresa_id), usuario.empresa_id
        )

        ahora = datetime.now(timezone.utc)
        self.db.execute(
            update(RefreshToken)
            .where(RefreshToken.usuario_id == usuario.id, RefreshToken.revoked_at.is_(None))
            .values(revoked_at=ahora)
        )
        self.db.execute(
            update(PasswordResetToken)
            .where(PasswordResetToken.usuario_id == usuario.id, PasswordResetToken.used_at.is_(None))
            .values(used_at=ahora)
        )
        self.db.flush()

        despues = serialize_entity(usuario)
        despues.pop("hashed_password", None)
        self._audit("restaurar", usuario.id, antes, despues)

        # Campos transitorios (no son columnas): UsuarioRead los expone para que
        # la pantalla pueda avisar de quién la había eliminado.
        usuario.reactivado = True
        usuario.eliminado_por = eliminado_por
        usuario.eliminado_en = eliminado_en
        self._adjuntar_roles_ctx(usuario)
        return usuario

    @staticmethod
    def _es_duplicado_de_usuario(exc: IntegrityError) -> bool:
        """True si el UNIQUE que falló es el de `usuarios.correo` o `username`.

        Aquí solo se traduce ese caso: la validación previa ya vio las cuentas
        vivas Y las borradas, así que llegar hasta acá significa que otra
        petición insertó el mismo dato entre la comprobación y el INSERT. El
        resto de errores de la base sigue saliendo como 500, para no esconder un
        defecto real (la misma regla de `app/core/exceptions.py`).
        """
        texto = str(getattr(exc, "orig", exc))
        return any(
            marca in texto
            for marca in (
                "usuarios_correo_key",
                "usuarios_username_key",
                "usuarios.correo",
                "usuarios.username",
            )
        )

    def crear(self, payload: Any) -> Usuario:
        data = payload.model_dump(exclude_unset=True)
        rol_ids = data.pop("rol_ids", [])
        password = data.pop("password")
        empresa_id = self._empresa_del_nuevo(data)
        data["empresa_id"] = empresa_id

        por_correo, por_username = self._ocupados(data)
        # Un duplicado vivo sigue siendo un 409 de siempre
        self._exigir_libres(por_correo, por_username, data)
        # Si el correo o el username están en una cuenta BORRADA, esa fila se
        # reutiliza: es la que ocupa el dato en la base.
        dormida = self._cuenta_dormida(por_correo, por_username, empresa_id)
        if dormida is not None:
            return self._reactivar(dormida, data, rol_ids, password)

        data["hashed_password"] = hash_password(password)
        data["created_by"] = self.ctx.user_id
        data["updated_by"] = self.ctx.user_id
        usuario = Usuario(**data)
        # El rol de superadmin (solo asignable por otro superadmin) es GLOBAL
        # (fila sin empresa); el resto queda anclado a la empresa resuelta
        usuario.asignaciones = [
            UsuarioRol(
                rol=rol,
                empresa_id=None if rol.nombre == ROL_SUPERADMIN else usuario.empresa_id,
            )
            for rol in self._cargar_roles(rol_ids, usuario.empresa_id)
        ]
        try:
            self.repo.add(usuario)
        except IntegrityError as exc:
            if not self._es_duplicado_de_usuario(exc):
                raise
            raise ConflictError(
                "El correo o el username acaban de quedar ocupados por otra cuenta. "
                "Refresque la pantalla, verifique y vuelva a intentarlo."
            ) from exc
        despues = serialize_entity(usuario)
        despues.pop("hashed_password", None)
        self._audit("crear", usuario.id, None, despues)
        return usuario

    def actualizar(self, entity_id: uuid.UUID, payload: Any) -> Usuario:
        data = payload.model_dump(exclude_unset=True) if not isinstance(payload, dict) else dict(payload)
        self._validar_unicos(data, exclude_id=entity_id)
        obj = self.repo.get_or_fail(entity_id)
        antes = serialize_entity(obj)
        antes.pop("hashed_password", None)
        data["updated_by"] = self.ctx.user_id
        obj = self.repo.update(obj, data)
        despues = serialize_entity(obj)
        despues.pop("hashed_password", None)
        self._audit("editar", obj.id, antes, despues)
        return obj

    def asignar_roles(self, entity_id: uuid.UUID, rol_ids: list[uuid.UUID]) -> Usuario:
        """Reemplaza los roles del usuario EN la empresa del contexto.

        Las filas de otras empresas no se tocan. El rol global de superadmin lo
        puede materializar/quitar un superadmin desde aquí, con guard para que
        no se lo quite a sí mismo.
        """
        if self.ctx.empresa_id is None:
            raise BusinessError(
                "Asignar roles requiere contexto de empresa: envíe el header X-Empresa-Id"
            )
        # El superadmin gestiona los roles de cualquier usuario, incluso de otro
        # superadmin (que solo tiene la fila global y no es miembro de ninguna
        # empresa, así que el repo scoped por membresía no lo encontraría); los
        # demás solo alcanzan a los miembros de su empresa activa
        repo = UsuarioRepository(self.db) if self.ctx.is_superadmin else self.repo
        usuario = repo.get_or_fail(entity_id)
        roles = self._cargar_roles(rol_ids, self.ctx.empresa_id)
        antes = [r.nombre for r in usuario.roles_en(self.ctx.empresa_id)]

        con_superadmin = any(r.nombre == ROL_SUPERADMIN for r in roles)
        tiene_superadmin = any(
            a.empresa_id is None and a.rol is not None and a.rol.nombre == ROL_SUPERADMIN
            for a in usuario.asignaciones
        )
        quita_superadmin = self.ctx.is_superadmin and tiene_superadmin and not con_superadmin
        if quita_superadmin and usuario.id == self.ctx.user_id:
            raise BusinessError("No puede quitarse a sí mismo el rol de Administrador General")

        # Diff sobre las filas de la empresa activa: se conservan las que siguen,
        # se quitan las que sobran y se agregan solo las nuevas (así los índices
        # únicos no ven duplicados transitorios dentro del mismo flush)
        deseados = {r.id: r for r in roles if r.nombre != ROL_SUPERADMIN}
        for asignacion in list(usuario.asignaciones):
            if asignacion.empresa_id == self.ctx.empresa_id:
                if asignacion.rol_id in deseados:
                    deseados.pop(asignacion.rol_id)
                else:
                    usuario.asignaciones.remove(asignacion)
            elif quita_superadmin and asignacion.empresa_id is None and (
                asignacion.rol is not None and asignacion.rol.nombre == ROL_SUPERADMIN
            ):
                usuario.asignaciones.remove(asignacion)
        for rol in deseados.values():
            usuario.asignaciones.append(UsuarioRol(rol=rol, empresa_id=self.ctx.empresa_id))
        if con_superadmin and not tiene_superadmin:
            rol_super = next(r for r in roles if r.nombre == ROL_SUPERADMIN)
            usuario.asignaciones.append(UsuarioRol(rol=rol_super, empresa_id=None))

        self.db.flush()
        self._audit(
            "editar",
            usuario.id,
            {"roles": antes},
            {"roles": [r.nombre for r in usuario.roles_en(self.ctx.empresa_id)]},
        )
        usuario.roles_ctx = usuario.roles_en(self.ctx.empresa_id)
        return usuario

    # ------------------------------------------------------------- membresías
    def _membresias_de(self, usuario: Usuario) -> list[dict[str, Any]]:
        """Agrupa las asignaciones con empresa en filas {empresa, roles}."""
        por_empresa: dict[uuid.UUID, dict[str, Any]] = {}
        for asignacion in usuario.asignaciones:
            if asignacion.empresa_id is None or asignacion.empresa is None:
                continue
            membresia = por_empresa.setdefault(
                asignacion.empresa_id,
                {
                    "empresa_id": asignacion.empresa_id,
                    "empresa_nombre": asignacion.empresa.nombre,
                    "roles": [],
                },
            )
            rol = asignacion.rol
            if rol is not None and all(r.id != rol.id for r in membresia["roles"]):
                membresia["roles"].append(rol)
        return sorted(por_empresa.values(), key=lambda m: m["empresa_nombre"])

    @staticmethod
    def _membresias_para_auditoria(membresias: list[dict[str, Any]]) -> dict[str, list[str]]:
        return {m["empresa_nombre"]: sorted(r.nombre for r in m["roles"]) for m in membresias}

    def listar_membresias(self, entity_id: uuid.UUID) -> list[dict[str, Any]]:
        if not self.ctx.is_superadmin:
            raise ForbiddenError(
                "Solo el Administrador General puede consultar las empresas de un usuario"
            )
        # Sin filtro tenant: el superadmin consulta al usuario esté donde esté
        usuario = UsuarioRepository(self.db).get_or_fail(entity_id)
        return self._membresias_de(usuario)

    def asignar_membresias(self, entity_id: uuid.UUID, payload: Any) -> list[dict[str, Any]]:
        """Reemplaza las membresías (roles POR empresa) de un usuario.

        Solo superadmin. Se reemplazan únicamente las filas con empresa: las
        globales (el rol de superadmin) se preservan y se gestionan por
        asignar_roles. La empresa principal se puede fijar con
        empresa_principal_id o se reasigna a la primera de la lista si la
        actual dejó de ser miembro.
        """
        if not self.ctx.is_superadmin:
            raise ForbiddenError(
                "Solo el Administrador General puede asignar empresas a un usuario"
            )
        # Sin filtro tenant: el superadmin gestiona al usuario esté donde esté
        usuario = UsuarioRepository(self.db).get_or_fail(entity_id)
        if any(
            a.empresa_id is None and a.rol is not None and a.rol.nombre == ROL_SUPERADMIN
            for a in usuario.asignaciones
        ):
            raise BusinessError(
                "El Administrador General es global y no lleva membresías por empresa"
            )

        membresias = payload.membresias
        if not membresias:
            raise BusinessError("Debe indicar al menos una empresa")
        empresa_ids = [m.empresa_id for m in membresias]
        if len(empresa_ids) != len(set(empresa_ids)):
            raise BusinessError("Hay empresas repetidas en la lista")
        if any(not m.rol_ids for m in membresias):
            raise BusinessError("Cada empresa debe tener al menos un rol")

        empresas_existentes = set(
            self.db.scalars(
                select(Empresa.id).where(Empresa.id.in_(empresa_ids), Empresa.deleted_at.is_(None))
            )
        )
        if len(empresas_existentes) != len(set(empresa_ids)):
            raise NotFoundError("Una o más empresas no existen")
        todos_rol_ids = {rol_id for m in membresias for rol_id in m.rol_ids}
        roles = {
            r.id: r
            for r in self.db.scalars(
                select(Rol).where(Rol.id.in_(todos_rol_ids), Rol.deleted_at.is_(None))
            )
        }
        if len(roles) != len(todos_rol_ids):
            raise NotFoundError("Uno o más roles no existen")
        if any(r.nombre == ROL_SUPERADMIN for r in roles.values()):
            raise BusinessError(
                "El rol Administrador General es global y no se asigna por empresa"
            )
        # Cada empresa solo puede recibir SUS roles o las plantillas de sistema:
        # colgarle a un usuario de la Quesera B un rol que hizo la Quesera A le
        # daría a B unos permisos que administra A, que es justo lo que se cerró.
        cruzados = [
            (m.empresa_id, roles[rol_id].nombre)
            for m in membresias
            for rol_id in m.rol_ids
            if roles[rol_id].empresa_id is not None
            and roles[rol_id].empresa_id != m.empresa_id
        ]
        if cruzados:
            raise BusinessError(
                "El rol '%s' es de otra empresa y no se puede asignar en esta" % cruzados[0][1]
            )
        if payload.empresa_principal_id is not None and payload.empresa_principal_id not in set(
            empresa_ids
        ):
            raise BusinessError("La empresa principal debe estar entre las empresas asignadas")

        antes = self._membresias_de(usuario)
        principal_antes = str(usuario.empresa_id) if usuario.empresa_id else None

        # Diff: se conservan las filas que siguen, se quitan las que sobran y se
        # agregan solo las nuevas (evita duplicados transitorios en los índices
        # únicos dentro del mismo flush). Las globales no se tocan.
        deseadas = {(m.empresa_id, rol_id) for m in membresias for rol_id in m.rol_ids}
        for asignacion in list(usuario.asignaciones):
            if asignacion.empresa_id is None:
                continue
            clave = (asignacion.empresa_id, asignacion.rol_id)
            if clave in deseadas:
                deseadas.discard(clave)
            else:
                usuario.asignaciones.remove(asignacion)
        for empresa_id, rol_id in deseadas:
            usuario.asignaciones.append(UsuarioRol(rol=roles[rol_id], empresa_id=empresa_id))

        if payload.empresa_principal_id is not None:
            usuario.empresa_id = payload.empresa_principal_id
        elif usuario.empresa_id not in set(empresa_ids):
            # La principal dejó de ser miembro: pasa a la primera de la lista
            usuario.empresa_id = membresias[0].empresa_id
        usuario.updated_by = self.ctx.user_id
        self.db.flush()

        despues = self._membresias_de(usuario)
        self._audit(
            "editar",
            usuario.id,
            {"membresias": self._membresias_para_auditoria(antes), "empresa_principal": principal_antes},
            {
                "membresias": self._membresias_para_auditoria(despues),
                "empresa_principal": str(usuario.empresa_id) if usuario.empresa_id else None,
            },
        )
        return despues

    # ------------------------------------------------------ lecturas con contexto
    def _adjuntar_roles_ctx(self, usuario: Usuario) -> None:
        """roles_ctx: atributo transitorio que UsuarioRead lee con prioridad para
        mostrar SOLO los roles de la empresa activa (superadmin sin header ve
        todos). Se asigna SIEMPRE, incluso sin empresa en el contexto: la
        instancia puede venir de la identity map de una sesión compartida con un
        roles_ctx viejo de otra petición, y el fallback del schema a la property
        roles no borra ese residuo."""
        if self.ctx.empresa_id is not None:
            usuario.roles_ctx = usuario.roles_en(self.ctx.empresa_id)
        else:
            usuario.roles_ctx = usuario.roles

    def listar(
        self,
        params: PageParams,
        *,
        incluir_eliminados: bool = False,
        **kwargs: Any,
    ) -> tuple[list[Usuario], int]:
        items, total = super().listar(
            params, incluir_eliminados=incluir_eliminados, **kwargs
        )
        for usuario in items:
            self._adjuntar_roles_ctx(usuario)
        if incluir_eliminados:
            self._marcar_eliminados(items)
        return items, total

    def _marcar_eliminados(self, usuarios: list[Usuario]) -> None:
        """Completa `eliminado_por` y `eliminado_en` en las cuentas borradas.

        El listado normal nunca las devuelve; con "Ver eliminados" sí, y la
        pantalla necesita decir quién las borró. Se resuelve EN BLOQUE —una
        consulta a la bitácora y otra a los nombres—, no una por fila. Si la
        cuenta se borró antes de que existiera la bitácora se cae a `updated_by`,
        que el soft delete deja apuntando a quien lo hizo (igual que
        `_quien_borro`).
        """
        borrados = [u for u in usuarios if u.deleted_at is not None]
        if not borrados:
            return
        from app.modules.auditoria.models import Auditoria

        filas = self.db.scalars(
            select(Auditoria)
            .where(
                Auditoria.entidad == Usuario.__name__,
                Auditoria.entidad_id.in_([u.id for u in borrados]),
                Auditoria.accion == "eliminar",
            )
            .order_by(Auditoria.created_at.asc())
        ).all()
        autores: dict[uuid.UUID, uuid.UUID | None] = {}
        for fila in filas:
            # Ascendente: la última pasada es el borrado más reciente.
            autores[fila.entidad_id] = fila.usuario_id

        ids_autores = {
            autores[u.id] if u.id in autores else u.updated_by for u in borrados
        }
        ids_autores.discard(None)
        nombres: dict[uuid.UUID, str] = {}
        if ids_autores:
            for autor in self.db.scalars(select(Usuario).where(Usuario.id.in_(ids_autores))):
                nombres[autor.id] = autor.nombre_completo
        for usuario in borrados:
            autor_id = autores[usuario.id] if usuario.id in autores else usuario.updated_by
            usuario.eliminado_por = nombres.get(autor_id) if autor_id is not None else None
            usuario.eliminado_en = usuario.deleted_at

    def obtener(self, entity_id: uuid.UUID) -> Usuario:
        usuario = super().obtener(entity_id)
        self._adjuntar_roles_ctx(usuario)
        return usuario

    def bloquear(self, entity_id: uuid.UUID, bloquear: bool) -> Usuario:
        usuario = self.repo.get_or_fail(entity_id)
        if usuario.id == self.ctx.user_id:
            raise BusinessError("No puede bloquearse a sí mismo")
        usuario.bloqueado = bloquear
        if not bloquear:
            usuario.intentos_fallidos = 0
        self.db.flush()
        self._audit("editar", usuario.id, {"bloqueado": not bloquear}, {"bloqueado": bloquear})
        return usuario

    def restablecer_password(self, entity_id: uuid.UUID, password: str) -> Usuario:
        usuario = self.repo.get_or_fail(entity_id)
        usuario.hashed_password = hash_password(password)
        usuario.intentos_fallidos = 0
        usuario.bloqueado = False
        self.db.flush()
        self._audit("editar", usuario.id, None, {"password": "restablecida"})
        return usuario

    def subir_foto(self, entity_id: uuid.UUID, file: UploadFile) -> Usuario:
        usuario = self.repo.get_or_fail(entity_id)
        usuario.foto_url = save_upload(file, empresa_id=usuario.empresa_id, subdir="fotos")
        self.db.flush()
        return usuario


class RolService(BaseService[Rol]):
    """Roles: los de la empresa se editan; las plantillas de sistema, no.

    Un rol de sistema (empresa_id NULL) es la MISMA FILA para las dos queseras.
    Editarlo desde una empresa le cambiaba las pantallas a los usuarios de la
    otra, así que desde aquí no se toca: ni el nombre, ni la descripción, ni los
    permisos, ni se borra. El camino para el dueño que quiere otra cosa es
    `copiar`, que le deja el mismo paquete de permisos en un rol SUYO.

    Tampoco lo edita el Administrador General por la API, y no es un descuido:
    la siembra le vuelve a agregar en el siguiente despliegue todo permiso que
    le hayan quitado (`seed_roles` sincroniza por unión), así que quitarle uno
    desde la aplicación daría una tranquilidad falsa; y lo que sí se quedaría
    pegado es lo AGREGADO, para las dos queseras a la vez. Las plantillas se
    cambian donde se declaran, en app/seeds/seed.py, y viajan en un despliegue.
    """

    repository_cls = RolRepository
    modulo = "roles"

    def _exigir_contexto_de_empresa(self, que: str) -> uuid.UUID:
        if self.ctx.empresa_id is None:
            raise BusinessError(
                f"{que} requiere contexto de empresa: envíe el header X-Empresa-Id"
            )
        return self.ctx.empresa_id

    @staticmethod
    def _exigir_que_sea_de_la_empresa(rol: Rol, verbo: str) -> None:
        if rol.empresa_id is None:
            raise ForbiddenError(
                f"'{rol.nombre}' es un rol de sistema: lo comparten todas las queseras de "
                f"esta instalación y la siembra lo mantiene en cada despliegue. Para {verbo}, "
                "cópielo a su empresa y trabaje sobre la copia."
            )

    def _cargar_permisos(self, permiso_ids: list[uuid.UUID]) -> list[Permiso]:
        if not permiso_ids:
            return []
        permisos = list(
            self.db.scalars(select(Permiso).where(Permiso.id.in_(permiso_ids), Permiso.deleted_at.is_(None)))
        )
        if len(permisos) != len(set(permiso_ids)):
            raise NotFoundError("Uno o más permisos no existen")
        return permisos

    def _exigir_nombre_libre(self, nombre: str, exclude_id: uuid.UUID | None = None) -> None:
        """El nombre no puede chocar con otro rol de la empresa ni con una plantilla.

        Que no choque con las plantillas no es exigencia de la base (los índices
        dejarían pasar un 'Ventas' de empresa junto al 'Ventas' de sistema): es
        para que el dueño no vea DOS roles llamados igual en la misma lista y
        tenga que adivinar cuál le asignó a quién. Con la otra quesera no hay
        choque posible: sus roles ni siquiera se ven desde aquí.
        """
        choque = self.repo.nombre_ocupado(nombre, exclude_id=exclude_id)
        if choque is None:
            return
        if choque.deleted_at is not None:
            raise ConflictError(
                f"El nombre '{nombre}' lo tiene un rol que ya se borró. Escoja otro nombre "
                "o pida que restauren el rol borrado."
            )
        raise ConflictError(f"Ya existe un rol '{nombre}'")

    def _nombre_libre_para_copia(self, base: str) -> str:
        candidato = f"{base} (copia)"[:80]
        intento = 2
        while self.repo.nombre_ocupado(candidato) is not None:
            candidato = f"{base} (copia {intento})"[:80]
            intento += 1
            if intento > 50:  # pragma: no cover - defensa, no caso real
                raise ConflictError(
                    f"No se encontró un nombre libre para copiar '{base}'. Indique uno."
                )
        return candidato

    def crear(self, payload: Any) -> Rol:
        data = payload.model_dump(exclude_unset=True)
        permiso_ids = data.pop("permiso_ids", [])
        empresa_id = self._exigir_contexto_de_empresa("Crear un rol")
        self._exigir_nombre_libre(data["nombre"])
        # es_sistema=False SIEMPRE: por la API solo nacen roles de una empresa.
        # Las plantillas las crea la siembra y nada más.
        rol = Rol(
            **data,
            empresa_id=empresa_id,
            es_sistema=False,
            created_by=self.ctx.user_id,
            updated_by=self.ctx.user_id,
        )
        rol.permisos = self._cargar_permisos(permiso_ids)
        self.repo.add(rol)
        self._audit("crear", rol.id, None, {"nombre": rol.nombre, "permisos": len(rol.permisos)})
        return rol

    def copiar(self, entity_id: uuid.UUID, nombre: str | None, descripcion: str | None) -> Rol:
        """Deja en MI empresa una copia editable de un rol, con sus mismos permisos.

        Es la salida para el dueño que quiere un rol de sistema "pero con un
        cambio": se lleva el paquete completo de permisos y a partir de ahí lo
        ajusta sin tocarle nada a la otra quesera. Sirve igual para duplicar un
        rol propio.
        """
        empresa_id = self._exigir_contexto_de_empresa("Copiar un rol")
        # get_or_fail pasa por base_query: solo alcanza los roles propios y las
        # plantillas, nunca uno de la otra quesera.
        origen = self.repo.get_or_fail(entity_id)
        if origen.nombre == ROL_SUPERADMIN:
            raise BusinessError(
                "El Administrador General no se copia: sus permisos no son una lista, "
                "son implícitos, y la copia quedaría vacía"
            )
        nombre_final = (nombre or "").strip() or self._nombre_libre_para_copia(origen.nombre)
        self._exigir_nombre_libre(nombre_final)
        copia = Rol(
            nombre=nombre_final,
            descripcion=(descripcion if descripcion is not None else origen.descripcion),
            empresa_id=empresa_id,
            es_sistema=False,
            created_by=self.ctx.user_id,
            updated_by=self.ctx.user_id,
        )
        copia.permisos = list(origen.permisos)
        self.repo.add(copia)
        self._audit(
            "crear",
            copia.id,
            None,
            {"nombre": copia.nombre, "permisos": len(copia.permisos), "copiado_de": origen.nombre},
        )
        return copia

    def validar_actualizar(self, obj: Rol, data: dict[str, Any]) -> None:
        self._exigir_que_sea_de_la_empresa(obj, "cambiarlo")
        if obj.es_sistema and data.get("nombre") and data["nombre"] != obj.nombre:
            raise BusinessError("No se puede renombrar un rol de sistema")
        if data.get("nombre") and data["nombre"] != obj.nombre:
            self._exigir_nombre_libre(data["nombre"], exclude_id=obj.id)

    def validar_eliminar(self, obj: Rol) -> None:
        self._exigir_que_sea_de_la_empresa(obj, "quitarlo")
        if obj.es_sistema:
            raise BusinessError("No se puede eliminar un rol de sistema")

    def asignar_permisos(self, entity_id: uuid.UUID, permiso_ids: list[uuid.UUID]) -> Rol:
        rol = self.repo.get_or_fail(entity_id)
        if rol.nombre == ROL_SUPERADMIN:
            raise BusinessError("El Administrador General tiene todos los permisos implícitos")
        self._exigir_que_sea_de_la_empresa(rol, "cambiarle los permisos")
        antes = len(rol.permisos)
        rol.permisos = self._cargar_permisos(permiso_ids)
        self.db.flush()
        self._audit("editar", rol.id, {"permisos": antes}, {"permisos": len(rol.permisos)})
        return rol


class PermisoService(BaseService[Permiso]):
    repository_cls = PermisoRepository
    modulo = "roles"
