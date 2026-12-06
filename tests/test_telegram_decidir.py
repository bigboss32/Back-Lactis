"""`decidir()`: qué hace Lactis con un gasto que le manda el conductor por Telegram.

Lo que pidió el dueño: «que el conductor mande "almuerzo 15 mil" y Lactis lo anote solo
en los viáticos del viaje; que pregunte cuando algo no está claro y que nunca se invente
la plata». Cada prueba es un caso con cifras puestas a mano: lo que escribió el conductor,
lo que leyó el modelo y lo que Lactis tiene que hacer.

decidir() es pura: aquí no hay base, ni Telegram, ni Claude. Los textos se comparan con
las funciones de textos.py (así un cambio de redacción no rompe la regla que se prueba).
"""

from __future__ import annotations

import uuid
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from app.modules.telegram import textos
from app.modules.telegram.decision import (
    CONSULTA_CORREGIR,
    CONSULTA_SALDO,
    RESP_HOY,
    RESP_MISMO,
    RESP_NINGUNO,
    RESP_NO,
    RESP_OTRO,
    RESP_SI,
    Anotar,
    EntradaDecision,
    FinDeViaje,
    Fuente,
    GastoParaDecidir,
    GastoVigente,
    LecturaParaDecidir,
    Opcion,
    Pregunta,
    Preguntar,
    Reenviar,
    Responder,
    Topes,
    ViajeCandidato,
    decidir,
    interpretar_respuesta_escrita,
    lectura_desde,
    registrar_respuesta,
)
from app.modules.telegram.textos import GastoTxt, Saldo
from app.modules.telegram.models import (
    CLASE_FOTO,
    CLASE_TEXTO,
    CLASE_VOZ,
    MOTIVO_DEMASIADOS_GASTOS,
    MOTIVO_DEVOLUCION,
    MOTIVO_ENTREGA_DE_VIATICOS,
    MOTIVO_ERA_EL_MISMO,
    MOTIVO_FIADO_O_PAGO_OTRO,
    MOTIVO_FIN_DE_VIAJE,
    MOTIVO_NO_ES_DE_SUS_VIAJES,
    MOTIVO_REENVIADO_AJENO,
    MOTIVO_RESPONDIO_NO,
    MOTIVO_SIN_GASTO,
    MOTIVO_SIN_VIAJE,
    MOTIVO_VIAJE_ANULADO,
    PREGUNTA_CONFIRMAR_FOTO,
    PREGUNTA_CONFIRMAR_MIL,
    PREGUNTA_CONFIRMAR_VOZ,
    PREGUNTA_DUPLICADO,
    PREGUNTA_ELEGIR_VIAJE,
    PREGUNTA_FALTA_DATO,
    PREGUNTA_FECHA,
    PREGUNTA_REENVIADO,
    PREGUNTA_VALOR_ALTO,
    PREGUNTA_VALOR_CUAL,
    PREGUNTA_VIAJE_RECIENTE,
    RESULTADO_ANOTADO,
    RESULTADO_NO_ANOTADO,
    RESULTADO_PREGUNTA,
    RESULTADO_REENVIADO,
)
from app.modules.transporte.models import ESTADO_VIAJE_ANULADO, ESTADO_VIAJE_EN_CURSO, ESTADO_VIAJE_FINALIZADO

COLOMBIA = timezone(timedelta(hours=-5))
HOY = date(2026, 12, 3)  # el mensaje llegó el jueves 3 de diciembre a las 4:15 p. m.
AYER = HOY - timedelta(days=1)
MOMENTO = datetime(2026, 12, 3, 16, 15, tzinfo=COLOMBIA)
VINCULO = uuid.UUID(int=7)
OTRO_VINCULO = uuid.UUID(int=8)

CON_ENTREGAS = Saldo(
    entregado=Decimal("300000"),
    gastado=Decimal("50000"),
    devuelto=Decimal("0"),
    por_devolver=Decimal("250000"),
    puesto_de_mas=Decimal("0"),
)
SIN_ENTREGAS = Saldo(0, 0, 0, 0, 0)


def viaje(
    numero: int = 12,
    destino: str = "Bogotá",
    estado: str = ESTADO_VIAJE_EN_CURSO,
    salida: date = date(2026, 12, 1),
    regreso: date | None = None,
    resumen: Saldo = CON_ENTREGAS,
) -> ViajeCandidato:
    return ViajeCandidato(
        id=uuid.UUID(int=1000 + numero),
        numero=numero,
        origen="Puerto Boyacá",
        destino=destino,
        estado=estado,
        fecha_salida=salida,
        fecha_regreso=regreso,
        resumen=resumen,
    )


V12 = viaje()


def g(
    valor: int | None,
    literal: str | None,
    categoria: str = "comida",
    concepto: str = "almuerzo",
    lugar: str | None = None,
    fecha: date | None = None,
) -> GastoParaDecidir:
    return GastoParaDecidir(valor, literal, categoria, concepto, lugar, fecha)


def lectura(*gastos: GastoParaDecidir, tipo: str = "gastos", falta: str = "nada", forma_pago: str = "no_dice"):
    return LecturaParaDecidir(tipo=tipo, gastos=tuple(gastos), forma_pago=forma_pago, falta=falta)


def texto(t: str, **kw) -> Fuente:
    return Fuente(CLASE_TEXTO, texto=t, **kw)


def entrada(
    lec,
    fuente: Fuente,
    candidatos=(V12,),
    vigentes=(),
    resp=None,
    n: int = 0,
    topes: Topes | None = None,
) -> EntradaDecision:
    return EntradaDecision(
        lectura=lec,
        fuente=fuente,
        fecha_mensaje=HOY,
        momento_mensaje=MOMENTO,
        vinculo_id=VINCULO,
        candidatos=tuple(candidatos),
        gastos_vigentes=tuple(vigentes),
        respuestas=resp or {},
        n_pregunta=n,
        topes=topes or Topes(),
        empresa="Lácteos La Esperanza",
    )


def responder(e: EntradaDecision, pregunta: Pregunta, valor: str) -> EntradaDecision:
    """El conductor toca el botón cuyo valor es `valor` y se vuelve a decidir (A5)."""
    opcion = next(o for o in pregunta.opciones if o.valor == valor)
    return replace(e, respuestas=registrar_respuesta(e.respuestas, pregunta, opcion), n_pregunta=pregunta.n)


def contestar_escrito(e: EntradaDecision, pregunta: Pregunta, dice: str) -> EntradaDecision:
    """El conductor contesta escribiendo (U3)."""
    opcion = interpretar_respuesta_escrita(pregunta, dice)
    assert opcion is not None, f"«{dice}» debía contestar la pregunta"
    return replace(e, respuestas=registrar_respuesta(e.respuestas, pregunta, opcion), n_pregunta=pregunta.n)


