from app.modules.telegram import textos
from app.modules.telegram.decision import Fuente, GastoParaDecidir, LecturaParaDecidir, Preguntar, EntradaDecision, decidir
from app.modules.telegram.models import CLASE_TEXTO
from tests.test_telegram_decidir import HOY, MOMENTO, VINCULO, viaje


def test_f7_que_fue_pregunta_por_el_gasto_equivocado():
    fuente = Fuente(CLASE_TEXTO, 'almuerzo 15 mil y 8 mil')
    lec = LecturaParaDecidir(tipo='gastos', falta='que_fue', gastos=(
        GastoParaDecidir(15000, '15 mil', 'comida', 'almuerzo'), GastoParaDecidir(8000, '8 mil', 'otro', '')))
    d = decidir(EntradaDecision(lectura=lec, fuente=fuente, fecha_mensaje=HOY, momento_mensaje=MOMENTO,
                                vinculo_id=VINCULO, candidatos=[viaje()]))
    assert isinstance(d, Preguntar)
    assert d.pregunta.texto != textos.pregunta_falta_que_fue(15000), d.pregunta.texto
