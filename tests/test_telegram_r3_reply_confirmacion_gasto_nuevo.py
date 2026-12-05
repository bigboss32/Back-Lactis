from tests.test_telegram_anotar import escenario, gastos_vigentes, lee  # noqa: F401
from tests.test_telegram_procesador import PEDRO_TG, bot, lector, llega, mensaje  # noqa: F401


def valores(db):
    return sorted(int(g.valor) for g in gastos_vigentes(db))


def ultimo_a_pedro(bot) -> int:
    return 1000 + max(i for i, e in enumerate(bot.enviados, start=1) if e["chat_id"] == PEDRO_TG)


def test_v2_gasto_nuevo_como_reply_a_confirmacion(escenario, db_session, bot, lector):
    lee(lector, (23000, "23 mil", "comida", "almuerzo"))
    llega(mensaje(PEDRO_TG, "almuerzo 23 mil"))
    conf_id = ultimo_a_pedro(bot)
    assert bot.a(PEDRO_TG)[-1].startswith("Anotado: almuerzo $23.000")
    lee(lector, (12500, "12500", "peaje", "peaje"))
    llega(mensaje(PEDRO_TG, "peaje 12500", reply_to_message={"message_id": conf_id}))
    pregunta = bot.a(PEDRO_TG)[-1]
    assert valores(db_session) == [12500, 23000], f"no se anoto el peaje; el bot dijo: {pregunta!r}"
