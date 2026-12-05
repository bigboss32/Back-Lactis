"""Segunda ronda de arreglos del bot: lo que la revisión encontró después de la primera.

- Una pregunta de duplicado que se vence ya no se da por «era el mismo» si el mensaje
  traía otro gasto o si el bot no estaba seguro de que fuera el mismo (U7: nada se
  pierde en silencio).
- La bandeja de salida deja de reintentar a las 24 h aunque cada intento fallido mueva
  `updated_at`.
- /deshacer no dice «No tengo gastos suyos anotados» cuando sí los hay pero ya no los
  puede quitar.
- Un «ok» o «listo» (o un reply a otro mensaje) no se toma como respuesta a «¿Los anoto
  ahí?», y lo que se le contesta va como reply a esa pregunta.

Los valores se escriben a mano. Nada sale a internet: Telegram y Claude son falsos.
"""
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from app.modules.notificaciones.models import Notificacion
from app.modules.telegram import avisos, barrido, textos
from app.modules.telegram.cliente import TelegramError
from app.modules.telegram.models import (
    MOTIVO_ERA_EL_MISMO,
    MOTIVO_PREGUNTA_VENCIDA,
    RESULTADO_ANOTADO,
    RESULTADO_NO_ANOTADO,
    RESULTADO_PREGUNTA,
    TelegramMensaje,
)
from tests.conftest import TestingSessionLocal, auth_headers
from tests.test_telegram_anotar import (  # noqa: F401 - escenario es fixture
    al_dueno,
    escenario,
    gastos_vigentes,
    lee,
    mensajes,
)
from tests.test_telegram_barrido import atrasar, correr, sin_viaje, viaje_de_pedro  # noqa: F401
from tests.test_telegram_deshacer import anota
from tests.test_telegram_procesador import (  # noqa: F401 - bot y lector son fixtures
    PEDRO_TG,
    bot,
    lector,
    llega,
    mensaje,
    viaje_con_viaticos,
    vincular_conductor,
    vincular_dueno,
)


def recargar(db, mensaje_id) -> TelegramMensaje:
    db.expire_all()
    return db.get(TelegramMensaje, mensaje_id)


def valores(db) -> list[int]:
    return sorted(int(g.valor) for g in gastos_vigentes(db))


# ============================== 1. la pregunta de duplicado que se vence (U7)
def _vence(db_session, mensaje_id):
    atrasar(db_session, mensaje_id, updated_at=25)
    correr(barrido.tarea_preguntas_vencidas)
    return recargar(db_session, mensaje_id)


def test_duplicado_dudoso_con_otro_gasto_que_se_vence_avisa_al_dueno(escenario, db_session, bot, lector):
    """«peaje 12500» quedó anotado. Luego «peaje de vuelta 12500 y almuerzo 20 mil»: el bot
    pregunta «¿Su peaje de vuelta es otro gasto?» y nadie contesta. Antes se daba por «era
    el mismo», sin aviso: se perdían el peaje de vuelta y el almuerzo. Ahora vence como
    cualquier pregunta: el dueño se entera (Telegram y campanita) con el mensaje entero,
    almuerzo incluido, y al conductor no se le dice «No lo anoté otra vez»."""
    lee(lector, (12500, "12500", "peaje", "peaje"))
    llega(mensaje(PEDRO_TG, "peaje 12500"))
    lee(lector, (12500, "12500", "peaje", "peaje de vuelta"), (20000, "20 mil", "comida", "almuerzo"))
    llega(mensaje(PEDRO_TG, "peaje de vuelta 12500 y almuerzo 20 mil"))
    _, segundo = mensajes(db_session)
    assert (segundo.resultado, segundo.pregunta["clase"]) == (RESULTADO_PREGUNTA, "duplicado")
    texto_pregunta, pregunta_id = segundo.pregunta["texto"], segundo.respuesta_message_id
    avisos_antes = len(al_dueno(bot))

    s = _vence(db_session, segundo.id)

    assert (s.resultado, s.motivo) == (RESULTADO_NO_ANOTADO, MOTIVO_PREGUNTA_VENCIDA)
    esperado = textos.aviso_dueno_pregunta_vencida("Pedro Pérez", "peaje de vuelta 12500 y almuerzo 20 mil")
    assert [a["texto"] for a in al_dueno(bot)[avisos_antes:]] == [esperado]
    assert "almuerzo 20 mil" in esperado
    assert len(db_session.scalars(select(Notificacion)).all()) >= 1
    assert {"chat_id": PEDRO_TG, "message_id": pregunta_id,
            "texto": textos.marca_vencida(texto_pregunta)} in bot.ediciones
    assert valores(db_session) == [12500]  # nada se anotó por su cuenta


