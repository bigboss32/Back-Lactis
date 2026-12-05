from datetime import datetime, timedelta, timezone

from app.modules.telegram import barrido
from app.modules.telegram.models import (
    MOTIVO_SIN_VIAJE, RESULTADO_NO_ANOTADO, RESULTADO_PREGUNTA, RESULTADO_REENVIADO, TelegramMensaje,
)
from tests.conftest import auth_headers
from tests.test_telegram_anotar import escenario, lee, mensajes  # noqa: F401
from tests.test_telegram_barrido import atrasar, correr, recargar, viaje_de_pedro
from tests.test_telegram_procesador import BOT_ID, PEDRO_TG, bot, lector, llega, mensaje, vincular_conductor  # noqa: F401

JUAN_TG = 5002


def ahora():
    return datetime.now(timezone.utc)


def test_h3_preguntas_de_empresa_bloqueada_tapan_el_vencimiento(
    escenario, db_session, bot, lector, base_datos, monkeypatch
):
    lee(lector, (32, "32", "comida", "almuerzo"))
    llega(mensaje(PEDRO_TG, "almuerzo 32"))
    (m,) = mensajes(db_session)
    assert m.resultado == RESULTADO_PREGUNTA
    atrasar(db_session, m.id, updated_at=25)
    empresa_b = base_datos["empresa_b"]
    juan = vincular_conductor(db_session, empresa_b, "Juan Gómez", JUAN_TG)
    bloqueada = TelegramMensaje(
        empresa_id=empresa_b.id, vinculo_id=juan.id, bot_id=BOT_ID, update_id=999_001,
        chat_id=JUAN_TG, telegram_message_id=1, fecha_mensaje=ahora() - timedelta(hours=40),
        clase="texto", texto="peaje 12", resultado=RESULTADO_PREGUNTA,
        pregunta=dict(m.pregunta or {}), n_pregunta=1,
    )
    db_session.add(bloqueada)
    db_session.commit()
    atrasar(db_session, bloqueada.id, updated_at=40)
    monkeypatch.setattr(barrido, "MAX_POR_TAREA", 1)  # el mismo efecto que 50 bloqueadas
    monkeypatch.setattr(barrido, "bot_bloqueado", lambda db, eid: eid == empresa_b.id)
    for _ in range(3):
        correr(barrido.tarea_preguntas_vencidas)
    assert recargar(db_session, TelegramMensaje, bloqueada.id).resultado == RESULTADO_PREGUNTA
    assert recargar(db_session, TelegramMensaje, m.id).resultado == RESULTADO_NO_ANOTADO


def test_h3_gastos_guardados_de_otro_conductor_tapan_la_oferta(
    client, base_datos, db_session, bot, lector, monkeypatch
):
    vincular_conductor(db_session, base_datos["empresa_a"])
    vincular_conductor(db_session, base_datos["empresa_a"], "Juan Gómez", JUAN_TG)
    h = auth_headers(client, "admin.a")
    lee(lector, (20000, "20 mil", "comida", "cena"))
    llega(mensaje(JUAN_TG, "cena 20 mil"))
    lee(lector, (15000, "15 mil", "comida", "almuerzo"))
    llega(mensaje(PEDRO_TG, "almuerzo 15 mil"))
    ms = mensajes(db_session)
    assert [(x.resultado, x.motivo) for x in ms] == [(RESULTADO_REENVIADO, MOTIVO_SIN_VIAJE)] * 2
    juan_m = next(x for x in ms if x.chat_id == JUAN_TG)
    pedro_m = next(x for x in ms if x.chat_id == PEDRO_TG)
    atrasar(db_session, juan_m.id, created_at=3)
    atrasar(db_session, pedro_m.id, created_at=1)
    bot.enviados.clear()
    viaje_de_pedro(client, h)
    monkeypatch.setattr(barrido, "MAX_POR_TAREA", 1)
    for _ in range(3):
        correr(barrido.tarea_gastos_sin_anotar)
    assert len(bot.a(PEDRO_TG)) == 1, "Pedro nunca recibe ¿Los anoto ahí?"
