"""El barrido del bot: lo que pasa SIN que llegue un mensaje nuevo.

Lo que el dueño pidió y estas pruebas cuidan (enmiendas A8, A11, U4, U7, U9 y A16):
- nada se pierde en silencio: una pregunta que el conductor nunca contestó vence, queda
  «no anotado» y el dueño se entera con sonido y en la campanita (U7);
- el gasto que llegó sin viaje queda guardado y, si el dueño crea el viaje en la semana,
  el conductor recibe UNA pregunta «¿Los anoto ahí?»; con «Sí» se anotan con las mismas
  reglas y la cifra de la pregunta es exactamente lo que se anota (U7);
- cuando el dueño cierra el viaje en Lactis, el conductor recibe sus cuentas con las
  cifras de la pantalla de viáticos, una sola vez (U9);
- el dueño que pidió el resumen recibe uno a las 8 p. m. hora de Colombia (U4);
- en la bitácora de auditoría, lo que hizo un conductor por Telegram sale con su nombre:
  «Pedro Pérez (Telegram)» (A16).

Los valores se escriben a mano. Nada sale a internet: Telegram y Claude son falsos.
"""
import uuid
from datetime import datetime, time, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.core.fechas import hoy_colombia
from app.core.storage import HORA_COLOMBIA
from app.modules.notificaciones.models import Notificacion
from app.modules.telegram import anotador, barrido, procesador, textos
from app.modules.telegram.cliente import TelegramError
from app.modules.telegram.models import (
    AVISO_VIAJE_FINALIZADO,
    AVISO_VIAJE_GASTOS_SIN_ANOTAR,
    AVISOS_RESUMEN,
    BAJA_SIN_CONFIRMAR,
    MOTIVO_PREGUNTA_VENCIDA,
    MOTIVO_SIN_VIAJE,
    PREGUNTA_CAMBIAR_VALOR,
    PREGUNTA_FALTA_DATO,
    RESULTADO_ANOTADO,
    RESULTADO_NO_ANOTADO,
    RESULTADO_PREGUNTA,
    RESULTADO_REENVIADO,
    VINCULO_PENDIENTE,
    TelegramAvisoViaje,
    TelegramMensaje,
    TelegramUpdate,
    TelegramVinculo,
)
from tests.conftest import auth_headers
from tests.test_telegram_anotar import (  # noqa: F401 - escenario es fixture
    al_dueno,
    escenario,
    gastos_vigentes,
    lee,
    mensajes,
    saldo,
)
from tests.test_telegram_procesador import (  # noqa: F401 - bot y lector son fixtures
    BOT_ID,
    DUENO_TG,
    EXTRANO_TG,
    PEDRO_TG,
    bot,
    lector,
    llega,
    mensaje,
    toque,
    vincular_conductor,
    vincular_dueno,
)
from tests.test_transporte import crear_vehiculo, crear_viaje

API = "/api/v1/transporte"


# ================================================================== ayudas
def ahora() -> datetime:
    return datetime.now(timezone.utc)


def correr(tarea, momento=None):
    """Una tarea del barrido con su propia sesión, como la corre `_correr_tareas`."""
    with procesador.abrir_sesion() as s:
        tarea(s, momento or ahora())
        s.commit()


def a_las(hora: int, minuto: int = 0) -> datetime:
    """Hoy a esa hora en Colombia."""
    return datetime.combine(hoy_colombia(), time(hora, minuto), tzinfo=HORA_COLOMBIA)


def atrasar(db, mensaje_id, **campos):
    """Mueve la hora de un mensaje hacia atrás (en SQLite la escribe el servidor)."""
    db.expire_all()
    m = db.get(TelegramMensaje, mensaje_id)
    for campo, horas in campos.items():
        setattr(m, campo, ahora() - timedelta(hours=horas))
    db.commit()