def test_duplicado_reciente_con_otro_gasto_en_el_mensaje_tambien_avisa(escenario, db_session, bot, lector):
    """«Eso ya lo anoté hace un momento… ¿Me lo mandó dos veces?» pero el mensaje traía
    también un peaje que no estaba en duda: si se vence no se puede dar todo por «era el
    mismo», porque el peaje se perdería sin que nadie se entere."""
    lee(lector, (15000, "15 mil", "comida", "almuerzo"))
    llega(mensaje(PEDRO_TG, "almuerzo 15 mil"))
    lee(lector, (15000, "15 mil", "comida", "almuerzo"), (12500, "12500", "peaje", "peaje"))
    llega(mensaje(PEDRO_TG, "almuerzo 15 mil y peaje 12500"))
    _, segundo = mensajes(db_session)
    assert segundo.pregunta["texto"].startswith("Eso ya lo anoté")
    avisos_antes = len(al_dueno(bot))

    s = _vence(db_session, segundo.id)

    assert (s.resultado, s.motivo) == (RESULTADO_NO_ANOTADO, MOTIVO_PREGUNTA_VENCIDA)
    assert [a["texto"] for a in al_dueno(bot)[avisos_antes:]] == [
        textos.aviso_dueno_pregunta_vencida("Pedro Pérez", "almuerzo 15 mil y peaje 12500")
    ]
    assert valores(db_session) == [15000]


def test_lo_anoto_otra_vez_sin_contestar_vence_con_aviso(client, base_datos, db_session, bot, lector):
    """«Ya hay almuerzo de $15.000 de hoy en este viaje. ¿Lo anoto otra vez?»: el que estaba
    lo anotaron en Lactis, no lo mandó él hace un momento. No se sabe si es el mismo: si
    se vence, el dueño se entera."""
    vincular_conductor(db_session, base_datos["empresa_a"])
    vincular_dueno(db_session, base_datos["empresa_a"], base_datos["admin_a"])
    h = auth_headers(client, "admin.a")
    viaje_con_viaticos(client, h, "100000", [("almuerzo", "15000")])
    lee(lector, (15000, "15 mil", "comida", "almuerzo"))
    llega(mensaje(PEDRO_TG, "almuerzo 15 mil"))
    (m,) = mensajes(db_session)
    assert m.pregunta["texto"].endswith("¿Lo anoto otra vez?")
    avisos_antes = len(al_dueno(bot))

    s = _vence(db_session, m.id)

    assert (s.resultado, s.motivo) == (RESULTADO_NO_ANOTADO, MOTIVO_PREGUNTA_VENCIDA)
    assert len(al_dueno(bot)) == avisos_antes + 1


def test_me_lo_mando_dos_veces_solo_sigue_sin_alarma(escenario, db_session, bot, lector):
    """El caso que sí es obvio no cambia: el mismo «almuerzo 15 mil» dos veces seguidas,
    sin nada más, vence como «era el mismo» y sin alarma."""
    lee(lector, (15000, "15 mil", "comida", "almuerzo"))
    llega(mensaje(PEDRO_TG, "almuerzo 15 mil"))
    llega(mensaje(PEDRO_TG, "almuerzo 15 mil"))
    _, segundo = mensajes(db_session)
    avisos_antes = len(al_dueno(bot))

    s = _vence(db_session, segundo.id)

    assert (s.resultado, s.motivo) == (RESULTADO_NO_ANOTADO, MOTIVO_ERA_EL_MISMO)
    assert len(al_dueno(bot)) == avisos_antes


