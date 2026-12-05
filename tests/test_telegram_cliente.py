"""EL CLIENTE DE TELEGRAM: que el token del bot no salga NUNCA y que las llamadas
vayan con lo que pide el diseño. Sin red: `httpx.MockTransport`.

Lo que pidió el dueño: «que nadie pueda sacar la llave del bot de los registros».
El token va dentro de la URL de cada llamada; quien lo tenga manda mensajes a nombre
del bot y lee lo que le escriben los conductores.

LO QUE SE MIDE:
  · el token no aparece en los registros (ni los nuestros ni los de httpx) ni en el
    texto de ningún `TelegramError`: con ok=false, con un 500 que no es JSON, con una
    falla de red cuyo texto trae la URL y con una descarga que se pasa del máximo;
  · 429: con retry_after corto se espera y se reintenta UNA vez; con uno largo no se
    bloquea el hilo;
  · la descarga corta al pasar del máximo, con y sin Content-Length;
  · sendMessage con botones inline, teclado fijo persistente, sin sonido y en
    respuesta a otro mensaje; setWebhook sin botar la cola y pidiendo edited_message.
"""
from __future__ import annotations

import json
import logging

import httpx
import pytest

from app.core.config import settings
from app.modules.telegram import cliente as modulo
from app.modules.telegram.cliente import (
    ALLOWED_UPDATES,
    ArchivoMuyGrande,
    TelegramClient,
    TelegramError,
)

TOKEN = "123456789:AAH-token-secreto-de-prueba_xyz"
SECRETO = TOKEN.split(":", 1)[1]


@pytest.fixture(autouse=True)
def token(monkeypatch):
    monkeypatch.setattr(settings, "TELEGRAM_BOT_TOKEN", TOKEN)


@pytest.fixture()
def registro(caplog):
    """Captura TODO: los registros de la app (el logger «quesera» no propaga a la raíz,
    así que se le cuelga el capturador) y los de httpx a nivel DEBUG en la raíz."""
    caplog.set_level(logging.DEBUG)
    app = logging.getLogger("quesera")
    app.addHandler(caplog.handler)
    yield caplog
    app.removeHandler(caplog.handler)


@pytest.fixture()
def sin_dormir(monkeypatch):
    esperas: list[int] = []
    monkeypatch.setattr(modulo, "_dormir", esperas.append)
    return esperas


def cliente_con(handler) -> TelegramClient:
    return TelegramClient(transport=httpx.MockTransport(handler))


def ok(resultado) -> httpx.Response:
    return httpx.Response(200, json={"ok": True, "result": resultado})


def cuerpo(peticion: httpx.Request) -> dict:
    return json.loads(peticion.content or b"{}")


def sin_token(texto: str) -> bool:
    return TOKEN not in texto and SECRETO not in texto


# --------------------------------------------------------------- el token
def test_el_token_no_sale_en_los_registros_ni_en_los_errores(registro):
    def handler(peticion: httpx.Request) -> httpx.Response:
        metodo = peticion.url.path.rsplit("/", 1)[-1]
        if metodo == "sendMessage":
            # Telegram devolviendo el token en la descripción (no debería, pero si pasa…)
            return httpx.Response(400, json={"ok": False, "error_code": 400, "description": f"Bad Request: {TOKEN}"})
        if metodo == "getMe":
            return httpx.Response(502, text=f"<html>Bad gateway {peticion.url}</html>")
        if metodo == "getWebhookInfo":
            # El texto de la excepción de httpx trae la URL, con el token adentro.
            raise httpx.ConnectError(f"no se pudo conectar a {peticion.url}", request=peticion)
        return httpx.Response(200, headers={"content-length": "999999"}, content=b"x" * 10)

    errores: list[TelegramError] = []
    with cliente_con(handler) as cliente:
        assert sin_token(repr(cliente))
        for llamada in (
            lambda: cliente.enviar(1, "hola"),
            lambda: cliente.yo(),
            lambda: cliente.webhook_info(),
            lambda: cliente.descargar("photos/file_1.jpg", max_bytes=1000),
        ):
            with pytest.raises(TelegramError) as e:
                llamada()
            errores.append(e.value)

    # Con el logger de httpx en DEBUG en la raíz igual no sale nada: el módulo lo
    # subió a WARNING al importarse.
    assert logging.getLogger("httpx").level >= logging.WARNING
    assert registro.records, "se esperaba al menos un aviso en el registro"
    for linea in registro.records:
        assert sin_token(linea.getMessage()), linea.getMessage()
    assert sin_token(registro.text)
    for error in errores:
        assert sin_token(str(error)) and sin_token(repr(error))
        assert all(sin_token(str(a)) for a in error.args)
        # Nada encadenado que un traceback pudiera imprimir.
        assert error.__cause__ is None
        assert error.__context__ is None or error.__suppress_context__ is True
    assert [e.codigo for e in errores] == [400, 502, None, 413]
    assert errores[0].descripcion == "Bad Request: <token>"
    assert errores[2].transitorio is True and errores[0].transitorio is False