def viaje_de_pedro(client, h, placa="PED001", destino="Bogotá"):
    hoy = hoy_colombia().isoformat()
    return crear_viaje(
        client, h, crear_vehiculo(client, h, placa=placa)["id"], conductor_nombre="Pedro Pérez",
        fecha_salida=hoy, origen="San José", destino=destino,
    )


def recargar(db, modelo, llave):
    db.expire_all()
    return db.get(modelo, llave)


# ============================================================ el enganche
def test_las_tareas_quedan_enganchadas_en_el_barrido():
    nombres = [t.__name__ for t in procesador.tareas_barrido]
    # A8 y A11 ya estaban (procesador y avisos); U7, U9 y U4 vienen de barrido.py
    for nombre in (
        "_tarea_bajas_sin_confirmar", "_tarea_limpiar_updates", "_tarea_avisos_pendientes",
        "tarea_preguntas_vencidas", "tarea_gastos_sin_anotar", "tarea_viajes_cerrados",
        "tarea_resumen_diario",
    ):
        assert nombres.count(nombre) == 1, nombre
    assert [t.__name__ for t in barrido.TAREAS] == nombres[-4:]


def test_a8_el_dueno_que_no_confirmo_se_da_de_baja_en_el_barrido(base_datos, db_session, bot):
    pendiente = vincular_dueno(
        db_session, base_datos["empresa_a"], base_datos["admin_a"], estado=VINCULO_PENDIENTE
    )
    pendiente.vinculado_en = ahora() - timedelta(minutes=31)
    db_session.commit()

    procesador.barrer_pendientes()

    v = recargar(db_session, TelegramVinculo, pendiente.id)
    assert v.deleted_at is not None and v.motivo_baja == BAJA_SIN_CONFIRMAR


def test_a11_el_payload_se_borra_a_los_30_dias_y_los_errores_se_quedan(base_datos, db_session, bot):
    viejo = mensaje(EXTRANO_TG, "hola")
    llega(viejo)
    f = recargar(db_session, TelegramUpdate, (BOT_ID, viejo["update_id"]))
    f.recibido_en = ahora() - timedelta(days=31)
    db_session.commit()

    procesador.barrer_pendientes()

    f = recargar(db_session, TelegramUpdate, (BOT_ID, viejo["update_id"]))
    assert f is not None and f.payload is None


# ====================================================== U7: preguntas vencidas
def test_la_pregunta_sin_respuesta_vence_y_el_dueno_se_entera(escenario, db_session, bot, lector, base_datos):
    lee(lector, (32, "32", "comida", "almuerzo"))
    llega(mensaje(PEDRO_TG, "almuerzo 32"))
    (m,) = mensajes(db_session)
    assert m.resultado == RESULTADO_PREGUNTA
    pregunta_texto, pregunta_mid = m.pregunta["texto"], m.respuesta_message_id
    bot.enviados.clear()

    # A las 23 h todavía se puede contestar: no se toca
    atrasar(db_session, m.id, updated_at=23)
    correr(barrido.tarea_preguntas_vencidas)
    assert recargar(db_session, TelegramMensaje, m.id).resultado == RESULTADO_PREGUNTA
    assert bot.enviados == []

    atrasar(db_session, m.id, updated_at=25)
    correr(barrido.tarea_preguntas_vencidas)

    m = recargar(db_session, TelegramMensaje, m.id)
    assert (m.resultado, m.motivo) == (RESULTADO_NO_ANOTADO, MOTIVO_PREGUNTA_VENCIDA)
    assert gastos_vigentes(db_session) == []
    esperado = textos.aviso_dueno_pregunta_vencida("Pedro Pérez", "almuerzo 32")
    (aviso,) = al_dueno(bot)
    assert aviso["texto"] == esperado and aviso["silencioso"] is False  # pide acción: con sonido
    assert bot.a(PEDRO_TG) == []  # al conductor no se le escribe otra vez
    # La pregunta pierde los botones y dice que venció
    assert {"chat_id": PEDRO_TG, "message_id": pregunta_mid,
            "texto": textos.marca_vencida(pregunta_texto)} in bot.ediciones
    # A15: en la campanita, una por usuario que consulta transporte (nunca para todos)
    (n,) = db_session.scalars(select(Notificacion)).all()
    assert n.usuario_id == base_datos["admin_a"].id
    assert n.referencia == f"tg:{m.id}:vencida:{base_datos['admin_a'].id}"
    assert (n.titulo, n.mensaje) == textos.notificacion_de_aviso(esperado)

    # Otra pasada no repite nada
    correr(barrido.tarea_preguntas_vencidas)
    assert len(al_dueno(bot)) == 1
    assert len(db_session.scalars(select(Notificacion)).all()) == 1
    # Y el botón viejo ya no anota
    llega(toque(PEDRO_TG, f"pq:{m.id.hex}:{m.n_pregunta}:0"))
    assert bot.callbacks[-1]["texto"] == textos.ya_quedo_resuelto()
    assert gastos_vigentes(db_session) == []