def anotado(d) -> list[tuple[str, int, date, str]]:
    assert isinstance(d, Anotar), d
    assert d.resultado == RESULTADO_ANOTADO
    return [(x.concepto, x.valor, x.fecha, x.categoria_leida) for x in d.gastos]


def pregunta(d, clase: str) -> Pregunta:
    assert isinstance(d, Preguntar), d
    assert d.resultado == RESULTADO_PREGUNTA
    assert d.pregunta.clase == clase, d.pregunta
    return d.pregunta


def valores(p: Pregunta) -> list[str]:
    return [o.valor for o in p.opciones]


# ------------------------------------------------------- casos de ejemplo del §2.6 (con A1)


def test_almuerzo_15_mil_se_anota_en_viaticos():
    d = decidir(entrada(lectura(g(15000, "15 mil")), texto("almuerzo 15 mil")))
    assert anotado(d) == [("almuerzo", 15000, HOY, "comida")]
    assert d.viaje == V12
    assert d.total == 15000


@pytest.mark.parametrize("resumen", [CON_ENTREGAS, SIN_ENTREGAS], ids=["con_entregas", "sin_entregas"])
def test_tanqueo_va_a_viaticos_haya_o_no_entregas(resumen):
    """A1: ya no hay camino «normal»: el ACPM sin entregas también va a viáticos, con su
    etiqueta en el concepto y la categoría leída aparte."""
    v = viaje(resumen=resumen)
    lec = lectura(g(180000, "180.000", "combustible", "tanqueo", "Puerto Boyacá"))
    d = decidir(entrada(lec, texto("tanqueé 180.000 en Puerto Boyacá"), candidatos=[v]))
    assert anotado(d) == [("Combustible: tanqueo – Puerto Boyacá", 180000, HOY, "combustible")]
    assert d.gastos[0].concepto_leido == "tanqueo"
    assert d.gastos[0].lugar == "Puerto Boyacá"


def test_ayer_peaje_y_parqueadero_dos_gastos_un_solo_anotar():
    lec = lectura(
        g(12500, "12500", "peaje", "peaje", fecha=AYER),
        g(8000, "8 mil", "parqueadero", "parqueadero", fecha=AYER),
    )
    d = decidir(entrada(lec, texto("ayer peaje 12500 y parqueadero 8 mil")))
    assert anotado(d) == [
        ("Peaje", 12500, AYER, "peaje"),
        ("Parqueadero", 8000, AYER, "parqueadero"),
    ]
    # Un solo Deshacer para los dos: el total del mensaje es la suma exacta.
    assert d.total == 12500 + 8000 == 20500


def test_un_millon_doscientos_de_llantas_pregunta_por_el_tope():
    lec = lectura(g(1_200_000, "1,2 millones", "reparacion_en_ruta", "llantas"))
    e = entrada(lec, texto("1,2 millones de llantas"))
    p = pregunta(decidir(e), PREGUNTA_VALOR_ALTO)
    assert p.texto == textos.pregunta_valor_alto("llantas", 1_200_000).texto
    assert valores(p) == [RESP_SI, RESP_NO]
    assert p.clave == "alto:0"

    assert anotado(decidir(responder(e, p, RESP_SI))) == [
        ("Reparación en ruta: llantas", 1_200_000, HOY, "reparacion_en_ruta")
    ]
    no = decidir(responder(e, p, RESP_NO))
    assert isinstance(no, Responder)
    assert (no.resultado, no.motivo) == (RESULTADO_NO_ANOTADO, MOTIVO_RESPONDIO_NO)


def test_almuerzo_15_pregunta_si_fueron_15_mil():
    """U11: «¿Almuerzo $15.000?» [Sí] [No, era otro valor]."""
    e = entrada(lectura(g(15, "15")), texto("almuerzo 15"))
    p = pregunta(decidir(e), PREGUNTA_CONFIRMAR_MIL)
    assert p.texto == textos.pregunta_confirmar_mil("almuerzo", 15).texto
    assert valores(p) == [RESP_SI, RESP_NO]
    assert anotado(decidir(responder(e, p, RESP_SI))) == [("almuerzo", 15000, HOY, "comida")]

    # Con «No» se le pide la cifra con los ceros y la acepta escrita (U3).
    e2 = responder(e, p, RESP_NO)
    p2 = pregunta(decidir(e2), PREGUNTA_FALTA_DATO)
    assert p2.texto == textos.escriba_valor_con_ceros()
    assert p2.acepta_cifra and p2.n == p.n + 1
    assert anotado(decidir(contestar_escrito(e2, p2, "18000"))) == [("almuerzo", 18000, HOY, "comida")]


def test_almuerzo_15_que_el_modelo_ya_paso_a_15000_tambien_pregunta():
    """El modelo debía dejar 15, pero si lo «completó» a 15000 el conductor no lo escribió:
    se pregunta igual, nunca se anota directo."""
    p = pregunta(decidir(entrada(lectura(g(15000, "15")), texto("almuerzo 15"))), PREGUNTA_CONFIRMAR_MIL)
    assert p.texto == textos.pregunta_confirmar_mil("almuerzo", 15).texto


def test_recibo_borroso_pregunta_y_la_cifra_escrita_lo_completa():
    foto = Fuente(CLASE_FOTO)
    e = entrada(lectura(g(None, None, "comida", "almuerzo"), falta="ilegible"), foto)
    p = pregunta(decidir(e), PREGUNTA_FALTA_DATO)
    assert p.texto == textos.pregunta_ilegible()
    assert p.acepta_cifra
    assert anotado(decidir(contestar_escrito(e, p, "son 45 mil"))) == [("almuerzo", 45000, HOY, "comida")]


def test_recibo_borroso_completado_por_el_mensaje_siguiente():
    """Continuación: el modelo junta la foto y «son 45 mil»; la cifra está escrita en el
    mensaje nuevo, así que vale sin preguntar."""
    fuente = texto("son 45 mil", anterior=Fuente(CLASE_FOTO))
    lec = lectura(g(45000, "45 mil", "comida", "almuerzo"))
    assert anotado(decidir(entrada(lec, fuente))) == [("almuerzo", 45000, HOY, "comida")]


