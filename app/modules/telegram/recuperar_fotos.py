"""RECUPERAR LAS FOTOS DEL BOT QUE SE PERDIERON CON EL DISCO DE RENDER.

Antes de guardar en R2, las fotos de los recibos que mandaban los conductores quedaban
en el disco del servidor, que Render borra en cada despliegue. La base sigue diciendo
dónde estaba cada una (`vehiculo_gastos.adjunto_url`), y el mensaje de Telegram guardó
el `file_id` de la foto: con eso se vuelve a bajar de Telegram, se prepara igual que la
primera vez (reducida si es imagen, el PDF tal cual) y se sube a R2 CON LA MISMA RUTA,
así que el enlace que ya tenía el gasto vuelve a abrir.

Lo subido a mano desde Lactis (facturas de gastos, mantenimientos y documentos) no tiene
de dónde recuperarse: solo se cuenta, para saber qué hay que volver a subir.

Se corre en el Shell de Render (allá están la base, R2 y el token del bot):

    python -m app.modules.telegram.recuperar_fotos          # solo dice qué haría
    python -m app.modules.telegram.recuperar_fotos --hacer  # sube lo que encuentre

No toca la base: solo lee y sube archivos. Se puede correr las veces que sea: lo que ya
está en R2 se salta.
"""
from __future__ import annotations

import argparse
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.logging_config import get_logger
from app.modules.telegram.cliente import TelegramError
from app.modules.telegram.models import TelegramMensaje
from app.modules.transporte.models import VehiculoDocumento, VehiculoGasto, VehiculoMantenimiento
from app.utils.files import ruta_local, tipo_de_contenido

logger = get_logger("telegram.recuperar_fotos")


@dataclass
class Resumen:
    ya_estaban: int = 0
    recuperadas: list[str] = field(default_factory=list)
    por_recuperar: list[str] = field(default_factory=list)  # sin --hacer
    no_se_pudo: list[str] = field(default_factory=list)  # Telegram no la dio o no sirve
    a_mano_perdidas: dict[str, int] = field(default_factory=dict)  # «gastos»: 3…

    def texto(self, hacer: bool) -> str:
        lineas = [f"Ya estaban guardadas: {self.ya_estaban}"]
        if hacer:
            lineas.append(f"Fotos del bot recuperadas desde Telegram: {len(self.recuperadas)}")
        else:
            lineas.append(
                f"Fotos del bot que se pueden recuperar: {len(self.por_recuperar)} "
                "(corra otra vez con --hacer para subirlas)"
            )
        lineas.append(f"Fotos del bot que Telegram ya no entregó: {len(self.no_se_pudo)}")
        for tipo, n in self.a_mano_perdidas.items():
            lineas.append(f"Archivos subidos a mano que se perdieron ({tipo}): {n} — hay que volver a subirlos")
        return "\n".join(lineas)


def _contenido(datos: bytes, ruta: str) -> bytes | None:
    """La foto lista para guardar con la extensión que ya tiene la ruta, como la preparó
    el bot la primera vez. None si no sirve."""
    from app.modules.telegram.procesador import _imagen_lista

    extension = Path(ruta).suffix.lower()
    if datos.startswith(b"%PDF"):
        return datos if extension == ".pdf" else None
    imagen = _imagen_lista(datos)
    if imagen is None:
        return None
    contenido, tipo = imagen
    return contenido if tipo == tipo_de_contenido(ruta) else None


def recuperar(
    db: Session,
    *,
    r2: Any,
    nuevo_cliente: Callable[[], Any],
    hacer: bool,
) -> Resumen:
    from app.modules.telegram.procesador import MAX_BYTES_FOTO, _bajar

    resumen = Resumen()

    def esta(ruta: str) -> bool:
        return ruta_local(ruta).is_file() or r2.existe(ruta)

    # Las fotos del bot: tienen de dónde volver
    filas = db.execute(
        select(VehiculoGasto.adjunto_url, TelegramMensaje.archivo_file_id)
        .join(TelegramMensaje, TelegramMensaje.id == VehiculoGasto.telegram_mensaje_id)
        .where(VehiculoGasto.adjunto_url.is_not(None), VehiculoGasto.deleted_at.is_(None))
    ).all()
    cliente = None
    try:
        for ruta, file_id in filas:
            if esta(ruta):
                resumen.ya_estaban += 1
                continue
            if not file_id:
                resumen.no_se_pudo.append(ruta)
                continue
            if not hacer:
                resumen.por_recuperar.append(ruta)
                continue
            if cliente is None:
                cliente = nuevo_cliente()
            try:
                datos = _bajar(cliente, file_id, MAX_BYTES_FOTO)
            except TelegramError as exc:
                logger.warning("No se pudo bajar de Telegram la foto %s (%s)", ruta, exc.metodo)
                datos = None
            contenido = _contenido(datos, ruta) if datos else None
            if contenido is None:
                resumen.no_se_pudo.append(ruta)
                continue
            r2.subir(clave=ruta, contenido=contenido, content_type=tipo_de_contenido(ruta))
            resumen.recuperadas.append(ruta)
    finally:
        if cliente is not None and hasattr(cliente, "cerrar"):
            cliente.cerrar()

    # Lo subido a mano: solo se cuenta
    del_bot = {ruta for ruta, _ in filas}
    for nombre, modelo in (
        ("gastos", VehiculoGasto),
        ("mantenimientos", VehiculoMantenimiento),
        ("documentos", VehiculoDocumento),
    ):
        rutas = db.scalars(
            select(modelo.adjunto_url).where(modelo.adjunto_url.is_not(None), modelo.deleted_at.is_(None))
        ).all()
        perdidas = 0
        for ruta in rutas:
            if ruta in del_bot:
                continue
            if esta(ruta):
                resumen.ya_estaban += 1
            else:
                perdidas += 1
        if perdidas:
            resumen.a_mano_perdidas[nombre] = perdidas
    return resumen


def main(argumentos: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--hacer", action="store_true", help="subir a R2 lo que encuentre")
    args = parser.parse_args(argumentos)

    import app.models_registry  # noqa: F401  (registra los modelos)
    from app.core.database import SessionLocal
    from app.core.storage import R2Client, r2_configurado
    from app.modules.telegram.cliente import TelegramClient

    if not r2_configurado():
        print("R2 no está configurado: no hay dónde guardar las fotos.")
        return 1
    with SessionLocal() as db:
        resumen = recuperar(db, r2=R2Client(), nuevo_cliente=TelegramClient, hacer=args.hacer)
    print(resumen.texto(args.hacer))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