def test_falta_dato_vence_a_las_6_horas_y_suelta_la_continuacion(escenario, db_session, bot, lector):
    lee(lector, (None, None, "comida", "almuerzo"), falta="valor")
    llega(mensaje(PEDRO_TG, "almuerzo"))
    (m,) = mensajes(db_session)
    assert m.pregunta["clase"] == PREGUNTA_FALTA_DATO
    assert recargar(db_session, TelegramVinculo, escenario["vinculo"].id).pregunta_pendiente_id == m.id

    atrasar(db_session, m.id, updated_at=5)
    correr(barrido.tarea_preguntas_vencidas)
    assert recargar(db_session, TelegramMensaje, m.id).resultado == RESULTADO_PREGUNTA

    atrasar(db_session, m.id, updated_at=7)
    correr(barrido.tarea_preguntas_vencidas)
    assert recargar(db_session, TelegramMensaje, m.id).motivo == MOTIVO_PREGUNTA_VENCIDA
    assert recargar(db_session, TelegramVinculo, escenario["vinculo"].id).pregunta_pendiente_id is None
    assert al_dueno(bot)[-1]["texto"] == textos.aviso_dueno_pregunta_vencida("Pedro Pérez", "almuerzo")


def test_la_pregunta_de_cambiar_valor_vence_sin_avisar_porque_el_gasto_sigue(
    escenario, db_session, bot, lector
):
    """«¿Cambio almuerzo $23.000 por $32.000?» sin respuesta: el gasto quedó como estaba,
    así que decirle al dueño «no quedó anotado» sería falso."""
    lee(lector, (23000, "23 mil", "comida", "almuerzo"))
    llega(mensaje(PEDRO_TG, "almuerzo 23 mil"))
    (anotado,) = mensajes(db_session)
    llega(mensaje(PEDRO_TG, "eran 32 mil", reply_to_message={"message_id": anotado.respuesta_message_id}))
    cambio = [x for x in mensajes(db_session) if x.resultado == RESULTADO_PREGUNTA]
    assert len(cambio) == 1 and cambio[0].pregunta["clase"] == PREGUNTA_CAMBIAR_VALOR
    bot.enviados.clear()

    atrasar(db_session, cambio[0].id, updated_at=25)
    correr(barrido.tarea_preguntas_vencidas)

    assert recargar(db_session, TelegramMensaje, cambio[0].id).motivo == MOTIVO_PREGUNTA_VENCIDA
    assert [g.valor for g in gastos_vigentes(db_session)] == [Decimal("23000")]
    assert bot.enviados == []
    assert db_session.scalars(select(Notificacion)).all() == []
    assert bot.ediciones[-1] == {"chat_id": PEDRO_TG, "message_id": cambio[0].respuesta_message_id,
                                 "botones": None}


