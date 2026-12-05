from datetime import datetime, timezone
from itertools import count
from tests.test_telegram_anotar import escenario, gastos_vigentes, lee  # noqa: F401
from tests.test_telegram_procesador import PEDRO_TG, bot, lector, llega, mensaje  # noqa: F401

_uid = count(900_000)


def test_v8_editado_sin_anotar_no_manda_a_deshacer(escenario, db_session, bot, lector):
    lee(lector, (15, "15", "comida", "almuerzo"))
    datos = mensaje(PEDRO_TG, "almuerzo 15")
    llega(datos)
    assert gastos_vigentes(db_session) == []
    cuerpo = dict(datos["message"], text="almuerzo 15000",
                  edit_date=int(datetime.now(timezone.utc).timestamp()))
    llega({"update_id": next(_uid), "edited_message": cuerpo})
    respuesta = bot.a(PEDRO_TG)[-1]
    assert "Deshacer" not in respuesta, respuesta
