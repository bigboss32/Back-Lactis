"""Lo que encontró la revisión del bot y quedó arreglado: cada prueba es una conversación
(o una cuenta) que antes salía mal.

Las reglas que cuidan: ninguna respuesta escrita contesta una pregunta que no era la suya
(U3), una misma foto no se anota dos veces, un botón que el servidor siempre rechaza no se
manda, ningún texto afirma algo falso y nada de plata se pierde en silencio.

Los valores se escriben a mano. Nada sale a internet: Telegram, Claude y la voz son falsos.
"""
from decimal import Decimal

from app.core.fechas import hoy_colombia
from app.modules.telegram import textos
from app.modules.telegram.models import RESULTADO_PREGUNTA
from tests.test_telegram_anotar import (  # noqa: F401 - escenario, bot y lector son fixtures
    escenario,
    gastos_vigentes,
    lee,
    mensajes,
)
from tests.test_telegram_procesador import (  # noqa: F401
    DUENO_TG,
    PEDRO_TG,
    bot,
    lector,
    llega,
    mensaje,
)


def vigentes(db) -> list[tuple[str, Decimal]]:
    return [(g.concepto, g.valor) for g in gastos_vigentes(db)]


def ultima_pregunta_id(bot) -> int:
    """El message_id de lo último que el bot le mandó a Pedro."""
    return 1000 + max(i for i, e in enumerate(bot.enviados, start=1) if e["chat_id"] == PEDRO_TG)


# ========================================= U3: la cifra de OTRO gasto no es respuesta
def test_un_gasto_nuevo_con_cifra_no_contesta_cuanto_fue(escenario, db_session, bot, lector):
    """«almuerzo» → «¿Cuánto fue?»; después «peaje 12500» es el peaje, no el almuerzo.
    Antes quedaba anotado «almuerzo $12.500» y el peaje se perdía."""
    lee(lector, (None, None, "comida", "almuerzo"), falta="valor")
    llega(mensaje(PEDRO_TG, "almuerzo"))
    assert bot.a(PEDRO_TG)[-1] == textos.pregunta_falta_valor("almuerzo")

    lee(lector, (12500, "12500", "peaje", "peaje"))
    llega(mensaje(PEDRO_TG, "peaje 12500"))

    assert vigentes(db_session) == [("Peaje", Decimal("12500"))]
    assert len(lector.llamadas) == 2  # el peaje lo leyó Claude
    # La pregunta del almuerzo sigue abierta: él todavía puede decir cuánto fue.
    assert any(m.resultado == RESULTADO_PREGUNTA for m in mensajes(db_session))


def test_un_gasto_nuevo_no_contesta_almuerzo_32(escenario, db_session, bot, lector):
    """«almuerzo 32» → «¿Almuerzo $32.000?»; «parqueadero 8 mil» es otro gasto."""
    lee(lector, (32, "32", "comida", "almuerzo"))
    llega(mensaje(PEDRO_TG, "almuerzo 32"))
    assert bot.a(PEDRO_TG)[-1] == textos.pregunta_confirmar_mil("almuerzo", 32).texto

    lee(lector, (8000, "8 mil", "parqueadero", "parqueadero"))
    llega(mensaje(PEDRO_TG, "parqueadero 8 mil"))

    assert vigentes(db_session) == [("Parqueadero", Decimal("8000"))]


def test_peaje_12_con_la_pregunta_de_mil_abierta_se_lee_como_gasto(escenario, db_session, bot, lector):
    """«peaje 12» mientras está abierta «¿ACPM $180.000?»: antes recibía «Tóqueme uno de
    los botones…» y el peaje no se leía nunca."""
    lee(lector, (180, "180", "combustible", "ACPM"))
    llega(mensaje(PEDRO_TG, "tanqueo 180"))
    lee(lector, (12, "12", "peaje", "peaje"))
    llega(mensaje(PEDRO_TG, "peaje 12"))

    assert len(lector.llamadas) == 2
    assert bot.a(PEDRO_TG)[-1] == textos.pregunta_confirmar_mil("peaje", 12).texto
    assert textos.toque_un_boton() not in bot.a(PEDRO_TG)


def test_la_cifra_sola_o_con_relleno_si_contesta(escenario, db_session, bot, lector):
    """Lo que sí es respuesta sigue siéndolo: «eran 23 mil» a «¿Almuerzo $32.000?» deja el
    almuerzo en $23.000, sin otra lectura de Claude."""
    lee(lector, (32, "32", "comida", "almuerzo"))
    llega(mensaje(PEDRO_TG, "almuerzo 32"))
    llega(mensaje(PEDRO_TG, "eran 23 mil"))

    assert vigentes(db_session) == [("almuerzo", Decimal("23000"))]
    assert len(lector.llamadas) == 1