def test_la_pregunta_que_nunca_salio_no_se_manda_despues_de_vencer(escenario, db_session, bot, lector):
    bot.falla_enviar = TelegramError("sendMessage", 502, "Bad Gateway")
    lee(lector, (32, "32", "comida", "almuerzo"))
    llega(mensaje(PEDRO_TG, "almuerzo 32"))
    (m,) = mensajes(db_session)
    assert m.avisos_pendientes is True
    bot.falla_enviar = None
    atrasar(db_session, m.id, updated_at=25)

    correr(barrido.tarea_preguntas_vencidas)

    assert bot.a(PEDRO_TG) == []  # la pregunta vieja no llega a destiempo
    assert [e["texto"] for e in al_dueno(bot)] == [
        textos.aviso_dueno_pregunta_vencida("Pedro Pérez", "almuerzo 32")
    ]
    assert recargar(db_session, TelegramMensaje, m.id).avisos_pendientes is False


# ================================================== U7: gastos guardados sin viaje
@pytest.fixture()
def sin_viaje(client, base_datos, db_session, bot, lector):
    """Pedro mandó dos gastos hace una hora y no tenía viaje: quedaron guardados."""
    vinculo = vincular_conductor(db_session, base_datos["empresa_a"])
    dueno = vincular_dueno(db_session, base_datos["empresa_a"], base_datos["admin_a"])
    h = auth_headers(client, "admin.a")
    lee(lector, (15000, "15 mil", "comida", "almuerzo"))
    llega(mensaje(PEDRO_TG, "almuerzo 15 mil"))
    lee(lector, (180000, "180 mil", "combustible", "ACPM"))
    llega(mensaje(PEDRO_TG, "ACPM 180 mil"))
    guardados = mensajes(db_session)
    assert [(x.resultado, x.motivo) for x in guardados] == [(RESULTADO_REENVIADO, MOTIVO_SIN_VIAJE)] * 2
    for x in guardados:
        atrasar(db_session, x.id, created_at=1)
    bot.enviados.clear()
    return {"vinculo": vinculo, "dueno": dueno, "h": h, "client": client, "guardados": guardados}


def la_pregunta(bot):
    (p,) = [e for e in bot.enviados if e["chat_id"] == PEDRO_TG]
    return p


def test_al_crear_el_viaje_se_pregunta_una_vez_con_la_suma_exacta(sin_viaje, db_session, bot):
    viaje = viaje_de_pedro(sin_viaje["client"], sin_viaje["h"])

    correr(barrido.tarea_gastos_sin_anotar)

    p = la_pregunta(bot)
    esperado = textos.pregunta_gastos_sin_anotar(viaje["numero"], "Bogotá", [15000, 180000])
    assert p["texto"] == esperado.texto and "$195.000" in p["texto"]
    corto = anotador.corto(uuid.UUID(viaje["id"]))
    assert p["botones"] == [[
        {"text": textos.BOTON_SI_ANOTARLOS, "callback_data": f"gs:{corto}:s"},
        {"text": textos.BOTON_NO, "callback_data": f"gs:{corto}:n"},
    ]]
    assert all(len(b["callback_data"].encode()) <= 64 for b in p["botones"][0])
    assert recargar(db_session, TelegramAvisoViaje, (uuid.UUID(viaje["id"]), AVISO_VIAJE_GASTOS_SIN_ANOTAR))
    assert gastos_vigentes(db_session) == []  # preguntar no anota

    correr(barrido.tarea_gastos_sin_anotar)
    assert len(bot.a(PEDRO_TG)) == 1  # UNA vez por viaje


