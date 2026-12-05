"""LO QUE DICE EL BOT: los textos para el conductor y para el dueño.

Lo que pidió el dueño: «que el conductor entienda qué quedó anotado y cuánto le queda, y
que a mí solo me haga sonar el celular cuando tenga que hacer algo». Y que el bot hable
del nombre de SU empresa, no de otra (enmienda U1).

Se mide, con cifras escritas a mano, que:

  · la plata sale con `pesos()` («$15.000»), las fechas como «3 dic», «hoy», «ayer» y las
    horas como «4:15 p. m.» en hora de Colombia, aunque el servidor corra en UTC;
  · la confirmación es corta (U5, U14) y la línea de saldo dice lo mismo que la pantalla
    de viáticos: entregado - gastado - devuelto = le quedan (o lo que puso de su bolsillo);
  · todo desglose suma EXACTO la cifra grande («Lo de hoy», gastos sin anotar, resumen);
  · lo que pide una acción del dueño empieza con «Necesito que haga algo:» (U4);
  · ningún texto dice algo que el bot no hace, ni trae dos puntos seguidos;
  · la palabra «turbo» no aparece en ningún archivo del bot (U1): la empresa va por nombre.
"""
import re
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from app.modules.telegram import textos
from app.modules.telegram.models import (
    CLASE_DOCUMENTO,
    CLASE_FOTO,
    CLASE_TEXTO,
    CLASE_VOZ,
    MOTIVO_DEVOLUCION,
    MOTIVO_ENTREGA_DE_VIATICOS,
    MOTIVO_FIADO_O_PAGO_OTRO,
    MOTIVO_REGLA_SERVICIO,
    MOTIVO_SIN_VIAJE,
)
from app.modules.telegram.textos import GastoTxt, PreguntaTxt, Saldo, ViajeTxt

EMPRESA = "Quesera El Prado"
HOY = date(2026, 12, 4)
AYER = date(2026, 12, 3)

# Viaje con entregas: le dieron $300.000, gastó $215.000 → le quedan $85.000.
CON_SALDO = Saldo(
    entregado=Decimal("300000"), gastado=Decimal("215000"), devuelto=Decimal("0"),
    por_devolver=Decimal("85000"), puesto_de_mas=Decimal("0"),
)
# Sin entregas: gastó $35.000 de su bolsillo.
PUSO = Saldo(entregado=0, gastado=35000, devuelto=0, por_devolver=0, puesto_de_mas=35000)
# Le dieron $300.000, gastó $260.000 y devolvió $40.000 → cuadrado.
CUADRADO = Saldo(entregado=300000, gastado=260000, devuelto=40000, por_devolver=0, puesto_de_mas=0)
# Le dieron $200.000 y gastó $230.000 → puso $30.000.
PUSO_DE_MAS = Saldo(entregado=200000, gastado=230000, devuelto=0, por_devolver=0, puesto_de_mas=30000)

CARPETA_BOT = Path(__file__).resolve().parents[1] / "app" / "modules" / "telegram"


def _cifras(texto: str) -> list[int]:
    """Las cifras en pesos de un texto: «$1.200.000» -> 1200000."""
    return [int(c.replace(".", "")) for c in re.findall(r"\$([\d.]+)", texto)]


# ------------------------------------------------------------------ U1
def test_la_palabra_turbo_no_aparece_en_el_bot():
    culpables = [
        f"{archivo.name}:{n}"
        for archivo in sorted(CARPETA_BOT.rglob("*.py"))
        for n, linea in enumerate(archivo.read_text(encoding="utf-8").splitlines(), 1)
        if "turbo" in linea.casefold()
    ]
    assert culpables == [], f"«turbo» aparece en: {culpables}"


def test_la_empresa_va_por_su_nombre():
    assert "Quesera El Prado se los debe" in textos.linea_saldo(PUSO, EMPRESA)
    assert "Quesera El Prado" in textos.bienvenida_conductor("Yojan", EMPRESA)
    assert textos.ya_no_vinculado(EMPRESA) == "Este Telegram ya no está vinculado a Quesera El Prado."


@pytest.mark.parametrize(
    ("nombre", "corto"),
    [
        ("Quesera El Prado S.A.S.", "Quesera El Prado"),
        ("Quesera El Prado SAS", "Quesera El Prado"),
        ("Lácteos Doña Rosa Ltda.", "Lácteos Doña Rosa"),
        ("Distribuidora Andina, S.A.", "Distribuidora Andina"),
        ("Lactosa", "Lactosa"),  # el «sa» final es parte del nombre
        ("  Quesera   La Casa  ", "Quesera La Casa"),
        ("", "la empresa"),
        (None, "la empresa"),
    ],
)
def test_nombre_corto_de_la_empresa(nombre, corto):
    assert textos.nombre_corto_empresa(nombre) == corto


