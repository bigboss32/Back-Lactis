"""GEMINI (Google) COMO LA IA DEL BOT: lee los gastos y pasa las notas de voz a texto con
una sola llave. Sin red: el cliente HTTP se cambia por uno con `httpx.MockTransport`.

LO QUE SE MIDE:
  · quién lee: Claude si está su llave, si no Gemini; IA_PROVEEDOR lo fija;
  · la petición: el mismo prompt (systemInstruction), el esquema pasado a responseSchema
    (anyOf con null → nullable, sin additionalProperties ni format), la foto como
    inlineData y la llave en el encabezado, nunca en la URL;
  · la respuesta se valida con el mismo Pydantic; el pensamiento no se toma como texto;
  · 429/5xx/red son pasajeros (y se reintentan), 4xx de configuración no; un bloqueo
    de Google es un rechazo; MAX_TOKENS se reintenta una vez con el doble;
  · el motivo cabe en telegram_mensajes.motivo (VARCHAR 30) y no lleva la llave;
  · la voz con Gemini cobra los segundos estimados.
"""
from __future__ import annotations

import base64
import json
import logging

import httpx
import pytest

from app.core.config import settings
from app.modules.telegram import gemini, lectura, voz
from app.modules.telegram.lectura import ESQUEMA_GEMINI, ESQUEMA_LECTURA, LecturaFallida, leer

LLAVE = "AIza-prueba-no-es-real"

LECTURA_OK = {
    "tipo": "gastos",
    "gastos": [{"valor_cop": 15000, "valor_literal": "15 mil", "categoria": "comida",
                "concepto": "almuerzo", "lugar": None, "fecha": None}],
    "forma_pago": "no_dice", "falta": "nada", "completa_anterior": False, "nota": None,
}


def respuesta(texto: str, fin: str = "STOP", **extra) -> dict:
    return {
        "candidates": [{"content": {"parts": [{"text": "pensando…", "thought": True}, {"text": texto}]},
                        "finishReason": fin}],
        "usageMetadata": {"promptTokenCount": 1200, "candidatesTokenCount": 80, "thoughtsTokenCount": 20},
        "modelVersion": "gemini-flash-latest",
        "responseId": "resp-1",
        **extra,
    }


@pytest.fixture()
def api(monkeypatch):
    vistas: list[httpx.Request] = []
    cola: list = []

    def handler(peticion: httpx.Request) -> httpx.Response:
        peticion.read()
        vistas.append(peticion)
        siguiente = cola.pop(0) if len(cola) > 1 else cola[0]
        if isinstance(siguiente, Exception):
            raise siguiente
        return siguiente

    monkeypatch.setattr(gemini, "_cliente_http", lambda: httpx.Client(transport=httpx.MockTransport(handler)))
    monkeypatch.setattr(gemini.time, "sleep", lambda s: None)
    monkeypatch.setattr(settings, "ANTHROPIC_API_KEY", "")
    monkeypatch.setattr(settings, "GEMINI_API_KEY", LLAVE)
    monkeypatch.setattr(settings, "IA_PROVEEDOR", "")
    monkeypatch.setattr(settings, "OPENAI_API_KEY", "")
    monkeypatch.setattr(settings, "DEEPGRAM_API_KEY", "")
    monkeypatch.setattr(settings, "VOZ_PROVEEDOR", "")
    monkeypatch.setattr(settings, "GEMINI_MODELO", "gemini-flash-latest")
    return vistas, cola


def contenido_con_foto() -> list[dict]:
    return lectura.armar_contenido(
        fecha_mensaje=lectura.datetime(2026, 12, 4, 15, 0, tzinfo=lectura.timezone.utc),
        texto="acpm", imagen=b"\xff\xd8\xff-foto", imagen_tipo="image/jpeg",
    )


# ------------------------------------------------------------ quién lee
def test_quien_lee_claude_si_esta_su_llave_si_no_gemini(monkeypatch):
    monkeypatch.setattr(settings, "IA_PROVEEDOR", "")
    monkeypatch.setattr(settings, "ANTHROPIC_API_KEY", "")
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "")
    assert settings.ia_proveedor is None and not settings.ia_configurada
    monkeypatch.setattr(settings, "GEMINI_API_KEY", LLAVE)
    assert settings.ia_proveedor == "gemini" and settings.ia_configurada
    monkeypatch.setattr(settings, "ANTHROPIC_API_KEY", "sk-ant-prueba")
    assert settings.ia_proveedor == "anthropic"
    monkeypatch.setattr(settings, "IA_PROVEEDOR", "Gemini ")
    assert settings.ia_proveedor == "gemini"
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "")
    assert settings.ia_proveedor is None  # fijado sin su llave: no hay IA, no se cambia sola