def test_album_segunda_foto_igual_pregunta_si_era_la_misma():
    """Álbum de fotos: cada foto es un mensaje. La primera ya se anotó hace 3 minutos;
    la segunda trae el mismo valor y fecha (U10, variante «hace n minutos»)."""
    ya = GastoVigente(V12.id, Decimal("45500"), HOY, "almuerzo", MOMENTO - timedelta(minutes=3), VINCULO, "comida")
    e = entrada(lectura(g(45500, "$ 45.500")), Fuente(CLASE_FOTO), vigentes=[ya])
    p = pregunta(decidir(e), PREGUNTA_DUPLICADO)
    assert p.texto == textos.pregunta_duplicado_reciente("almuerzo", 45500, 3).texto
    assert [(o.etiqueta, o.valor) for o in p.opciones] == [
        ("Sí, era el mismo", RESP_MISMO),
        ("No, es otro", RESP_OTRO),
    ]
    mismo = decidir(responder(e, p, RESP_MISMO))
    assert isinstance(mismo, Responder)
    assert (mismo.resultado, mismo.motivo) == (RESULTADO_NO_ANOTADO, MOTIVO_ERA_EL_MISMO)
    assert anotado(decidir(responder(e, p, RESP_OTRO))) == [("almuerzo", 45500, HOY, "comida")]


# ----------------------------------------------------------------------- 2.4: no se anota


@pytest.mark.parametrize(
    ("lec", "motivo", "texto_conductor"),
    [
        (lectura(tipo="entrega_de_viaticos"), MOTIVO_ENTREGA_DE_VIATICOS, textos.entrega_de_viaticos),
        (lectura(tipo="devolucion"), MOTIVO_DEVOLUCION, textos.devolucion),
        (lectura(g(30000, "30 mil"), forma_pago="fiado"), MOTIVO_FIADO_O_PAGO_OTRO, textos.fiado_o_pago_otro),
        (lectura(g(30000, "30 mil"), forma_pago="lo_pago_otro"), MOTIVO_FIADO_O_PAGO_OTRO, textos.fiado_o_pago_otro),
    ],
    ids=["entrega", "devolucion", "fiado", "lo_pago_otro"],
)
def test_lo_que_mueve_la_caja_o_no_pago_el_se_reenvia(lec, motivo, texto_conductor):
    d = decidir(entrada(lec, texto("almuerzo 30 mil")))
    assert isinstance(d, Reenviar)
    assert (d.resultado, d.motivo, d.texto_conductor) == (RESULTADO_REENVIADO, motivo, texto_conductor())


@pytest.mark.parametrize("forma", ["fiado", "lo_pago_otro"])
def test_sin_ningun_gasto_la_forma_de_pago_no_lo_manda_al_dueno(forma):
    """«Tan confiado bajando» (nota de voz) llegó marcado «fiado» y sin gastos: al dueño le
    llegó «anótelo en Lactis» sin nada que anotar. Sin gasto no se reenvía: se pregunta."""
    d = decidir(entrada(lectura(forma_pago=forma), texto("tan confiado bajando")))
    assert not isinstance(d, Reenviar)
    p = pregunta(d, PREGUNTA_FALTA_DATO)
    assert p.texto == textos.pregunta_falta_gasto()


def test_consulta_correccion_y_otro_no_anotan():
    saldo = decidir(entrada(lectura(tipo="consulta_saldo"), texto("cuánto me queda")))
    assert isinstance(saldo, Responder) and saldo.consulta == CONSULTA_SALDO

    corregir = decidir(entrada(lectura(tipo="correccion"), texto("borre el último")))
    assert isinstance(corregir, Responder) and corregir.consulta == CONSULTA_CORREGIR
    assert corregir.texto == textos.correccion()

    otro = decidir(entrada(lectura(tipo="otro"), texto("buenas tardes")))
    assert isinstance(otro, Responder)
    assert (otro.resultado, otro.motivo, otro.texto) == (RESULTADO_NO_ANOTADO, MOTIVO_SIN_GASTO, textos.sin_gasto())


def test_mas_de_cinco_gastos_no_se_anota_nada():
    gastos = [g(1000 * (k + 10), f"{k + 10} mil", "comida", f"cosa {k}") for k in range(6)]
    fuente = texto(" ".join(f"cosa {k} {k + 10} mil" for k in range(6)))
    d = decidir(entrada(lectura(*gastos), fuente))
    assert isinstance(d, Responder)
    assert (d.resultado, d.motivo) == (RESULTADO_NO_ANOTADO, MOTIVO_DEMASIADOS_GASTOS)


# ------------------------------------------------------------------------- falta_dato


def test_falta_el_valor_pregunta_y_la_cifra_escrita_lo_completa():
    e = entrada(lectura(g(None, None), falta="valor"), texto("almuerzo"))
    p = pregunta(decidir(e), PREGUNTA_FALTA_DATO)
    assert p.texto == textos.pregunta_falta_valor("almuerzo")
    assert p.clave == "valor:0" and p.acepta_cifra and p.opciones == ()
    assert anotado(decidir(contestar_escrito(e, p, "23.000"))) == [("almuerzo", 23000, HOY, "comida")]


def test_falta_en_que_fue_pregunta_sin_aceptar_cifra():
    e = entrada(lectura(g(15000, "15 mil", "otro", ""), falta="que_fue"), texto("15 mil"))
    p = pregunta(decidir(e), PREGUNTA_FALTA_DATO)
    assert p.texto == textos.pregunta_falta_que_fue(15000)
    assert not p.acepta_cifra
    # «en qué fue» se contesta con palabras: va por continuación, no por U3.
    assert interpretar_respuesta_escrita(p, "20 mil") is None


def test_varios_valores_confusos_pregunta():
    e = entrada(lectura(g(15000, "15 mil"), falta="varios_valores_confusos"), texto("almuerzo 15 o 20"))
    p = pregunta(decidir(e), PREGUNTA_FALTA_DATO)
    assert p.texto == textos.pregunta_valores_confusos()


# ------------------------------------------------------------------- A2: montos por tramos


def test_literal_dentro_de_otro_numero_no_cuenta():
    """«almuerzo 115 mil» con literal «15 mil»: el tramo completo es 115.000, no 15.000."""
    d = decidir(entrada(lectura(g(15000, "15 mil")), texto("almuerzo 115 mil")))
    p = pregunta(d, PREGUNTA_FALTA_DATO)
    assert p.texto == textos.pregunta_valor_en_numeros("almuerzo")
    assert p.clave == "valor:0"


def test_once_mil_quinientos_no_contiene_mil_quinientos():
    d = decidir(entrada(lectura(g(1500, "1.500")), texto("almuerzo 11.500")))
    pregunta(d, PREGUNTA_FALTA_DATO)


def test_quince_mil_quinientos_es_un_solo_tramo():
    d = decidir(entrada(lectura(g(15500, "15 mil 500")), texto("almuerzo 15 mil 500")))
    assert anotado(d) == [("almuerzo", 15500, HOY, "comida")]