# ------------------------------------------------------------------ formato
def test_fechas_cortas_y_relativas():
    assert textos.fecha_corta(date(2026, 12, 3)) == "3 dic"
    assert textos.fecha_corta(date(2026, 1, 15)) == "15 ene"
    assert textos.fecha_corta(date(2025, 12, 3), referencia=HOY) == "3 dic de 2025"
    assert textos.fecha_relativa(HOY, HOY) == "hoy"
    assert textos.fecha_relativa(AYER, HOY) == "ayer"
    assert textos.fecha_relativa(date(2026, 12, 1), HOY) == "el 1 dic"
    assert textos.fecha_relativa(date(2026, 12, 1), HOY, con_el=False) == "1 dic"


@pytest.mark.parametrize(
    ("momento", "esperado"),
    [
        (datetime(2026, 12, 3, 21, 15, tzinfo=timezone.utc), "4:15 p. m."),
        (datetime(2026, 12, 4, 5, 0, tzinfo=timezone.utc), "12:00 a. m."),  # medianoche
        (datetime(2026, 12, 4, 17, 5, tzinfo=timezone.utc), "12:05 p. m."),  # mediodía
        (datetime(2026, 12, 4, 14, 30, tzinfo=timezone.utc), "9:30 a. m."),
        (datetime(2026, 12, 3, 21, 15), "4:15 p. m."),  # sin zona = UTC, como la base
    ],
)
def test_hora_en_colombia(momento, esperado):
    assert textos.hora(momento) == esperado


def test_fecha_y_hora_cambia_de_dia_en_colombia():
    # 2:30 a. m. UTC del 4 son las 9:30 p. m. del 3 en Colombia.
    momento = datetime(2026, 12, 4, 2, 30, tzinfo=timezone.utc)
    assert textos.fecha_y_hora(momento) == "el 3 dic a las 9:30 p. m."


def test_recortar_cuenta_los_puntos_suspensivos():
    assert textos.recortar("  almuerzo   en  Honda ", 50) == "almuerzo en Honda"
    recortado = textos.recortar("a" * 300, 200)
    assert len(recortado) == 200 and recortado.endswith("…")


def test_telegram_de():
    assert textos.telegram_de("pedro_99", "Pedro") == "@pedro_99"
    assert textos.telegram_de("@pedro_99", None) == "@pedro_99"
    assert textos.telegram_de(None, "Pedro Pérez") == "Pedro Pérez"
    assert textos.telegram_de("", "") == "una cuenta sin nombre"


# ------------------------------------------------------------------ concepto y origen
@pytest.mark.parametrize(
    ("categoria", "concepto", "lugar", "esperado"),
    [
        ("comida", "almuerzo", "Puerto Boyacá", "almuerzo – Puerto Boyacá"),
        ("hospedaje", "hotel", None, "hotel"),
        ("combustible", "ACPM", "Puerto Boyacá", "Combustible: ACPM – Puerto Boyacá"),
        ("cargue_descargue", "coteros", None, "Cargue y descargue: coteros"),
        ("reparacion_en_ruta", "despinche llanta", "Honda", "Reparación en ruta: despinche llanta – Honda"),
        ("peaje", "peaje", "Pipiral", "Peaje – Pipiral"),  # no se repite la etiqueta
        ("peaje", "", None, "Peaje"),
        ("inventada", "algo", None, "Otro: algo"),
    ],
)
def test_concepto_del_gasto(categoria, concepto, lugar, esperado):
    assert textos.concepto_del_gasto(categoria, concepto, lugar) == esperado


def test_concepto_del_gasto_cabe_en_200():
    concepto = textos.concepto_del_gasto("combustible", "ACPM " * 60, "Puerto Boyacá")
    assert len(concepto) == 200 and concepto.endswith("…")


def test_mensaje_original():
    assert textos.mensaje_original(CLASE_TEXTO, "almuerzo 15 mil") == "almuerzo 15 mil"
    assert textos.mensaje_original(CLASE_VOZ, None, "peaje doce mil quinientos") == (
        "(nota de voz) peaje doce mil quinientos"
    )
    assert textos.mensaje_original(CLASE_FOTO, "ACPM") == "(foto del recibo) ACPM"
    assert textos.mensaje_original(CLASE_FOTO, None) == "(foto del recibo)"
    assert len(textos.mensaje_original(CLASE_TEXTO, "x" * 3000)) == 1000


def test_enlace_ver_en_lactis_va_a_los_viaticos_del_viaje():
    assert textos.enlace_ver_en_lactis("https://lactis.maroa.co/", "abc") == (
        "https://lactis.maroa.co/transporte/viajes/abc/viaticos"
    )


