from app.core.config import settings
from app.modules.telegram import textos
from tests.test_telegram_procesador import DUENO_TG, PEDRO_TG, bot, lector, llega, mensaje, vincular_conductor, vincular_dueno  # noqa: F401


def test_v7_tope_de_voz_tapa_el_aviso_del_tope_de_lecturas(base_datos, db_session, bot, lector, monkeypatch):
    vincular_conductor(db_session, base_datos["empresa_a"])
    vincular_dueno(db_session, base_datos["empresa_a"], base_datos["admin_a"])
    monkeypatch.setattr(settings, "OPENAI_API_KEY", "llave-falsa")
    monkeypatch.setattr(settings, "VOZ_MAX_MINUTOS_DIA_EMPRESA", 0)
    bot.archivos["V1"] = b"o" * 100
    llega(mensaje(PEDRO_TG, None, voice={"file_id": "V1", "file_unique_id": "UV", "duration": 8,
                                         "file_size": 100, "mime_type": "audio/ogg"}))
    assert bot.a(DUENO_TG) == [textos.aviso_dueno_tope_voz()]
    monkeypatch.setattr(settings, "TELEGRAM_MAX_LECTURAS_DIA_EMPRESA", 0)
    llega(mensaje(PEDRO_TG, "almuerzo 15 mil"))
    assert textos.aviso_dueno_tope_lecturas() in bot.a(DUENO_TG), bot.a(DUENO_TG)