def test_la_voz_usa_gemini_si_no_hay_otra_llave(monkeypatch):
    monkeypatch.setattr(settings, "VOZ_PROVEEDOR", "")
    for llave in ("OPENAI_API_KEY", "DEEPGRAM_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.setattr(settings, llave, "")
    assert settings.voz_proveedor is None and not settings.voz_configurada
    monkeypatch.setattr(settings, "GEMINI_API_KEY", LLAVE)
    assert settings.voz_proveedor == "gemini"
    monkeypatch.setattr(settings, "OPENAI_API_KEY", "sk-openai")
    assert settings.voz_proveedor == "openai"
    monkeypatch.setattr(settings, "VOZ_PROVEEDOR", "deepgram")
    assert settings.voz_proveedor is None  # sin llave de Deepgram


# ------------------------------------------------------------ el esquema
def test_el_esquema_de_gemini_es_el_mismo_en_su_formato():
    esquema = ESQUEMA_GEMINI
    texto = json.dumps(esquema)
    assert "additionalProperties" not in texto and '"format"' not in texto and "anyOf" not in texto
    assert esquema["propertyOrdering"] == list(ESQUEMA_LECTURA["properties"])
    assert esquema["required"] == ESQUEMA_LECTURA["required"]
    gasto = esquema["properties"]["gastos"]["items"]
    assert gasto["properties"]["valor_cop"] == {"type": "integer", "nullable": True}
    assert gasto["properties"]["fecha"] == {"type": "string", "nullable": True}
    assert gasto["properties"]["categoria"]["enum"] == list(lectura.CATEGORIAS)
    assert esquema["properties"]["nota"] == {"type": "string", "nullable": True}


# ------------------------------------------------------------ la lectura
def test_lee_con_gemini_el_mismo_prompt_esquema_y_la_foto(api):
    vistas, cola = api
    cola.append(httpx.Response(200, json=respuesta(json.dumps(LECTURA_OK))))
    lectura_ok, uso = leer(contenido_con_foto())

    assert lectura_ok.gastos[0].valor_cop == 15000 and lectura_ok.gastos[0].concepto == "almuerzo"
    (peticion,) = vistas
    assert str(peticion.url) == (
        "https://generativelanguage.googleapis.com/v1beta/models/gemini-flash-latest:generateContent"
    )
    assert peticion.headers["x-goog-api-key"] == LLAVE and LLAVE not in str(peticion.url)
    cuerpo = json.loads(peticion.content)
    assert cuerpo["systemInstruction"]["parts"][0]["text"] == lectura.SISTEMA_LECTURA
    config = cuerpo["generationConfig"]
    assert config["responseMimeType"] == "application/json" and config["responseSchema"] == ESQUEMA_GEMINI
    partes = cuerpo["contents"][0]["parts"]
    foto = partes[0]["inlineData"]
    assert foto["mimeType"] == "image/jpeg" and base64.b64decode(foto["data"]) == b"\xff\xd8\xff-foto"
    assert "<mensaje>acpm</mensaje>" in partes[-1]["text"]
    assert uso["proveedor"] == "gemini" and uso["llamadas"] == 1
    assert (uso["entrada"], uso["salida"], uso["modelo"]) == (1200, 100, "gemini-flash-latest")


def test_cada_llamada_pasa_por_el_tope(api):
    vistas, cola = api
    cola.extend([httpx.Response(200, json=respuesta("{", fin="MAX_TOKENS")),
                 httpx.Response(200, json=respuesta(json.dumps(LECTURA_OK)))])
    contadas = []
    leer(contenido_con_foto(), antes_de_cada_llamada=lambda: contadas.append(1))
    assert len(contadas) == 2 and len(vistas) == 2
    assert json.loads(vistas[1].content)["generationConfig"]["maxOutputTokens"] == lectura.MAX_TOKENS_REINTENTO


@pytest.mark.parametrize(
    "respuestas, motivo, transitoria, llamadas",
    [
        ([httpx.Response(429, json={"error": {"status": "RESOURCE_EXHAUSTED"}})], "ia_limite", True, 3),
        ([httpx.Response(503)], "ia_503", True, 3),
        ([httpx.ConnectError("sin red")], "ia_red", True, 3),
        ([httpx.Response(403, json={"error": {"status": "PERMISSION_DENIED"}})], "ia_config:403", False, 1),
        ([httpx.Response(404, json={"error": {"status": "NOT_FOUND"}})], "ia_config:404", False, 1),
        ([httpx.Response(200, json=respuesta("", fin="SAFETY"))], "ia_rechazo", False, 1),
        ([httpx.Response(200, json={"promptFeedback": {"blockReason": "PROHIBITED_CONTENT"}})], "ia_rechazo", False, 1),
        ([httpx.Response(200, json=respuesta("no es json"))], "ia_salida_invalida", True, 1),
        ([httpx.Response(200, json=respuesta("   "))], "ia_sin_texto", True, 1),
    ],
)
def test_los_errores_se_clasifican_y_no_llevan_la_llave(api, respuestas, motivo, transitoria, llamadas, caplog):
    vistas, cola = api
    cola.extend(respuestas)
    caplog.set_level(logging.DEBUG)
    with pytest.raises(LecturaFallida) as e:
        leer(contenido_con_foto())
    assert (e.value.motivo, e.value.transitoria, len(vistas)) == (motivo, transitoria, llamadas)
    assert len(e.value.motivo) <= 30  # telegram_mensajes.motivo es VARCHAR(30)
    assert LLAVE not in e.value.motivo and LLAVE not in caplog.text


def test_un_reintento_que_sale_bien_no_falla(api):
    vistas, cola = api
    cola.extend([httpx.Response(503), httpx.Response(200, json=respuesta(json.dumps(LECTURA_OK)))])
    lectura_ok, uso = leer(contenido_con_foto())
    assert lectura_ok.tipo == "gastos" and len(vistas) == 2 and uso["llamadas"] == 1


def test_el_pdf_va_como_inline_data(api):
    vistas, cola = api
    cola.append(httpx.Response(200, json=respuesta(json.dumps(LECTURA_OK))))
    contenido = lectura.armar_contenido(
        fecha_mensaje=lectura.datetime(2026, 12, 4, tzinfo=lectura.timezone.utc), pdf=b"%PDF-1.4 recibo"
    )
    leer(contenido)
    partes = json.loads(vistas[0].content)["contents"][0]["parts"]
    assert partes[0]["inlineData"]["mimeType"] == "application/pdf"


# ------------------------------------------------------------ la voz
def test_la_voz_con_gemini_transcribe_y_cobra_lo_estimado(api):
    vistas, cola = api
    cola.append(httpx.Response(200, json=respuesta("  peaje doce mil quinientos  ")))
    nota = b"OggS" + b"\x00" * 3996
    t = voz.transcribir(nota, "audio/ogg", duracion_declarada=7)
    assert t.texto == "peaje doce mil quinientos" and t.segundos == voz.segundos_a_cobrar(7, len(nota))
    cuerpo = json.loads(vistas[0].content)
    audio = cuerpo["contents"][0]["parts"][0]["inlineData"]
    assert audio["mimeType"] == "audio/ogg" and base64.b64decode(audio["data"]) == nota
    assert "responseSchema" not in cuerpo["generationConfig"]


def test_la_voz_con_gemini_clasifica_los_errores(api):
    vistas, cola = api
    cola.append(httpx.Response(401, json={"error": {"status": "UNAUTHENTICATED"}}))
    with pytest.raises(voz.VozFallida) as e:
        voz.transcribir(b"OggS" + b"\x00" * 100, "audio/ogg", duracion_declarada=3)
    assert e.value.motivo == "voz_config:401:gemini" and not e.value.transitoria
    assert len(e.value.motivo) <= 30

    cola.clear()
    cola.append(httpx.ConnectError("sin red"))
    with pytest.raises(voz.VozFallida) as e:
        voz.transcribir(b"OggS" + b"\x00" * 100, "audio/ogg", duracion_declarada=3)
    assert e.value.motivo == "voz_red:gemini" and e.value.transitoria


def test_sin_ninguna_llave_de_voz_no_se_llama_a_nadie(api, monkeypatch):
    vistas, cola = api
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "")
    with pytest.raises(voz.VozFallida) as e:
        voz.transcribir(b"OggS" + b"\x00" * 100, "audio/ogg", duracion_declarada=3)
    assert e.value.motivo == "voz_sin_llave" and vistas == []