@pytest.mark.parametrize(
    ("texto", "comando"),
    [
        ("Cuánto me queda", textos.COMANDO_VIATICOS),
        ("cuanto me queda", textos.COMANDO_VIATICOS),
        ("¿CUÁNTO ME QUEDA?", textos.COMANDO_VIATICOS),
        ("/viaticos", textos.COMANDO_VIATICOS),
        ("/viaticos@LactisBot", textos.COMANDO_VIATICOS),
        ("Lo de hoy", textos.COMANDO_HOY),
        ("lo de hoy", textos.COMANDO_HOY),
        ("/hoy", textos.COMANDO_HOY),
        ("almuerzo 15 mil", None),
        ("", None),
        (None, None),
    ],
)
def test_comando_del_teclado_fijo(texto, comando):
    assert textos.comando_de_teclado(texto) == comando


# ------------------------------------------------------------------ U13 y U2: textos fijos
def test_bienvenida_y_ayuda_del_conductor():
    assert textos.bienvenida_conductor("Yojan", EMPRESA) == (
        "Listo, Yojan. Ya quedó vinculado a Quesera El Prado. Mándeme aquí cada gasto del "
        "viaje: escrito («almuerzo 15 mil»), la foto del recibo o un audio. Yo lo anoto y "
        "le confirmo. Escriba los valores completos (15000 o 15 mil)."
    )
    ayuda = textos.ayuda_conductor().split("\n")
    assert len(ayuda) == 3
    assert "15000 o 15 mil" in ayuda[0]
    assert ayuda[1] == "Si me equivoco, toque Deshacer."
    assert ayuda[2] == "Las entregas y devoluciones de plata las anota el dueño."


def test_no_puedo_anotar_ahora_no_dice_el_motivo_al_conductor():
    assert textos.no_puedo_anotar_ahora() == (
        "Ahora no puedo anotar gastos. Guárdeme los recibos y avísele al dueño."
    )


def test_desconocido():
    assert textos.desconocido().startswith("Hola. Todavía no está vinculado.")


def test_mensaje_de_whatsapp_dice_hasta_cuando_sirve_el_enlace():
    vence = datetime(2026, 12, 6, 21, 15, tzinfo=timezone.utc)  # 4:15 p. m. en Colombia
    texto = textos.mensaje_whatsapp("Yojan", "https://t.me/LactisBot?start=abc", vence)
    assert texto.startswith("Hola Yojan. Para mandarme los gastos del viaje por Telegram:")
    assert "2) Después abra este enlace: https://t.me/LactisBot?start=abc 3) Toque INICIAR." in texto
    assert texto.endswith("sirve hasta el 6 dic a las 4:15 p. m.")


def test_avisos_de_vinculo():
    assert textos.aviso_dueno_conductor_vinculado("Yojan", "@yojan") == (
        "Yojan vinculó su Telegram (@yojan) como conductor. Si no fue él, toque Desvincular."
    )
    assert textos.aviso_dueno_telegram_cambio("Yojan", "@otro") == (
        "Necesito que haga algo: el Telegram de Yojan cambió a @otro. Si no fue él, "
        "desvincúlelo en Lactis."
    )
    assert textos.dueno_falta_confirmar() == "Falta un paso: confirme en Lactis que este Telegram es suyo."
    assert textos.notificacion_vinculo_confirmado("@miguel") == (
        "Telegram vinculado", "Quedó vinculado su Telegram @miguel."
    )
    assert textos.marca_desvinculado("Yojan vinculó…", "Miguel") == "Yojan vinculó…\n\nDesvinculado por Miguel."


# ------------------------------------------------------------------ saldo
def test_linea_de_saldo_del_conductor():
    assert textos.linea_saldo(CON_SALDO, EMPRESA) == "Le quedan $85.000 de viáticos."
    assert textos.linea_saldo(PUSO, EMPRESA) == (
        "Lleva $35.000 puestos de su bolsillo: Quesera El Prado se los debe."
    )
    assert textos.linea_saldo(CUADRADO, EMPRESA) == "Ya no le quedan viáticos."
    assert textos.linea_saldo(Saldo(), EMPRESA) == "No le han entregado viáticos."


def test_linea_de_saldo_del_dueno():
    assert textos.linea_saldo_dueno(CON_SALDO) == "Le quedan $85.000 de viáticos."
    assert textos.linea_saldo_dueno(PUSO) == "Lleva $35.000 puestos de su bolsillo."


def test_saldo_del_viaje_cuadra():
    texto = textos.saldo_viaje(12, "Bogotá", "Cali", CON_SALDO, EMPRESA)
    assert texto == (
        "Viaje #12, Bogotá → Cali:\n"
        "Le entregaron $300.000 y ha gastado $215.000.\n"
        "Le quedan $85.000."
    )
    entregado, gastado, quedan = _cifras(texto)
    assert entregado - gastado == quedan


