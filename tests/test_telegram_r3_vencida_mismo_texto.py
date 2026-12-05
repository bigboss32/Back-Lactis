from app.modules.telegram import barrido
from app.modules.telegram.models import MOTIVO_PREGUNTA_VENCIDA, PREGUNTA_ELEGIR_VIAJE, RESULTADO_ANOTADO, RESULTADO_PREGUNTA, TelegramMensaje
from tests.test_telegram_anotar import al_dueno, escenario, gastos_vigentes, lee, mensajes  # noqa: F401
from tests.test_telegram_barrido import atrasar, correr, recargar, viaje_de_pedro
from tests.test_telegram_procesador import PEDRO_TG, bot, lector, llega, mensaje, toque  # noqa: F401


def test_h3_vencida_no_se_da_por_la_misma_por_texto_igual(escenario, db_session, bot, lector):
    viaje_de_pedro(escenario["client"], escenario["h"], placa="PED002", destino="Medellín")
    lee(lector, (12500, "12500", "peaje", "peaje"))
    llega(mensaje(PEDRO_TG, "peaje 12500"))
    (a,) = mensajes(db_session)
    assert a.resultado == RESULTADO_PREGUNTA and a.pregunta["clase"] == PREGUNTA_ELEGIR_VIAJE
    llega(mensaje(PEDRO_TG, "peaje 12500"))
    _, b = mensajes(db_session)
    assert b.resultado == RESULTADO_PREGUNTA, (b.resultado, b.motivo)
    llega(toque(PEDRO_TG, f"pq:{b.id.hex}:{b.n_pregunta}:0"))
    b = recargar(db_session, TelegramMensaje, b.id)
    assert b.resultado == RESULTADO_ANOTADO
    assert len(gastos_vigentes(db_session)) == 1
    bot.enviados.clear()

    atrasar(db_session, a.id, created_at=32, updated_at=25)
    correr(barrido.tarea_preguntas_vencidas)
    a = recargar(db_session, TelegramMensaje, a.id)
    assert a.motivo == MOTIVO_PREGUNTA_VENCIDA, a.motivo   # hoy: era_el_mismo
    assert al_dueno(bot), "el dueno no se entero"