def test_sin_token_no_se_arma_el_cliente(monkeypatch):
    monkeypatch.setattr(settings, "TELEGRAM_BOT_TOKEN", "")
    with pytest.raises(TelegramError) as e:
        TelegramClient()
    assert e.value.metodo == "config"


# ------------------------------------------------------------------- 429
def test_429_corto_espera_y_reintenta_una_vez(sin_dormir):
    respuestas = [
        httpx.Response(429, json={"ok": False, "error_code": 429, "description": "Too Many Requests", "parameters": {"retry_after": 3}}),
        ok({"message_id": 77}),
    ]
    llamadas = []

    def handler(peticion):
        llamadas.append(peticion)
        return respuestas.pop(0)

    assert cliente_con(handler).enviar(5, "Anotado: almuerzo $15.000") == 77
    assert sin_dormir == [3]
    assert len(llamadas) == 2


def test_429_largo_no_bloquea_el_hilo(sin_dormir):
    def handler(peticion):
        return httpx.Response(429, json={"ok": False, "error_code": 429, "description": "Too Many Requests", "parameters": {"retry_after": 30}})

    with pytest.raises(TelegramError) as e:
        cliente_con(handler).enviar(5, "hola")
    assert sin_dormir == []
    assert (e.value.codigo, e.value.retry_after, e.value.transitorio) == (429, 30, True)


def test_429_dos_veces_seguidas_no_reintenta_sin_fin(sin_dormir):
    llamadas = []

    def handler(peticion):
        llamadas.append(peticion)
        return httpx.Response(429, json={"ok": False, "error_code": 429, "description": "Too Many Requests", "parameters": {"retry_after": 1}})

    with pytest.raises(TelegramError):
        cliente_con(handler).enviar(5, "hola")
    assert len(llamadas) == 2 and sin_dormir == [1]


# --------------------------------------------------------------- descarga
def test_descarga_que_pasa_del_maximo_por_content_length():
    def handler(peticion):
        assert peticion.url.path == f"/file/bot{TOKEN}/voice/file_9.oga"
        return httpx.Response(200, headers={"content-length": "5000"}, content=b"a" * 5000)

    with pytest.raises(ArchivoMuyGrande):
        cliente_con(handler).descargar("voice/file_9.oga", max_bytes=4999)


def test_descarga_que_pasa_del_maximo_sin_content_length():
    """El encabezado puede faltar: se cuenta lo que va llegando y se corta."""

    def trozos():
        for _ in range(10):
            yield b"b" * 1000

    def handler(peticion):
        return httpx.Response(200, content=trozos())  # sin Content-Length: va por partes

    with pytest.raises(ArchivoMuyGrande) as e:
        cliente_con(handler).descargar("documents/file_2.pdf", max_bytes=2500)
    assert e.value.codigo == 413


def test_descarga_dentro_del_maximo_y_ruta_rara():
    def handler(peticion):
        return httpx.Response(200, content=b"\xff\xd8recibo")

    cliente = cliente_con(handler)
    assert cliente.descargar("photos/file_1.jpg", max_bytes=100) == b"\xff\xd8recibo"
    for ruta in ("../otro/archivo", "/etc/passwd", ""):
        with pytest.raises(TelegramError):
            cliente.descargar(ruta, max_bytes=100)


def test_get_file():
    def handler(peticion):
        assert peticion.url.path.endswith("/getFile")
        assert cuerpo(peticion) == {"file_id": "AgAC-foto"}
        return ok({"file_id": "AgAC-foto", "file_unique_id": "u1", "file_size": 45210, "file_path": "photos/file_1.jpg"})

    assert cliente_con(handler).archivo("AgAC-foto") == ("photos/file_1.jpg", 45210)


# --------------------------------------------------------------- mensajes
def test_enviar_con_botones_sin_sonido_y_en_respuesta():
    enviados = []

    def handler(peticion):
        enviados.append((peticion.url.path, cuerpo(peticion)))
        return ok({"message_id": 10})

    botones = [[{"text": "Deshacer", "callback_data": "dz:0123456789abcdef0123456789abcdef"}, {"text": "Ver en Lactis", "url": "https://lactis.maroa.co/transporte"}]]
    assert cliente_con(handler).enviar(99, "Anotado: almuerzo $15.000", botones, responder_a=55, silencioso=True) == 10
    ((ruta, datos),) = enviados
    assert ruta == f"/bot{TOKEN}/sendMessage"
    assert datos == {
        "chat_id": 99,
        "text": "Anotado: almuerzo $15.000",
        "reply_markup": {"inline_keyboard": botones},
        "reply_parameters": {"message_id": 55, "allow_sending_without_reply": True},
        "disable_notification": True,
    }
    assert "parse_mode" not in datos