def test_saldo_del_viaje_con_devolucion_y_cuadrado():
    texto = textos.saldo_viaje(12, "Bogotá", "Cali", CUADRADO, EMPRESA)
    assert texto == (
        "Viaje #12, Bogotá → Cali:\n"
        "Le entregaron $300.000, ha gastado $260.000 y devolvió $40.000.\n"
        "Está cuadrado: no le queda nada."
    )
    entregado, gastado, devuelto = _cifras(texto)
    assert entregado - gastado - devuelto == 0


def test_saldo_del_viaje_puso_de_mas():
    texto = textos.saldo_viaje(12, "Bogotá", "Cali", PUSO_DE_MAS, EMPRESA)
    assert texto.endswith("Ha puesto de su bolsillo $30.000: Quesera El Prado se lo debe.")
    entregado, gastado, puso = _cifras(texto)
    assert gastado - entregado == puso


def test_saldo_del_viaje_sin_entregas():
    assert textos.saldo_viaje(12, "Bogotá", "Cali", Saldo(), EMPRESA) == (
        "Viaje #12, Bogotá → Cali: no le han entregado viáticos. Lo que usted pague se anota "
        "como plata suya que Quesera El Prado le debe."
    )
    assert textos.saldo_viaje(12, "Bogotá", "Cali", PUSO, EMPRESA) == (
        "Viaje #12, Bogotá → Cali: no le han entregado viáticos.\n"
        "Ha puesto de su bolsillo $35.000: Quesera El Prado se lo debe."
    )


def test_saldo_acepta_el_resumen_de_viaticos():
    class Resumen:  # lo que devuelve ViaticosService.resumen(), con más campos
        entregado, gastado, devuelto = Decimal("300000"), Decimal("215000"), Decimal("0")
        por_devolver, puesto_de_mas, numero = Decimal("85000"), Decimal("0"), 12

    assert textos.Saldo.de_resumen(Resumen()) == CON_SALDO
    assert textos.linea_saldo(Resumen(), EMPRESA) == "Le quedan $85.000 de viáticos."


def test_lo_de_hoy_suma_exacto():
    texto = textos.lo_de_hoy(
        12, [("almuerzo", 15000), ("ACPM", 180000), ("peaje", 12500)], CON_SALDO, EMPRESA
    )
    assert texto == (
        "Hoy en el viaje #12:\n"
        "• almuerzo $15.000\n"
        "• ACPM $180.000\n"
        "• peaje $12.500\n"
        "Total $207.500.\n"
        "Le quedan $85.000 de viáticos."
    )


def test_lo_de_hoy_con_muchos_renglones_junta_el_resto_con_su_suma():
    gastos = [(f"peaje {n}", 10000 + n) for n in range(1, 13)]  # 12 peajes
    texto = textos.lo_de_hoy(12, gastos, CON_SALDO, EMPRESA)
    renglones = [r for r in texto.split("\n") if r.startswith("• ")]
    assert len(renglones) == 10
    assert renglones[-1] == "• y 3 más por $30.033"  # 10010 + 10011 + 10012
    *partes, total, _quedan = _cifras(texto)
    assert sum(partes) == total == sum(v for _, v in gastos) == 120078


def test_lo_de_hoy_sin_gastos():
    assert textos.lo_de_hoy(12, [], CON_SALDO, EMPRESA) == (
        "Hoy no ha anotado gastos en el viaje #12.\nLe quedan $85.000 de viáticos."
    )


# ------------------------------------------------------------------ confirmación (U5, U14)
def test_confirmacion_corta_de_un_gasto_escrito():
    gasto = GastoTxt("almuerzo", 15000, HOY)
    assert textos.confirmacion_anotado([gasto], CON_SALDO, EMPRESA, HOY) == (
        "Anotado: almuerzo $15.000\nLe quedan $85.000 de viáticos."
    )


def test_confirmacion_con_fecha_distinta_y_viaje_nombrado():
    gasto = GastoTxt("peaje", 12500, AYER)
    texto = textos.confirmacion_anotado([gasto], PUSO, EMPRESA, HOY, viaje_numero=12)
    assert texto == (
        "Anotado en el viaje #12: peaje $12.500 (ayer)\n"
        "Lleva $35.000 puestos de su bolsillo: Quesera El Prado se los debe."
    )
    otro = textos.confirmacion_anotado([GastoTxt("peaje", 12500, date(2026, 12, 1))], PUSO, EMPRESA, HOY)
    assert otro.startswith("Anotado: peaje $12.500 (el 1 dic)\n")


