"""LAS NOTAS DE VOZ A TEXTO: OpenAI por defecto, Deepgram detrás de VOZ_PROVEEDOR, y
los segundos que se cobran. Sin red: el cliente HTTP se cambia por uno con
`httpx.MockTransport`.

Lo que pidió el dueño: «que el conductor pueda mandar un audio, pero que no se gaste
la plata de la voz sin control y que la llave no quede regada».

LO QUE SE MIDE:
  · la petición a OpenAI: multipart con el modelo de VOZ_MODELO (configurable),
    language=es y el archivo como «.ogg» (la extensión «.oga» de Telegram no está en
    la lista de OpenAI);
  · la de Deepgram: nova-3, es-419, el audio crudo con su Content-Type;
  · los segundos: los que reporta el proveedor, o si no, el mayor entre lo declarado y
    el piso por peso (una nota con duration=0 no pasa gratis);
  · sin llave no se llama a nadie; 5xx/429/red son pasajeros y 401 no; la llave no
    aparece en el error ni en los registros.
"""
from __future__ import annotations

import logging

import httpx
import pytest

from app.core.config import settings
from app.modules.telegram import voz
from app.modules.telegram.voz import (
    Transcripcion,
    VozFallida,
    nombre_de_archivo,
    segundos_a_cobrar,
    transcribir,
)

LLAVE_OPENAI = "sk-openai-prueba-no-es-real"
LLAVE_DEEPGRAM = "dg-prueba-no-es-real"
NOTA = b"OggS" + b"\x00" * 3996  # 4.000 bytes: piso de 1 segundo


@pytest.fixture()
def peticiones(monkeypatch):
    """Cambia el cliente HTTP de voz por uno falso. Devuelve (lista de peticiones,
    función para cargar la respuesta)."""
    vistas: list[httpx.Request] = []
    estado = {"responder": lambda peticion: httpx.Response(200, json={"text": " hola "})}

    def handler(peticion: httpx.Request) -> httpx.Response:
        peticion.read()
        vistas.append(peticion)
        return estado["responder"](peticion)

    monkeypatch.setattr(voz, "_cliente_http", lambda: httpx.Client(transport=httpx.MockTransport(handler)))
    monkeypatch.setattr(settings, "OPENAI_API_KEY", LLAVE_OPENAI)
    monkeypatch.setattr(settings, "DEEPGRAM_API_KEY", LLAVE_DEEPGRAM)
    monkeypatch.setattr(settings, "VOZ_PROVEEDOR", "openai")
    monkeypatch.setattr(settings, "VOZ_MODELO", "modelo-de-voz-de-prueba")

    def cargar(responder):
        estado["responder"] = responder

    return vistas, cargar


@pytest.fixture()
def registro(caplog):
    caplog.set_level(logging.DEBUG)
    app = logging.getLogger("quesera")
    app.addHandler(caplog.handler)
    yield caplog
    app.removeHandler(caplog.handler)


# ------------------------------------------------------------------ OpenAI
def test_openai_manda_el_modelo_configurado_en_espanol_y_como_ogg(peticiones):
    vistas, cargar = peticiones
    cargar(lambda p: httpx.Response(200, json={"text": "  tanqueé 180 mil en Puerto Boyacá  ", "usage": {"type": "duration", "seconds": 6.2}}))

    resultado = transcribir(NOTA, "audio/ogg", duracion_declarada=5)

    # Lo que se le devuelve al conductor va sin espacios de sobra; 6,2 s se cobran como 7.
    assert resultado == Transcripcion(texto="tanqueé 180 mil en Puerto Boyacá", segundos=7)
    (peticion,) = vistas
    assert str(peticion.url) == "https://api.openai.com/v1/audio/transcriptions"
    assert peticion.headers["authorization"] == f"Bearer {LLAVE_OPENAI}"
    cuerpo = peticion.content
    assert b'name="model"\r\n\r\nmodelo-de-voz-de-prueba\r\n' in cuerpo
    assert b'name="language"\r\n\r\nes\r\n' in cuerpo
    assert b'filename="nota.ogg"' in cuerpo
    assert b"Content-Type: audio/ogg" in cuerpo
    assert b'name="prompt"' not in cuerpo  # sin pistas largas


def test_openai_sin_duracion_usa_la_estimada(peticiones):
    """Si OpenAI no reporta los segundos se guarda lo que se cobró antes de llamar:
    declarados 0, pero 40.000 bytes de Opus son por lo menos 10 segundos."""
    _, cargar = peticiones
    cargar(lambda p: httpx.Response(200, json={"text": "almuerzo 15 mil"}))
    assert transcribir(b"x" * 40_000, "audio/ogg", duracion_declarada=0).segundos == 10


def test_audio_reenviado_conserva_su_extension(peticiones):
    vistas, _ = peticiones
    transcribir(NOTA, "audio/mpeg", nombre="Nota del ayudante.MP3")
    assert b'filename="audio.mp3"' in vistas[0].content
    assert b"Content-Type: audio/mpeg" in vistas[0].content


