"""Deshacer y corregir desde Telegram (diseño §1.7 y §8.6, enmienda A6, U6).

Lo que el dueño pidió y estas pruebas cuidan:
- [Deshacer] se toca dos veces: el primer toque solo pregunta «¿Seguro?», el segundo
  quita; un tercero dice que ya estaba deshecho;
- lo quitado queda en la auditoría como «eliminar» a nombre de quien lo tocó (el
  conductor o el usuario de Lactis), y la confirmación y el aviso del dueño quedan con
  «DESHECHO por …» y sin botones;
- el conductor solo deshace lo suyo mientras la plata no se haya movido con esas cifras
  (≤48 h, viaje en curso, nadie lo editó en Lactis, sin entregas después); el dueño con
  permiso de eliminar sí puede; nadie más;
- /deshacer muestra las últimas 3 anotaciones con un botón cada una; responder a la
  confirmación con otro valor pregunta «¿Cambio X por Y?» antes de cambiarlo.

Los valores se escriben a mano. Nada sale a internet: Telegram es falso.
"""
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.core.fechas import hoy_colombia
from app.modules.auditoria.models import Auditoria
from app.modules.telegram import avisos, textos
from app.modules.telegram.models import RESULTADO_ANOTADO, RESULTADO_DESHECHO, TelegramMensaje
from app.modules.transporte.models import VehiculoGasto, Viaje, ViajeViatico
from tests.test_telegram_anotar import (  # noqa: F401 - escenario, bot y lector son fixtures
    bot,
    escenario,
    gastos_vigentes,
    lector,
    lee,
    mensajes,
)
from tests.test_telegram_procesador import (
    DUENO_TG,
    EXTRANO_TG,
    PEDRO_TG,
    llega,
    mensaje,
    toque,
    vincular_dueno,
)

API = "/api/v1/transporte"


def anota(bot, lector, texto, valor, concepto="almuerzo", categoria="comida"):
    lee(lector, (valor, str(valor), categoria, concepto))
    llega(mensaje(PEDRO_TG, texto))


def toca(user_id, data, entrada, message_id):
    """Un toque sobre un mensaje enviado, con los botones que tenía (Telegram los manda
    en el callback)."""
    datos = toque(user_id, data, texto=entrada["texto"], message_id=message_id)
    datos["callback_query"]["message"]["reply_markup"] = {"inline_keyboard": entrada["botones"]}
    return datos


def enviado(bot, message_id):
    return bot.enviados[message_id - 1001]


# ================================================================ dos toques
def test_deshacer_en_dos_toques_quita_el_gasto_y_marca_los_mensajes(escenario, db_session, bot, lector):
    vinculo = escenario["vinculo"]
    anota(bot, lector, "almuerzo 15 mil", 15000)
    (m,) = mensajes(db_session)
    (gasto,) = gastos_vigentes(db_session)
    conf, aviso = enviado(bot, 1001), enviado(bot, 1002)
    assert aviso["chat_id"] == DUENO_TG

    # Primer toque: solo cambia ESE botón; [Ver en Lactis] se queda
    llega(toca(PEDRO_TG, f"dz:{m.id.hex}", conf, 1001))
    assert bot.ediciones[-1] == {
        "chat_id": PEDRO_TG, "message_id": 1001,
        "botones": [[{"text": textos.BOTON_DESHACER_SEGURO, "callback_data": f"dz2:{m.id.hex}"},
                     conf["botones"][0][1]]],
    }
    assert len(gastos_vigentes(db_session)) == 1

    # Segundo toque: lo quita
    llega(toca(PEDRO_TG, f"dz2:{m.id.hex}", conf, 1001))
    # Al conductor: si era otro valor, que lo mande bien (si no, el gasto se pierde).
    assert bot.callbacks[-1]["texto"] == textos.deshacer_listo_conductor()
    assert gastos_vigentes(db_session) == []
    db_session.expire_all()
    m = db_session.get(TelegramMensaje, m.id)
    assert (m.resultado, m.deshecho_por) == (RESULTADO_DESHECHO, "Pedro Pérez")
    eliminar = db_session.scalars(
        select(Auditoria).where(Auditoria.entidad_id == gasto.id, Auditoria.accion == "eliminar")
    ).one()
    assert eliminar.usuario_id == vinculo.id
    # Las dos quedan con «DESHECHO por Pedro Pérez …» (la confirmación y el aviso)
    editadas = {e["message_id"]: e["texto"] for e in bot.ediciones if "texto" in e}
    for message_id, original in ((1001, conf["texto"]), (1002, aviso["texto"])):
        assert editadas[message_id] == textos.marca_deshecho(original, "Pedro Pérez", m.deshecho_en)
    assert all(e["botones"] is None for e in m.avisos)

    # Tercer toque: ya estaba
    llega(toca(PEDRO_TG, f"dz2:{m.id.hex}", conf, 1001))
    assert bot.callbacks[-1]["texto"] == textos.ya_estaba_deshecho()
    assert len(db_session.scalars(select(Auditoria).where(Auditoria.accion == "eliminar")).all()) == 1