def test_confirmacion_de_varios_gastos():
    gastos = [GastoTxt("peaje", 12500, AYER), GastoTxt("parqueadero", 8000, AYER)]
    assert textos.confirmacion_anotado(gastos, CON_SALDO, EMPRESA, HOY) == (
        "Anotado:\n"
        "• peaje $12.500 (ayer)\n"
        "• parqueadero $8.000 (ayer)\n"
        "Le quedan $85.000 de viáticos."
    )


def test_confirmacion_de_voz_primero_lo_entendido():
    gasto = GastoTxt("ACPM", 180000, HOY, "Puerto Boyacá")
    assert textos.confirmacion_anotado([gasto], CON_SALDO, EMPRESA, HOY, clase=CLASE_VOZ) == (
        "Entendí: ACPM $180.000 en Puerto Boyacá. Anotado.\nLe quedan $85.000 de viáticos."
    )


def test_confirmacion_de_foto_dice_el_total_del_recibo():
    gasto = GastoTxt("ACPM", 45500, HOY)
    texto = textos.confirmacion_anotado(
        [gasto], CON_SALDO, EMPRESA, HOY, clase=CLASE_FOTO, foto_no_guardada=True
    )
    assert texto == (
        "Del recibo: total $45.500\n"
        "Anotado: ACPM\n"
        "Le quedan $85.000 de viáticos.\n"
        "(No pude guardar la foto.)"
    )
    assert "Si algo está mal" not in texto


def test_aviso_al_dueno_de_un_gasto_anotado():
    gasto = GastoTxt("almuerzo", 15000, HOY)
    assert textos.aviso_dueno_anotado("Yojan", 12, [gasto], CON_SALDO, HOY) == (
        "Yojan · viaje #12: almuerzo $15.000\nLe quedan $85.000 de viáticos."
    )
    voz = textos.aviso_dueno_anotado(
        "Yojan", 12, [gasto], CON_SALDO, HOY, clase=CLASE_VOZ, transcripcion="almuerzo quince mil"
    )
    assert voz.endswith("\nMandó: nota de voz: «almuerzo quince mil»")
    foto = textos.aviso_dueno_anotado("Yojan", 12, [gasto], PUSO, HOY, clase=CLASE_FOTO, texto="almuerzo")
    assert foto == (
        "Yojan · viaje #12: almuerzo $15.000\n"
        "Lleva $35.000 puestos de su bolsillo.\n"
        "Mandó: foto del recibo con el texto «almuerzo»"
    )
    assert not foto.startswith(textos.PIDE_ACCION)  # va sin sonido


def test_fuente_desc():
    assert textos.fuente_desc(CLASE_TEXTO, "almuerzo 15") == "«almuerzo 15»"
    assert textos.fuente_desc(CLASE_FOTO, None) == "foto del recibo"
    assert textos.fuente_desc(CLASE_DOCUMENTO, "ACPM") == "archivo del recibo con el texto «ACPM»"
    largo = textos.fuente_desc(CLASE_VOZ, None, "a" * 1000)
    assert len(largo) < 340


# ------------------------------------------------------------------ Deshacer
def test_marca_deshecho_con_fecha_y_hora_de_colombia():
    momento = datetime(2026, 12, 3, 21, 15, tzinfo=timezone.utc)
    assert textos.marca_deshecho("Anotado: almuerzo $15.000", "Miguel", momento) == (
        "Anotado: almuerzo $15.000\n\nDESHECHO por Miguel el 3 dic a las 4:15 p. m."
    )


def test_textos_del_deshacer():
    assert textos.deshacer_listo() == "Listo, lo quité."
    assert textos.no_se_pudo_deshacer("El viaje está finalizado: reábralo para modificar sus gastos.") == (
        "No se pudo deshacer: El viaje está finalizado: reábralo para modificar sus gastos."
    )
    assert textos.conductor_no_puede_deshacer() == (
        "Eso ya no lo puedo quitar yo. Pídale al dueño que lo corrija en Lactis."
    )
    assert textos.BOTON_DESHACER_SEGURO == "¿Seguro? Toque otra vez"


# ------------------------------------------------------------------ preguntas
def test_pregunta_es_su_texto_y_trae_sus_botones():
    p = textos.pregunta_valor_alto("llantas", 1_200_000)
    assert isinstance(p, PreguntaTxt) and isinstance(p, str)
    assert p == p.texto == "Llantas por $1.200.000. Es un valor alto: ¿lo anoto?"
    assert p.opciones == ("Sí, anotar", "No")


def test_confirmar_mil_u11():
    p = textos.pregunta_confirmar_mil("almuerzo", 32)
    assert p.texto == "¿Almuerzo $32.000?"
    assert p.opciones == ("Sí", "No, era otro valor")
    # La misma pregunta si se le pasa la cifra ya por mil.
    assert textos.pregunta_confirmar_mil("almuerzo", 32000) == p
    # Después de [No, era otro valor]: el ejemplo nunca es el valor que acaba de rechazar
    # (siempre un múltiplo de mil), para que no parezca que el bot insiste en él.
    texto = textos.escriba_valor_con_ceros()
    assert texto == "¿Cuánto fue? Escríbalo completo, con los ceros (por ejemplo 12500 o 12 mil 500)."
    assert "12000" not in texto and "32000" not in texto