def test_dos_gastos_no_pueden_usar_la_misma_cifra():
    """«almuerzo y cena 15 mil»: una sola cifra para dos gastos → no se sabe cuánto fue cada uno."""
    lec = lectura(g(15000, "15 mil", concepto="almuerzo"), g(15000, "15 mil", concepto="cena"))
    p = pregunta(decidir(entrada(lec, texto("almuerzo y cena 15 mil"))), PREGUNTA_FALTA_DATO)
    assert p.texto == textos.pregunta_valores_confusos()


def test_dos_gastos_con_su_cifra_cada_uno_se_anotan():
    lec = lectura(g(15000, "15 mil", concepto="almuerzo"), g(15000, "15 mil", concepto="cena"))
    d = decidir(entrada(lec, texto("almuerzo 15 mil y cena 15 mil")))
    assert anotado(d) == [("almuerzo", 15000, HOY, "comida"), ("cena", 15000, HOY, "comida")]
    assert d.total == 30000


def test_valor_inventado_no_se_anota():
    """El modelo dice 50.000 pero el conductor no escribió esa cifra."""
    d = decidir(entrada(lectura(g(50000, "50 mil")), texto("almuerzo con el ayudante")))
    pregunta(d, PREGUNTA_FALTA_DATO)


# ----------------------------------------------------------------- A3: fotos y PDF


def test_foto_con_varios_valores_pregunta_cual_es_el_total():
    lec = lectura(
        g(38000, "38.000", concepto="almuerzo"),
        g(7500, "7.500", concepto="gaseosa"),
        g(45500, "45.500", concepto="total"),
    )
    e = entrada(lec, Fuente(CLASE_FOTO))
    p = pregunta(decidir(e), PREGUNTA_VALOR_CUAL)
    assert p.texto == textos.pregunta_valor_cual([38000, 7500, 45500]).texto
    assert valores(p) == ["38000", "7500", "45500", RESP_NINGUNO]
    assert p.acepta_cifra

    d = decidir(responder(e, p, "45500"))
    assert anotado(d) == [("total", 45500, HOY, "comida")]
    assert len(d.gastos) == 1  # una foto es UN gasto

    # «Ninguno» → que escriba el total.
    e2 = responder(e, p, RESP_NINGUNO)
    p2 = pregunta(decidir(e2), PREGUNTA_FALTA_DATO)
    assert p2.texto == textos.pregunta_ilegible()
    assert anotado(decidir(contestar_escrito(e2, p2, "46000"))) == [("almuerzo", 46000, HOY, "comida")]


def test_foto_barata_se_anota_directo():
    d = decidir(entrada(lectura(g(45500, "$ 45.500")), Fuente(CLASE_FOTO)))
    assert anotado(d) == [("almuerzo", 45500, HOY, "comida")]


def test_foto_por_encima_del_tope_de_foto_pregunta():
    lec = lectura(g(250_000, "250.000", "hospedaje", "hotel"))
    e = entrada(lec, Fuente(CLASE_FOTO))
    p = pregunta(decidir(e), PREGUNTA_CONFIRMAR_FOTO)
    assert p.texto == textos.pregunta_confirmar_foto(250_000).texto
    assert anotado(decidir(responder(e, p, RESP_SI))) == [("hotel", 250_000, HOY, "hospedaje")]
    # Con «No» se le pide el valor.
    p2 = pregunta(decidir(responder(e, p, RESP_NO)), PREGUNTA_FALTA_DATO)
    assert p2.clave == "valor:0"


def test_foto_alta_confirmada_no_se_pregunta_dos_veces():
    """Si ya dijo «Sí, anotar» a lo leído del recibo, el tope no vuelve a preguntar."""
    lec = lectura(g(1_500_000, "1.500.000", "reparacion_en_ruta", "llantas"))
    e = entrada(lec, Fuente(CLASE_FOTO))
    p = pregunta(decidir(e), PREGUNTA_CONFIRMAR_FOTO)
    assert anotado(decidir(responder(e, p, RESP_SI))) == [
        ("Reparación en ruta: llantas", 1_500_000, HOY, "reparacion_en_ruta")
    ]


def test_foto_con_pie_que_dice_otra_cifra_pregunta_cual():
    lec = lectura(g(45500, "45.500"))
    e = entrada(lec, Fuente(CLASE_FOTO, texto="almuerzo 50 mil"))
    p = pregunta(decidir(e), PREGUNTA_VALOR_CUAL)
    assert p.texto == textos.pregunta_valor_recibo_o_texto(45500, 50000).texto
    assert valores(p) == ["45500", "50000", RESP_NINGUNO]
    assert anotado(decidir(responder(e, p, "50000"))) == [("almuerzo", 50000, HOY, "comida")]


def test_foto_con_pie_que_coincide_se_anota():
    d = decidir(entrada(lectura(g(45500, "45.500")), Fuente(CLASE_FOTO, texto="almuerzo 45.500")))
    assert anotado(d) == [("almuerzo", 45500, HOY, "comida")]


def test_foto_cuyo_literal_no_da_el_valor_pregunta():
    """El modelo dice 45.500 pero copió «4.550»: el recibo no se leyó bien."""
    d = decidir(entrada(lectura(g(45500, "4.550")), Fuente(CLASE_FOTO)))
    p = pregunta(d, PREGUNTA_FALTA_DATO)
    assert p.texto == textos.pregunta_ilegible()


# ---------------------------------------------------------------------------- U14: voz


def test_voz_con_una_cifra_clara_se_anota_directo():
    voz = Fuente(CLASE_VOZ, transcripcion="tanqueé ACPM ciento ochenta mil en Puerto Boyacá")
    lec = lectura(g(180000, "ciento ochenta mil", "combustible", "ACPM", "Puerto Boyacá"))
    assert anotado(decidir(entrada(lec, voz))) == [("Combustible: ACPM – Puerto Boyacá", 180000, HOY, "combustible")]


def test_voz_con_dos_cifras_confirma_antes_de_anotar():
    voz = Fuente(CLASE_VOZ, transcripcion="peaje doce mil quinientos y parqueadero ocho mil")
    lec = lectura(
        g(12500, "doce mil quinientos", "peaje", "peaje"),
        g(8000, "ocho mil", "parqueadero", "parqueadero"),
    )
    e = entrada(lec, voz)
    p = pregunta(decidir(e), PREGUNTA_CONFIRMAR_VOZ)
    assert p.texto == textos.pregunta_confirmar_voz([GastoTxt("peaje", 12500, HOY), GastoTxt("parqueadero", 8000, HOY)], HOY).texto
    assert anotado(decidir(responder(e, p, RESP_SI)))[1] == ("Parqueadero", 8000, HOY, "parqueadero")
    no = decidir(responder(e, p, RESP_NO))
    assert isinstance(no, Responder) and no.motivo == MOTIVO_RESPONDIO_NO