# ---------------------------------------------------------------- Deepgram
def test_deepgram_detras_de_voz_proveedor(peticiones, monkeypatch):
    vistas, cargar = peticiones
    monkeypatch.setattr(settings, "VOZ_PROVEEDOR", "deepgram")
    cargar(
        lambda p: httpx.Response(
            200,
            json={
                "metadata": {"duration": 4.01},
                "results": {"channels": [{"alternatives": [{"transcript": " peaje 12.500 "}]}]},
            },
        )
    )

    assert transcribir(NOTA, "audio/ogg", duracion_declarada=4) == Transcripcion(texto="peaje 12.500", segundos=5)
    (peticion,) = vistas
    assert peticion.url.host == "api.deepgram.com" and peticion.url.path == "/v1/listen"
    assert dict(peticion.url.params) == {"model": "nova-3", "language": "es-419", "smart_format": "true"}
    assert peticion.headers["authorization"] == f"Token {LLAVE_DEEPGRAM}"
    assert peticion.headers["content-type"] == "audio/ogg"
    assert peticion.content == NOTA


def test_deepgram_respuesta_sin_transcripcion(peticiones, monkeypatch):
    _, cargar = peticiones
    monkeypatch.setattr(settings, "VOZ_PROVEEDOR", "deepgram")
    cargar(lambda p: httpx.Response(200, json={"results": {"channels": []}}))
    with pytest.raises(VozFallida) as e:
        transcribir(NOTA, "audio/ogg")
    assert (e.value.motivo, e.value.transitoria) == ("voz_respuesta_invalida", False)


# ------------------------------------------------------------------ errores
@pytest.mark.parametrize("proveedor", ["openai", "deepgram"])
def test_sin_llave_no_se_llama_a_nadie(peticiones, monkeypatch, proveedor):
    vistas, _ = peticiones
    monkeypatch.setattr(settings, "VOZ_PROVEEDOR", proveedor)
    monkeypatch.setattr(settings, "OPENAI_API_KEY", "")
    monkeypatch.setattr(settings, "DEEPGRAM_API_KEY", "")
    with pytest.raises(VozFallida) as e:
        transcribir(NOTA, "audio/ogg")
    assert (e.value.motivo, e.value.transitoria) == ("voz_sin_llave", False)
    assert vistas == []


@pytest.mark.parametrize(
    ("codigo", "transitoria"),
    [(500, True), (503, True), (429, True), (401, False), (400, False), (404, False)],
)
def test_errores_http(peticiones, registro, codigo, transitoria):
    _, cargar = peticiones
    cargar(lambda p: httpx.Response(codigo, json={"error": {"message": f"llave {LLAVE_OPENAI} inválida"}}))
    with pytest.raises(VozFallida) as e:
        transcribir(NOTA, "audio/ogg")
    assert e.value.transitoria is transitoria
    assert e.value.motivo == f"voz_{codigo}:openai"
    assert LLAVE_OPENAI not in str(e.value)
    assert LLAVE_OPENAI not in registro.text
    assert registro.records  # quedó registrado (sin la llave)


def test_falla_de_red_es_pasajera_y_no_suelta_la_llave(peticiones, registro):
    _, cargar = peticiones

    def caida(peticion):
        raise httpx.ConnectError(f"sin red; cabeceras {dict(peticion.headers)}", request=peticion)

    cargar(caida)
    with pytest.raises(VozFallida) as e:
        transcribir(NOTA, "audio/ogg")
    assert (e.value.motivo, e.value.transitoria) == ("voz_red:openai", True)
    assert e.value.__cause__ is None and e.value.__suppress_context__ is True
    assert LLAVE_OPENAI not in str(e.value) and LLAVE_OPENAI not in registro.text


def test_respuesta_que_no_es_json(peticiones):
    _, cargar = peticiones
    cargar(lambda p: httpx.Response(200, text="<html>error</html>"))
    with pytest.raises(VozFallida) as e:
        transcribir(NOTA, "audio/ogg")
    assert e.value.motivo == "voz_respuesta_invalida"


# ------------------------------------------------------------------ segundos
@pytest.mark.parametrize(
    ("declarada", "n_bytes", "esperado"),
    [
        (7, 1_000, 7),  # lo declarado manda si es más que el piso
        (0, 40_000, 10),  # duration=0 mentiroso: 40.000 / 4.000 = 10
        (None, 0, 1),  # nunca menos de 1
        (3, 12_001, 4),  # 12.001 / 4.000 = 3,0003 → 4
        (-5, 4_000, 1),  # un negativo no resta
    ],
)
def test_segundos_a_cobrar(declarada, n_bytes, esperado):
    assert segundos_a_cobrar(declarada, n_bytes) == esperado


def test_nombre_de_archivo():
    assert nombre_de_archivo("audio/ogg") == "nota.ogg"
    assert nombre_de_archivo(None) == "nota.ogg"
    assert nombre_de_archivo("audio/mpeg") == "nota.mp3"
    assert nombre_de_archivo("audio/ogg", "voice.oga") == "audio.ogg"
    assert nombre_de_archivo("audio/mp4", "grabación.m4a") == "audio.m4a"
    assert nombre_de_archivo("audio/ogg", "raro.../../x") == "nota.ogg"


def test_constantes_coherentes():
    """Dos minutos de nota caben en el tope de descarga con margen."""
    assert voz.MAX_SEGUNDOS_NOTA * voz.BYTES_POR_SEGUNDO_MAX < voz.MAX_BYTES_AUDIO
