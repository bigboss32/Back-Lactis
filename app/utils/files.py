"""Almacenamiento de archivos adjuntos (logos, fotos, facturas de transporte y del bot).

DÓNDE QUEDAN: en Cloudflare R2 si está configurado (producción), y si no en la carpeta
`UPLOADS_DIR` del servidor (el portátil, las pruebas). El disco de Render se borra en
cada despliegue o reinicio: guardar ahí era perder las facturas al día siguiente.

LA RUTA NO CAMBIA: en la base se guarda la misma ruta relativa de siempre
(`<empresa>/<subdir>/<uuid><ext>`), y esa misma ruta es la llave del objeto en R2.
`GET /uploads/<ruta>` sirve el archivo del disco si está ahí (los viejos, el portátil) y
si no, redirige a un enlace firmado de R2 de corta duración. Así las pantallas siguen
abriendo `uploads/<ruta>` sin saber dónde quedó el archivo.
"""
import mimetypes
import re
import uuid
from pathlib import Path

from fastapi import HTTPException, UploadFile
from fastapi.responses import FileResponse, RedirectResponse, Response

from app.core.config import settings
from app.core.exceptions import BusinessError
from app.core.logging_config import get_logger
from app.core.storage import R2Client, r2_configurado

logger = get_logger("files")

ALLOWED_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".pdf", ".xlsx", ".xls", ".csv"}

# Lo que puede ser una ruta de `save_upload`: <empresa o «global»>/<subdir>/<hex><ext>.
# Nada de «..», barras al comienzo ni otros caracteres: la ruta llega por la URL.
_RUTA_VALIDA = re.compile(r"^[0-9a-zA-Z-]{1,64}/[a-z_]{1,40}/[0-9a-f]{32}\.[a-z0-9]{2,5}$")


def ruta_de_subida_valida(ruta: str) -> bool:
    return bool(_RUTA_VALIDA.match(ruta or "")) and Path(ruta).suffix.lower() in ALLOWED_EXTENSIONS


def tipo_de_contenido(ruta: str) -> str:
    return mimetypes.guess_type(ruta)[0] or "application/octet-stream"


def save_upload(file: UploadFile, *, empresa_id: uuid.UUID | None, subdir: str) -> str:
    """Guarda el archivo (en R2 si está configurado; si no, bajo
    uploads/<empresa>/<subdir>/) y retorna la ruta relativa."""
    extension = Path(file.filename or "").suffix.lower()
    if extension not in ALLOWED_EXTENSIONS:
        raise BusinessError(f"Extensión no permitida: {extension or '(sin extensión)'}")

    content = file.file.read()
    max_bytes = settings.MAX_UPLOAD_SIZE_MB * 1024 * 1024
    if len(content) > max_bytes:
        raise BusinessError(f"El archivo supera el máximo de {settings.MAX_UPLOAD_SIZE_MB} MB")

    tenant_dir = str(empresa_id) if empresa_id else "global"
    filename = f"{uuid.uuid4().hex}{extension}"
    ruta = f"{tenant_dir}/{subdir}/{filename}"

    if r2_configurado():
        R2Client().subir(clave=ruta, contenido=content, content_type=tipo_de_contenido(ruta))
        return ruta

    target_dir = Path(settings.UPLOADS_DIR) / tenant_dir / subdir
    target_dir.mkdir(parents=True, exist_ok=True)
    (target_dir / filename).write_bytes(content)
    return ruta


def ruta_local(ruta: str) -> Path:
    return Path(settings.UPLOADS_DIR) / ruta


def borrar_subida(ruta: str) -> None:
    """Borra un archivo que quedó sin dueño (la transacción que lo usaba se revirtió).
    Nunca lanza: lo peor que pasa es que quede un archivo huérfano."""
    try:
        ruta_local(ruta).unlink(missing_ok=True)
    except OSError:  # pragma: no cover - el disco no deja
        logger.warning("No se pudo borrar un archivo que quedó sin dueño")
    if r2_configurado():
        try:
            R2Client().borrar(ruta)
        except Exception:  # noqa: BLE001 - un huérfano en R2 no tumba nada
            logger.warning("Quedó un archivo huérfano en R2: %s", ruta)


def servir_subida(ruta: str) -> Response:
    """`GET /uploads/<ruta>`: el archivo del disco si está ahí; si no, un enlace firmado
    de R2 (corta duración, no se guarda en ningún lado). 404 si no está en ninguno."""
    base = Path(settings.UPLOADS_DIR).resolve()
    local = (base / ruta).resolve()
    if local.is_relative_to(base) and local.is_file():
        return FileResponse(local, media_type=tipo_de_contenido(ruta))
    if ruta_de_subida_valida(ruta) and r2_configurado():
        cliente = R2Client()
        if cliente.existe(ruta):
            url = cliente.enlace_firmado(clave=ruta, segundos=max(60, settings.R2_URL_VER_MINUTOS * 60))
            return RedirectResponse(url, status_code=307, headers={"Cache-Control": "no-store"})
    raise HTTPException(status_code=404, detail="Not Found")
