"""Cliente de la Bot API de Telegram (httpx, sin librerías de bots).

Por qué a mano y no con python-telegram-bot: el bot solo usa una docena de métodos y
todos son un POST con JSON. Una librería de bots trae su propio bucle, su propio
modelo de hilos y su propio manejo de errores, y aquí ya hay webhook, barrido e
idempotencia propios (ver diseño §1.1).

LA REGLA DE ORO DE ESTE ARCHIVO: EL TOKEN NUNCA SALE.
La URL de cada llamada lleva el token del bot (`/bot<token>/<método>` y
`/file/bot<token>/<ruta>`). Quien lo tenga manda mensajes a nombre del bot y lee
todo lo que le escriben los conductores. Por eso:
  - el logger «httpx» (que a nivel INFO escribe cada URL que pide) se sube a WARNING
    al importar este módulo, y lo mismo «httpcore»;
  - `TelegramError` se arma solo con el método, el código y la descripción que
    devuelve Telegram (a la que además se le borra el token si apareciera);
  - las excepciones de httpx (cuyo texto puede traer la URL) se cambian por
    `TelegramError` con `from None`, para que el traceback no las arrastre;
  - `repr()` del cliente no muestra el token.

`TelegramClient()` se instancia DENTRO de cada función que lo usa, para que las
pruebas lo reemplacen (mismo patrón que Wompi). Acepta `transport` para que las
pruebas propias del cliente usen `httpx.MockTransport` sin red.
"""
from __future__ import annotations

import json
import logging
import time
from typing import Any

import httpx

from app.core.config import settings
from app.core.logging_config import get_logger

logger = get_logger("telegram.cliente")

# httpx registra a nivel INFO «HTTP Request: POST https://api.telegram.org/bot<TOKEN>/…».
# En Render eso dejaría el token en los registros. Se sube a WARNING aquí, al importar,
# para que valga aunque nadie se acuerde de hacerlo en el arranque.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

URL_BASE = "https://api.telegram.org"
TIMEOUT_SEGUNDOS = 15.0
# Una descarga de foto o audio puede tardar más que un sendMessage.
TIMEOUT_DESCARGA_SEGUNDOS = 30.0

# Límites de la Bot API (core.telegram.org/bots/api). Se cortan aquí para no gastar
# una llamada en algo que Telegram va a rechazar.
MAX_TEXTO = 4096
MAX_TEXTO_CALLBACK = 200
MAX_CALLBACK_DATA_BYTES = 64

# Ante un 429, Telegram dice cuántos segundos esperar. Si es poco se espera y se
# reintenta UNA vez; si es más, no se bloquea el hilo: se devuelve el error y el
# barrido lo intenta después.
MAX_ESPERA_429 = 5

# Lo que el webhook recibe. `edited_message` va para poder contestarle al conductor
# que los mensajes editados no se toman (enmienda A14): si no se pide, Telegram no lo
# manda y el conductor creería que su corrección quedó.
ALLOWED_UPDATES = ["message", "edited_message", "callback_query"]
# Un solo worker de uvicorn: más conexiones simultáneas no ayudan.
MAX_CONEXIONES_WEBHOOK = 10

# Se deja como variable del módulo para que las pruebas no duerman de verdad.
_dormir = time.sleep


