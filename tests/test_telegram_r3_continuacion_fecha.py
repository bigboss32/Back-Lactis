from datetime import datetime, timedelta, timezone
from app.core.fechas import hoy_colombia
from app.modules.telegram.models import RESULTADO_PREGUNTA
from tests.test_telegram_anotar import escenario, gastos_vigentes, lee, mensajes  # noqa: F401
from tests.test_telegram_procesador import PEDRO_TG, bot, lector, llega, mensaje  # noqa: F401

COL = timezone(timedelta(hours=-5))


def test_f10_continuacion_cambia_la_fecha_del_anterior(escenario, db_session, bot, lector):
    hoy = hoy_colombia()
    ayer = hoy - timedelta(days=1)
    dia1 = datetime(ayer.year, ayer.month, ayer.day, 22, 0, tzinfo=COL)
    dia2 = dia1 + timedelta(hours=3)
    lee(lector, (None, None, 'comida', 'almuerzo'), (12500, '12500', 'peaje', 'peaje'), falta='valor')
    llega(mensaje(PEDRO_TG, 'almuerzo y peaje 12500', fecha=dia1.astimezone(timezone.utc)))
    (ant,) = [m for m in mensajes(db_session) if m.resultado == RESULTADO_PREGUNTA]
    lee(lector, (15000, 'quince mil', 'comida', 'almuerzo'), (12500, '12500', 'peaje', 'peaje'), completa_anterior=True)
    llega(mensaje(PEDRO_TG, 'el almuerzo fueron quince mil pesos', fecha=dia2.astimezone(timezone.utc)))
    fechas = sorted((x.concepto, x.fecha) for x in gastos_vigentes(db_session))
    assert fechas and all(f == ayer for _, f in fechas), fechas