def test_voz_larga_confirma_aunque_tenga_una_cifra():
    largo = "almuerzo quince mil " + "y le cuento que la carretera estaba muy mala " * 5
    assert len(largo) > 200
    voz = Fuente(CLASE_VOZ, transcripcion=largo)
    pregunta(decidir(entrada(lectura(g(15000, "quince mil")), voz)), PREGUNTA_CONFIRMAR_VOZ)


# ---------------------------------------------------------------------- 2.3: qué viaje


def test_sin_viaje_en_curso_se_reenvia():
    d = decidir(entrada(lectura(g(15000, "15 mil")), texto("almuerzo 15 mil"), candidatos=[]))
    assert isinstance(d, Reenviar)
    assert (d.motivo, d.texto_conductor) == (MOTIVO_SIN_VIAJE, textos.sin_viaje())


def test_viaje_finalizado_hace_poco_pregunta_y_se_anota_en_viaticos():
    """A1: en un viaje finalizado los viáticos SÍ se permiten (ya no hay viaje_cerrado)."""
    fin = viaje(numero=9, destino="Tunja", estado=ESTADO_VIAJE_FINALIZADO, salida=date(2026, 11, 28), regreso=AYER)
    e = entrada(lectura(g(15000, "15 mil")), texto("almuerzo 15 mil"), candidatos=[fin])
    p = pregunta(decidir(e), PREGUNTA_VIAJE_RECIENTE)
    assert p.texto == textos.pregunta_viaje_reciente(9, "Tunja", AYER, HOY).texto
    assert valores(p) == [fin.id.hex, RESP_NO]
    d = decidir(responder(e, p, fin.id.hex))
    # Sin fecha escrita y mandado después del regreso: queda con el día del regreso, que
    # sí es del viaje (con la del mensaje quedaba un gasto de después de volver).
    assert anotado(d) == [("almuerzo", 15000, AYER, "comida")]
    assert d.viaje == fin
    no = decidir(responder(e, p, RESP_NO))
    assert isinstance(no, Reenviar) and no.motivo == MOTIVO_SIN_VIAJE


def test_finalizado_hace_mas_de_tres_dias_o_dos_recientes_se_reenvia():
    viejo = viaje(numero=9, estado=ESTADO_VIAJE_FINALIZADO, regreso=HOY - timedelta(days=4))
    d = decidir(entrada(lectura(g(15000, "15 mil")), texto("almuerzo 15 mil"), candidatos=[viejo]))
    assert isinstance(d, Reenviar) and d.motivo == MOTIVO_SIN_VIAJE

    a = viaje(numero=9, estado=ESTADO_VIAJE_FINALIZADO, regreso=AYER)
    b = viaje(numero=10, estado=ESTADO_VIAJE_FINALIZADO, regreso=HOY)
    d = decidir(entrada(lectura(g(15000, "15 mil")), texto("almuerzo 15 mil"), candidatos=[a, b]))
    assert isinstance(d, Reenviar) and d.motivo == MOTIVO_SIN_VIAJE


def test_finalizado_sin_fecha_de_regreso_usa_la_fecha_de_cierre():
    fin = replace(viaje(numero=9, estado=ESTADO_VIAJE_FINALIZADO), fecha_cierre=AYER)
    d = decidir(entrada(lectura(g(15000, "15 mil")), texto("almuerzo 15 mil"), candidatos=[fin]))
    pregunta(d, PREGUNTA_VIAJE_RECIENTE)


def test_dos_viajes_en_curso_pregunta_de_cual():
    v12 = viaje(12, "Bogotá", salida=date(2026, 12, 1))
    v14 = viaje(14, "San Gil", salida=date(2026, 12, 2))
    e = entrada(lectura(g(15000, "15 mil")), texto("almuerzo 15 mil"), candidatos=[v14, v12])
    p = pregunta(decidir(e), PREGUNTA_ELEGIR_VIAJE)
    assert p.texto == textos.pregunta_elegir_viaje([v12.txt, v14.txt], HOY).texto
    assert valores(p) == [v12.id.hex, v14.id.hex, RESP_NINGUNO]  # por fecha de salida
    assert p.opciones[0].etiqueta == textos.boton_viaje(v12.txt, HOY) == "#12 a Bogotá (salió 1 dic)"

    d = decidir(responder(e, p, v14.id.hex))
    assert anotado(d) == [("almuerzo", 15000, HOY, "comida")] and d.viaje == v14
    # Escrito: «#12», «el de San Gil» (U3).
    assert decidir(contestar_escrito(e, p, "#12")).viaje == v12
    assert decidir(contestar_escrito(e, p, "el de San Gil")).viaje == v14
    # [Ninguno]: sí tiene viajes en curso, así que no se le dice que no tiene; al dueño
    # se le dicen cuáles le ofrecí.
    ninguno = decidir(responder(e, p, RESP_NINGUNO))
    assert isinstance(ninguno, Reenviar) and ninguno.motivo == MOTIVO_NO_ES_DE_SUS_VIAJES
    assert ninguno.texto_conductor == textos.no_es_de_sus_viajes(2)
    assert ninguno.texto_conductor == "No lo anoto en esos viajes. Le avisé al dueño para que lo anote donde va."
    assert ninguno.detalle == "#12, #14"


def test_mas_de_cuatro_viajes_en_curso_muestra_los_cuatro_mas_recientes():
    viajes = [viaje(n, f"Destino {n}", salida=date(2026, 11, 20 + n)) for n in range(1, 7)]
    p = pregunta(
        decidir(entrada(lectura(g(15000, "15 mil")), texto("almuerzo 15 mil"), candidatos=viajes)),
        PREGUNTA_ELEGIR_VIAJE,
    )
    assert p.texto.startswith("Tiene 6 viajes en curso.")
    assert valores(p) == [v.id.hex for v in viajes[2:]] + [RESP_NINGUNO]


def test_unico_viaje_en_curso_se_anota_ahi_sin_preguntar_aunque_haya_salido_hace_dias():
    """Con un solo viaje en curso se sabe cuál es: no se pregunta «¿es de ese viaje?»,
    ni siquiera si salió hace semanas (un viaje largo sigue abierto)."""
    for dias in (0, 7, 10, 30):
        unico = viaje(salida=HOY - timedelta(days=dias))
        d = decidir(entrada(lectura(g(15000, "15 mil")), texto("almuerzo 15 mil"), candidatos=[unico]))
        assert isinstance(d, Anotar), dias
        assert d.viaje == unico
        assert [x[1] for x in anotado(d)] == [15000]


