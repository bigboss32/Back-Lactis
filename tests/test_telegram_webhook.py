"""El webhook del bot de Telegram y la tarjeta del superadmin.

Lo que el dueño pidió y estas pruebas cuidan:
- sin bot configurado la URL no existe (404); con el secreto malo o sin él se rechaza
  (403) SIN escribir nada en la base: un extraño que la encuentre no llena la tabla;
- un update bueno se guarda 'pendiente' y se pone en la fila de los hilos del bot; si
  Telegram lo reenvía, queda una sola fila y no se atiende dos veces;
- un cuerpo de más de 1 MB se rechaza (413) aunque mienta en el Content-Length;
- el webhook no usa BackgroundTasks: el mensaje se atiende en un hilo «telegram» propio,
  así una lectura lenta de la IA no deja a la web sin hilos;
- el estado, conectar y desconectar el bot son solo del administrador general.

Nada sale a internet: el cliente de Telegram es un falso.
"""
import asyncio
import inspect
import json
import threading
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import BackgroundTasks
from sqlalchemy import select

from app.core.config import settings
from app.core.fechas import hoy_colombia
from app.modules.telegram import procesador, webhook_router
from app.modules.telegram.cliente import TelegramError
from app.modules.telegram.models import (
    UPDATE_ERROR,
    UPDATE_IGNORADO,
    UPDATE_PENDIENTE,
    IaConsumo,
    TelegramUpdate,
)
from tests.conftest import TestingSessionLocal, auth_headers
from tests.test_telegram_procesador import BOT_ID, bot, mensaje  # noqa: F401 (fixture)

URL = "/api/v1/telegram/webhook"
ADMIN = "/api/v1/telegram/admin/webhook"
SECRETO = {"X-Telegram-Bot-Api-Secret-Token": "secreto-de-prueba"}


@pytest.fixture()
def fila_de_hilos(monkeypatch):
    """Reemplaza `programar` para ver qué se mandó a los hilos sin procesarlo."""
    programados: list[tuple[int, int]] = []
    monkeypatch.setattr(procesador, "programar", lambda b, u: programados.append((b, u)))
    return programados


def filas(db):
    db.expire_all()
    return db.scalars(select(TelegramUpdate)).all()


# ================================================================== webhook
def test_sin_bot_configurado_la_url_no_existe(client, base_datos, db_session):
    r = client.post(URL, json=mensaje(5001, "hola"), headers=SECRETO)
    assert r.status_code == 404
    assert r.json()["error"]["code"] == "not_found"
    assert filas(db_session) == []


def test_secreto_malo_o_ausente_no_escribe_nada(client, base_datos, db_session, bot, fila_de_hilos):
    assert client.post(URL, json=mensaje(5001, "hola")).status_code == 403
    r = client.post(URL, json=mensaje(5001, "hola"),
                    headers={"X-Telegram-Bot-Api-Secret-Token": "secreto-de-prueba-no"})
    assert r.status_code == 403
    assert filas(db_session) == [] and fila_de_hilos == []


def test_update_bueno_queda_pendiente_y_va_a_los_hilos_una_sola_vez(
    client, base_datos, db_session, bot, fila_de_hilos
):
    datos = mensaje(5001, "almuerzo 15 mil")
    r = client.post(URL, json=datos, headers=SECRETO)
    assert r.status_code == 200 and r.json() == {"ok": True}
    # Telegram lo reenvía (no le llegó la respuesta): una sola fila, un solo turno
    assert client.post(URL, json=datos, headers=SECRETO).status_code == 200

    fila, = filas(db_session)
    assert (fila.bot_id, fila.update_id, fila.estado) == (BOT_ID, datos["update_id"], UPDATE_PENDIENTE)
    assert (fila.tipo, fila.telegram_user_id, fila.chat_id) == ("mensaje", 5001, 5001)
    assert fila.payload == datos
    assert fila_de_hilos == [(BOT_ID, datos["update_id"])]
    # En la petición no se habló con Telegram
    assert bot.enviados == []


def test_cuerpo_invalido(client, base_datos, db_session, bot, fila_de_hilos):
    r = client.post(URL, content=b"esto no es json", headers=SECRETO)
    assert r.status_code == 400
    r = client.post(URL, json={"message": {}}, headers=SECRETO)
    assert r.status_code == 400
    assert r.json()["error"]["code"] == "update_invalido"
    assert filas(db_session) == []


def test_cuerpo_de_mas_de_un_mega(client, base_datos, db_session, bot, fila_de_hilos):
    grande = json.dumps({"update_id": 1, "relleno": "x" * (1024 * 1024)}).encode()
    r = client.post(URL, content=grande, headers={**SECRETO, "Content-Type": "application/json"})
    assert r.status_code == 413
    assert filas(db_session) == []


def test_el_tope_cuenta_lo_que_llega_aunque_el_content_length_mienta():
    class PeticionFalsa:
        headers = {"content-length": "10"}

        async def stream(self):
            for _ in range(3):
                yield b"x" * (512 * 1024)

    with pytest.raises(webhook_router.CuerpoMuyGrande):
        asyncio.run(webhook_router._leer_cuerpo(PeticionFalsa()))


