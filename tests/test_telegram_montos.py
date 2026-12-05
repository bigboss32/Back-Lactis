"""LOS MONTOS QUE MANDA EL CONDUCTOR: de dónde sale la plata que anota el bot.

Lo que pidió el dueño: «que el bot anote los gastos que le mandan los conductores, pero
que nunca invente plata». El modelo de IA dice cuánto fue cada gasto; el bot solo lo anota
si esa cifra está COMPLETA en lo que el conductor escribió o dijo (enmienda A2).

Se mide, con cifras escritas a mano, que:

  · `monto()` lee las formas en que un conductor colombiano escribe plata («15 mil»,
    «180.000», «1'200.000», «1,2 millones», «2 palos», «180 lucas», «ciento ochenta mil»)
    y devuelve None ante lo dudoso («barras», «180,000», «12.50»);
  · `montos_en_texto()` saca tramos COMPLETOS: «almuerzo 115 mil» tiene un tramo de
    $115.000 y no esconde un «15 mil»; «11.500» no contiene «1.500»; «150» no contiene
    «15»; «15 mil 500» es UN tramo; ni placas, ni fechas, ni horas son plata;
  · `emparejar()` usa cada tramo UNA sola vez en todo el mensaje: «almuerzo y cena 15 mil»
    leído como dos gastos de $15.000 deja uno en `confusos` (se pregunta), nunca $30.000.
"""
import unicodedata

import pytest

from app.modules.telegram.montos import Tramo, emparejar, monto, montos_en_texto


# ------------------------------------------------------------------ monto()
@pytest.mark.parametrize(
    ("literal", "esperado"),
    [
        ("15 mil", 15_000),
        ("180.000", 180_000),
        ("$ 45.500", 45_500),
        ("$45.500", 45_500),
        ("1'200.000", 1_200_000),
        ("1,2 millones", 1_200_000),
        ("1.2 millones", 1_200_000),
        ("1,25 millones", 1_250_000),
        ("2 palos", 2_000_000),
        ("un palo", 1_000_000),
        ("180 lucas", 180_000),
        ("una luca", 1_000),
        ("15k", 15_000),
        ("15 k", 15_000),
        ("15mil", 15_000),
        ("45 500", 45_500),
        ("1 200 000", 1_200_000),
        ("15 mil 500", 15_500),
        ("1 millón 200 mil", 1_200_000),
        ("1 millon 200 mil", 1_200_000),
        ("ciento ochenta mil", 180_000),
        ("un millón doscientos mil", 1_200_000),
        ("Un Millón", 1_000_000),
        ("quince mil", 15_000),
        ("treinta y cinco mil", 35_000),
        ("veintidós mil", 22_000),
        ("mil quinientos", 1_500),
        ("medio millón", 500_000),
        ("quince", 15),  # se anota solo después de «¿Fueron $15.000?»
        ("45.500,00", 45_500),  # los centavos en cero de un recibo
        ("45.500 pesos", 45_500),
        ("1,2 millones de pesos", 1_200_000),
        ("COP 45.500", 45_500),
        ("15 mil.", 15_000),
        ("  180.000  ", 180_000),
    ],
)
def test_monto_lee_las_formas_de_escribir_plata(literal, esperado):
    assert monto(literal) == esperado


def test_monto_con_tildes_sueltas_como_llega_desde_un_mac():
    # «millón» en NFD: la «o» y la tilde son dos caracteres distintos.
    nfd = unicodedata.normalize("NFD", "1 millón 200 mil")
    assert nfd != "1 millón 200 mil"
    assert monto(nfd) == 1_200_000


@pytest.mark.parametrize(
    "literal",
    [
        "barras",  # jerga dudosa: unos dicen mil, otros un millón
        "2 barras",
        "180,000",  # ¿ciento ochenta mil o ciento ochenta con decimales?
        "12.50",
        "1,2",  # coma decimal sin multiplicador
        "almuerzo 15 mil",  # no es SOLO un monto
        "15 mil y 2 mil",
        "millón",  # sin cifra delante
        "un",  # un artículo no es plata
        "",
        "   ",
        None,
    ],
)
def test_monto_devuelve_none_ante_lo_dudoso(literal):
    assert monto(literal) is None


# ------------------------------------------------------------------ montos_en_texto()
def _tramos(fuente):
    return [(t.texto, t.valor) for t in montos_en_texto(fuente)]


def test_almuerzo_115_mil_es_un_solo_tramo_y_no_esconde_un_15_mil():
    assert _tramos("almuerzo 115 mil") == [("115 mil", 115_000)]


def test_15_mil_500_es_un_solo_tramo_de_15500():
    assert _tramos("almuerzo 15 mil 500") == [("15 mil 500", 15_500)]


def test_11500_no_contiene_1500_ni_150_contiene_15():
    assert _tramos("11.500") == [("11.500", 11_500)]
    assert _tramos("150") == [("150", 150)]


def test_varios_gastos_en_un_mensaje():
    assert _tramos("ayer peaje 12500 y parqueadero 8 mil") == [("12500", 12_500), ("8 mil", 8_000)]
    assert _tramos("tanqueé 180.000 en Puerto Boyacá") == [("180.000", 180_000)]
    assert _tramos("1,2 millones de llantas") == [("1,2 millones", 1_200_000)]


def test_el_ultimo_pedazo_sin_multiplicador_tiene_que_llenar_los_ceros():
    # «15 mil 2 gaseosas» no es $15.002: son $15.000 y un «2» que no es plata del almuerzo.
    assert _tramos("almuerzo 15 mil 2 gaseosas 5 mil") == [
        ("15 mil", 15_000),
        ("2", 2),
        ("5 mil", 5_000),
    ]