def test_unico_viaje_en_curso_con_fecha_rara_igual_pregunta_la_fecha_no_el_viaje():
    """Lo que sí se sigue preguntando es una fecha de antes de que saliera el viaje."""
    unico = viaje(salida=HOY - timedelta(days=3))
    lec = lectura(g(15000, "15 mil", fecha=HOY - timedelta(days=6)))
    d = decidir(entrada(lec, texto("almuerzo 15 mil del lunes"), candidatos=[unico]))
    pregunta(d, PREGUNTA_FECHA)
    assert d.viaje == unico


def test_viaje_escogido_que_quedo_anulado_se_reenvia():
    """A4: al volver a decidir con datos frescos, el viaje que escogió ya está anulado."""
    anulado = replace(V12, estado=ESTADO_VIAJE_ANULADO)
    e = entrada(lectura(g(15000, "15 mil")), texto("almuerzo 15 mil"), candidatos=[anulado], resp={"viaje": V12.id.hex})
    d = decidir(e)
    assert isinstance(d, Reenviar)
    assert (d.motivo, d.texto_conductor) == (MOTIVO_VIAJE_ANULADO, textos.viaje_anulado(12))


# ------------------------------------------------------------------------------ fecha


def test_fecha_futura_pregunta_sin_ofrecer_esa_fecha():
    manana = HOY + timedelta(days=1)
    e = entrada(lectura(g(15000, "15 mil", fecha=manana)), texto("almuerzo 15 mil"))
    p = pregunta(decidir(e), PREGUNTA_FECHA)
    assert p.texto == textos.pregunta_fecha("almuerzo", manana, HOY, V12.fecha_salida, 7).texto
    assert valores(p) == [RESP_HOY, RESP_NO]
    assert anotado(decidir(responder(e, p, RESP_HOY))) == [("almuerzo", 15000, HOY, "comida")]


def test_fecha_antes_de_la_salida_ofrece_esa_fecha_o_la_de_hoy():
    antes = date(2026, 11, 28)  # el viaje salió el 1 de diciembre
    e = entrada(lectura(g(15000, "15 mil", fecha=antes)), texto("almuerzo 15 mil"))
    p = pregunta(decidir(e), PREGUNTA_FECHA)
    assert valores(p) == [antes.isoformat(), RESP_HOY, RESP_NO]
    assert anotado(decidir(responder(e, p, antes.isoformat()))) == [("almuerzo", 15000, antes, "comida")]
    assert decidir(contestar_escrito(e, p, "hoy")).gastos[0].fecha == HOY
    no = decidir(responder(e, p, RESP_NO))
    assert isinstance(no, Responder) and no.motivo == MOTIVO_RESPONDIO_NO


def test_fecha_de_hace_mas_de_una_semana_pregunta():
    v = viaje(salida=date(2026, 11, 20))
    vieja = date(2026, 11, 25)
    p = pregunta(
        decidir(entrada(lectura(g(15000, "15 mil", fecha=vieja)), texto("almuerzo 15 mil"), candidatos=[v])),
        PREGUNTA_FECHA,
    )
    assert p.clave == "fecha:0"


def test_un_dia_antes_de_la_salida_se_acepta():
    d = decidir(entrada(lectura(g(15000, "15 mil", fecha=date(2026, 11, 30))), texto("almuerzo 15 mil")))
    assert anotado(d) == [("almuerzo", 15000, date(2026, 11, 30), "comida")]


# ---------------------------------------------------------------------- U10: duplicado


def test_duplicado_contra_un_gasto_hecho_en_lactis():
    """Variante «¿lo anoto otra vez?»: el gasto existente se anotó en Lactis."""
    ya = GastoVigente(V12.id, Decimal("15000"), HOY, "Almuerzo en Barbosa", MOMENTO - timedelta(hours=1))
    e = entrada(lectura(g(15000, "15 mil")), texto("almuerzo 15 mil"), vigentes=[ya])
    p = pregunta(decidir(e), PREGUNTA_DUPLICADO)
    assert p.texto == textos.pregunta_duplicado("Almuerzo en Barbosa", 15000, HOY, HOY).texto
    assert [(o.etiqueta, o.valor) for o in p.opciones] == [
        ("Sí, es otro gasto", RESP_OTRO),
        ("No, es el mismo", RESP_MISMO),
    ]
    assert isinstance(decidir(responder(e, p, RESP_OTRO)), Anotar)
    # «sí, es el mismo» escrito: la palabra «mismo» pesa más que el «sí» y no se anota.
    d = decidir(contestar_escrito(e, p, "sí, es el mismo"))
    assert isinstance(d, Responder) and d.motivo == MOTIVO_ERA_EL_MISMO


def test_duplicado_del_mismo_conductor_hace_mas_de_dos_horas_usa_la_otra_variante():
    ya = GastoVigente(V12.id, Decimal("15000"), HOY, "almuerzo", MOMENTO - timedelta(hours=3), VINCULO)
    p = pregunta(decidir(entrada(lectura(g(15000, "15 mil")), texto("almuerzo 15 mil"), vigentes=[ya])), PREGUNTA_DUPLICADO)
    assert p.texto == textos.pregunta_duplicado("almuerzo", 15000, HOY, HOY).texto


def test_duplicado_de_otro_conductor_reciente_usa_la_variante_general():
    ya = GastoVigente(V12.id, Decimal("15000"), HOY, "almuerzo", MOMENTO - timedelta(minutes=5), OTRO_VINCULO)
    p = pregunta(decidir(entrada(lectura(g(15000, "15 mil")), texto("almuerzo 15 mil"), vigentes=[ya])), PREGUNTA_DUPLICADO)
    assert valores(p) == [RESP_OTRO, RESP_MISMO]


def test_no_es_duplicado_si_cambia_la_fecha_el_valor_o_el_viaje():
    otros = [
        GastoVigente(V12.id, Decimal("15000"), AYER, "almuerzo", MOMENTO, VINCULO),
        GastoVigente(V12.id, Decimal("16000"), HOY, "almuerzo", MOMENTO, VINCULO),
        GastoVigente(uuid.UUID(int=99), Decimal("15000"), HOY, "almuerzo", MOMENTO, VINCULO),
    ]
    assert isinstance(decidir(entrada(lectura(g(15000, "15 mil")), texto("almuerzo 15 mil"), vigentes=otros)), Anotar)


