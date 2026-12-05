import pytest
from app.modules.telegram.decision import Anotar, Fuente, GastoParaDecidir, LecturaParaDecidir, EntradaDecision, decidir
from app.modules.telegram.models import CLASE_TEXTO
from tests.test_telegram_decidir import HOY, MOMENTO, VINCULO, viaje


@pytest.mark.parametrize('forma', ['el_conductor', 'fiado', 'lo_pago_otro', 'no_dice'])
def test_f6_forma_pago_mezclada(forma):
    fuente = Fuente(CLASE_TEXTO, 'hotel 80 mil lo pagó el cliente, almuerzo 15 mil')
    lec = LecturaParaDecidir(tipo='gastos', forma_pago=forma, gastos=(
        GastoParaDecidir(80000, '80 mil', 'hospedaje', 'hotel', forma_pago='lo_pago_otro'),
        GastoParaDecidir(15000, '15 mil', 'comida', 'almuerzo')))
    d = decidir(EntradaDecision(lectura=lec, fuente=fuente, fecha_mensaje=HOY, momento_mensaje=MOMENTO,
                                vinculo_id=VINCULO, candidatos=[viaje()]))
    anotados = [(x.concepto_leido, x.valor) for x in d.gastos] if isinstance(d, Anotar) else None
    assert anotados == [('almuerzo', 15000)], (forma, type(d).__name__, anotados)
    assert [f.concepto for f in d.fiados] == ['hotel']