def test_si_anotarlos_los_anota_con_las_reglas_y_avisa(sin_viaje, db_session, bot):
    viaje = viaje_de_pedro(sin_viaje["client"], sin_viaje["h"])
    correr(barrido.tarea_gastos_sin_anotar)
    p = la_pregunta(bot)
    bot.enviados.clear()

    llega(toque(PEDRO_TG, p["botones"][0][0]["callback_data"], texto=p["texto"], message_id=555))

    gastos = gastos_vigentes(db_session)
    assert sorted(g.valor for g in gastos) == [Decimal("15000"), Decimal("180000")]
    assert {str(g.viaje_id) for g in gastos} == {viaje["id"]}
    assert {g.origen for g in gastos} == {"telegram"}
    assert {g.reportado_por for g in gastos} == {"Pedro Pérez"}
    assert [x.resultado for x in mensajes(db_session)] == [RESULTADO_ANOTADO] * 2
    # La pregunta queda contestada y cada gasto tiene su confirmación (con Deshacer)
    assert {"chat_id": PEDRO_TG, "message_id": 555,
            "texto": textos.marca_respondio(p["texto"], textos.BOTON_SI_ANOTARLOS)} in bot.ediciones
    confirmaciones = [e for e in bot.enviados if e["chat_id"] == PEDRO_TG]
    assert len(confirmaciones) == 2
    assert all(e["texto"].startswith("Anotado:") for e in confirmaciones)
    assert all(e["botones"][0][0]["text"] == textos.BOTON_DESHACER for e in confirmaciones)
    # El aviso de reenvío del dueño queda marcado (sus botones ya no sirven)
    marcados = [e for e in bot.ediciones if e.get("chat_id") == DUENO_TG]
    assert len(marcados) == 2
    assert all(e["texto"].endswith(f"Pedro Pérez pidió anotarlo en el viaje #{viaje['numero']}.") for e in marcados)

    # Un segundo toque no anota nada más
    llega(toque(PEDRO_TG, p["botones"][0][0]["callback_data"], texto=p["texto"]))
    assert bot.callbacks[-1]["texto"] == textos.ya_quedo_resuelto()
    assert len(gastos_vigentes(db_session)) == 2


def test_no_los_deja_guardados_y_un_si_tardio_no_los_anota(sin_viaje, db_session, bot):
    viaje_de_pedro(sin_viaje["client"], sin_viaje["h"])
    correr(barrido.tarea_gastos_sin_anotar)
    p = la_pregunta(bot)

    llega(toque(PEDRO_TG, p["botones"][0][1]["callback_data"], texto=p["texto"]))
    assert bot.callbacks[-1]["texto"] == textos.no_los_anote(2) == "Listo, no los anoté."
    assert [(x.resultado, x.motivo) for x in mensajes(db_session)] == [(RESULTADO_REENVIADO, MOTIVO_SIN_VIAJE)] * 2

    llega(toque(PEDRO_TG, p["botones"][0][0]["callback_data"], texto=p["texto"]))
    assert bot.callbacks[-1]["texto"] == textos.ya_quedo_resuelto()
    assert gastos_vigentes(db_session) == []
    correr(barrido.tarea_gastos_sin_anotar)
    assert len(bot.a(PEDRO_TG)) == 1


def test_otro_telegram_no_contesta_por_el_conductor(sin_viaje, db_session, bot, base_datos):
    vincular_conductor(db_session, base_datos["empresa_a"], nombre="Juan Gómez", telegram_user_id=EXTRANO_TG)
    viaje_de_pedro(sin_viaje["client"], sin_viaje["h"])
    correr(barrido.tarea_gastos_sin_anotar)
    p = la_pregunta(bot)

    for intruso in (EXTRANO_TG, DUENO_TG):
        llega(toque(intruso, p["botones"][0][0]["callback_data"], texto=p["texto"]))
        assert bot.callbacks[-1]["texto"] == textos.ya_quedo_resuelto()
    assert gastos_vigentes(db_session) == []


def test_lo_de_hace_mas_de_7_dias_no_se_ofrece(sin_viaje, db_session, bot):
    """Al conductor se le prometió preguntarle si el viaje aparecía en 7 días."""
    viejo, _ = sin_viaje["guardados"]
    atrasar(db_session, viejo.id, created_at=24 * 8)
    viaje = viaje_de_pedro(sin_viaje["client"], sin_viaje["h"])
    correr(barrido.tarea_gastos_sin_anotar)
    # Solo el de hace una hora: $180.000
    assert la_pregunta(bot)["texto"] == textos.pregunta_gastos_sin_anotar(
        viaje["numero"], "Bogotá", [180000]
    ).texto


