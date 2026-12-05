from app.modules.telegram.models import PREGUNTA_CAMBIAR_VALOR
from tests.test_telegram_anotar import escenario, lee, mensajes  # noqa: F401
from tests.test_telegram_procesador import PEDRO_TG, bot, lector, llega, mensaje  # noqa: F401


def test_h4_reply_con_gasto_nuevo_no_es_cambio_de_valor(escenario, db_session, bot, lector):
    lee(lector, (23000, "23 mil", "comida", "almuerzo"))
    llega(mensaje(PEDRO_TG, "almuerzo 23 mil"))
    (anotado,) = mensajes(db_session)
    lee(lector, (32000, "32 mil", "peaje", "peaje"))
    llega(mensaje(PEDRO_TG, "peaje 32 mil", reply_to_message={"message_id": anotado.respuesta_message_id}))
    cambio = [m for m in mensajes(db_session) if (m.pregunta or {}).get("clase") == PREGUNTA_CAMBIAR_VALOR]
    assert cambio == [], bot.a(PEDRO_TG)[-1]