def test_preguntas_de_valor():
    assert textos.pregunta_falta_valor("almuerzo") == "Entendí almuerzo, pero no cuánto costó. ¿Cuánto fue?"
    assert textos.pregunta_falta_que_fue(15000) == "Entendí $15.000, pero no en qué se gastó. ¿En qué fue?"
    assert textos.pregunta_valor_en_numeros("el almuerzo") == (
        "¿Cuánto fue el almuerzo? Escríbamelo en números, por ejemplo 15000."
    )
    recibo = textos.pregunta_valor_recibo_o_texto(45500, 50000)
    assert recibo.texto == "En el recibo leí $45.500 y usted escribió $50.000. ¿Cuál anoto?"
    assert recibo.opciones == ("$45.500", "$50.000", "Ninguno")
    cual = textos.pregunta_valor_cual([45500, 3800, 41700, 10, 99])
    assert cual.texto == "Vi varios valores en el recibo. ¿Cuál es el total?"
    assert cual.opciones == ("$45.500", "$3.800", "$41.700", "$10", "Ninguno")  # máx. 4
    foto = textos.pregunta_confirmar_foto(250000)
    assert (foto.texto, foto.opciones) == ("Del recibo leí $250.000. ¿Lo anoto?", ("Sí, anotar", "No"))


def test_confirmar_voz_u14():
    gastos = [GastoTxt("ACPM", 180000, HOY, "Puerto Boyacá"), GastoTxt("peaje", 12500, AYER)]
    p = textos.pregunta_confirmar_voz(gastos, HOY)
    assert p.texto == "Entendí: ACPM $180.000 en Puerto Boyacá y peaje $12.500 (ayer). ¿Está bien?"
    assert p.opciones == ("Sí, anotar", "No")
    assert textos.pregunta_confirmar_voz([("ACPM", 180000)]) == "Entendí: ACPM $180.000. ¿Está bien?"


def test_duplicado_u10_la_opcion_mismo_nunca_es_la_que_anota():
    p = textos.pregunta_duplicado_reciente("almuerzo", 45500, 3)
    assert p.texto == "Eso ya lo anoté hace 3 minutos: almuerzo $45.500. ¿Me lo mandó dos veces?"
    assert p.opciones == ("Sí, era el mismo", "No, es otro")
    assert textos.pregunta_duplicado_reciente(3, "almuerzo", 45500) == p
    assert "hace un momento" in textos.pregunta_duplicado_reciente("almuerzo", 1, 0)
    assert "hace 1 minuto:" in textos.pregunta_duplicado_reciente("almuerzo", 1, 1)
    assert "hace 1 hora y 5 minutos" in textos.pregunta_duplicado_reciente("almuerzo", 1, 65)
    otro = textos.pregunta_duplicado("almuerzo", 15000, AYER, HOY)
    assert otro.texto == "Ya hay almuerzo de $15.000 de ayer en este viaje. ¿Lo anoto otra vez?"
    assert otro.opciones == ("Sí, es otro gasto", "No, es el mismo")
    assert "del 1 dic" in textos.pregunta_duplicado("almuerzo", 15000, date(2026, 12, 1), HOY)


def test_pregunta_de_fecha_dice_por_que_y_no_ofrece_una_fecha_futura():
    salida = date(2026, 12, 1)
    futura = textos.pregunta_fecha("almuerzo", date(2026, 12, 5), HOY, salida)
    assert futura.texto == (
        "Almuerzo: la fecha 5 dic no me cuadra (todavía no ha llegado). ¿Con qué fecha lo anoto?"
    )
    assert futura.opciones == ("Con fecha 4 dic (la del mensaje)", "No lo anote")
    antes = textos.pregunta_fecha("almuerzo", date(2026, 11, 20), HOY, salida)
    assert "(el viaje salió el 1 dic)" in antes.texto
    assert antes.opciones == ("Con fecha 20 nov", "Con fecha 4 dic (la del mensaje)", "No lo anote")
    vieja = textos.pregunta_fecha("almuerzo", date(2026, 11, 20), HOY, date(2026, 11, 1))
    assert "(es de hace más de 7 días)" in vieja.texto