def test_otro_concepto_del_mismo_valor_no_se_afirma_que_ya_se_anoto():
    """«almuerzo 15 mil» quedó anotado hace 5 minutos; «cena 15 mil» (misma categoría,
    otro nombre) no recibe «Eso ya lo anoté…», que sería falso: se pregunta si la cena es
    otro gasto, con la opción que anota primero."""
    ya = GastoVigente(V12.id, Decimal("15000"), HOY, "almuerzo", MOMENTO - timedelta(minutes=5), VINCULO, "comida")
    e = entrada(lectura(g(15000, "15 mil", "comida", "cena")), texto("cena 15 mil"), vigentes=[ya])
    p = pregunta(decidir(e), PREGUNTA_DUPLICADO)
    assert p.texto == "Ya hay almuerzo de $15.000 de hoy en este viaje. ¿Su cena es otro gasto?"
    assert valores(p) == [RESP_OTRO, RESP_MISMO]
    assert anotado(decidir(responder(e, p, RESP_OTRO))) == [("cena", 15000, HOY, "comida")]


def test_otra_categoria_del_mismo_valor_no_es_duplicado():
    """Un desayuno y un parqueadero de $8.000 el mismo día son dos gastos: no se pregunta."""
    ya = GastoVigente(V12.id, Decimal("8000"), HOY, "desayuno", MOMENTO - timedelta(minutes=30), VINCULO, "comida")
    d = decidir(entrada(lectura(g(8000, "8 mil", "parqueadero", "parqueadero")), texto("parqueadero 8 mil"), vigentes=[ya]))
    assert anotado(d) == [("Parqueadero", 8000, HOY, "parqueadero")]


def test_la_salida_futura_no_es_un_boton():
    """El viaje sale dentro de dos días: un botón con esa fecha lo rechazaría Lactis (una
    fecha futura no se anota). Solo quedan la del mensaje y «No lo anote»."""
    salida = HOY + timedelta(days=2)
    v = viaje(salida=salida)
    e = entrada(lectura(g(15000, "15 mil")), texto("almuerzo 15 mil"), candidatos=[v])
    p = pregunta(decidir(e), PREGUNTA_FECHA)
    etiquetas = [o.etiqueta for o in p.opciones]
    assert etiquetas == [textos.boton_con_fecha_del_mensaje(HOY), "No lo anote"]
    assert valores(p) == [RESP_HOY, RESP_NO]
    assert anotado(decidir(responder(e, p, RESP_HOY))) == [("almuerzo", 15000, HOY, "comida")]


def test_uno_de_dos_gastos_era_el_mismo_se_anota_solo_el_otro():
    ya = GastoVigente(V12.id, Decimal("12500"), HOY, "Peaje: peaje", MOMENTO - timedelta(minutes=10), VINCULO)
    lec = lectura(g(12500, "12500", "peaje", "peaje"), g(8000, "8 mil", "parqueadero", "parqueadero"))
    e = entrada(lec, texto("peaje 12500 y parqueadero 8 mil"), vigentes=[ya])
    p = pregunta(decidir(e), PREGUNTA_DUPLICADO)
    assert p.clave == "dup:0"
    d = decidir(responder(e, p, RESP_MISMO))
    assert anotado(d) == [("Parqueadero", 8000, HOY, "parqueadero")]
    assert d.descartados == (0,)
    assert d.total == 8000


# ------------------------------------------------------------------------ A14: reenviado


def test_mensaje_reenviado_pregunta_si_lo_pago_el():
    e = entrada(lectura(g(15000, "15 mil")), texto("almuerzo 15 mil", reenviado=True))
    p = pregunta(decidir(e), PREGUNTA_REENVIADO)
    assert p.texto == textos.pregunta_reenviado().texto
    assert anotado(decidir(responder(e, p, RESP_SI))) == [("almuerzo", 15000, HOY, "comida")]
    no = decidir(responder(e, p, RESP_NO))
    assert isinstance(no, Responder)
    assert (no.resultado, no.motivo) == (RESULTADO_NO_ANOTADO, MOTIVO_REENVIADO_AJENO)


# ------------------------------------------------------------------------- U9: fin de viaje


def test_fin_de_viaje_con_un_viaje_en_curso():
    d = decidir(entrada(lectura(tipo="fin_de_viaje"), texto("ya llegué")))
    assert isinstance(d, FinDeViaje)
    assert d.viaje == V12 and d.motivo == MOTIVO_FIN_DE_VIAJE
    assert d.texto_conductor == textos.fin_de_viaje_conductor(12, CON_ENTREGAS, "Lácteos La Esperanza")


def test_fin_de_viaje_sin_viaje_o_con_dos():
    sin = decidir(entrada(lectura(tipo="fin_de_viaje"), texto("ya llegué"), candidatos=[]))
    assert isinstance(sin, Responder) and sin.texto == textos.fin_de_viaje_sin_viaje()

    v14 = viaje(14, "San Gil", salida=date(2026, 12, 2))
    e = entrada(lectura(tipo="fin_de_viaje"), texto("ya llegué"), candidatos=[V12, v14])
    p = pregunta(decidir(e), PREGUNTA_ELEGIR_VIAJE)
    d = decidir(responder(e, p, v14.id.hex))
    assert isinstance(d, FinDeViaje) and d.viaje == v14


# --------------------------------------------------------------------- A5: n de la pregunta


def test_el_numero_de_la_pregunta_sube_con_cada_una():
    """A5: viaje (n=1) → duplicado (n=2). Un toque viejo lleva el n anterior y no vale."""
    v14 = viaje(14, "San Gil", salida=date(2026, 12, 2))
    ya = GastoVigente(v14.id, Decimal("15000"), HOY, "almuerzo", MOMENTO - timedelta(hours=5))
    e = entrada(lectura(g(15000, "15 mil")), texto("almuerzo 15 mil"), candidatos=[V12, v14], vigentes=[ya])
    p1 = pregunta(decidir(e), PREGUNTA_ELEGIR_VIAJE)
    assert p1.n == 1
    e2 = responder(e, p1, v14.id.hex)
    p2 = pregunta(decidir(e2), PREGUNTA_DUPLICADO)
    assert p2.n == 2
    assert decidir(e2).viaje == v14  # la pregunta lleva el viaje ya escogido
    assert anotado(decidir(responder(e2, p2, RESP_OTRO))) == [("almuerzo", 15000, HOY, "comida")]


def test_decidir_es_pura_misma_entrada_misma_decision():
    e = entrada(lectura(g(15, "15")), texto("almuerzo 15"), n=4)
    assert decidir(e) == decidir(e)
    assert decidir(e).pregunta.n == 5


# --------------------------------------------------------------------- U3: respuestas escritas


def _p(clase, opciones, acepta_cifra=False) -> Pregunta:
    return Pregunta(clase, "¿?", "x", 1, tuple(opciones), acepta_cifra)