# ================================== 2. la bandeja no se reintenta más de 24 h
def _con_bandeja(escenario, db_session, texto="Anotado: almuerzo $15.000", horas=None, sin_hora=False):
    m = TelegramMensaje(
        empresa_id=escenario["vinculo"].empresa_id, vinculo_id=escenario["vinculo"].id, bot_id=1,
        update_id=99, chat_id=PEDRO_TG, telegram_message_id=5, fecha_mensaje=datetime.now(timezone.utc),
        clase="texto", resultado=RESULTADO_ANOTADO,
    )
    db_session.add(m)
    db_session.flush()
    e = avisos.entrada(avisos.ROL_CONDUCTOR, PEDRO_TG, texto)
    if horas is not None:
        e["creada"] = (datetime.now(timezone.utc) - timedelta(hours=horas)).isoformat()
    if sin_hora:
        e.pop("creada", None)
    avisos.agregar(m, [e])
    db_session.commit()
    return m


def _barrer():
    with TestingSessionLocal() as s:
        avisos.tarea_avisos_pendientes(s, datetime.now(timezone.utc))


def test_lo_que_lleva_mas_de_24h_sin_salir_ya_no_se_manda(escenario, db_session, bot):
    """El «Anotado» se guardó hace 25 h y Telegram fallaba (un 401 por el token, que se
    reintenta). Cada intento fallido movía `updated_at`, así que el tope de 24 h nunca
    cortaba: días después salía de golpe. Ahora la edad es la de la entrada."""
    m = _con_bandeja(escenario, db_session, horas=25)
    atrasar(db_session, m.id, created_at=25, updated_at=0.1)  # el último intento fue hace 6 min

    _barrer()

    assert bot.a(PEDRO_TG) == []
    m = recargar(db_session, m.id)
    assert [e["error"] for e in m.avisos] == [barrido.ERROR_VENCIDO]
    assert m.avisos_pendientes is False


def test_sin_hora_en_la_entrada_cuenta_la_del_mensaje(escenario, db_session, bot):
    m = _con_bandeja(escenario, db_session, sin_hora=True)
    atrasar(db_session, m.id, created_at=25, updated_at=0.1)

    _barrer()

    assert bot.a(PEDRO_TG) == []
    assert [e["error"] for e in recargar(db_session, m.id).avisos] == [barrido.ERROR_VENCIDO]


def test_lo_de_hace_23h_aun_se_reintenta_y_luego_vence(escenario, db_session, bot, monkeypatch):
    """Dentro de las 24 h se sigue intentando aunque falle; pasadas, se deja."""
    m = _con_bandeja(escenario, db_session, horas=23)
    atrasar(db_session, m.id, created_at=23, updated_at=0.1)
    bot.falla_enviar = TelegramError("sendMessage", 401, "Unauthorized")

    _barrer()

    m = recargar(db_session, m.id)
    assert m.avisos_pendientes is True and m.avisos[0]["error"] is None
    # Pasan dos horas más (la entrada ya tiene 25 h); el último intento fue hace 6 min.
    lista = [dict(e) for e in m.avisos]
    lista[0]["creada"] = (datetime.now(timezone.utc) - timedelta(hours=25)).isoformat()
    m.avisos = lista
    db_session.commit()
    atrasar(db_session, m.id, updated_at=0.1)
    bot.falla_enviar = None

    _barrer()

    assert bot.a(PEDRO_TG) == []
    m = recargar(db_session, m.id)
    assert [e["error"] for e in m.avisos] == [barrido.ERROR_VENCIDO]
    assert m.avisos_pendientes is False


