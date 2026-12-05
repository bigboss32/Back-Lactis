from app.modules.telegram.decision import RESP_VARIOS, Anotar, Fuente, decidir
from app.modules.telegram.models import CLASE_FOTO, CLASE_TEXTO, PREGUNTA_VALOR_CUAL
from tests.test_telegram_decidir import entrada, g, lectura, responder


def test_h2_continuacion_de_foto_con_otro_gasto_escrito_no_se_pierde():
    fuente = Fuente(CLASE_TEXTO, texto="180 mil y aparte peaje 12.500", anterior=Fuente(CLASE_FOTO))
    lec = lectura(g(180000, "180 mil", "combustible", "ACPM"), g(12500, "12.500", "peaje", "peaje"))
    d = decidir(entrada(lec, fuente))
    assert isinstance(d, Anotar) and sorted(x.valor for x in d.gastos) == [12500, 180000], d


def test_h2_foto_con_dos_recibos_distintos_se_pueden_anotar_los_dos():
    lec = lectura(g(12500, "12.500", "peaje", "peaje"), g(15000, "15.000", "comida", "almuerzo"))
    e = entrada(lec, Fuente(CLASE_FOTO))
    p = decidir(e).pregunta
    assert p.clase == PREGUNTA_VALOR_CUAL
    assert RESP_VARIOS in [o.valor for o in p.opciones], p.opciones
    d2 = decidir(responder(e, p, RESP_VARIOS))
    assert isinstance(d2, Anotar) and sorted(x.valor for x in d2.gastos) == [12500, 15000], d2


def test_h2_foto_con_subtotal_y_total_sigue_preguntando_el_total():
    lec = lectura(g(13000, "13.000", "comida", "subtotal"), g(15000, "15.000", "comida", "almuerzo"))
    e = entrada(lec, Fuente(CLASE_FOTO))
    p = decidir(e).pregunta
    assert p.clase == PREGUNTA_VALOR_CUAL
    assert RESP_VARIOS not in [o.valor for o in p.opciones]
    d2 = decidir(responder(e, p, "15000"))
    assert isinstance(d2, Anotar) and [x.valor for x in d2.gastos] == [15000], d2


def test_h2_pie_de_foto_de_la_misma_clase_entra_en_la_pregunta():
    fuente = Fuente(CLASE_FOTO, "almuerzo 15 mil")
    lec = lectura(g(15000, "15 mil", "comida", "almuerzo"), g(13000, "13.000", "comida", "subtotal"))
    p = decidir(entrada(lec, fuente)).pregunta
    assert p.clase == PREGUNTA_VALOR_CUAL
