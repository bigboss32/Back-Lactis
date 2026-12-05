from datetime import datetime, timezone
from itertools import count
from app.modules.telegram import textos
from app.modules.telegram.models import UPDATE_PROCESADO
from tests.test_telegram_anotar import escenario, gastos_vigentes, lee  # noqa: F401
from tests.test_telegram_procesador import PEDRO_TG, bot, lector, llega, mensaje  # noqa: F401

_uid = count(900_000)


def valores(db):
    return sorted(int(g.valor) for g in gastos_vigentes(db))


def _editado_ubicacion(user_id, message_id, lat):
    ahora = int(datetime.now(timezone.utc).timestamp())
    return {
        "update_id": next(_uid),
        "edited_message": {
            "message_id": message_id, "date": ahora - 60, "edit_date": ahora,
            "chat": {"id": user_id, "type": "private"},
            "from": {"id": user_id, "is_bot": False, "first_name": "Pedro"},
            "location": {"latitude": lat, "longitude": -74.0, "live_period": 28800},
        },
    }


def test_v5_ubicacion_en_vivo_llena_el_chat_y_dispara_la_rafaga(escenario, db_session, bot, lector):
    inicio = mensaje(PEDRO_TG, None, location={"latitude": 4.0, "longitude": -74.0, "live_period": 28800})
    llega(inicio)
    mid = inicio["message"]["message_id"]
    for i in range(21):
        llega(_editado_ubicacion(PEDRO_TG, mid, 4.0 + i / 1000))
    editados = [t for t in bot.a(PEDRO_TG) if t == textos.mensaje_editado()]
    lee(lector, (15000, "15 mil", "comida", "almuerzo"))
    estado = llega(mensaje(PEDRO_TG, "almuerzo 15 mil"))
    assert (estado, valores(db_session), len(editados)) == (UPDATE_PROCESADO, [15000], 0)