def test_el_dueno_deshace_y_queda_a_su_nombre(escenario, db_session, bot, lector, base_datos):
    anota(bot, lector, "almuerzo 15 mil", 15000)
    (m,) = mensajes(db_session)
    (gasto,) = gastos_vigentes(db_session)
    aviso = enviado(bot, 1002)
    llega(toca(DUENO_TG, f"dz:{m.id.hex}", aviso, 1002))
    llega(toca(DUENO_TG, f"dz2:{m.id.hex}", aviso, 1002))
    assert gastos_vigentes(db_session) == []
    db_session.expire_all()
    assert db_session.get(TelegramMensaje, m.id).deshecho_por == "Admin.A Prueba"
    eliminar = db_session.scalars(
        select(Auditoria).where(Auditoria.entidad_id == gasto.id, Auditoria.accion == "eliminar")
    ).one()
    assert eliminar.usuario_id == base_datos["admin_a"].id


# ==================================================================== A6
def _pasaron_49_horas(db, escenario, h, client):
    for g in db.scalars(select(VehiculoGasto)).all():
        g.created_at = datetime.now(timezone.utc) - timedelta(hours=49)
    db.commit()


def _viaje_finalizado(db, escenario, h, client):
    for v in db.scalars(select(Viaje)).all():
        v.estado = "finalizado"
    db.commit()


def _editado_en_lactis(db, escenario, h, client):
    (g,) = gastos_vigentes(db)
    r = client.put(f"{API}/viajes/{escenario['viaje']['id']}/viaticos/gastos/{g.id}",
                   json={"concepto": "Almuerzo en Puerto Boyacá"}, headers=h)
    assert r.status_code == 200, r.text


def _entrega_despues(db, escenario, h, client):
    r = client.post(f"{API}/viajes/{escenario['viaje']['id']}/viaticos/entregas",
                    json={"fecha": hoy_colombia().isoformat(), "valor": "50000"}, headers=h)
    assert r.status_code == 201, r.text
    # SQLite guarda la hora al segundo: la prueba corre en el mismo segundo de la
    # anotación, y «después» tiene que quedar después de verdad.
    entrega = db.get(ViajeViatico, uuid.UUID(r.json()["id"]))
    entrega.created_at = datetime.now(timezone.utc) + timedelta(seconds=2)
    db.commit()


@pytest.mark.parametrize(
    "cambio", [_pasaron_49_horas, _viaje_finalizado, _editado_en_lactis, _entrega_despues]
)
def test_el_conductor_no_deshace_si_la_plata_ya_se_movio(escenario, db_session, bot, lector, cambio):
    anota(bot, lector, "almuerzo 15 mil", 15000)
    (m,) = mensajes(db_session)
    conf = enviado(bot, 1001)
    cambio(db_session, escenario, escenario["h"], escenario["client"])

    llega(toca(PEDRO_TG, f"dz:{m.id.hex}", conf, 1001))
    assert bot.callbacks[-1] == {"id": bot.callbacks[-1]["id"],
                                 "texto": textos.conductor_no_puede_deshacer(), "alerta": True}
    llega(toca(PEDRO_TG, f"dz2:{m.id.hex}", conf, 1001))  # ni con el segundo toque directo
    assert bot.callbacks[-1]["texto"] == textos.conductor_no_puede_deshacer()
    assert len(gastos_vigentes(db_session)) == 1


