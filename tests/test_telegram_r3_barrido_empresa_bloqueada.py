from datetime import datetime, timedelta, timezone
from itertools import count
from app.core.config import settings
from app.modules.telegram import barrido
from app.modules.telegram.models import RESULTADO_NO_ANOTADO, RESULTADO_PREGUNTA, TelegramMensaje
from tests.test_telegram_barrido import correr
from tests.test_telegram_procesador import BOT_ID, PEDRO_TG, bot, vincular_conductor  # noqa: F401

_uid = count(900_000)


def _pregunta(empresa_id, vinculo_id, chat_id, horas):
    viejo = datetime.now(timezone.utc) - timedelta(hours=horas)
    return TelegramMensaje(
        empresa_id=empresa_id, vinculo_id=vinculo_id, bot_id=BOT_ID, update_id=next(_uid),
        chat_id=chat_id, telegram_message_id=1, fecha_mensaje=viejo, clase="texto",
        texto="almuerzo 15000", resultado=RESULTADO_PREGUNTA,
        pregunta={"clase": "elegir_viaje", "texto": "¿En cuál viaje?", "clave": "viaje", "n": 1, "opciones": []},
        created_at=viejo, updated_at=viejo,
    )


def test_v6_preguntas_de_empresa_bloqueada_atascan_el_vencimiento(base_datos, db_session, bot, monkeypatch):
    a, b = base_datos["empresa_a"], base_datos["empresa_b"]
    monkeypatch.setattr(settings, "TELEGRAM_EMPRESAS_HABILITADAS", str(a.id))
    va = vincular_conductor(db_session, a)
    vb = vincular_conductor(db_session, b, nombre="Luis Bloqueado", telegram_user_id=5002)
    for _ in range(barrido.MAX_POR_TAREA):
        db_session.add(_pregunta(b.id, vb.id, 5002, horas=72))
    propia = _pregunta(a.id, va.id, PEDRO_TG, horas=30)
    db_session.add(propia)
    db_session.commit()
    propia_id = propia.id
    correr(barrido.tarea_preguntas_vencidas)
    db_session.expire_all()
    assert db_session.get(TelegramMensaje, propia_id).resultado == RESULTADO_NO_ANOTADO