def test_preguntas_de_viaje():
    viajes = [ViajeTxt(n, "Bogotá", date(2026, 12, 1)) for n in range(10, 16)]  # 6 viajes
    p = textos.pregunta_elegir_viaje(viajes, HOY)
    assert p.texto == "Tiene 6 viajes en curso. ¿De cuál es este gasto?"
    assert p.opciones == (
        "#10 a Bogotá (salió 1 dic)", "#11 a Bogotá (salió 1 dic)",
        "#12 a Bogotá (salió 1 dic)", "#13 a Bogotá (salió 1 dic)", "Ninguno",
    )
    assert textos.boton_viaje(12, "Bogotá", date(2026, 12, 1)) == "#12 a Bogotá (salió 1 dic)"
    viejo = textos.pregunta_viaje_viejo(ViajeTxt(12, "Bogotá", date(2026, 11, 20)), HOY)
    assert viejo.texto == "¿Este gasto es del viaje #12 a Bogotá, que salió el 20 nov?"
    assert viejo.opciones == ("Sí", "No, es de otro viaje")
    reciente = textos.pregunta_viaje_reciente(9, "Tunja", AYER, HOY)
    assert reciente.texto == (
        "No tiene un viaje en curso. ¿Este gasto es del viaje #9 a Tunja, que terminó el 3 dic?"
    )
    assert reciente.opciones == ("Sí, de ese viaje", "No")


def test_gastos_sin_anotar_suma_exacto():
    p = textos.pregunta_gastos_sin_anotar(12, "Bogotá", [15000, 180000, 12500])
    assert p.texto == (
        "Ya está creado el viaje #12 a Bogotá. Tengo 3 gastos suyos sin anotar ($207.500). "
        "¿Los anoto ahí?"
    )
    assert p.opciones == ("Sí, anotarlos", "No")
    uno = textos.pregunta_gastos_sin_anotar(12, "Bogotá", [15000])
    assert "Tengo 1 gasto suyo sin anotar ($15.000). ¿Lo anoto ahí?" in uno.texto


def test_otras_preguntas():
    assert textos.pregunta_reenviado().opciones == ("Sí", "No")
    cambio = textos.pregunta_cambiar_valor("almuerzo", 23000, 32000)
    assert (cambio.texto, cambio.opciones) == ("¿Cambio almuerzo $23.000 por $32.000?", ("Sí, cambiar", "No"))
    assert textos.marca_respondio("¿Almuerzo $32.000?", "Sí") == "¿Almuerzo $32.000?\n\nRespondió: Sí"
    assert textos.boton_anotacion("almuerzo", 23000, HOY, HOY) == "Almuerzo $23.000 – hoy"


# ------------------------------------------------------------------ avisos al dueño (U4)
def test_reenvio_sin_viaje_pide_accion_y_dice_que_lo_guarda():
    texto = textos.aviso_dueno_reenvio(
        "Yojan", MOTIVO_SIN_VIAJE, CLASE_TEXTO, "almuerzo 15 mil", con_botones_de_viaje=True
    )
    assert texto == (
        "Necesito que haga algo: Yojan mandó esto y no lo anoté:\n"
        "«almuerzo 15 mil»\n"
        "Motivo: no tiene un viaje en curso a su nombre (revise que el conductor del viaje "
        "esté escrito «Yojan»).\n"
        "Si crea el viaje en los próximos 7 días, le pregunto a él si lo anoto ahí.\n"
        "O toque aquí el viaje donde lo anoto."
    )


@pytest.mark.parametrize(
    ("motivo", "frase"),
    [
        (MOTIVO_ENTREGA_DE_VIATICOS, "Motivo: es una entrega de viáticos: anótela en Lactis si es correcta."),
        (MOTIVO_DEVOLUCION, "Motivo: es una devolución de viáticos: anótela en Lactis cuando reciba la plata."),
        (MOTIVO_FIADO_O_PAGO_OTRO, "Motivo: dice que quedó fiado o que lo pagó otra persona"),
    ],
)
def test_reenvios_al_dueno(motivo, frase):
    texto = textos.aviso_dueno_reenvio("Yojan", motivo, CLASE_VOZ, None, "me mandaron 300 por Nequi")
    assert texto.startswith("Necesito que haga algo: Yojan mandó esto y no lo anoté:\n")
    assert "nota de voz: «me mandaron 300 por Nequi»" in texto
    assert frase in texto
    assert "7 días" not in texto


def test_reenvio_por_regla_del_servicio():
    texto = textos.aviso_dueno_reenvio(
        "Yojan", MOTIVO_REGLA_SERVICIO, CLASE_TEXTO, "almuerzo 15 mil",
        detalle="El viaje no tiene conductor.",
    )
    assert "Motivo: Lactis no lo dejó anotar (El viaje no tiene conductor): revíselo en Lactis." in texto