def test_lo_de_hace_23h_sale(escenario, db_session, bot):
    m = _con_bandeja(escenario, db_session, horas=23)
    atrasar(db_session, m.id, created_at=23, updated_at=0.1)

    _barrer()

    assert bot.a(PEDRO_TG) == ["Anotado: almuerzo $15.000"]


# ============================ 3. /deshacer cuando hay gastos que ya no puede quitar
def test_deshacer_sin_anotaciones_y_con_anotaciones_que_no_puede_quitar(escenario, db_session, bot, lector):
    llega(mensaje(PEDRO_TG, "/deshacer"))
    assert bot.enviados[-1]["texto"] == textos.sin_anotaciones_para_quitar()

    anota(bot, lector, "almuerzo 15 mil", 15000)
    from app.modules.transporte.models import VehiculoGasto

    for g in db_session.scalars(select(VehiculoGasto)).all():
        g.created_at = datetime.now(timezone.utc) - timedelta(hours=49)  # A6: más de 48 h
    db_session.commit()
    llega(mensaje(PEDRO_TG, "/deshacer"))
    assert bot.enviados[-1]["texto"] == textos.conductor_no_puede_deshacer()
    assert bot.enviados[-1]["botones"] is None


# ================================= 4. «ok» / «listo» y «¿Los anoto ahí?» (U7)
def _guardados_y_peaje(sin_viaje, bot, lector):  # noqa: F811
    viaje_de_pedro(sin_viaje["client"], sin_viaje["h"])
    correr(barrido.tarea_gastos_sin_anotar)
    pregunta_id = 1000 + len(bot.enviados)
    assert bot.enviados[-1]["texto"].startswith("Ya está creado el viaje")
    lee(lector, (12500, "12500", "peaje", "peaje"))
    llega(mensaje(PEDRO_TG, "peaje 12500"))
    confirmacion_id = 1000 + len(bot.enviados)
    assert "peaje $12.500" in bot.enviados[-1]["texto"]
    return pregunta_id, confirmacion_id


def test_listo_como_reply_a_la_confirmacion_no_es_respuesta_a_los_guardados(
    sin_viaje, db_session, bot, lector  # noqa: F811
):
    """Antes: «Tóqueme uno de los botones de este mensaje para seguir.» como reply al
    «listo» del conductor, que no tiene botones."""
    _, confirmacion_id = _guardados_y_peaje(sin_viaje, bot, lector)
    lee(lector, tipo="otro")
    llega(mensaje(PEDRO_TG, "listo", reply_to_message={"message_id": confirmacion_id}))
    assert textos.toque_un_boton() not in bot.a(PEDRO_TG)
    llega(mensaje(PEDRO_TG, "ok"))
    assert textos.toque_un_boton() not in bot.a(PEDRO_TG)
    llega(mensaje(PEDRO_TG, "sí", reply_to_message={"message_id": confirmacion_id}))
    assert textos.toque_un_boton() not in bot.a(PEDRO_TG)
    assert valores(db_session) == [12500]


def test_si_o_no_escrito_contesta_como_reply_a_la_pregunta_de_los_guardados(
    sin_viaje, db_session, bot, lector  # noqa: F811
):
    pregunta_id, _ = _guardados_y_peaje(sin_viaje, bot, lector)
    n = len(lector.llamadas)
    llega(mensaje(PEDRO_TG, "sí"))
    assert bot.enviados[-1]["texto"] == textos.toque_un_boton()
    assert bot.enviados[-1]["responder_a"] == pregunta_id
    llega(mensaje(PEDRO_TG, "no", reply_to_message={"message_id": pregunta_id}))
    assert bot.enviados[-1]["texto"] == textos.toque_un_boton()
    assert bot.enviados[-1]["responder_a"] == pregunta_id
    assert len(lector.llamadas) == n
    assert valores(db_session) == [12500]