def test_el_dueno_si_deshace_aunque_hubo_una_entrega_despues(escenario, db_session, bot, lector):
    anota(bot, lector, "almuerzo 15 mil", 15000)
    (m,) = mensajes(db_session)
    _entrega_despues(db_session, escenario, escenario["h"], escenario["client"])
    llega(toca(DUENO_TG, f"dz2:{m.id.hex}", enviado(bot, 1002), 1002))
    assert gastos_vigentes(db_session) == []


def test_nadie_mas_puede_deshacer(escenario, db_session, bot, lector, base_datos):
    from tests.test_telegram_vinculos import usuario_con_rol

    anota(bot, lector, "almuerzo 15 mil", 15000)
    (m,) = mensajes(db_session)
    consulta = usuario_con_rol(db_session, base_datos["empresa_a"], "Consulta", "solo.mira")
    vincular_dueno(db_session, base_datos["empresa_a"], consulta, telegram_user_id=7005)
    for quien in (EXTRANO_TG, 7005):
        llega(toque(quien, f"dz2:{m.id.hex}"))
        assert bot.callbacks[-1] == {"id": bot.callbacks[-1]["id"], "texto": textos.no_puede_deshacer(),
                                     "alerta": True}
    assert len(gastos_vigentes(db_session)) == 1


def test_si_el_servicio_no_deja_quitarlo_se_dice_y_no_cambia_nada(escenario, db_session, bot, lector):
    anota(bot, lector, "almuerzo 15 mil", 15000)
    (m,) = mensajes(db_session)
    for v in db_session.scalars(select(Viaje)).all():
        v.estado = "anulado"
    db_session.commit()
    llega(toca(DUENO_TG, f"dz2:{m.id.hex}", enviado(bot, 1002), 1002))
    respuesta = bot.callbacks[-1]
    assert respuesta["alerta"] is True and respuesta["texto"].startswith("No se pudo deshacer: ")
    assert len(gastos_vigentes(db_session)) == 1
    db_session.expire_all()
    assert db_session.get(TelegramMensaje, m.id).resultado == RESULTADO_ANOTADO


# ==================================================================== U6
def test_deshacer_lista_las_ultimas_tres_y_quita_la_que_toque(escenario, db_session, bot, lector):
    llega(mensaje(PEDRO_TG, "/deshacer"))
    assert bot.a(PEDRO_TG) == [textos.sin_anotaciones_para_quitar()]

    anota(bot, lector, "almuerzo 15 mil", 15000)
    anota(bot, lector, "peaje 12500", 12500, "peaje", "peaje")
    anota(bot, lector, "parqueadero 8 mil", 8000, "parqueadero", "parqueadero")
    anota(bot, lector, "lavada 20 mil", 20000, "lavada", "lavada")
    gastos = {g.valor: g for g in gastos_vigentes(db_session)}
    por_valor = {}
    for m in mensajes(db_session):
        if m.resultado == RESULTADO_ANOTADO:
            (g,) = [x for x in gastos.values() if x.telegram_mensaje_id == m.id]
            por_valor[int(g.valor)] = (m, g)

    llega(mensaje(PEDRO_TG, "/deshacer"))
    lista = bot.enviados[-1]
    assert lista["texto"] == textos.elegir_cual_quitar()
    esperados = [20000, 8000, 12500]  # las últimas 3, la más nueva primero
    assert [f[0]["callback_data"] for f in lista["botones"]] == [
        f"dz:{por_valor[v][0].id.hex}" for v in esperados
    ]
    assert lista["botones"][0][0]["text"] == textos.boton_anotacion(
        por_valor[20000][1].concepto, 20000, hoy_colombia(), hoy_colombia()
    )
    lista_id = 1000 + len(bot.enviados)

    llega(toca(PEDRO_TG, f"dz:{por_valor[8000][0].id.hex}", lista, lista_id))
    assert bot.ediciones[-1]["botones"][1] == [
        {"text": textos.BOTON_DESHACER_SEGURO, "callback_data": f"dz2:{por_valor[8000][0].id.hex}"}
    ]
    # Telegram manda con el segundo toque los botones como quedaron después del primero
    seguro = {**lista, "botones": bot.ediciones[-1]["botones"]}
    llega(toca(PEDRO_TG, f"dz2:{por_valor[8000][0].id.hex}", seguro, lista_id))
    assert sorted(int(g.valor) for g in gastos_vigentes(db_session)) == [12500, 15000, 20000]
    # La fila tocada sale de la lista; las demás se quedan
    assert bot.ediciones[-1] == {"chat_id": PEDRO_TG, "message_id": lista_id,
                                 "botones": [lista["botones"][0], lista["botones"][2]]}