def test_lo_que_llego_despues_de_crear_el_viaje_no_se_ofrece(sin_viaje, db_session, bot):
    for x in sin_viaje["guardados"]:
        atrasar(db_session, x.id, created_at=-1)  # una hora DESPUÉS del viaje
    viaje_de_pedro(sin_viaje["client"], sin_viaje["h"])
    correr(barrido.tarea_gastos_sin_anotar)
    assert bot.a(PEDRO_TG) == []


def test_el_valor_confirmado_por_mil_es_el_que_se_ofrece(client, base_datos, db_session, bot, lector):
    """«almuerzo 32» confirmado como $32.000 antes de saber que no había viaje: la
    pregunta dice $32.000 (lo que de verdad se anota), no $32."""
    vincular_conductor(db_session, base_datos["empresa_a"])
    h = auth_headers(client, "admin.a")
    lee(lector, (32, "32", "comida", "almuerzo"))
    llega(mensaje(PEDRO_TG, "almuerzo 32"))
    (m,) = mensajes(db_session)
    llega(toque(PEDRO_TG, f"pq:{m.id.hex}:{m.n_pregunta}:0"))  # «Sí» a ¿Almuerzo $32.000?
    m = recargar(db_session, TelegramMensaje, m.id)
    assert (m.resultado, m.motivo) == (RESULTADO_REENVIADO, MOTIVO_SIN_VIAJE)
    atrasar(db_session, m.id, created_at=1)
    bot.enviados.clear()
    viaje = viaje_de_pedro(client, h)

    correr(barrido.tarea_gastos_sin_anotar)

    assert la_pregunta(bot)["texto"] == textos.pregunta_gastos_sin_anotar(
        viaje["numero"], "Bogotá", [32000]
    ).texto
    p = la_pregunta(bot)
    llega(toque(PEDRO_TG, p["botones"][0][0]["callback_data"], texto=p["texto"]))
    assert [g.valor for g in gastos_vigentes(db_session)] == [Decimal("32000")]


def test_con_la_suscripcion_vencida_no_se_pregunta_todavia(sin_viaje, db_session, bot, monkeypatch):
    monkeypatch.setattr(barrido, "bot_bloqueado", lambda db, empresa_id: True)
    viaje_de_pedro(sin_viaje["client"], sin_viaje["h"])
    correr(barrido.tarea_gastos_sin_anotar)
    assert bot.a(PEDRO_TG) == []
    monkeypatch.setattr(barrido, "bot_bloqueado", lambda db, empresa_id: False)
    correr(barrido.tarea_gastos_sin_anotar)
    assert len(bot.a(PEDRO_TG)) == 1


def test_si_telegram_falla_la_pregunta_se_hace_en_el_siguiente_barrido(sin_viaje, db_session, bot):
    viaje_de_pedro(sin_viaje["client"], sin_viaje["h"])
    bot.falla_enviar = TelegramError("sendMessage", 502, "Bad Gateway")
    correr(barrido.tarea_gastos_sin_anotar)
    db_session.expire_all()
    assert db_session.scalars(select(TelegramAvisoViaje)).all() == []
    bot.falla_enviar = None
    correr(barrido.tarea_gastos_sin_anotar)
    assert len(bot.a(PEDRO_TG)) == 1


