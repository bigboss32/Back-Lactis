from app.modules.telegram.cliente import TelegramError
from tests.test_telegram_anotar import escenario, mensajes  # noqa: F401
from tests.test_telegram_procesador import PEDRO_TG, bot, fila, lector, llega, mensaje  # noqa: F401


def test_h4_getfile_400_pierde_la_foto_en_silencio(escenario, db_session, bot, lector, monkeypatch):
    def archivo(file_id):
        raise TelegramError("getFile", 400, "Bad Request: wrong file_id or the file is temporarily unavailable")

    monkeypatch.setattr(bot, "archivo", archivo)
    bot.enviados.clear()
    datos = mensaje(PEDRO_TG, None, photo=[
        {"file_id": "f1", "file_unique_id": "u1", "file_size": 1000, "width": 10, "height": 10}
    ])
    llega(datos)
    f = fila(db_session, datos)
    assert (f.estado, f.error, f.intentos) == ("error", "telegram_400", 3)  # definitivo
    assert mensajes(db_session) == []
    assert bot.a(PEDRO_TG), "al conductor no se le dijo nada y el update quedó definitivo"