class TelegramError(Exception):
    """Falla de una llamada a Telegram. Nunca lleva la URL ni el token.

    - `metodo`: el método de la Bot API («sendMessage», «getFile», «descarga»…).
    - `codigo`: el error_code de Telegram o el estado HTTP; None si fue la red.
    - `descripcion`: la descripción de Telegram o el tipo de falla de red.
    - `retry_after`: segundos que pidió esperar Telegram en un 429.
    """

    def __init__(
        self,
        metodo: str,
        codigo: int | None,
        descripcion: str,
        retry_after: int | None = None,
    ) -> None:
        self.metodo = metodo
        self.codigo = codigo
        self.descripcion = _sin_token(descripcion or "")[:300]
        self.retry_after = retry_after
        super().__init__(f"Telegram {metodo}: {codigo if codigo is not None else 'red'} {self.descripcion}")

    @property
    def transitorio(self) -> bool:
        """True si vale la pena reintentar más tarde (red, 429 o 5xx).

        También 401 y 404 de la Bot API: así contesta Telegram cuando el token se revocó o
        se cambió en BotFather y el servidor todavía tiene el viejo. Es un problema de
        configuración, no del chat: cuando se arregla, lo pendiente tiene que salir. (El
        404 de una DESCARGA sí es del archivo, que ya no está en Telegram.) Los 400 y 403
        sí son del chat (bot bloqueado, chat que no existe) y no se reintentan."""
        return self.codigo is None or self.codigo == 429 or self.codigo >= 500 or self.de_configuracion

    @property
    def de_configuracion(self) -> bool:
        """401/404 de la Bot API: el token que tiene el servidor no sirve (ver `transitorio`)."""
        return self.codigo == 401 or (self.codigo == 404 and self.metodo != "descarga")


class ArchivoMuyGrande(TelegramError):
    """La descarga pasó del máximo permitido: se corta sin terminar de bajarla."""


def _sin_token(texto: str) -> str:
    """Borra el token (y su parte secreta) de un texto, por si Telegram o httpx lo
    devolvieran dentro de una descripción. Es una segunda reja: la primera es no
    ponerlo nunca en un mensaje."""
    token = settings.TELEGRAM_BOT_TOKEN
    if not token or not texto:
        return texto
    texto = texto.replace(token, "<token>")
    secreto = token.split(":", 1)[-1]
    if len(secreto) >= 8:
        texto = texto.replace(secreto, "<token>")
    return texto


def _recortar(texto: str, maximo: int) -> str:
    """Telegram rechaza los textos largos entero; mejor cortarlo y que llegue."""
    if len(texto) <= maximo:
        return texto
    return texto[: maximo - 1] + "…"


def teclado_inline(botones: list[list[dict[str, str]]]) -> dict[str, Any]:
    """Filas de botones `{"text", "callback_data" | "url"}` → reply_markup inline.

    Valida aquí el límite de 64 bytes del callback_data: si un callback se pasa,
    Telegram rechaza el mensaje ENTERO y el conductor se queda sin confirmación. Es
    un error de programación, así que se avisa con ValueError y no con TelegramError.
    """
    filas: list[list[dict[str, str]]] = []
    for fila in botones:
        nueva: list[dict[str, str]] = []
        for boton in fila:
            if "callback_data" in boton:
                if len(boton["callback_data"].encode("utf-8")) > MAX_CALLBACK_DATA_BYTES:
                    raise ValueError(
                        f"callback_data de más de {MAX_CALLBACK_DATA_BYTES} bytes: "
                        f"{boton['callback_data'][:20]}…"
                    )
            elif "url" not in boton:
                raise ValueError("Cada botón necesita callback_data o url")
            nueva.append(dict(boton))
        filas.append(nueva)
    return {"inline_keyboard": filas}


def teclado_fijo(filas: list[list[str]]) -> dict[str, Any]:
    """El teclado de abajo que no se va (enmienda U8): «Cuánto me queda», «Lo de hoy».

    `is_persistent` lo deja visible aunque el conductor lo esconda, y
    `resize_keyboard` lo hace del tamaño de los botones y no de media pantalla.
    """
    return {
        "keyboard": [[{"text": texto} for texto in fila] for fila in filas],
        "is_persistent": True,
        "resize_keyboard": True,
    }


