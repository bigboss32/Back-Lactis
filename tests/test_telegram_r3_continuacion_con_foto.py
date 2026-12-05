from app.modules.telegram.decision import Anotar, Fuente, GastoParaDecidir, LecturaParaDecidir, EntradaDecision, decidir
from app.modules.telegram.models import CLASE_FOTO, CLASE_TEXTO
from tests.test_telegram_decidir import HOY, MOMENTO, VINCULO, viaje


def entrada(lec, fuente, respuestas=None):
    return EntradaDecision(lectura=lec, fuente=fuente, fecha_mensaje=HOY, momento_mensaje=MOMENTO,
                           vinculo_id=VINCULO, candidatos=[viaje()], respuestas=respuestas or {})


def test_f2_continuacion_con_foto_no_bota_el_gasto_escrito():
    fuente = Fuente(CLASE_FOTO, '', anterior=Fuente(CLASE_TEXTO, 'almuerzo 15 mil y peaje'))
    lec = LecturaParaDecidir(tipo='gastos', completa_anterior=True, gastos=(
        GastoParaDecidir(15000, '15 mil', 'comida', 'almuerzo'),
        GastoParaDecidir(12500, '$ 12.500', 'peaje', 'peaje')))
    d = decidir(entrada(lec, fuente))
    assert isinstance(d, Anotar), d
    assert sorted((x.concepto_leido, x.valor) for x in d.gastos) == [('almuerzo', 15000), ('peaje', 12500)]
