from tests.test_telegram_procesador import EXTRANO_TG, bot, llega, mensaje  # noqa: F401


def test_h6_start_basura_no_tiene_tope(base_datos, db_session, bot):
    for _ in range(10):
        llega(mensaje(EXTRANO_TG, "/start AAAAAAAAAAAAAAAAAAAAAA"))
    assert len(bot.a(EXTRANO_TG)) <= 3