def test_lo_que_pide_accion_empieza_igual():
    for texto in (
        textos.aviso_dueno_pregunta_vencida("Yojan", "almuerzo"),
        textos.aviso_dueno_suscripcion(),
        textos.aviso_dueno_sin_ia(),
        textos.aviso_dueno_tope_lecturas(),
        textos.aviso_dueno_tope_voz(),
        textos.aviso_dueno_fin_de_viaje("Yojan", 12, "Bogotá"),
        textos.aviso_dueno_telegram_cambio("Yojan", "@otro"),
    ):
        assert texto.startswith("Necesito que haga algo: ")
    assert textos.aviso_dueno_pregunta_vencida("Yojan", "almuerzo") == (
        "Necesito que haga algo: Yojan mandó «almuerzo» y no terminó de responderme. "
        "No quedó anotado."
    )


def test_notificacion_de_respaldo_cabe_en_la_tabla():
    titulo, mensaje = textos.notificacion_de_aviso(textos.aviso_dueno_fin_de_viaje("Yojan", 12, "Bogotá"))
    assert titulo == "Telegram: hay algo por revisar"
    assert mensaje == "Yojan dice que terminó el viaje #12 a Bogotá. Ciérrelo en Lactis cuando revise los gastos."
    _, largo = textos.notificacion_de_aviso("x" * 2000)
    assert len(largo) == 500


def test_resumen_diario_suma_exacto():
    linea = textos.linea_resumen_diario("Yojan", 12, [15000, 180000, 12500], CON_SALDO)
    assert linea == "Hoy en el viaje #12 Yojan anotó 3 gastos por $207.500. Le quedan $85.000 de viáticos."
    assert "anotó 1 gasto por $15.000" in textos.linea_resumen_diario("Yojan", 12, [15000], CON_SALDO)


# ------------------------------------------------------------------ fin del viaje (U9)
def test_fin_de_viaje_del_conductor():
    assert textos.fin_de_viaje_conductor(12, CON_SALDO, EMPRESA) == (
        "Listo. Le aviso al dueño para que cierre el viaje #12. Hasta ahora le entregaron "
        "$300.000 y gastó $215.000; le quedan $85.000 por devolver."
    )
    assert textos.fin_de_viaje_conductor(12, PUSO_DE_MAS, EMPRESA).endswith(
        "le entregaron $200.000 y gastó $230.000; Quesera El Prado le debe $30.000."
    )
    assert textos.fin_de_viaje_conductor(12, CUADRADO, EMPRESA).endswith(
        "le entregaron $300.000, gastó $260.000 y devolvió $40.000; quedó cuadrado."
    )


def test_viaje_cerrado_en_lactis():
    texto = textos.viaje_cerrado_conductor(12, CON_SALDO, EMPRESA)
    assert texto == (
        "El viaje #12 quedó cerrado en Lactis. Le entregaron $300.000 y gastó $215.000. "
        "Debe devolver $85.000."
    )
    entregado, gastado, devolver = _cifras(texto)
    assert entregado - gastado == devolver
    assert textos.viaje_cerrado_conductor(12, PUSO, EMPRESA) == (
        "El viaje #12 quedó cerrado en Lactis. No le entregaron viáticos y gastó $35.000. "
        "Quesera El Prado le debe $35.000."
    )


# ------------------------------------------------------------------ honestidad y forma
def _todos_los_textos_fijos():
    """Todas las funciones públicas sin parámetros obligatorios."""
    import inspect

    for nombre, funcion in inspect.getmembers(textos, inspect.isfunction):
        if nombre.startswith("_") or funcion.__module__ != textos.__name__:
            continue
        obligatorios = [
            p for p in inspect.signature(funcion).parameters.values()
            if p.default is inspect.Parameter.empty
            and p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)
        ]
        if not obligatorios:
            yield nombre, funcion()


def test_los_textos_fijos_no_estan_vacios_ni_traen_dos_puntos_seguidos():
    vistos = dict(_todos_los_textos_fijos())
    assert len(vistos) > 40
    for nombre, texto in vistos.items():
        assert texto and texto == texto.strip(), nombre
        assert ".." not in texto, nombre
        assert "turbo" not in texto.casefold(), nombre


def test_la_rafaga_no_promete_seguir():
    # Los mensajes de más NO se leen: el texto no puede decir «y sigo».
    assert "sigo" not in textos.muchos_mensajes()
    assert "mándeme otra vez" in textos.muchos_mensajes()


def test_sin_viaje_no_promete_anotar_sin_preguntar():
    texto = textos.sin_viaje()
    assert "le pregunto si lo anoto" in texto and "7 días" in texto


def test_boton_de_la_fecha_del_mensaje_no_dice_hoy():
    assert textos.boton_con_fecha_del_mensaje(HOY) == "Con fecha 4 dic (la del mensaje)"
    assert "hoy" not in textos.boton_con_fecha_del_mensaje(HOY - timedelta(days=1))
