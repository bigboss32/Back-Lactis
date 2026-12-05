from app.modules.telegram import textos
from app.modules.telegram.models import RESULTADO_ANOTADO, RESULTADO_DESHECHO, TelegramMensaje
from tests.test_telegram_anotar import escenario, gastos_vigentes, lee, mensajes  # noqa: F401
from tests.test_telegram_barrido import recargar
from tests.test_telegram_procesador import PEDRO_TG, bot, lector, llega, mensaje, toque  # noqa: F401

API = "/api/v1/transporte"


def test_h8_deshacer_de_gasto_ya_borrado_en_lactis(escenario, db_session, bot, lector):
    lee(lector, (15000, "15 mil", "comida", "almuerzo"))
    llega(mensaje(PEDRO_TG, "almuerzo 15 mil"))
    (m,) = mensajes(db_session)
    (gasto,) = gastos_vigentes(db_session)
    r = escenario["client"].delete(
        f"{API}/viajes/{gasto.viaje_id}/viaticos/gastos/{gasto.id}", headers=escenario["h"]
    )
    assert r.status_code == 204, r.text
    assert recargar(db_session, TelegramMensaje, m.id).resultado == RESULTADO_ANOTADO
    llega(toque(PEDRO_TG, f"dz2:{m.id.hex}", message_id=1001))
    m = recargar(db_session, TelegramMensaje, m.id)
    falso = bot.callbacks[-1]["texto"] == textos.deshacer_listo_conductor()
    assert not (m.resultado == RESULTADO_DESHECHO and m.deshecho_por == "Pedro Pérez" and falso), (
        m.resultado, m.deshecho_por, bot.callbacks[-1]["texto"]
    )