def test_la_voz_cortada_por_el_tope_se_reintenta_y_no_se_anota_a_medias(api):
    vistas, cola = api
    cola.extend([httpx.Response(200, json=respuesta("peaje doce mil y", fin="MAX_TOKENS")),
                 httpx.Response(200, json=respuesta("peaje doce mil y almuerzo veinte mil"))])
    t = voz.transcribir(b"OggS" + b"\x00" * 100, "audio/ogg", duracion_declarada=3)
    assert t.texto == "peaje doce mil y almuerzo veinte mil"
    topes = [json.loads(v.content)["generationConfig"]["maxOutputTokens"] for v in vistas]
    assert topes == list(voz.GEMINI_TOPES_VOZ)

    vistas.clear(); cola.clear()
    cola.append(httpx.Response(200, json=respuesta("peaje doce", fin="MAX_TOKENS")))
    with pytest.raises(voz.VozFallida) as e:
        voz.transcribir(b"OggS" + b"\x00" * 100, "audio/ogg", duracion_declarada=3)
    assert e.value.motivo == "voz_max_tokens:gemini" and len(vistas) == 2


def test_408_y_409_son_pasajeros_y_un_cuerpo_raro_no_revienta(api):
    vistas, cola = api
    cola.append(httpx.Response(409, json={"error": {"status": "ABORTED"}}))
    with pytest.raises(LecturaFallida) as e:
        leer(contenido_con_foto())
    assert (e.value.motivo, e.value.transitoria, len(vistas)) == ("ia_409", True, 3)

    for cuerpo in ([{"error": {"status": "INVALID_ARGUMENT"}}], ["x"], "texto"):
        vistas.clear(); cola.clear()
        cola.append(httpx.Response(400, json=cuerpo))
        with pytest.raises(LecturaFallida) as e:
            leer(contenido_con_foto())
        assert e.value.motivo == "ia_config:400"

    vistas.clear(); cola.clear()
    cola.append(httpx.Response(200, json=[{"candidates": []}]))
    with pytest.raises(LecturaFallida) as e:
        leer(contenido_con_foto())
    assert e.value.motivo == "ia_salida_invalida"