def test_enviar_con_teclado_fijo():
    enviados = []

    def handler(peticion):
        enviados.append(cuerpo(peticion))
        return ok({"message_id": 11})

    cliente_con(handler).enviar(99, "Listo.", teclado=[["Cuánto me queda", "Lo de hoy"]])
    assert enviados[0]["reply_markup"] == {
        "keyboard": [[{"text": "Cuánto me queda"}, {"text": "Lo de hoy"}]],
        "is_persistent": True,
        "resize_keyboard": True,
    }
    assert "disable_notification" not in enviados[0]


def test_botones_mal_armados_no_llegan_a_telegram():
    def handler(peticion):  # pragma: no cover - no debe llamarse
        raise AssertionError("no debía llamar a Telegram")

    cliente = cliente_con(handler)
    with pytest.raises(ValueError):
        cliente.enviar(1, "x", [[{"text": "a", "callback_data": "pq:" + "x" * 62}]])  # 65 bytes
    with pytest.raises(ValueError):
        cliente.enviar(1, "x", [[{"text": "a", "callback_data": "dz"}]], teclado=[["Lo de hoy"]])
    with pytest.raises(ValueError):
        cliente.enviar(1, "x", [[{"text": "sin acción"}]])


def test_texto_largo_se_corta_al_limite():
    enviados = []

    def handler(peticion):
        enviados.append(cuerpo(peticion))
        return ok({"message_id": 1})

    cliente_con(handler).enviar(1, "a" * 5000)
    assert len(enviados[0]["text"]) == 4096 and enviados[0]["text"].endswith("…")


def test_editar_texto_y_botones():
    enviados = []
    respuestas = [
        ok(True),
        httpx.Response(400, json={"ok": False, "error_code": 400, "description": "Bad Request: message is not modified: specified new message content and reply markup are exactly the same"}),
        ok(True),
        httpx.Response(400, json={"ok": False, "error_code": 400, "description": "Bad Request: message to edit not found"}),
    ]

    def handler(peticion):
        enviados.append((peticion.url.path.rsplit("/", 1)[-1], cuerpo(peticion)))
        return respuestas.pop(0)

    cliente = cliente_con(handler)
    cliente.editar(1, 2, "Deshecho por Pedro a las 4:15 p. m.")
    cliente.editar(1, 2, "Deshecho por Pedro a las 4:15 p. m.")  # el mismo texto otra vez: no es error
    cliente.editar_botones(1, 2)  # quitar los botones
    with pytest.raises(TelegramError):
        cliente.editar(1, 3, "otro")
    assert enviados[0] == ("editMessageText", {"chat_id": 1, "message_id": 2, "text": "Deshecho por Pedro a las 4:15 p. m."})
    assert enviados[2] == ("editMessageReplyMarkup", {"chat_id": 1, "message_id": 2, "reply_markup": {"inline_keyboard": []}})


def test_responder_callback():
    enviados = []
    respuestas = [
        ok(True),
        httpx.Response(400, json={"ok": False, "error_code": 400, "description": "Bad Request: query is too old and response timeout expired or query ID is invalid"}),
    ]

    def handler(peticion):
        enviados.append(cuerpo(peticion))
        return respuestas.pop(0)

    cliente = cliente_con(handler)
    assert cliente.responder_callback("cb1", "Eso ya no lo puedo quitar yo. Pídale al dueño que lo corrija en Lactis.", alerta=True) is True
    assert cliente.responder_callback("cb2") is False  # vencido: no es un error
    assert enviados[0] == {
        "callback_query_id": "cb1",
        "text": "Eso ya no lo puedo quitar yo. Pídale al dueño que lo corrija en Lactis.",
        "show_alert": True,
    }
    assert enviados[1] == {"callback_query_id": "cb2"}


def test_accion_escribiendo_no_revienta():
    def handler(peticion):
        return httpx.Response(500, json={"ok": False, "error_code": 500, "description": "Internal"})

    cliente_con(handler).accion_escribiendo(1)  # cortesía: si falla, no pasa nada


# ---------------------------------------------------------------- webhook
def test_webhook():
    enviados = []

    def handler(peticion):
        metodo = peticion.url.path.rsplit("/", 1)[-1]
        enviados.append((metodo, cuerpo(peticion)))
        if metodo == "getWebhookInfo":
            return ok({"url": "https://api.ejemplo/telegram/webhook", "pending_update_count": 2})
        if metodo == "getMe":
            return ok({"id": 123456789, "is_bot": True, "username": "lactis_bot"})
        return ok(True)

    cliente = cliente_con(handler)
    cliente.set_webhook("https://api.ejemplo/telegram/webhook", "secreto-del-webhook")
    cliente.borrar_webhook()
    assert cliente.webhook_info()["pending_update_count"] == 2
    assert cliente.yo()["username"] == "lactis_bot"

    assert enviados[0] == (
        "setWebhook",
        {
            "url": "https://api.ejemplo/telegram/webhook",
            "secret_token": "secreto-del-webhook",
            "allowed_updates": ["message", "edited_message", "callback_query"],
            "max_connections": 10,
            "drop_pending_updates": False,
        },
    )
    assert "edited_message" in ALLOWED_UPDATES
    assert enviados[1] == ("deleteWebhook", {"drop_pending_updates": False})
