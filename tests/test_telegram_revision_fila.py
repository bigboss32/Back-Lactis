"""Lo que encontró la revisión en la fila de updates del bot y quedó arreglado.

- El borrado del payload a los 30 días deja NULL de verdad (no el JSON «null»), así el
  barrido no reescribe las mismas filas cada minuto.
- Un update que ya está en la fila no se mete otra vez, y un 'error' no se toma antes de
  cumplir su espera: cada copia gastaba un intento y una lectura de la IA.
- Un 401/404 de Telegram (el token que tiene el servidor ya no sirve) no deja el gasto
  perdido para siempre: se retoma cuando el token vuelve a servir.
"""
from datetime import datetime, timedelta, timezone

from sqlalchemy import text, update

from app.modules.telegram import procesador, textos
from app.modules.telegram.cliente import TelegramError
from app.modules.telegram.models import (
    UPDATE_ERROR,
    UPDATE_PROCESADO,
    TelegramMensaje,
    TelegramUpdate,
)
from tests.test_telegram_procesador import (  # noqa: F401 - bot y lector son fixtures
    BOT_ID,
    EXTRANO_TG,
    PEDRO_TG,
    bot,
    fila,
    lector,
    llega,
    mensaje,
    vincular_conductor,
)


def test_el_payload_borrado_queda_null_y_no_se_vuelve_a_tocar(base_datos, db_session):
    """Un update de hace 40 días: al limpiar, el payload queda NULL de SQL. El segundo
    barrido ya no encuentra nada que borrar (antes quedaba el JSON «null» y lo reescribía
    cada 60 segundos para siempre)."""
    hace_40 = datetime.now(timezone.utc) - timedelta(days=40)
    db_session.add(TelegramUpdate(
        bot_id=BOT_ID, update_id=1, recibido_en=hace_40, tipo="mensaje",
        payload={"message": {"text": "almuerzo 15 mil"}}, estado=UPDATE_ERROR,
    ))
    db_session.commit()

    procesador._tarea_limpiar_updates(db_session, datetime.now(timezone.utc))
    db_session.commit()
    assert db_session.execute(text("select payload is null from telegram_updates")).scalar() == 1

    otra_vez = db_session.execute(
        update(TelegramUpdate)
        .where(TelegramUpdate.payload.is_not(None))
        .values(estado=UPDATE_ERROR)
        .execution_options(synchronize_session=False)
    )
    assert otra_vez.rowcount == 0


def test_un_mensaje_sin_lectura_guarda_null_de_sql(base_datos, db_session, bot, lector):
    """Un mensaje que se registra sin lectura (lectura=None) deja NULL de SQL, no el JSON
    «null»: el barrido de guardados filtra con `lectura IS NOT NULL`."""
    vinculo = vincular_conductor(db_session, base_datos["empresa_a"])
    db_session.add(TelegramMensaje(
        empresa_id=base_datos["empresa_a"].id, vinculo_id=vinculo.id, bot_id=BOT_ID, update_id=7,
        chat_id=PEDRO_TG, telegram_message_id=3, fecha_mensaje=datetime.now(timezone.utc),
        clase="texto", resultado="no_anotado", lectura=None, pregunta=None,
    ))
    db_session.commit()
    nulos = db_session.execute(
        text("select lectura is null, pregunta is null from telegram_mensajes")
    ).one()
    assert tuple(nulos) == (1, 1)


class EjecutorQueNoCorre:
    """Recibe lo que se le pone en la fila y no lo corre: así se ve qué quedó esperando."""

    def __init__(self):
        self.en_fila: list[tuple] = []

    def submit(self, funcion, *args):
        self.en_fila.append(args)
        return object()