class TelegramClient:
    """Llamadas a la Bot API. Una instancia por tarea; se cierra con `cerrar()` o
    usándola en un `with`."""

    def __init__(self, token: str | None = None, transport: httpx.BaseTransport | None = None) -> None:
        self._token = token if token is not None else settings.TELEGRAM_BOT_TOKEN
        if not self._token:
            raise TelegramError("config", None, "Falta TELEGRAM_BOT_TOKEN")
        self._http = httpx.Client(base_url=URL_BASE, timeout=TIMEOUT_SEGUNDOS, transport=transport)

    def __repr__(self) -> str:  # el token jamás en un repr (un logger.debug(cliente) lo filtraría)
        return "TelegramClient(<token oculto>)"

    def __enter__(self) -> TelegramClient:
        return self

    def __exit__(self, *_: object) -> None:
        self.cerrar()

    def cerrar(self) -> None:
        self._http.close()

    # ------------------------------------------------------------------ base
    def _llamar(
        self,
        metodo: str,
        datos: dict[str, Any] | None = None,
        *,
        reintento: bool = True,
        archivos: dict[str, tuple[str, bytes, str]] | None = None,
    ) -> Any:
        """POST a un método y devuelve `result`. Un 429 corto se espera y se
        reintenta una sola vez; cualquier otra falla es `TelegramError`.

        Con `archivos` va como multipart (sendVoice): los campos que no son texto
        (reply_parameters) se mandan en JSON, como pide la Bot API."""
        try:
            if archivos:
                campos = {
                    k: v if isinstance(v, str) else json.dumps(v)
                    for k, v in (datos or {}).items()
                }
                respuesta = self._http.post(
                    f"/bot{self._token}/{metodo}", data=campos, files=archivos
                )
            else:
                respuesta = self._http.post(f"/bot{self._token}/{metodo}", json=datos or {})
        except httpx.HTTPError as e:
            # El texto de las excepciones de httpx puede traer la URL: solo se guarda el tipo.
            logger.warning("Telegram %s: falla de red (%s)", metodo, type(e).__name__)
            raise TelegramError(metodo, None, type(e).__name__) from None

        try:
            cuerpo = respuesta.json()
        except ValueError:
            logger.warning("Telegram %s: respuesta que no es JSON (HTTP %s)", metodo, respuesta.status_code)
            raise TelegramError(metodo, respuesta.status_code, "respuesta que no es JSON") from None

        if isinstance(cuerpo, dict) and cuerpo.get("ok"):
            return cuerpo.get("result")

        cuerpo = cuerpo if isinstance(cuerpo, dict) else {}
        codigo = cuerpo.get("error_code") or respuesta.status_code
        descripcion = str(cuerpo.get("description") or "")
        parametros = cuerpo.get("parameters") or {}
        retry_after = parametros.get("retry_after") if isinstance(parametros, dict) else None
        if codigo == 429 and reintento and isinstance(retry_after, int) and retry_after <= MAX_ESPERA_429:
            _dormir(retry_after)
            return self._llamar(metodo, datos, reintento=False, archivos=archivos)
        error = TelegramError(metodo, codigo, descripcion, retry_after=retry_after)
        logger.warning("%s", error)
        raise error

    # -------------------------------------------------------------- mensajes
    def enviar(
        self,
        chat_id: int,
        texto: str,
        botones: list[list[dict[str, str]]] | None = None,
        responder_a: int | None = None,
        *,
        teclado: list[list[str]] | None = None,
        silencioso: bool = False,
    ) -> int:
        """sendMessage. Devuelve el message_id.

        - `botones`: filas de botones inline (Deshacer, Ver en Lactis, preguntas).
        - `teclado`: el teclado fijo de abajo. Telegram no deja mandar los dos en el
          mismo mensaje, por eso se rechaza pedir ambos.
        - `silencioso`: `disable_notification`; los gastos anotados llegan sin sonido
          al dueño y lo que pide acción llega con sonido (enmienda U4).
        - Sin parse_mode: el texto va tal cual, así un «<» o un «*» del conductor no
          rompe el mensaje ni se interpreta como formato.
        """
        if botones and teclado:
            raise ValueError("Un mensaje no puede llevar botones inline y teclado fijo a la vez")
        datos: dict[str, Any] = {"chat_id": chat_id, "text": _recortar(texto, MAX_TEXTO)}
        if botones:
            datos["reply_markup"] = teclado_inline(botones)
        elif teclado:
            datos["reply_markup"] = teclado_fijo(teclado)
        if responder_a is not None:
            # allow_sending_without_reply: si el mensaje original se borró, igual llega.
            datos["reply_parameters"] = {"message_id": responder_a, "allow_sending_without_reply": True}
        if silencioso:
            datos["disable_notification"] = True
        resultado = self._llamar("sendMessage", datos)
        return int(resultado["message_id"])

    def copiar(
        self,
        chat_id: int,
        de_chat_id: int,
        message_id: int,
        *,
        silencioso: bool = False,
    ) -> int:
        """copyMessage: el mismo mensaje (la foto del recibo con su texto, el PDF, la nota
        de voz) en otro chat, sin el «Reenviado de». Devuelve el message_id de la copia."""
        datos: dict[str, Any] = {"chat_id": chat_id, "from_chat_id": de_chat_id, "message_id": message_id}
        if silencioso:
            datos["disable_notification"] = True
        resultado = self._llamar("copyMessage", datos)
        return int(resultado["message_id"])

    def enviar_voz(
        self,
        chat_id: int,
        audio: bytes,
        responder_a: int | None = None,
        *,
        silencioso: bool = False,
    ) -> int:
        """sendVoice con un Ogg/Opus (la respuesta en voz). Devuelve el message_id."""
        datos: dict[str, Any] = {"chat_id": str(chat_id)}
        if responder_a is not None:
            datos["reply_parameters"] = {"message_id": responder_a, "allow_sending_without_reply": True}
        if silencioso:
            datos["disable_notification"] = "true"
        resultado = self._llamar(
            "sendVoice", datos, archivos={"voice": ("respuesta.ogg", audio, "audio/ogg")}
        )
        return int(resultado["message_id"])

    def editar(
        self,
        chat_id: int,
        message_id: int,
        texto: str,
        botones: list[list[dict[str, str]]] | None = None,
    ) -> None:
        """editMessageText. Sin `botones`, el mensaje queda sin botones (así se quita
        el [Deshacer] de un gasto ya deshecho)."""
        datos: dict[str, Any] = {
            "chat_id": chat_id,
            "message_id": message_id,
            "text": _recortar(texto, MAX_TEXTO),
        }
        if botones:
            datos["reply_markup"] = teclado_inline(botones)
        self._editar("editMessageText", datos)

    def editar_botones(
        self,
        chat_id: int,
        message_id: int,
        botones: list[list[dict[str, str]]] | None = None,
    ) -> None:
        """editMessageReplyMarkup: cambia solo los botones (por ejemplo [Deshacer] →
        [¿Seguro? Toque otra vez]). Sin `botones`, los quita."""
        datos = {
            "chat_id": chat_id,
            "message_id": message_id,
            "reply_markup": teclado_inline(botones) if botones else {"inline_keyboard": []},
        }
        self._editar("editMessageReplyMarkup", datos)

    def _editar(self, metodo: str, datos: dict[str, Any]) -> None:
        try:
            self._llamar(metodo, datos)
        except TelegramError as e:
            # Editar con lo mismo que ya tenía es un 400 «message is not modified».
            # Pasa con un doble toque o un reintento del barrido: el mensaje ya quedó
            # como se quería, así que no es un error.
            if e.codigo == 400 and "message is not modified" in e.descripcion.lower():
                return
            raise

    def responder_callback(self, callback_id: str, texto: str | None = None, alerta: bool = False) -> bool:
        """answerCallbackQuery. Hay que llamarlo SIEMPRE: si no, el botón se queda
        con el relojito dando vueltas en el celular del conductor.

        Devuelve False (sin error) si Telegram dice que el callback ya venció: pasa
        cuando el barrido procesa un toque viejo, y para entonces ya no hay relojito
        que quitar.
        """
        datos: dict[str, Any] = {"callback_query_id": callback_id}
        if texto:
            datos["text"] = _recortar(texto, MAX_TEXTO_CALLBACK)
        if alerta:
            datos["show_alert"] = True
        try:
            self._llamar("answerCallbackQuery", datos)
        except TelegramError as e:
            descripcion = e.descripcion.lower()
            if e.codigo == 400 and ("query is too old" in descripcion or "query id is invalid" in descripcion):
                return False
            raise
        return True

    def accion_escribiendo(self, chat_id: int) -> None:
        """sendChatAction «typing»: el conductor ve «escribiendo…» mientras se lee
        la foto o el audio. Si falla no importa: es cortesía, no se reintenta."""
        try:
            self._llamar("sendChatAction", {"chat_id": chat_id, "action": "typing"})
        except TelegramError:
            pass

    # -------------------------------------------------------------- archivos
    def archivo(self, file_id: str) -> tuple[str, int | None]:
        """getFile → (file_path, file_size). La ruta sirve al menos una hora."""
        resultado = self._llamar("getFile", {"file_id": file_id})
        ruta = (resultado or {}).get("file_path")
        if not ruta:
            raise TelegramError("getFile", None, "Telegram no devolvió la ruta del archivo")
        tamano = resultado.get("file_size")
        return str(ruta), int(tamano) if isinstance(tamano, int) else None

    def descargar(self, file_path: str, max_bytes: int) -> bytes:
        """Baja un archivo y CORTA si pasa de `max_bytes`, sin terminar de bajarlo.

        Se revisa el Content-Length y además se cuenta lo que va llegando, porque el
        encabezado puede faltar o mentir. El tope protege la memoria del servidor
        (Render con poca RAM): un audio o un PDF de 20 MB no debe entrar entero.
        """
        if not file_path or file_path.startswith("/") or ".." in file_path.split("/"):
            raise TelegramError("descarga", None, "ruta de archivo inválida")
        try:
            with self._http.stream(
                "GET", f"/file/bot{self._token}/{file_path}", timeout=TIMEOUT_DESCARGA_SEGUNDOS
            ) as respuesta:
                if respuesta.status_code != 200:
                    raise TelegramError("descarga", respuesta.status_code, "no se pudo bajar el archivo")
                declarado = respuesta.headers.get("content-length")
                if declarado and declarado.isdigit() and int(declarado) > max_bytes:
                    raise ArchivoMuyGrande("descarga", 413, f"el archivo pesa más de {max_bytes} bytes")
                partes: list[bytes] = []
                total = 0
                for trozo in respuesta.iter_bytes():
                    total += len(trozo)
                    if total > max_bytes:
                        raise ArchivoMuyGrande("descarga", 413, f"el archivo pesa más de {max_bytes} bytes")
                    partes.append(trozo)
        except httpx.HTTPError as e:
            logger.warning("Telegram descarga: falla de red (%s)", type(e).__name__)
            raise TelegramError("descarga", None, type(e).__name__) from None
        return b"".join(partes)

    # --------------------------------------------------------------- webhook
    def set_webhook(self, url: str, secret: str) -> None:
        """setWebhook con el secreto que Telegram manda en cada POST.

        `drop_pending_updates=False` (enmienda A17): si se vuelve a registrar el
        webhook con mensajes en cola, esos mensajes son gastos de los conductores y
        no se pueden perder en silencio.
        """
        self._llamar(
            "setWebhook",
            {
                "url": url,
                "secret_token": secret,
                "allowed_updates": ALLOWED_UPDATES,
                "max_connections": MAX_CONEXIONES_WEBHOOK,
                "drop_pending_updates": False,
            },
        )

    def borrar_webhook(self) -> None:
        """deleteWebhook, también sin botar lo que está en cola."""
        self._llamar("deleteWebhook", {"drop_pending_updates": False})

    def webhook_info(self) -> dict[str, Any]:
        """getWebhookInfo: url, pending_update_count, last_error_message…"""
        return dict(self._llamar("getWebhookInfo") or {})

    def yo(self) -> dict[str, Any]:
        """getMe: sirve para comprobar que el token es bueno y ver el @usuario real."""
        return dict(self._llamar("getMe") or {})
