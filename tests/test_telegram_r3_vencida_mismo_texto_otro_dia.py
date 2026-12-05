import uuid
from datetime import datetime, timedelta, timezone
from app.modules.telegram import barrido
from app.modules.telegram.models import MOTIVO_PREGUNTA_VENCIDA, RESULTADO_NO_ANOTADO, RESULTADO_PREGUNTA, TelegramMensaje
from app.modules.transporte.models import Viaje
from tests.test_telegram_anotar import al_dueno, escenario, gastos_vigentes, lee, mensajes  # noqa: F401
from tests.test_telegram_barrido import atrasar, correr, viaje_de_pedro
from tests.test_telegram_procesador import PEDRO_TG, bot, lector, llega, mensaje  # noqa: F401


def valores(db):
    return sorted(int(g.valor) for g in gastos_vigentes(db))


def test_v3_pregunta_vencida_no_es_era_el_mismo_por_texto_igual(escenario, db_session, bot, lector):
    client, h = escenario["client"], escenario["h"]
    segundo = viaje_de_pedro(client, h, placa="PED002", destino="Cali")
    lee(lector, (15000, "15000", "comida", "almuerzo"))
    ayer = datetime.now(timezone.utc) - timedelta(hours=25)
    llega(mensaje(PEDRO_TG, "almuerzo 15000", fecha=ayer))
    (primero,) = mensajes(db_session)
    assert primero.resultado == RESULTADO_PREGUNTA, primero.pregunta
    atrasar(db_session, primero.id, created_at=25)
    v = db_session.get(Viaje, uuid.UUID(segundo["id"]))
    v.estado = "finalizado"
    db_session.commit()
    llega(mensaje(PEDRO_TG, "almuerzo 15000"))
    assert valores(db_session) == [15000]
    avisos_antes = len(al_dueno(bot))
    atrasar(db_session, primero.id, updated_at=24.5)
    correr(barrido.tarea_preguntas_vencidas)
    db_session.expire_all()
    p = db_session.get(TelegramMensaje, primero.id)
    assert (p.resultado, p.motivo) == (RESULTADO_NO_ANOTADO, MOTIVO_PREGUNTA_VENCIDA)
    assert len(al_dueno(bot)) == avisos_antes + 1
