from decimal import Decimal
from app.modules.telegram.models import RESULTADO_PREGUNTA, RESULTADO_REEMPLAZADO, TelegramMensaje
from tests.test_telegram_anotar import escenario, gastos_vigentes, lee, mensajes  # noqa: F401
from tests.test_telegram_procesador import PEDRO_TG, bot, lector, llega, mensaje  # noqa: F401


def test_f1_reply_con_completa_false_pierde_el_anterior(escenario, db_session, bot, lector):
    lee(lector, (15000, '15 mil', 'comida', 'almuerzo'), (None, None, 'peaje', 'peaje'), falta='valor')
    llega(mensaje(PEDRO_TG, 'almuerzo 15 mil y peaje'))
    (ant,) = [m for m in mensajes(db_session) if m.resultado == RESULTADO_PREGUNTA]
    assert ant.pregunta['clase'] == 'falta_dato'
    lee(lector, (8000, '8 mil', 'parqueadero', 'parqueadero'), completa_anterior=False)
    llega(mensaje(PEDRO_TG, 'ya le dije, el parqueadero fue 8 mil',
                  reply_to_message={'message_id': ant.respuesta_message_id}))
    db_session.expire_all()
    ant = db_session.get(TelegramMensaje, ant.id)
    valores = sorted(x.valor for x in gastos_vigentes(db_session))
    assert not (ant.resultado == RESULTADO_REEMPLAZADO and Decimal('15000') not in valores), (ant.resultado, valores)
