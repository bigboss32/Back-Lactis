from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from app.modules.telegram import procesador
from app.modules.telegram.models import TelegramUpdate
from tests.conftest import TestingSessionLocal
from tests.test_telegram_procesador import BOT_ID, PEDRO_TG, anotador, bot, lector, mensaje, vincular_conductor  # noqa: F401


def test_h7_rafaga_por_recibido_en_despues_de_caida(base_datos, db_session, bot, anotador, lector):
    vincular_conductor(db_session, base_datos["empresa_a"])
    inicio = datetime.now(timezone.utc) - timedelta(hours=1)
    lista = [mensaje(PEDRO_TG, f"peaje {1000 + i}", fecha=inicio + timedelta(seconds=150 * i)) for i in range(25)]
    with TestingSessionLocal() as s:
        for d in lista:
            assert procesador.guardar_update(s, d, BOT_ID)
    for d in lista:
        procesador.procesar_update(BOT_ID, d["update_id"])
    db_session.expire_all()
    ignorados = db_session.scalars(
        select(TelegramUpdate).where(TelegramUpdate.error == procesador.ERROR_RAFAGA)
    ).all()
    assert ignorados == []
