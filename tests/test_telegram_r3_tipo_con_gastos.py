import pytest
from app.modules.telegram.decision import Fuente, GastoParaDecidir, LecturaParaDecidir, Responder, EntradaDecision, decidir
from app.modules.telegram.models import CLASE_TEXTO
from tests.test_telegram_decidir import HOY, MOMENTO, VINCULO, viaje


@pytest.mark.parametrize('tipo', ['consulta_saldo', 'otro'])
def test_f3_tipo_no_gastos_con_gastos_leidos(tipo):
    fuente = Fuente(CLASE_TEXTO, 'pagué el peaje de 12500, ¿cuánto me queda?')
    lec = LecturaParaDecidir(tipo=tipo, gastos=(GastoParaDecidir(12500, '12500', 'peaje', 'peaje'),))
    d = decidir(EntradaDecision(lectura=lec, fuente=fuente, fecha_mensaje=HOY, momento_mensaje=MOMENTO,
                                vinculo_id=VINCULO, candidatos=[viaje()]))
    assert not isinstance(d, Responder), d
