from datetime import datetime, timedelta, timezone
from sqlalchemy import select
from app.core.config import settings
from app.modules.telegram import procesador, voz
from app.modules.telegram.models import IaConsumo
from tests.test_telegram_anotar import escenario, lee  # noqa: F401
from tests.test_telegram_procesador import BOT_ID, PEDRO_TG, bot, lector, llega, mensaje  # noqa: F401


def test_f11_voz_se_cobra_otra_vez_en_el_reintento(escenario, db_session, bot, lector, monkeypatch):
    monkeypatch.setattr(settings, 'OPENAI_API_KEY', 'llave-falsa')
    llamadas = []

    def transcribir(audio, mime, **kw):
        llamadas.append(1)
        if len(llamadas) == 1:
            raise voz.VozFallida('voz_red', transitoria=True)
        return voz.Transcripcion('peaje doce mil quinientos', 30)

    monkeypatch.setattr(voz, 'transcribir', transcribir)
    bot.archivos['V9'] = b'o' * 100
    lee(lector, (12500, 'doce mil quinientos', 'peaje', 'peaje'))
    datos = mensaje(PEDRO_TG, None, voice={'file_id': 'V9', 'file_unique_id': 'UV9', 'duration': 30,
                                          'file_size': 100, 'mime_type': 'audio/ogg'})
    llega(datos)
    procesador.procesar_update(BOT_ID, datos['update_id'], ahora=datetime.now(timezone.utc) + timedelta(minutes=30))
    assert len(llamadas) == 2
    db_session.expire_all()
    total = sum(c.segundos_voz for c in db_session.scalars(select(IaConsumo)).all())
    assert total == 30, total
