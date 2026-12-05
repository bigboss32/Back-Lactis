from app.core.config import settings
from app.modules.telegram import textos
from app.modules.telegram.models import PREGUNTA_FALTA_DATO
from tests.test_telegram_anotar import escenario, lee, mensajes  # noqa: F401
from tests.test_telegram_procesador import JPEG, PEDRO_TG, bot, lector, llega, mensaje  # noqa: F401


def test_h9_misma_foto_con_pregunta_sin_botones(escenario, db_session, bot, lector, monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "UPLOADS_DIR", str(tmp_path))
    bot.archivos["F1"] = JPEG
    foto = [{"file_id": "F1", "file_unique_id": "U1", "file_size": len(JPEG)}]
    lee(lector, (None, None, "comida", "almuerzo"), falta="ilegible")
    llega(mensaje(PEDRO_TG, None, photo=foto))
    (p,) = mensajes(db_session)
    assert p.pregunta["clase"] == PREGUNTA_FALTA_DATO and p.pregunta["opciones"] == []
    lee(lector, (45000, "45.000", "comida", "almuerzo"))
    llega(mensaje(PEDRO_TG, None, photo=foto, caption="total 45.000"))
    ultimo = bot.a(PEDRO_TG)[-1]
    assert ultimo != textos.toque_un_boton(), "le pide tocar botones que no existen"