def test_los_articulos_no_son_plata():
    assert _tramos("un almuerzo de 15 mil") == [("15 mil", 15_000)]


def test_placas_fechas_horas_porcentajes_y_numeros_de_viaje_no_son_plata():
    assert _tramos("placa ABC123, 120km, el 3/12 a las 4:15 p. m., viaje #12, IVA 19%") == []


def test_lo_dudoso_queda_como_tramo_sin_valor():
    # Está ahí (el bot sabe que hay una cifra), pero no respalda ningún valor.
    assert _tramos("almuerzo 180,000") == [("180,000", None)]
    assert _tramos("me costó 2 barras") == [("2 barras", None)]


def test_los_tramos_apuntan_a_su_lugar_en_la_fuente():
    fuente = "peaje $ 12.500 y almuerzo 15 mil pesos"
    for tramo in montos_en_texto(fuente):
        assert fuente[tramo.inicio:tramo.fin] == tramo.texto
    assert _tramos(fuente) == [("$ 12.500", 12_500), ("15 mil pesos", 15_000)]


def test_sin_fuente_no_hay_tramos():
    assert montos_en_texto("") == []
    assert montos_en_texto(None) == []
    assert montos_en_texto("almuerzo con el ayudante") == []


# ------------------------------------------------------------------ emparejar()
def test_literal_15_mil_dentro_de_115_mil_no_coincide():
    par = emparejar([(15_000, "15 mil")], montos_en_texto("almuerzo 115 mil"))
    assert par.tramos == (None,)
    assert par.sin_tramo == (0,)
    assert not par.ok


def test_1500_no_se_saca_de_11500_ni_15_de_150():
    assert emparejar([(1_500, "1.500")], montos_en_texto("11.500")).sin_tramo == (0,)
    assert emparejar([(15, "15")], montos_en_texto("150")).sin_tramo == (0,)
    assert emparejar([(15_000, "15")], montos_en_texto("150")).sin_tramo == (0,)


def test_almuerzo_y_cena_15_mil_con_dos_gastos_es_confuso():
    tramos = montos_en_texto("almuerzo y cena 15 mil")
    par = emparejar([(15_000, "15 mil"), (15_000, "15 mil")], tramos)
    assert par.tramos[0] == Tramo(16, 22, "15 mil", 15_000)
    assert par.tramos[1] is None
    assert par.confusos == (1,)  # → pregunta varios_valores_confusos
    assert par.sin_tramo == ()
    assert not par.ok


def test_dos_gastos_con_su_propio_tramo():
    tramos = montos_en_texto("ayer peaje 12500 y parqueadero 8 mil")
    par = emparejar([(12_500, "12500"), (8_000, "8 mil")], tramos)
    assert par.ok
    assert [t.texto for t in par.tramos] == ["12500", "8 mil"]


def test_dos_almuerzos_iguales_con_dos_cifras_si_se_aceptan():
    tramos = montos_en_texto("almuerzo 15 mil y otro almuerzo 15 mil")
    par = emparejar([(15_000, "15 mil"), (15_000, "15 mil")], tramos)
    assert par.ok
    assert par.tramos[0] != par.tramos[1]


def test_el_literal_escoge_entre_tramos_del_mismo_valor():
    tramos = montos_en_texto("peaje 12.500 y peaje 12500")
    par = emparejar([(12_500, "12500"), (12_500, "12.500")], tramos)
    assert par.ok
    assert [t.texto for t in par.tramos] == ["12500", "12.500"]


def test_el_literal_solo_no_basta():
    # El modelo dice «15 mil» y $15.000, pero en el mensaje no hay ninguna cifra.
    par = emparejar([(15_000, "15 mil")], montos_en_texto("almuerzo"))
    assert par.sin_tramo == (0,)


def test_almuerzo_15_pide_confirmar_mil():
    tramos = montos_en_texto("almuerzo 15")
    # Como lo pide el prompt: valor 15 y literal «15».
    par = emparejar([(15, "15")], tramos)
    assert par.ok and par.confirmar_mil(0)
    # Si el modelo ya lo volvió $15.000, el «15» lo respalda pero igual se pregunta.
    par = emparejar([(15_000, "15")], tramos)
    assert par.ok and par.confirmar_mil(0)


def test_cifra_completa_no_pide_confirmar_mil():
    par = emparejar([(15_000, "15 mil")], montos_en_texto("almuerzo 15 mil"))
    assert par.ok and not par.confirmar_mil(0)


def test_la_cifra_exacta_gana_sobre_la_de_por_mil():
    # «almuerzo 15 mil y cena 15»: el de $15.000 se queda con «15 mil» y el otro con «15».
    tramos = montos_en_texto("almuerzo 15 mil y cena 15")
    par = emparejar([(15_000, "15"), (15_000, "15 mil")], tramos)
    assert par.ok
    assert [t.texto for t in par.tramos] == ["15", "15 mil"]
    assert par.confirmar_mil(0) and not par.confirmar_mil(1)


def test_un_tramo_dudoso_no_respalda_nada():
    par = emparejar([(180_000, "180,000")], montos_en_texto("almuerzo 180,000"))
    assert par.sin_tramo == (0,)


def test_gasto_sin_valor_queda_sin_tramo():
    par = emparejar([(None, None)], montos_en_texto("almuerzo 15 mil"))
    assert par.sin_tramo == (0,)