# ========================================================== U9: viaje cerrado
def test_al_cerrar_el_viaje_en_lactis_el_conductor_recibe_sus_cuentas_una_vez(escenario, db_session, bot):
    client, h, viaje = escenario["client"], escenario["h"], escenario["viaje"]
    base = f"{API}/viajes/{viaje['id']}"
    hoy = hoy_colombia().isoformat()
    r = client.post(f"{base}/viaticos/gastos", json={"fecha": hoy, "concepto": "Peaje", "valor": "30000"},
                    headers=h)
    assert r.status_code == 201, r.text
    r = client.post(f"{base}/finalizar", json={}, headers=h)
    assert r.status_code == 200, r.text
    bot.enviados.clear()

    procesador.barrer_pendientes()  # por el barrido de verdad: prueba el enganche

    esperado = textos.viaje_cerrado_conductor(
        viaje["numero"], textos.Saldo(entregado=100000, gastado=30000, por_devolver=70000), "Quesera A"
    )
    assert bot.a(PEDRO_TG) == [esperado]
    assert "Debe devolver $70.000." in esperado
    # Mismas cifras que la pantalla de viáticos
    assert saldo(db_session, uuid.UUID(viaje["id"]), escenario["vinculo"]).por_devolver == 70000
    procesador.barrer_pendientes()
    assert bot.a(PEDRO_TG) == [esperado]


def test_cierre_con_falla_pasajera_se_reintenta(escenario, db_session, bot):
    client, h, viaje = escenario["client"], escenario["h"], escenario["viaje"]
    assert client.post(f"{API}/viajes/{viaje['id']}/finalizar", json={}, headers=h).status_code == 200
    bot.enviados.clear()
    bot.falla_enviar = TelegramError("sendMessage", None, "sin red")
    correr(barrido.tarea_viajes_cerrados)
    db_session.expire_all()
    assert db_session.scalars(select(TelegramAvisoViaje)).all() == []
    bot.falla_enviar = None
    correr(barrido.tarea_viajes_cerrados)
    assert len(bot.a(PEDRO_TG)) == 1


def test_cierre_de_antes_de_vincularse_no_se_avisa(escenario, db_session, bot):
    client, h, viaje = escenario["client"], escenario["h"], escenario["viaje"]
    assert client.post(f"{API}/viajes/{viaje['id']}/finalizar", json={}, headers=h).status_code == 200
    bot.enviados.clear()
    # Se vinculó después del cierre: no le llega, pero queda marcado
    v = recargar(db_session, TelegramVinculo, escenario["vinculo"].id)
    v.vinculado_en = ahora() + timedelta(minutes=5)
    db_session.commit()
    correr(barrido.tarea_viajes_cerrados)
    assert bot.a(PEDRO_TG) == []
    assert recargar(db_session, TelegramAvisoViaje, (uuid.UUID(viaje["id"]), AVISO_VIAJE_FINALIZADO))


def test_cierre_de_hace_mas_de_3_dias_no_se_avisa(escenario, db_session, bot):
    """Al estrenar el bot (o después de un apagón) no le llueven cierres viejos."""
    client, h, viaje = escenario["client"], escenario["h"], escenario["viaje"]
    assert client.post(f"{API}/viajes/{viaje['id']}/finalizar", json={}, headers=h).status_code == 200
    bot.enviados.clear()
    correr(barrido.tarea_viajes_cerrados, ahora() + timedelta(days=4))
    assert bot.a(PEDRO_TG) == []
    db_session.expire_all()
    assert db_session.scalars(select(TelegramAvisoViaje)).all() == []


def test_cierre_de_un_viaje_sin_conductor_vinculado_no_manda_nada(escenario, db_session, bot):
    client, h = escenario["client"], escenario["h"]
    hoy = hoy_colombia().isoformat()
    otro = crear_viaje(client, h, crear_vehiculo(client, h, placa="JUA001")["id"],
                       conductor_nombre="Juan Gómez", fecha_salida=hoy, destino="Medellín")
    assert client.post(f"{API}/viajes/{otro['id']}/finalizar", json={}, headers=h).status_code == 200
    bot.enviados.clear()
    correr(barrido.tarea_viajes_cerrados)
    assert bot.enviados == []