def test_la_cifra_con_la_palabra_de_la_pregunta_contesta(escenario, db_session, bot, lector):
    """«almuerzo 23000» a «¿Almuerzo $32.000?»: la palabra es la de la pregunta."""
    lee(lector, (32, "32", "comida", "almuerzo"))
    llega(mensaje(PEDRO_TG, "almuerzo 32"))
    llega(mensaje(PEDRO_TG, "almuerzo 23000"))

    assert vigentes(db_session) == [("almuerzo", Decimal("23000"))]
    assert len(lector.llamadas) == 1


# ============================== U3: un «listo» de acuse no dice «sí» a otra pregunta
def _duplicado_abierto(escenario, db_session, bot, lector):
    """El dueño ya anotó un almuerzo de $15.000 en Lactis; Pedro manda el suyo y el bot
    pregunta si lo anota otra vez. Él no contesta y manda el peaje (queda anotado)."""
    client, h, viaje = escenario["client"], escenario["h"], escenario["viaje"]
    r = client.post(
        f"/api/v1/transporte/viajes/{viaje['id']}/viaticos/gastos",
        json={"fecha": hoy_colombia().isoformat(), "concepto": "almuerzo", "valor": "15000"},
        headers=h,
    )
    assert r.status_code == 201, r.text
    lee(lector, (15000, "15 mil", "comida", "almuerzo"))
    llega(mensaje(PEDRO_TG, "almuerzo 15 mil"))
    pregunta_id = ultima_pregunta_id(bot)
    assert "¿Lo anoto otra vez?" in bot.a(PEDRO_TG)[-1]
    lee(lector, (12500, "12500", "peaje", "peaje"))
    llega(mensaje(PEDRO_TG, "peaje 12500"))
    confirmacion_id = ultima_pregunta_id(bot)
    assert bot.a(PEDRO_TG)[-1].startswith("Anotado: peaje $12.500")
    return pregunta_id, confirmacion_id


def test_listo_como_reply_a_otra_confirmacion_no_anota_el_duplicado(escenario, db_session, bot, lector):
    """Antes «listo» como reply a la confirmación del peaje contestaba «sí» a «¿Lo anoto
    otra vez?» y quedaban dos almuerzos de $15.000."""
    _, confirmacion_id = _duplicado_abierto(escenario, db_session, bot, lector)
    lee(lector, tipo="otro")
    llega(mensaje(PEDRO_TG, "listo", reply_to_message={"message_id": confirmacion_id}))

    assert sorted(v for _, v in vigentes(db_session)) == [Decimal("12500"), Decimal("15000")]


def test_listo_sin_reply_despues_de_otra_confirmacion_no_anota(escenario, db_session, bot, lector):
    """Sin reply, el «listo» llega después de la confirmación del peaje: no se sabe a cuál
    va, así que no contesta la pregunta; se le muestra cuál está abierta."""
    pregunta_id, _ = _duplicado_abierto(escenario, db_session, bot, lector)
    llega(mensaje(PEDRO_TG, "listo"))

    assert sorted(v for _, v in vigentes(db_session)) == [Decimal("12500"), Decimal("15000")]
    assert bot.enviados[-1]["texto"] == textos.toque_un_boton()
    assert bot.enviados[-1]["responder_a"] == pregunta_id


def test_si_como_reply_a_la_pregunta_si_contesta(escenario, db_session, bot, lector):
    """Respondiéndole a la pregunta misma, el «sí» vale aunque después llegaran otras."""
    pregunta_id, _ = _duplicado_abierto(escenario, db_session, bot, lector)
    llega(mensaje(PEDRO_TG, "sí", reply_to_message={"message_id": pregunta_id}))

    assert sorted(v for _, v in vigentes(db_session)) == [
        Decimal("12500"), Decimal("15000"), Decimal("15000")
    ]


# ================================================================ fin de viaje (U9)
def test_el_segundo_ya_termine_no_promete_otro_aviso(escenario, db_session, bot, lector):
    """El aviso al dueño sale una sola vez por viaje. La segunda vez que Pedro dice que
    terminó, no se le dice «Le aviso al dueño…» (no se manda nada): se le dice que ya se
    le avisó, con las mismas cifras."""
    numero = escenario["viaje"]["numero"]
    lee(lector, tipo="fin_de_viaje")
    llega(mensaje(PEDRO_TG, "ya llegué, terminé el viaje"))
    llega(mensaje(PEDRO_TG, "terminé"))
    primero, segundo = bot.a(PEDRO_TG)
    assert primero == (
        f"Listo. Le aviso al dueño para que cierre el viaje #{numero}. Hasta ahora le "
        "entregaron $100.000 y gastó $0; le quedan $100.000 por devolver."
    )
    assert segundo == (
        f"Ya le avisé al dueño que terminó el viaje #{numero}. Hasta ahora le entregaron "
        "$100.000 y gastó $0; le quedan $100.000 por devolver."
    )
    assert len([e for e in bot.enviados if e["chat_id"] == DUENO_TG]) == 1