def test_un_update_que_ya_espera_en_la_fila_no_se_mete_otra_vez(monkeypatch):
    """El barrido ve 'pendiente' el update 50 y lo programa; un minuto después lo ve igual
    (el hilo no ha llegado) y lo vuelve a programar. Queda UNA sola vez en la fila."""
    ejecutor = EjecutorQueNoCorre()
    monkeypatch.setattr(procesador, "EN_LINEA", False)
    monkeypatch.setattr(procesador, "_el_ejecutor", lambda: ejecutor)
    monkeypatch.setattr(procesador, "_en_cola", 0)
    monkeypatch.setattr(procesador, "_en_fila", set())

    assert procesador.programar(BOT_ID, 50) is not None
    assert procesador.programar(BOT_ID, 50) is None
    assert procesador.programar(BOT_ID, 51) is not None
    assert [a[:2] for a in ejecutor.en_fila] == [(BOT_ID, 50), (BOT_ID, 51)]
    assert procesador._en_cola == 2


def test_un_error_no_se_toma_antes_de_su_espera(base_datos, db_session, bot, monkeypatch):
    """El update 60 falló hace 1 minuto en su primer intento (espera: 2 minutos). Una copia
    vieja que todavía estaba en la fila no lo toma: no gasta el segundo intento con el
    servicio todavía caído. A los 3 minutos sí."""
    ahora = datetime.now(timezone.utc)
    db_session.add(TelegramUpdate(
        bot_id=BOT_ID, update_id=60, recibido_en=ahora - timedelta(minutes=1), tipo="mensaje",
        payload={}, estado=UPDATE_ERROR, intentos=1, tomado_en=ahora - timedelta(minutes=1),
    ))
    db_session.commit()
    monkeypatch.setattr(procesador, "_despachar", lambda db, cliente, f: UPDATE_PROCESADO)

    assert procesador.procesar_update(BOT_ID, 60, ahora) is None
    db_session.expire_all()
    assert db_session.get(TelegramUpdate, (BOT_ID, 60)).intentos == 1

    assert procesador.procesar_update(BOT_ID, 60, ahora + timedelta(minutes=2)) == UPDATE_PROCESADO
    db_session.expire_all()
    assert db_session.get(TelegramUpdate, (BOT_ID, 60)).intentos == 2


def test_un_token_que_no_sirve_no_pierde_el_mensaje(base_datos, db_session, bot):
    """El dueño cambió el token en BotFather y el servidor todavía tiene el viejo: Telegram
    contesta 401 a la respuesta. El mensaje queda en 'error' sin gastar intentos (antes
    quedaba con 3, perdido para siempre y sin respuesta). Cuando el token vuelve a servir,
    el barrido lo retoma y se contesta."""
    bot.falla_enviar = TelegramError("sendMessage", 401, "Unauthorized")
    datos = mensaje(EXTRANO_TG, "hola")
    assert llega(datos) == UPDATE_ERROR
    f = fila(db_session, datos)
    assert (f.estado, f.intentos, f.error) == (UPDATE_ERROR, 0, "telegram_401")

    # Mientras siga sin servir, los intentos del barrido tampoco se gastan.
    luego = datetime.now(timezone.utc) + timedelta(minutes=10)
    assert procesador.barrer_pendientes(luego) == 1
    assert fila(db_session, datos).intentos == 0

    bot.falla_enviar = None
    assert procesador.barrer_pendientes(luego + timedelta(minutes=10)) == 1
    assert fila(db_session, datos).estado == UPDATE_PROCESADO
    assert bot.a(EXTRANO_TG) == [textos.desconocido()]


def test_un_404_de_descarga_si_es_del_archivo(base_datos):
    """El 404 de bajar una foto es del archivo (ya no está en Telegram), no del token."""
    assert TelegramError("descarga", 404, "Not Found").de_configuracion is False
    assert TelegramError("sendMessage", 404, "Not Found").de_configuracion is True
    assert TelegramError("sendMessage", 403, "Forbidden").transitorio is False
    assert TelegramError("sendMessage", 400, "chat not found").transitorio is False