SI_NO = [Opcion("Sí, anotar", RESP_SI, "si"), Opcion("No", RESP_NO, "no")]


@pytest.mark.parametrize(
    ("dice", "esperado"),
    [
        ("si", RESP_SI),
        ("Sí", RESP_SI),
        ("ok", RESP_SI),
        ("dale", RESP_SI),
        ("listo!", RESP_SI),
        ("sí señor", RESP_SI),
        ("correcto", RESP_SI),
        ("no", RESP_NO),
        ("nada", RESP_NO),
        ("ninguno", RESP_NO),
        ("si no", None),  # dice las dos cosas: no se adivina
        ("quién sabe", None),
        ("sí pero el almuerzo fue más caro", None),  # más de 4 palabras
        ("", None),
    ],
)
def test_si_y_no_escritos(dice, esperado):
    o = interpretar_respuesta_escrita(_p(PREGUNTA_VALOR_ALTO, SI_NO), dice)
    assert (o.valor if o else None) == esperado


def test_cifra_escrita_solo_en_preguntas_de_valor():
    mil = _p(PREGUNTA_CONFIRMAR_MIL, [Opcion("Sí", RESP_SI, "si"), Opcion("No, era otro valor", RESP_NO, "no")], True)
    assert interpretar_respuesta_escrita(mil, "32000").valor == "32000"
    assert interpretar_respuesta_escrita(mil, "fueron 32 mil").valor == "32000"
    assert interpretar_respuesta_escrita(mil, "32") is None  # justo lo que se aclara
    assert interpretar_respuesta_escrita(mil, "si").valor == RESP_SI
    assert interpretar_respuesta_escrita(_p(PREGUNTA_VALOR_ALTO, SI_NO), "32000") is None

    cual = _p(PREGUNTA_VALOR_CUAL, [Opcion("$45.500", "45500"), Opcion("$50.000", "50000"), Opcion("Ninguno", RESP_NINGUNO, "no")], True)
    o = interpretar_respuesta_escrita(cual, "45.500")
    assert (o.etiqueta, o.valor) == ("$45.500", "45500")
    assert interpretar_respuesta_escrita(cual, "ninguno").valor == RESP_NINGUNO


def test_viaje_por_numero_o_destino():
    opciones = [
        Opcion("#12 a Bogotá", "a" * 32, palabras=("12", "bogota")),
        Opcion("#14 a La Dorada", "b" * 32, palabras=("14", "la dorada")),
        Opcion("Ninguno", RESP_NINGUNO, "no"),
    ]
    p = _p(PREGUNTA_ELEGIR_VIAJE, opciones)
    assert interpretar_respuesta_escrita(p, "12").valor == "a" * 32
    assert interpretar_respuesta_escrita(p, "#14").valor == "b" * 32
    assert interpretar_respuesta_escrita(p, "el de Bogotá").valor == "a" * 32
    assert interpretar_respuesta_escrita(p, "a la dorada").valor == "b" * 32
    assert interpretar_respuesta_escrita(p, "13") is None
    assert interpretar_respuesta_escrita(p, "si") is None  # no hay un «sí» entre los botones
    assert interpretar_respuesta_escrita(p, "ninguno").valor == RESP_NINGUNO


def test_interpretar_acepta_la_pregunta_guardada_en_json():
    p = Pregunta(PREGUNTA_DUPLICADO, "¿?", "dup:0", 3, (Opcion("Sí, es otro gasto", RESP_OTRO, "si", ("otro",)),))
    assert Pregunta.de_dict(p.a_dict()) == p
    assert interpretar_respuesta_escrita(p.a_dict(), "dale").valor == RESP_OTRO


# ------------------------------------------------------------------------------ ayudas


def test_el_concepto_lleva_la_etiqueta_y_el_lugar():
    """A1: todo va a viáticos, así que la categoría leída queda en la etiqueta del
    concepto y aparte en `categoria_leida`."""
    lec = lectura(
        g(25000, "25 mil", "cargue_descargue", "coteros", "Corabastos"),
        g(60000, "60 mil", "hospedaje", "hotel"),
    )
    d = decidir(entrada(lec, texto("coteros 25 mil en Corabastos y hotel 60 mil")))
    assert anotado(d) == [
        ("Cargue y descargue: coteros – Corabastos", 25000, HOY, "cargue_descargue"),
        ("hotel", 60000, HOY, "hospedaje"),
    ]
    assert d.total == 85000


def test_lectura_desde_la_lectura_guardada_en_json():
    guardada = {
        "tipo": "GASTOS",
        "gastos": [
            {
                "valor_cop": 15000,
                "valor_literal": "15 mil",
                "categoria": "Comida",
                "concepto": " almuerzo  corriente ",
                "lugar": None,
                "fecha": "2026-12-02",
            }
        ],
        "forma_pago": "no_dice",
        "falta": "nada",
        "completa_anterior": False,
        "nota": None,
    }
    lec = lectura_desde(guardada)
    assert lec.tipo == "gastos"
    assert lec.gastos[0] == GastoParaDecidir(15000, "15 mil", "comida", "almuerzo corriente", None, AYER)
    d = decidir(entrada(guardada, texto("ayer almuerzo corriente 15 mil")))
    assert anotado(d) == [("almuerzo corriente", 15000, AYER, "comida")]


def test_lectura_desde_la_lectura_del_modelo():
    from app.modules.telegram.lectura import LecturaMensaje

    modelo = LecturaMensaje.model_validate(
        {
            "tipo": "gastos",
            "gastos": [
                {
                    "valor_cop": 12500,
                    "valor_literal": "12.500",
                    "categoria": "peaje",
                    "concepto": "peaje",
                    "lugar": "Pipiral",
                    "fecha": None,
                }
            ],
            "forma_pago": "el_conductor",
            "falta": "nada",
            "completa_anterior": False,
            "nota": None,
        }
    )
    d = decidir(entrada(modelo, texto("peaje 12.500 en Pipiral")))
    assert anotado(d) == [("Peaje – Pipiral", 12500, HOY, "peaje")]


def test_los_topes_salen_de_las_settings(monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "TELEGRAM_TOPE_PREGUNTAR", 500_000)
    monkeypatch.setattr(settings, "TELEGRAM_TOPE_FOTO", 100_000)
    topes = Topes.desde_settings()
    assert topes == Topes(preguntar=500_000, foto=100_000)
    # Con el tope en $500.000, un ACPM de $600.000 escrito ya pregunta.
    lec = lectura(g(600_000, "600 mil", "combustible", "ACPM"))
    pregunta(decidir(entrada(lec, texto("ACPM 600 mil"), topes=topes)), PREGUNTA_VALOR_ALTO)
