"""La voz no se enreda: lo que le llega a ElevenLabs es español que se puede decir de
corrido, sin enlaces, horas con «p. m.», siglas, mayúsculas, paréntesis ni cifras
pegadas."""
from __future__ import annotations

import pytest

from app.modules.telegram import habla


def decir(texto: str) -> str:
    return habla.texto_para_hablar(texto)


@pytest.mark.parametrize(
    "texto, dicho",
    [
        ("a las 2:15 p. m.", "A las dos y quince de la tarde."),
        ("a las 1:05 a. m.", "A la una y cinco de la madrugada."),
        ("a las 9:30 p. m.", "A las nueve y media de la noche."),
        ("a las 12:00 p. m.", "A las doce del mediodía."),
        ("a las 12:00 a. m.", "A las doce de la noche."),
        ("a las 7:00 a. m.", "A las siete de la mañana."),
        ("a las 4:21 p.m.", "A las cuatro y veintiuno de la tarde."),
    ],
)
def test_las_horas_se_dicen_como_las_dice_la_gente(texto, dicho):
    assert decir(texto) == dicho


def test_el_punto_de_pm_que_cierra_la_frase_se_queda_y_el_de_en_medio_no():
    assert decir("Salió a las 2:15 p. m. Llegó a las 6:40 p. m., tarde.") == (
        "Salió a las dos y quince de la tarde. Llegó a las seis y cuarenta de la tarde, tarde."
    )


def test_los_enlaces_no_se_leen():
    assert decir("Revíselo en https://lactis.maroa.co/transporte/viajes/8e31de2f-d792/viaticos.") == (
        "Revíselo en Lactis."
    )
    assert decir("Abra este enlace: https://t.me/bot?start=abc\nToque INICIAR.") == (
        "Abra este enlace: el del mensaje escrito. Toque iniciar."
    )
    assert decir("https://lactis.maroa.co/x") == ""


def test_las_siglas_se_deletrean_y_las_mayusculas_no_se_gritan():
    assert decir("ACPM $180.000") == "A ce pe eme ciento ochenta mil pesos."
    assert decir("DESHECHO por Ana. El PDF pesa 3 MB.") == (
        "Deshecho por Ana. El pe de efe pesa 3 megas."
    )
    # Las cortas que no se conocen se dejan: en minúscula serían otra palabra.
    assert decir("Su NIT") == "Su NIT."


@pytest.mark.parametrize(
    "texto, dicho",
    [
        ("almuerzo 15 mil", "Almuerzo quince mil."),
        ("ACPM 180 mil", "A ce pe eme ciento ochenta mil."),
        ("1 mil", "Mil."),
        ("21 mil", "Veintiún mil."),
        ("de 2 millones", "De dos millones."),
        ("1 millón", "Un millón."),
        ("por ejemplo 15000", "Por ejemplo quince mil."),
        ("peaje 12500 y 1006", "Peaje doce mil quinientos y mil seis."),
    ],
)
def test_las_cifras_pegadas_y_los_miles_escritos_se_dicen_en_palabras(texto, dicho):
    assert decir(texto) == dicho


def test_los_numeros_cortos_y_los_telefonos_se_dejan():
    assert decir("Tiene 2 viajes y 21 gastos") == "Tiene 2 viajes y 21 gastos."
    assert decir("Llame al 3001234567") == "Llame al 3001234567."


def test_los_parentesis_son_una_pausa_y_no_dejan_comas_sueltas():
    assert decir("peaje $12.500 (ayer). ¿Está bien?") == "Peaje doce mil quinientos pesos, ayer. ¿Está bien?"
    assert decir("Motivo: (sin viaje) nada") == "Motivo: sin viaje, nada."
    assert decir("de sus viajes en curso (#1, #2).") == "De sus viajes en curso, número 1, número 2."


def test_comandos_barras_y_rutas_del_menu():
    assert decir("Use /deshacer o /viaticos@lactisbot.") == "Use deshacer o viaticos."
    assert decir("Entre a Lactis > Transporte > Telegram.") == "Entre a Lactis, Transporte, Telegram."
    assert decir("23 mil / fue el almuerzo") == "Veintitrés mil, fue el almuerzo."
    assert decir("Vinculó su Telegram (@pedrito)") == "Vinculó su Telegram, pedrito."


def test_las_listas_numeradas_no_dicen_el_numero_con_parentesis():
    assert decir("1) Instale Telegram.\n2) Abra el bot.") == "Instale Telegram. Abra el bot."


def test_cada_frase_empieza_con_mayuscula_y_sin_espacio_antes_de_la_coma():
    assert decir("Pedro Pérez · viaje #1: ACPM\n\nDESHECHO por Ana") == (
        "Pedro Pérez, viaje número 1: a ce pe eme. Deshecho por Ana."
    )
    # Después de dos puntos la frase sigue: no se pone mayúscula.
    assert decir("no lo anoté:\n«almuerzo 15 mil»") == "No lo anoté: almuerzo quince mil."


def test_la_confirmacion_completa_queda_de_corrido():
    texto = (
        "Pedro Pérez · viaje #12: ACPM $130.000\n"
        "Lleva $30.000 puestos de su bolsillo.\n\n"
        "DESHECHO por Admin el 5 dic a las 2:17 p. m."
    )
    assert decir(texto) == (
        "Pedro Pérez, viaje número 12: a ce pe eme ciento treinta mil pesos. "
        "Lleva treinta mil pesos puestos de su bolsillo. "
        "Deshecho por Admin el 5 de diciembre a las dos y diecisiete de la tarde."
    )