def test_el_webhook_no_usa_background_tasks_y_procesa_en_hilos_telegram(base_datos, monkeypatch):
    parametros = inspect.signature(webhook_router.webhook).parameters.values()
    assert all(p.annotation is not BackgroundTasks for p in parametros)
    assert not hasattr(webhook_router, "BackgroundTasks")  # ni siquiera se importa

    hilos: list[str] = []
    monkeypatch.setattr(procesador, "EN_LINEA", False)
    monkeypatch.setattr(procesador, "procesar_update", lambda b, u: hilos.append(threading.current_thread().name))
    futuro = procesador.programar(BOT_ID, 1)
    futuro.result(timeout=10)
    assert hilos and hilos[0].startswith("telegram")

    # Con la fila llena no se encola: queda 'pendiente' para el barrido
    monkeypatch.setattr(procesador, "_en_cola", procesador.MAX_EN_COLA)
    assert procesador.programar(BOT_ID, 2) is None


def test_de_punta_a_punta_un_grupo_se_ignora(client, base_datos, db_session, bot):
    datos = mensaje(5001, "almuerzo 15 mil", chat_type="group")
    assert client.post(URL, json=datos, headers=SECRETO).status_code == 200
    fila, = filas(db_session)
    assert fila.estado == UPDATE_IGNORADO
    assert bot.enviados == []


# ================================================================== admin
def test_la_tarjeta_del_bot_es_solo_del_superadmin(client, base_datos, db_session, bot):
    h = auth_headers(client, "admin.a")
    assert client.get(ADMIN, headers=h).status_code == 403
    assert client.post(ADMIN, headers=h).status_code == 403
    assert client.delete(ADMIN, headers=h).status_code == 403
    assert bot.registrados == [] and bot.borrados == 0


def test_estado_conectar_y_desconectar(client, base_datos, db_session, bot, monkeypatch):
    monkeypatch.setattr(settings, "TELEGRAM_WEBHOOK_URL", "")
    hs = auth_headers(client, "superadmin")
    bot.webhook = {"url": "https://api.ejemplo/api/v1/telegram/webhook", "pending_update_count": 4,
                   "last_error_message": "Connection timed out"}
    db_session.add(IaConsumo(empresa_id=base_datos["empresa_a"].id, dia=hoy_colombia(), lecturas=7))
    with TestingSessionLocal() as s:
        procesador.guardar_update(s, mensaje(5001, "hola"), BOT_ID)
    fila_error = db_session.scalars(select(TelegramUpdate)).one()
    fila_error.estado, fila_error.error = UPDATE_ERROR, "ia_red"
    fila_error.tomado_en = datetime.now(timezone.utc) - timedelta(minutes=3)
    db_session.commit()

    r = client.get(ADMIN, headers=hs)
    assert r.status_code == 200, r.text
    estado = r.json()
    assert estado["bot_configurado"] is True and estado["bot_usuario"] == "LactisPruebaBot"
    assert estado["url_registrada"] == "https://api.ejemplo/api/v1/telegram/webhook"
    assert estado["pendientes"] == 4
    assert estado["ultimo_error_telegram"] == "Connection timed out"
    assert estado["errores_24h"] == 1
    assert [e["motivo"] for e in estado["ultimos_errores"]] == ["ia_red"]
    assert estado["lecturas_hoy"] == 7
    assert settings.TELEGRAM_BOT_TOKEN not in r.text

    r = client.post(ADMIN, headers=hs)
    assert r.status_code == 200, r.text
    assert bot.registrados == [("https://testserver/api/v1/telegram/webhook", "secreto-de-prueba")]
    monkeypatch.setattr(settings, "TELEGRAM_WEBHOOK_URL", "https://back.ejemplo/api/v1/telegram/webhook")
    client.post(ADMIN, headers=hs)
    assert bot.registrados[-1][0] == "https://back.ejemplo/api/v1/telegram/webhook"

    assert client.delete(ADMIN, headers=hs).status_code == 200
    assert bot.borrados == 1


def test_si_telegram_no_contesta_la_tarjeta_lo_dice(client, base_datos, db_session, bot, monkeypatch):
    hs = auth_headers(client, "superadmin")

    def falla():
        raise TelegramError("getWebhookInfo", None, "ConnectError")

    monkeypatch.setattr(bot, "webhook_info", falla)
    r = client.get(ADMIN, headers=hs)
    assert r.status_code == 200
    assert r.json()["ultimo_error_telegram"] == "No se pudo consultar a Telegram (ConnectError)."

    def rechaza(url, secreto):
        raise TelegramError("setWebhook", 400, "bad webhook: HTTPS url must be provided")

    monkeypatch.setattr(bot, "set_webhook", rechaza)
    r = client.post(ADMIN, headers=hs)
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "telegram_error"


def test_sin_bot_no_se_puede_conectar(client, base_datos, db_session):
    hs = auth_headers(client, "superadmin")
    r = client.post(ADMIN, headers=hs)
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "telegram_no_configurado"
    estado = client.get(ADMIN, headers=hs).json()
    assert estado["bot_configurado"] is False and estado["url_registrada"] is None
