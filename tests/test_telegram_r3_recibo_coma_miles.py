from app.modules.telegram import textos
from app.modules.telegram.decision import Fuente, GastoParaDecidir, LecturaParaDecidir, Preguntar, EntradaDecision, decidir
from app.modules.telegram.models import CLASE_FOTO
from tests.test_telegram_decidir import HOY, MOMENTO, VINCULO, viaje


def test_f8_recibo_con_coma_de_miles():
    lec = LecturaParaDecidir(tipo='gastos', gastos=(GastoParaDecidir(45500, '$45,500', 'comida', 'almuerzo'),))
    d = decidir(EntradaDecision(lectura=lec, fuente=Fuente(CLASE_FOTO, ''), fecha_mensaje=HOY,
                                momento_mensaje=MOMENTO, vinculo_id=VINCULO, candidatos=[viaje()]))
    assert not (isinstance(d, Preguntar) and d.pregunta.texto == textos.pregunta_ilegible()), d