def test_responder_con_otro_valor_pregunta_y_cambia(escenario, db_session, bot, lector):
    anota(bot, lector, "almuerzo 23 mil", 23000)
    (gasto,) = gastos_vigentes(db_session)
    conf, aviso = enviado(bot, 1001), enviado(bot, 1002)

    llega(mensaje(PEDRO_TG, "eran 32 mil", reply_to_message={"message_id": 1001}))
    assert len(lector.llamadas) == 1  # sin otra lectura
    pregunta = bot.enviados[-1]
    assert pregunta["texto"] == textos.pregunta_cambiar_valor("almuerzo", 23000, 32000)
    assert [b["text"] for b in pregunta["botones"][0]] == [textos.BOTON_SI_CAMBIAR, textos.BOTON_NO]
    assert gastos_vigentes(db_session)[0].valor == Decimal("23000")

    llega(toque(PEDRO_TG, pregunta["botones"][0][0]["callback_data"], message_id=1000 + len(bot.enviados)))
    (gasto,) = gastos_vigentes(db_session)
    assert gasto.valor == Decimal("32000") and gasto.updated_by == escenario["vinculo"].id
    assert bot.a(PEDRO_TG)[-1] == (
        f"{textos.cambio_hecho('almuerzo', 32000)}\n"
        f"{textos.linea_saldo(textos.Saldo(entregado=100000, gastado=32000, por_devolver=68000), 'Quesera A')}"
    )
    editadas = {e["message_id"]: e["texto"] for e in bot.ediciones if "texto" in e}
    for message_id, original in ((1001, conf["texto"]), (1002, aviso["texto"])):
        assert editadas[message_id] == textos.marca_cambiado(original, "almuerzo", Decimal("23000"), 32000,
                                                             "Pedro Pérez")
    # Sigue anotado y el conductor lo puede deshacer (el cambio lo hizo él)
    (m,) = [x for x in mensajes(db_session) if x.resultado == RESULTADO_ANOTADO]
    llega(toca(PEDRO_TG, f"dz2:{m.id.hex}", conf, 1001))
    assert gastos_vigentes(db_session) == []


def test_responder_que_no_deja_el_valor_como_estaba(escenario, db_session, bot, lector):
    anota(bot, lector, "almuerzo 23 mil", 23000)
    llega(mensaje(PEDRO_TG, "eran 32 mil", reply_to_message={"message_id": 1001}))
    pregunta = bot.enviados[-1]
    llega(toque(PEDRO_TG, pregunta["botones"][0][1]["callback_data"]))
    assert gastos_vigentes(db_session)[0].valor == Decimal("23000")
    assert bot.a(PEDRO_TG)[-1] == textos.cambio_cancelado()


def test_cambiar_el_valor_tiene_las_mismas_reglas_del_deshacer(escenario, db_session, bot, lector):
    anota(bot, lector, "almuerzo 23 mil", 23000)
    _entrega_despues(db_session, escenario, escenario["h"], escenario["client"])
    llega(mensaje(PEDRO_TG, "eran 32 mil", reply_to_message={"message_id": 1001}))
    assert bot.a(PEDRO_TG)[-1] == textos.conductor_no_puede_cambiar()
    assert gastos_vigentes(db_session)[0].valor == Decimal("23000")