# ======================================================== U4: resumen diario
def test_resumen_de_las_8_pm_para_quien_lo_pidio(escenario, db_session, bot, lector):
    dueno = recargar(db_session, TelegramVinculo, escenario["dueno"].id)
    dueno.avisos_modo = AVISOS_RESUMEN
    db_session.commit()
    viaje = escenario["viaje"]
    lee(lector, (180000, "180 mil", "combustible", "ACPM"), (12500, "12500", "peaje", "peaje"))
    llega(mensaje(PEDRO_TG, "ACPM 180 mil y peaje 12500"))
    assert al_dueno(bot) == []  # con resumen no le llega uno por gasto

    correr(barrido.tarea_resumen_diario, a_las(19, 59))
    assert al_dueno(bot) == []

    correr(barrido.tarea_resumen_diario, a_las(20, 5))
    esperado = textos.resumen_diario([
        textos.linea_resumen_diario(
            "Pedro Pérez", viaje["numero"], [180000, 12500],
            textos.Saldo(entregado=100000, gastado=192500, puesto_de_mas=92500),
        )
    ])
    assert [e["texto"] for e in al_dueno(bot)] == [esperado]
    assert "2 gastos por $192.500" in esperado
    assert recargar(db_session, TelegramVinculo, dueno.id).ultimo_resumen_dia == hoy_colombia()

    correr(barrido.tarea_resumen_diario, a_las(21, 0))
    assert len(al_dueno(bot)) == 1  # uno solo por día


def test_sin_gastos_hoy_no_hay_resumen_y_quien_pidio_cada_gasto_tampoco(escenario, db_session, bot):
    dueno = recargar(db_session, TelegramVinculo, escenario["dueno"].id)
    dueno.avisos_modo = AVISOS_RESUMEN
    db_session.commit()
    correr(barrido.tarea_resumen_diario, a_las(20, 30))
    assert al_dueno(bot) == []
    assert recargar(db_session, TelegramVinculo, dueno.id).ultimo_resumen_dia == hoy_colombia()


def test_resumen_no_cuenta_lo_deshecho(escenario, db_session, bot, lector):
    dueno = recargar(db_session, TelegramVinculo, escenario["dueno"].id)
    dueno.avisos_modo = AVISOS_RESUMEN
    db_session.commit()
    lee(lector, (15000, "15 mil", "comida", "almuerzo"))
    llega(mensaje(PEDRO_TG, "almuerzo 15 mil"))
    (gasto,) = gastos_vigentes(db_session)
    gasto.deleted_at = ahora()
    db_session.commit()
    with procesador.abrir_sesion() as s:
        assert barrido.texto_resumen(s, escenario["vinculo"].empresa_id, hoy_colombia()) is None


# ======================================================== A16: auditoría legible
def test_auditoria_muestra_al_conductor_de_telegram_por_su_nombre(escenario, db_session, bot, lector, base_datos):
    lee(lector, (15000, "15 mil", "comida", "almuerzo"))
    llega(mensaje(PEDRO_TG, "almuerzo 15 mil"))
    (gasto,) = gastos_vigentes(db_session)

    r = escenario["client"].get("/api/v1/auditoria", params={"page_size": 100}, headers=escenario["h"])
    assert r.status_code == 200, r.text
    filas = r.json()["items"]
    del_bot = [f for f in filas if f["entidad_id"] == str(gasto.id) and f["accion"] == "crear"]
    assert len(del_bot) == 1
    assert del_bot[0]["usuario_id"] == str(escenario["vinculo"].id)
    assert del_bot[0]["usuario_nombre"] == "Pedro Pérez (Telegram)"
    del_admin = [f for f in filas if f["usuario_id"] == str(base_datos["admin_a"].id)]
    assert del_admin and {f["usuario_nombre"] for f in del_admin} == {base_datos["admin_a"].nombre_completo}
    assert not any(f["usuario_nombre"] is None and f["usuario_id"] for f in filas)


def test_nombres_de_autores_sin_ids_y_con_un_id_desconocido(db_session, base_datos):
    from app.modules.auditoria.service import nombres_de_autores

    assert nombres_de_autores(db_session, set()) == {}
    desconocido = uuid.uuid4()
    nombres = nombres_de_autores(db_session, {desconocido, base_datos["admin_a"].id})
    assert nombres == {base_datos["admin_a"].id: base_datos["admin_a"].nombre_completo}
