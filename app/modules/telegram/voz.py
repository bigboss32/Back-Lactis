"""Notas de voz a texto (OpenAI, Deepgram o Gemini, con httpx).

Por qué un servicio aparte: Claude no recibe audio (solo texto, imagen y PDF), y
correr Whisper dentro de Render no cabe en la memoria del plan (mapa §2.3).

El proveedor se elige con `VOZ_PROVEEDOR` (vacía = automático: OpenAI si está su
llave, si no Deepgram, si no Gemini con la misma llave que lee los gastos) y el modelo de OpenAI con `VOZ_MODELO`: el nombre es configurable porque
no se probó contra la red, y si OpenAI lo cambia se arregla en Render sin desplegar.

Lo que este módulo NO hace: revisar los topes de consumo. Eso lo hace quien llama
(enmienda A9), ANTES de llamar, con `segundos_a_cobrar()`; y después guarda los
`segundos` que devuelve `transcribir()`.

Las llaves nunca salen: ni en los logs ni en el texto de `VozFallida`.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import httpx

from app.core.config import settings
from app.core.logging_config import get_logger

logger = get_logger("telegram.voz")

URL_OPENAI = "https://api.openai.com/v1/audio/transcriptions"
URL_DEEPGRAM = "https://api.deepgram.com/v1/listen"
MODELO_DEEPGRAM = "nova-3"
TIMEOUT_SEGUNDOS = 60.0

# Una nota de voz de gasto dura segundos. Dos minutos es holgado y acota el costo:
# si es más larga, el bot le pide al conductor que la corte (lo decide quien llama).
MAX_SEGUNDOS_NOTA = 120
# Tope de la descarga de un audio. Dos minutos de nota de voz (OGG/Opus) pesan unos
# cientos de KB; un mp3 reenviado de dos minutos, unos 2 MB. 5 MB deja margen sin
# meter a la memoria un archivo de 20 MB.
MAX_BYTES_AUDIO = 5 * 1024 * 1024
# Para estimar la duración por el peso: Telegram graba las notas en Opus a menos de
# 32 kbit/s, es decir, como mucho unos 4.000 bytes por segundo. Dividir por eso da
# un PISO de la duración real, que sirve para que un `duration` falso (lo declara el
# celular de quien manda) no se salte el tope de minutos.
BYTES_POR_SEGUNDO_MAX = 4_000

# Extensión del nombre del archivo según el tipo. OpenAI decide el formato por la
# extensión, y «.oga» (la de Telegram) no está en su lista: por eso se manda «.ogg».
_EXTENSIONES = {
    "audio/ogg": "ogg",
    "audio/opus": "ogg",
    "audio/mpeg": "mp3",
    "audio/mp3": "mp3",
    "audio/mp4": "m4a",
    "audio/m4a": "m4a",
    "audio/x-m4a": "m4a",
    "audio/aac": "m4a",
    "audio/wav": "wav",
    "audio/x-wav": "wav",
    "audio/webm": "webm",
    "audio/flac": "flac",
}


class VozFallida(Exception):
    """No se pudo transcribir. `transitoria` dice si vale la pena reintentar más tarde
    (red, 429 o 5xx); `motivo` es una etiqueta corta para el registro, sin llaves."""

    def __init__(self, motivo: str, transitoria: bool) -> None:
        self.motivo = motivo
        self.transitoria = transitoria
        super().__init__(motivo)


@dataclass(frozen=True)
class Transcripcion:
    """Lo que se entendió y cuántos segundos duró el audio.

    `segundos` es la duración que reportó el proveedor si la dio; si no, la que se
    cobró antes de llamar. Es lo que se suma a `ia_consumo.segundos_voz`.
    """

    texto: str
    segundos: int


def segundos_a_cobrar(duracion_declarada: int | None, n_bytes: int) -> int:
    """Los segundos con que se revisa el tope de voz ANTES de llamar al proveedor.

    Se toma el mayor entre lo que declara Telegram (`voice.duration`, que pone el
    celular de quien manda) y un piso calculado por el peso del archivo: así una
    nota con `duration=0` no pasa gratis. Nunca menos de 1.
    """
    declarada = max(0, int(duracion_declarada or 0))
    por_peso = math.ceil(max(0, n_bytes) / BYTES_POR_SEGUNDO_MAX)
    return max(1, declarada, por_peso)


def nombre_de_archivo(mime: str | None, nombre: str | None = None) -> str:
    """El nombre con que se sube el audio. Con un audio reenviado (mp3/m4a) se
    respeta su extensión; con una nota de voz de Telegram, «nota.ogg»."""
    if nombre and "." in nombre:
        extension = nombre.rsplit(".", 1)[-1].lower()
        if extension == "oga":
            extension = "ogg"
        if extension.isalnum() and len(extension) <= 5:
            return f"audio.{extension}"
    return f"nota.{_EXTENSIONES.get((mime or '').lower(), 'ogg')}"


def _cliente_http() -> httpx.Client:
    """Fábrica del cliente HTTP: las pruebas la reemplazan por uno con MockTransport."""
    return httpx.Client(timeout=TIMEOUT_SEGUNDOS)


def transcribir(
    audio: bytes,
    mime: str | None,
    *,
    nombre: str | None = None,
    duracion_declarada: int | None = None,
) -> Transcripcion:
    """Pasa el audio a texto con el proveedor configurado.

    `duracion_declarada` es el `duration` de Telegram; solo se usa si el proveedor
    no reporta la duración. Lanza `VozFallida` si no hay llave (sin llamar a nadie),
    si el proveedor falla o si la respuesta no trae texto donde se espera.
    """
    respaldo = segundos_a_cobrar(duracion_declarada, len(audio))
    proveedor = settings.voz_proveedor
    if proveedor is None:
        raise VozFallida("voz_sin_llave", transitoria=False)
    if proveedor == "deepgram":
        return _deepgram(audio, mime, respaldo)
    if proveedor == "gemini":
        return _gemini(audio, mime, respaldo)
    return _openai(audio, mime, nombre, respaldo)


# Corto y sin ejemplos: una pista larga contamina la transcripción (se vio con Whisper).
GEMINI_TOPES_VOZ = (8000, 16000)

PEDIDO_GEMINI = (
    "Transcriba literalmente esta nota de voz en español de Colombia. Devuelva solo lo "
    "que se dice, sin comentarios ni comillas. Si no se entiende nada, devuelva un texto vacío."
)


def _gemini(audio: bytes, mime: str | None, respaldo: int) -> Transcripcion:
    """La nota de voz con Gemini, con la misma llave que lee los gastos. Gemini no
    reporta la duración: se usa la estimada (la de Telegram)."""
    import base64

    from app.modules.telegram import gemini

    tipo = (mime or "audio/ogg").split(";", 1)[0].strip() or "audio/ogg"
    partes = [
        {"inlineData": {"mimeType": tipo, "data": base64.standard_b64encode(audio).decode("ascii")}},
        {"text": PEDIDO_GEMINI},
    ]
    # El modelo piensa antes de contestar y eso gasta del mismo tope: si se acaba, el texto
    # sale cortado (y los gastos del final se perderían sin decirlo) o vacío. Se reintenta
    # una vez con el doble; si tampoco alcanza, falla en vez de anotar media nota.
    for tope in GEMINI_TOPES_VOZ:
        try:
            resp = gemini.generar(partes, max_tokens=tope)
        except gemini.ErrorGemini as e:
            motivo = "voz_red:gemini" if e.motivo == "ia_red" else f"voz_{e.motivo.removeprefix('ia_')}:gemini"
            raise VozFallida(motivo[:30], transitoria=e.transitoria) from None
        if resp.rechazada:
            raise VozFallida("voz_rechazo:gemini", transitoria=False)
        if resp.fin == "MAX_TOKENS":
            continue
        if resp.fin not in ("", "STOP"):
            raise VozFallida(f"voz_fin:{resp.fin}"[:30], transitoria=True)
        return Transcripcion(texto=resp.texto.strip(), segundos=respaldo)
    raise VozFallida("voz_max_tokens:gemini", transitoria=False)


def _openai(audio: bytes, mime: str | None, nombre: str | None, respaldo: int) -> Transcripcion:
    if not settings.OPENAI_API_KEY:
        raise VozFallida("voz_sin_llave", transitoria=False)
    archivo = nombre_de_archivo(mime, nombre)
    cuerpo = _post(
        "openai",
        URL_OPENAI,
        headers={"Authorization": f"Bearer {settings.OPENAI_API_KEY}"},
        # language=es (enmienda B): las notas son en español y sin la pista el modelo
        # a veces transcribe nombres de pueblos como si fueran inglés. Nada de
        # `prompt` largo: en las pruebas locales una pista larga contaminó el texto.
        data={"model": settings.VOZ_MODELO, "language": "es"},
        files={"file": (archivo, audio, mime or "audio/ogg")},
    )
    texto = cuerpo.get("text")
    if not isinstance(texto, str):
        raise VozFallida("voz_respuesta_invalida", transitoria=False)
    return Transcripcion(texto=texto.strip(), segundos=_segundos_openai(cuerpo) or respaldo)


def _segundos_openai(cuerpo: dict[str, Any]) -> int | None:
    """OpenAI reporta la duración en `usage` cuando cobra por segundos
    (`{"type": "duration", "seconds": …}`) o en `duration` con la respuesta
    detallada. Si no viene, None y se usa la estimada."""
    uso = cuerpo.get("usage")
    if isinstance(uso, dict) and uso.get("type") == "duration":
        segundos = uso.get("seconds")
        if isinstance(segundos, (int, float)) and segundos >= 0:
            return max(1, math.ceil(segundos))
    duracion = cuerpo.get("duration")
    if isinstance(duracion, (int, float)) and duracion >= 0:
        return max(1, math.ceil(duracion))
    return None


def _deepgram(audio: bytes, mime: str | None, respaldo: int) -> Transcripcion:
    if not settings.DEEPGRAM_API_KEY:
        raise VozFallida("voz_sin_llave", transitoria=False)
    cuerpo = _post(
        "deepgram",
        URL_DEEPGRAM,
        params={"model": MODELO_DEEPGRAM, "language": "es-419", "smart_format": "true"},
        headers={
            "Authorization": f"Token {settings.DEEPGRAM_API_KEY}",
            "Content-Type": mime or "audio/ogg",
        },
        content=audio,
    )
    try:
        texto = cuerpo["results"]["channels"][0]["alternatives"][0]["transcript"]
    except (KeyError, IndexError, TypeError):
        raise VozFallida("voz_respuesta_invalida", transitoria=False) from None
    if not isinstance(texto, str):
        raise VozFallida("voz_respuesta_invalida", transitoria=False)
    segundos = None
    metadata = cuerpo.get("metadata")
    duracion = metadata.get("duration") if isinstance(metadata, dict) else None
    if isinstance(duracion, (int, float)) and duracion >= 0:
        segundos = max(1, math.ceil(duracion))
    return Transcripcion(texto=texto.strip(), segundos=segundos or respaldo)


def _post(proveedor: str, url: str, **kwargs: Any) -> dict[str, Any]:
    """Un POST con el manejo de errores común. Los mensajes de error se arman a mano
    con el proveedor y el código: nunca con el texto de la excepción de httpx (que
    trae la petición) ni con los encabezados (que traen la llave)."""
    try:
        with _cliente_http() as http:
            respuesta = http.post(url, **kwargs)
    except httpx.HTTPError as e:
        logger.warning("Voz %s: falla de red (%s)", proveedor, type(e).__name__)
        raise VozFallida(f"voz_red:{proveedor}", transitoria=True) from None

    codigo = respuesta.status_code
    if codigo >= 400:
        transitoria = codigo >= 500 or codigo in (408, 409, 429)
        # 401/403: llave mala o sin saldo; 400/404/415: modelo o formato. Ninguno se
        # arregla reintentando: se registra como error para que lo vea el superadmin.
        nivel = logger.warning if transitoria else logger.error
        nivel("Voz %s: HTTP %s", proveedor, codigo)
        raise VozFallida(f"voz_{codigo}:{proveedor}", transitoria=transitoria)

    try:
        cuerpo = respuesta.json()
    except ValueError:
        raise VozFallida("voz_respuesta_invalida", transitoria=False) from None
    if not isinstance(cuerpo, dict):
        raise VozFallida("voz_respuesta_invalida", transitoria=False)
    return cuerpo
