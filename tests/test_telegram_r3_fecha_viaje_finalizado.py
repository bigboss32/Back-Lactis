from datetime import date
from app.modules.telegram.decision import Anotar, decidir
from app.modules.telegram.models import PREGUNTA_VIAJE_RECIENTE
from app.modules.transporte.models import ESTADO_VIAJE_FINALIZADO
from tests.test_telegram_decidir import entrada, g, lectura, pregunta, responder, texto, viaje


def test_h6_gasto_en_viaje_finalizado_queda_despues_del_regreso():
    fin = viaje(estado=ESTADO_VIAJE_FINALIZADO, salida=date(2026, 11, 28), regreso=date(2026, 12, 1))
    e = entrada(lectura(g(15000, "15 mil")), texto("almuerzo 15 mil"), candidatos=(fin,))
    p = pregunta(decidir(e), PREGUNTA_VIAJE_RECIENTE)
    d = decidir(responder(e, p, fin.id.hex))
    if isinstance(d, Anotar):
        assert all(x.fecha <= fin.fecha_regreso for x in d.gastos), [x.fecha for x in d.gastos]
