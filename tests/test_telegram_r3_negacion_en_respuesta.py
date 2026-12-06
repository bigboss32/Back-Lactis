from datetime import timedelta
import pytest
from app.modules.telegram.decision import RESP_MISMO, RESP_OTRO, GastoVigente, decidir, interpretar_respuesta_escrita
from app.modules.telegram.models import PREGUNTA_DUPLICADO, PREGUNTA_ELEGIR_VIAJE
from tests.test_telegram_decidir import HOY, MOMENTO, V12, VINCULO, entrada, g, lectura, pregunta, texto, viaje


def _dup_reciente():
    vig = GastoVigente(V12.id, 15000, HOY, "Comida: almuerzo", MOMENTO - timedelta(minutes=3), VINCULO, "comida")
    d = decidir(entrada(lectura(g(15000, "15 mil")), texto("almuerzo 15 mil"), vigentes=(vig,)))
    return pregunta(d, PREGUNTA_DUPLICADO)


def _dup_lactis():
    vig = GastoVigente(V12.id, 15000, HOY, "almuerzo", MOMENTO - timedelta(hours=5), None, None)
    d = decidir(entrada(lectura(g(15000, "15 mil")), texto("almuerzo 15 mil"), vigentes=(vig,)))
    return pregunta(d, PREGUNTA_DUPLICADO)


@pytest.mark.parametrize("dice", ["no es el mismo", "no fue dos veces"])
def test_h1_no_es_el_mismo_no_descarta(dice):
    p = _dup_reciente()
    assert [o.valor for o in p.opciones] == [RESP_MISMO, RESP_OTRO]
    op = interpretar_respuesta_escrita(p, dice)
    assert op is None or op.valor == RESP_OTRO, f"{dice} eligio {op}"


def test_h1_no_es_otro_no_anota_doble():
    p = _dup_lactis()
    assert p.opciones[0].valor == RESP_OTRO
    op = interpretar_respuesta_escrita(p, "no es otro")
    assert op is None or op.valor == RESP_MISMO, f"eligio {op}"


def test_h1_no_es_el_12_no_elige_el_12():
    v12 = viaje(salida=HOY - timedelta(days=20))
    v14 = viaje(14, "Tunja", salida=HOY - timedelta(days=2))
    d = decidir(entrada(lectura(g(15000, "15 mil")), texto("almuerzo 15 mil"), candidatos=(v12, v14)))
    p = pregunta(d, PREGUNTA_ELEGIR_VIAJE)
    op = interpretar_respuesta_escrita(p, "no es el 12")
    assert op is None or op.valor != v12.id.hex, f"eligio {op}"
