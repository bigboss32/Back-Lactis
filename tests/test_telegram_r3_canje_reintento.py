from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from app.modules.telegram import procesador, textos
from app.modules.telegram.cliente import TelegramError
from app.modules.telegram.models import UPDATE_ERROR, VINCULO_PENDIENTE, VINCULO_USUARIO, TelegramVinculo
from tests.conftest import auth_headers
from tests.test_telegram_procesador import DUENO_TG, PEDRO_TG, bot, llega, mensaje, vincular_dueno  # noqa: F401

API = "/api/v1/transporte"


def ahora():
    return datetime.now(timezone.utc)


def test_h1_canje_dueno_reintento_dice_que_el_enlace_no_sirve(client, base_datos, db_session, bot):
    h = auth_headers(client, "admin.a")
    codigo = client.post(f"{API}/telegram/codigos/mio", headers=h).json()["codigo"]
    bot.falla_enviar = TelegramError("sendMessage", 502, "Bad Gateway")
    datos = mensaje(DUENO_TG, f"/start {codigo}")
    assert llega(datos) == UPDATE_ERROR
    db_session.expire_all()
    v = db_session.scalars(
        select(TelegramVinculo).where(TelegramVinculo.telegram_user_id == DUENO_TG)
    ).one()
    assert (v.tipo, v.estado, v.deleted_at) == (VINCULO_USUARIO, VINCULO_PENDIENTE, None)
    bot.falla_enviar = None
    assert procesador.barrer_pendientes(ahora() + timedelta(minutes=3)) == 1
    db_session.expire_all()
    v = db_session.get(TelegramVinculo, v.id)
    assert v.deleted_at is None and v.estado == VINCULO_PENDIENTE  # sigue vivo
    assert textos.codigo_invalido() not in bot.a(DUENO_TG)


def test_h1_canje_conductor_reintento_pierde_el_aviso_al_dueno(client, base_datos, db_session, bot):
    vincular_dueno(db_session, base_datos["empresa_a"], base_datos["admin_a"])
    h = auth_headers(client, "admin.a")
    codigo = client.post(f"{API}/telegram/codigos", json={"conductor_nombre": "Pedro Pérez"},
                         headers=h).json()["codigo"]
    bot.falla_enviar = TelegramError("sendMessage", 502, "Bad Gateway")
    assert llega(mensaje(PEDRO_TG, f"/start {codigo}")) == UPDATE_ERROR
    bot.falla_enviar = None
    assert procesador.barrer_pendientes(ahora() + timedelta(minutes=3)) == 1
    assert bot.a(PEDRO_TG)  # el reintento sí le contesta al conductor
    assert bot.a(DUENO_TG), "el dueño nunca recibió 'X vinculó su Telegram'"
