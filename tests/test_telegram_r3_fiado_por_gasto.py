import pytest
from app.modules.telegram.decision import Anotar, Reenviar, decidir
from tests.test_telegram_decidir import entrada, g, lectura, texto
from dataclasses import replace


@pytest.mark.parametrize("forma", ["no_dice", "el_conductor", "fiado"])
def test_h5_forma_de_pago_mezclada(forma):
    acpm = replace(g(800000, "800 mil", "combustible", "ACPM"), forma_pago="fiado")
    lec = lectura(g(15000, "15 mil", "comida", "almuerzo"), acpm, forma_pago=forma)
    d = decidir(entrada(lec, texto("almuerzo 15 mil y el ACPM 800 mil quedo fiado")))
    assert isinstance(d, Anotar), d
    assert [x.valor for x in d.gastos] == [15000]
    assert [f.concepto for f in d.fiados] == ["ACPM"]


def test_h5_sin_forma_por_gasto_vale_la_del_mensaje():
    lec = lectura(g(15000, "15 mil", "comida", "almuerzo"), g(800000, "800 mil", "combustible", "ACPM"),
                  forma_pago="fiado")
    d = decidir(entrada(lec, texto("almuerzo 15 mil y ACPM 800 mil, todo fiado")))
    assert isinstance(d, Reenviar)
