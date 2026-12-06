"""Lo que encontró la revisión del bot en la plata y en los avisos, y quedó arreglado.

Cada prueba es una conversación que antes salía mal: una foto anotada dos veces, un
gasto perdido por un toque, un botón que el servidor siempre rechaza, un aviso que se
mandaba dos veces, una alarma falsa que pedía mandar otra vez un gasto ya anotado, o
plata que cambiaba sin que el otro se enterara.

Los valores se escriben a mano. Nada sale a internet: Telegram y Claude son falsos.
"""
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import select

from app.core.config import settings
from app.core.exceptions import BusinessError
from app.core.fechas import hoy_colombia
from app.modules.notificaciones.models import Notificacion
from app.modules.telegram import anotador, avisos, barrido, procesador, textos
from app.modules.telegram.models import (
    MOTIVO_ERA_EL_MISMO,
    MOTIVO_NO_ES_DE_SUS_VIAJES,
    MOTIVO_SIN_VIAJE,
    RESULTADO_ANOTADO,
    RESULTADO_NO_ANOTADO,
    RESULTADO_PREGUNTA,
    RESULTADO_REENVIADO,
    TelegramMensaje,
)
from app.modules.transporte.viaticos_service import ViaticosService
from tests.conftest import TestingSessionLocal, auth_headers
from tests.test_telegram_anotar import (  # noqa: F401 - escenario es fixture
    al_dueno,
    escenario,
    gastos_vigentes,
    lee,
    mensajes,
)
from tests.test_telegram_barrido import atrasar, correr, viaje_de_pedro
from tests.test_telegram_deshacer import _entrega_despues, anota, enviado, toca
from tests.test_telegram_procesador import (  # noqa: F401 - bot y lector son fixtures
    DUENO_TG,
    JPEG,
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

HOY = hoy_colombia()


def recargar(db, mensaje_id) -> TelegramMensaje:
    db.expire_all()
    return db.get(TelegramMensaje, mensaje_id)


def valores(db) -> list[int]:
    return [int(g.valor) for g in gastos_vigentes(db)]


def otro_viaje(client, h, destino, conductor="Juan Gómez", placa="OTR001"):
    campos = {"conductor_nombre": conductor} if conductor else {}
    return crear_viaje(client, h, crear_vehiculo(client, h, placa=placa)["id"], fecha_salida=HOY.isoformat(),
                       origen="San José", destino=destino, **campos)


def pedro_sin_viaje(client, base_datos, db_session):
    vincular_conductor(db_session, base_datos["empresa_a"])
    vincular_dueno(db_session, base_datos["empresa_a"], base_datos["admin_a"])
    return auth_headers(client, "admin.a")


# ======================================================= la misma foto dos veces (A4)
def test_la_foto_guardada_sin_viaje_y_mandada_otra_vez_no_se_anota_dos_veces(
    client, base_datos, db_session, bot, lector, monkeypatch, tmp_path
):
    """Ayer Pedro mandó la foto del ACPM de $180.000 sin viaje y quedó guardada. Hoy el
    dueño crea el viaje y Pedro manda la MISMA foto: se anota. El barrido ya no le pregunta
    «Tengo 1 gasto suyo sin anotar ($180.000)» (antes lo anotaba otra vez: $360.000 puestos
    de su bolsillo), y el aviso viejo del dueño dice que ya quedó anotado."""
    monkeypatch.setattr(settings, "UPLOADS_DIR", str(tmp_path))
    h = pedro_sin_viaje(client, base_datos, db_session)
    otro_viaje(client, h, "Cali")  # hay un viaje en curso de otro conductor: el aviso trae botón
    bot.archivos["F1"] = JPEG
    foto = [{"file_id": "F1", "file_unique_id": "U1", "file_size": len(JPEG)}]
    lee(lector, (180000, "180.000", "combustible", "ACPM"))
    llega(mensaje(PEDRO_TG, None, photo=foto))
    (guardado,) = mensajes(db_session)
    assert (guardado.resultado, guardado.motivo) == (RESULTADO_REENVIADO, MOTIVO_SIN_VIAJE)
    (aviso,) = al_dueno(bot)
    assert aviso["botones"]
    atrasar(db_session, guardado.id, created_at=20)

    viaje_de_pedro(client, h)
    llega(mensaje(PEDRO_TG, None, photo=foto))
    assert valores(db_session) == [180000]

    g = recargar(db_session, guardado.id)
    assert (g.resultado, g.motivo) == (RESULTADO_NO_ANOTADO, MOTIVO_ERA_EL_MISMO)
    edicion = next(e for e in bot.ediciones if e.get("message_id") == 1001 + bot.enviados.index(aviso))
    assert edicion["texto"] == f"{aviso['texto']}\n\nYa quedó anotado: llegó otra vez con la misma foto."
    assert [e["botones"] for e in g.avisos if e["rol"] == "dueno" and e["clave"] != "copia"] == [None]

    antes = len(bot.a(PEDRO_TG))
    correr(barrido.tarea_gastos_sin_anotar)
    assert len(bot.a(PEDRO_TG)) == antes  # no se le ofrece
    # Y el botón viejo del dueño ya no lo anota
    llega(toque(DUENO_TG, aviso["botones"][0][0]["callback_data"]))
    assert bot.callbacks[-1]["texto"] == textos.ya_quedo_resuelto()
    assert valores(db_session) == [180000]


# ============================================ U0: los botones de viaje del dueño
def test_un_viaje_sin_conductor_no_sale_como_boton(client, base_datos, db_session, bot, lector):
    """Hay dos viajes en curso: #… a Cali con conductor y #… a Neiva sin conductor. Lactis
    no deja anotar gastos de viaje sin conductor, así que el botón de Neiva siempre fallaba
    (y antes, al fallar, el gasto quedaba perdido)."""
    h = pedro_sin_viaje(client, base_datos, db_session)
    cali = otro_viaje(client, h, "Cali")
    otro_viaje(client, h, "Neiva", conductor=None, placa="NEI001")
    lee(lector, (15000, "15 mil", "comida", "almuerzo"))
    llega(mensaje(PEDRO_TG, "almuerzo 15 mil"))
    (aviso,) = al_dueno(bot)
    assert [f[0]["text"] for f in aviso["botones"]] == [textos.boton_anotar_en_viaje(cali["numero"], "Cali")]


def test_si_lactis_no_deja_anotar_en_ese_viaje_el_gasto_sigue_guardado(
    client, base_datos, db_session, bot, lector, monkeypatch
):
    """El dueño toca [Anotar en #… a Cali] y Lactis lo rechaza. Solo él ve el porqué; el
    gasto sigue guardado (antes quedaba «no anotado» para siempre y a Pedro le llegaba un
    «No lo pude anotar» por un viaje que él no escogió). Puede tocar otra vez."""
    h = pedro_sin_viaje(client, base_datos, db_session)
    otro_viaje(client, h, "Cali")
    lee(lector, (15000, "15 mil", "comida", "almuerzo"))
    llega(mensaje(PEDRO_TG, "almuerzo 15 mil"))
    (m,) = mensajes(db_session)
    (aviso,) = al_dueno(bot)
    al_conductor = len(bot.a(PEDRO_TG))
    original = ViaticosService.anotar_gasto

    def rechaza(self, *a, **kw):
        raise BusinessError("El viaje ya está finalizado")

    monkeypatch.setattr(ViaticosService, "anotar_gasto", rechaza)
    llega(toque(DUENO_TG, aviso["botones"][0][0]["callback_data"]))
    assert bot.callbacks[-1] == {"id": bot.callbacks[-1]["id"], "alerta": True,
                                 "texto": "No lo pude anotar: El viaje ya está finalizado."}
    assert (recargar(db_session, m.id).resultado, recargar(db_session, m.id).motivo) == (
        RESULTADO_REENVIADO, MOTIVO_SIN_VIAJE)
    assert len(bot.a(PEDRO_TG)) == al_conductor

    monkeypatch.setattr(ViaticosService, "anotar_gasto", original)
    llega(toque(DUENO_TG, aviso["botones"][0][0]["callback_data"]))
    assert valores(db_session) == [15000]


def test_el_que_solo_consulta_recibe_el_aviso_sin_botones(client, base_datos, db_session, bot, lector):
    """Un dueño con rol Consulta no puede anotar: recibe el aviso, pero sin los botones
    [Anotar en #…] (siempre le contestaban «Usted no puede anotar gastos de viajes») y sin
    la línea que le dice que los toque."""
    from tests.test_telegram_vinculos import usuario_con_rol

    vincular_conductor(db_session, base_datos["empresa_a"])
    vincular_dueno(db_session, base_datos["empresa_a"], base_datos["admin_a"])
    consulta = usuario_con_rol(db_session, base_datos["empresa_a"], "Consulta", "solo.mira")
    vincular_dueno(db_session, base_datos["empresa_a"], consulta, telegram_user_id=7005)
    h = auth_headers(client, "admin.a")
    otro_viaje(client, h, "Cali")
    lee(lector, (15000, "15 mil", "comida", "almuerzo"))
    llega(mensaje(PEDRO_TG, "almuerzo 15 mil"))
    (admin,) = al_dueno(bot)
    (solo_mira,) = [e for e in bot.enviados if e["chat_id"] == 7005]
    assert admin["botones"] and admin["texto"].endswith("O toque aquí el viaje donde lo anoto.")
    assert solo_mira["botones"] is None
    assert "toque" not in solo_mira["texto"]
    assert admin["texto"].startswith(solo_mira["texto"])


def test_no_es_de_sus_viajes_le_llega_al_dueno_con_los_botones(escenario, db_session, bot, lector):
    """Pedro tiene el viaje en curso y contesta [Ninguno]: no se le dice «No tiene un viaje
    en curso» (falso). El dueño ve el motivo verdadero, con el número del viaje que se le
    ofreció, y puede anotarlo donde va."""
    client, h = escenario["client"], escenario["h"]
    numero = escenario["viaje"]["numero"]
    otro = viaje_de_pedro(client, h, placa="PED002", destino="Cali")
    lee(lector, (15000, "15 mil", "comida", "almuerzo"))
    llega(mensaje(PEDRO_TG, "almuerzo 15 mil"))
    (m,) = mensajes(db_session)
    pregunta = bot.enviados[-1]
    ninguno = next(f[0] for f in pregunta["botones"] if f[0]["text"] == textos.BOTON_NINGUNO)
    llega(toque(PEDRO_TG, ninguno["callback_data"]))

    m = recargar(db_session, m.id)
    assert (m.resultado, m.motivo) == (RESULTADO_REENVIADO, MOTIVO_NO_ES_DE_SUS_VIAJES)
    assert bot.a(PEDRO_TG)[-1] == "No lo anoto en esos viajes. Le avisé al dueño para que lo anote donde va."
    aviso = al_dueno(bot)[-1]
    ofrecidos = [f[0]["text"] for f in pregunta["botones"] if f[0]["text"] != textos.BOTON_NINGUNO]
    # En el orden en que se le ofrecieron
    orden = sorted([numero, otro["numero"]], key=lambda n: next(i for i, t in enumerate(ofrecidos) if f"#{n}" in t))
    assert f"Motivo: él dijo que no es de sus viajes en curso (#{orden[0]}, #{orden[1]})." in aviso["texto"]
    assert len(aviso["botones"]) == 2

    llega(toque(DUENO_TG, aviso["botones"][0][0]["callback_data"]))
    assert valores(db_session) == [15000]


def test_el_segundo_gasto_sin_viaje_del_dia_llega_sin_sonido(client, base_datos, db_session, bot, lector):
    """Pedro empieza a gastar antes de que exista el viaje. El primer gasto le llega al
    dueño con sonido; el segundo, a la media hora, sin sonido (antes eran 6 a 10 alarmas
    iguales en un día)."""
    pedro_sin_viaje(client, base_datos, db_session)
    lee(lector, (15000, "15 mil", "comida", "almuerzo"))
    llega(mensaje(PEDRO_TG, "almuerzo 15 mil"))
    lee(lector, (12500, "12500", "peaje", "peaje"))
    llega(mensaje(PEDRO_TG, "peaje 12500"))
    primero, segundo = al_dueno(bot)
    assert primero["silencioso"] is False
    assert segundo["silencioso"] is True and segundo["texto"].startswith(textos.PIDE_ACCION)


# ===================================================== Deshacer que siempre falla (A6)
def test_la_lista_de_deshacer_no_ofrece_lo_que_ya_no_puede_quitar(escenario, db_session, bot, lector):
    """Después de una entrega registrada en Lactis, el conductor ya no puede quitar el
    almuerzo (A6). /deshacer ya no se lo ofrece (antes salía [Almuerzo $15.000 – hoy] y al
    tocarlo: «Eso ya no lo puedo quitar yo…»). Tampoco le dice «No tengo gastos suyos
    anotados», que sería falso: le dice que se lo pida al dueño."""
    anota(bot, lector, "almuerzo 15 mil", 15000)
    _entrega_despues(db_session, escenario, escenario["h"], escenario["client"])
    llega(mensaje(PEDRO_TG, "/deshacer"))
    assert bot.enviados[-1]["texto"] == textos.conductor_no_puede_deshacer()
    assert bot.enviados[-1]["botones"] is None


def test_lo_anotado_en_un_viaje_ya_cerrado_no_trae_deshacer(escenario, db_session, bot, lector):
    """El viaje de Pedro terminó ayer y manda un gasto: «¿Este gasto es del viaje #… que
    terminó…?» [Sí, de ese viaje]. Queda anotado en el viaje cerrado y la confirmación trae
    solo [Ver en Lactis]: el [Deshacer] siempre le diría que no (A6)."""
    from app.modules.transporte.models import Viaje

    (viaje,) = db_session.scalars(select(Viaje)).all()
    viaje.estado = "finalizado"
    viaje.fecha_regreso = HOY - timedelta(days=1)
    db_session.commit()
    lee(lector, (15000, "15 mil", "comida", "almuerzo"))
    llega(mensaje(PEDRO_TG, "almuerzo 15 mil"))
    pregunta = bot.enviados[-1]
    assert pregunta["texto"].startswith("No tiene un viaje en curso. ¿Este gasto es del viaje")
    llega(toque(PEDRO_TG, pregunta["botones"][0][0]["callback_data"]))
    assert valores(db_session) == [15000]
    confirmacion = [e for e in bot.enviados if e["chat_id"] == PEDRO_TG][-1]
    assert confirmacion["texto"].startswith(f"Anotado en el viaje #{viaje.numero}")
    assert [b["text"] for f in confirmacion["botones"] for b in f] == [textos.BOTON_VER_EN_LACTIS]


# ====================================== la pregunta de duplicado que se vence (U7)
def test_el_duplicado_sin_contestar_no_alarma_ni_pide_mandarlo_otra_vez(escenario, db_session, bot, lector):
    """Por mala señal Pedro manda dos veces «almuerzo 15 mil». La primera queda anotada y
    la segunda pregunta si lo mandó dos veces; no contesta (es obvio). Al vencerse: sin
    alarma al dueño y la pregunta dice «No lo anoté otra vez.» (antes: «Mándeme el gasto
    otra vez», y al obedecer quedaba $15.000 doble)."""
    lee(lector, (15000, "15 mil", "comida", "almuerzo"))
    llega(mensaje(PEDRO_TG, "almuerzo 15 mil"))
    llega(mensaje(PEDRO_TG, "almuerzo 15 mil"))
    _, segundo = mensajes(db_session)
    assert (segundo.resultado, segundo.pregunta["clase"]) == (RESULTADO_PREGUNTA, "duplicado")
    texto_pregunta = segundo.pregunta["texto"]
    pregunta_id = segundo.respuesta_message_id
    avisos_antes = len(al_dueno(bot))
    atrasar(db_session, segundo.id, updated_at=25)

    correr(barrido.tarea_preguntas_vencidas)
    s = recargar(db_session, segundo.id)
    assert (s.resultado, s.motivo) == (RESULTADO_NO_ANOTADO, MOTIVO_ERA_EL_MISMO)
    assert len(al_dueno(bot)) == avisos_antes
    assert db_session.scalars(select(Notificacion)).all() == []
    assert {"chat_id": PEDRO_TG, "message_id": pregunta_id,
            "texto": f"{texto_pregunta}\n\nNo lo anoté otra vez."} in bot.ediciones
    assert valores(db_session) == [15000]


# ================================================= Deshacer del dueño (al conductor)
def test_si_el_dueno_le_quita_un_gasto_el_conductor_se_entera(escenario, db_session, bot, lector):
    """El dueño toca [Deshacer] en el aviso del ACPM de $130.000 de Pedro. A Pedro le llega
    un mensaje nuevo, con sonido, con lo quitado y el saldo nuevo (antes solo se editaba en
    silencio un mensaje viejo)."""
    anota(bot, lector, "ACPM 130 mil", 130000, concepto="ACPM", categoria="combustible")
    aviso = enviado(bot, 1002)
    assert aviso["chat_id"] == DUENO_TG
    (m,) = mensajes(db_session)
    llega(toca(DUENO_TG, f"dz2:{m.id.hex}", aviso, 1002))
    assert gastos_vigentes(db_session) == []
    ultimo = bot.enviados[-1]
    numero = escenario["viaje"]["numero"]
    assert ultimo["chat_id"] == PEDRO_TG and ultimo["silencioso"] is False
    assert ultimo["texto"] == (
        f"Admin.A Prueba quitó del viaje #{numero}: Combustible: ACPM $130.000.\n"
        "Le quedan $100.000 de viáticos."
    )


def test_si_el_viaje_ya_estaba_cerrado_se_le_dice_como_queda_la_cuenta(escenario, db_session, bot, lector):
    """El viaje ya estaba cerrado: le entregaron $100.000 y gastó $130.000 (le debían
    $30.000). El dueño quita el ACPM: ahora el que debe es Pedro, $100.000."""
    anota(bot, lector, "ACPM 130 mil", 130000, concepto="ACPM", categoria="combustible")
    aviso = enviado(bot, 1002)
    (m,) = mensajes(db_session)
    from app.modules.transporte.models import Viaje

    for v in db_session.scalars(select(Viaje)).all():
        v.estado = "finalizado"
    db_session.commit()
    llega(toca(DUENO_TG, f"dz2:{m.id.hex}", aviso, 1002))
    assert bot.enviados[-1]["texto"].endswith("\nAhora debe devolver $100.000.")


# ======================================================= U6: el cambio de valor
def test_el_cambio_de_valor_le_llega_al_dueno(escenario, db_session, bot, lector):
    """Pedro corrige el almuerzo de $23.000 a $32.000. Al dueño le llega un aviso nuevo,
    sin sonido, con el saldo de ahora, y su aviso viejo ya no muestra el saldo de antes
    (decía «Le quedan $77.000 de viáticos», que ya no era cierto)."""
    anota(bot, lector, "almuerzo 23 mil", 23000)
    aviso_viejo = enviado(bot, 1002)
    assert "Le quedan $77.000" in aviso_viejo["texto"]
    llega(mensaje(PEDRO_TG, "eran 32 mil", reply_to_message={"message_id": 1001}))
    pregunta = bot.enviados[-1]
    llega(toque(PEDRO_TG, pregunta["botones"][0][0]["callback_data"]))
    numero = escenario["viaje"]["numero"]
    nuevo = al_dueno(bot)[-1]
    assert nuevo["silencioso"] is True
    assert nuevo["texto"] == (
        f"Pedro Pérez · viaje #{numero}: cambió almuerzo $23.000 → $32.000\n"
        "Le quedan $68.000 de viáticos."
    )
    editado = [e for e in bot.ediciones if e.get("message_id") == 1002][-1]["texto"]
    assert "$77.000" not in editado
    assert editado.endswith("CAMBIADO por Pedro Pérez: almuerzo pasó de $23.000 a $32.000.")


def test_era_32_no_23_es_un_cambio_de_valor(escenario, db_session, bot, lector):
    """«era 32 no 23» como reply a «Anotado: almuerzo $23.000»: uno de los dos es el valor
    de ahora, el otro es el nuevo (antes salía la lista para quitar gastos)."""
    anota(bot, lector, "almuerzo 23 mil", 23000)
    llega(mensaje(PEDRO_TG, "era 32 no 23", reply_to_message={"message_id": 1001}))
    assert bot.enviados[-1]["texto"] == "¿Cambio almuerzo $23.000 por $32.000?"
    assert len(lector.llamadas) == 1


def test_el_otro_valor_se_escoge_bien():
    """Cuál de los dos tramos es el nuevo, con el valor de ahora en $23.000."""
    actual = Decimal("23000")
    assert anotador._el_otro_valor([32, 23], actual) == 32000
    assert anotador._el_otro_valor([23, 32], actual) == 32000
    assert anotador._el_otro_valor([32000, 23000], actual) == 32000
    assert anotador._el_otro_valor([23000, 32], actual) == 32
    assert anotador._el_otro_valor([15, 18], actual) is None  # ninguno es el de ahora
    assert anotador._el_otro_valor([23, 23000], actual) is None  # los dos lo son


# ================================================== la bandeja no sale dos veces
def test_el_barrido_no_manda_otra_vez_lo_que_el_hilo_esta_mandando(escenario, db_session, bot, lector, monkeypatch):
    """El anotador guardó la bandeja («Anotado» a Pedro y el aviso al dueño) y la está
    mandando; en ese momento corre el barrido. Antes los dos mandaban todo: dos «Anotado:
    almuerzo $15.000» (y Pedro podía deshacer el único gasto creyendo que quedó doble).
    Ahora cada entrada se reserva antes de salir: a cada uno le llega UNA vez."""
    original = bot.enviar
    corrio = []

    def enviar_y_barrer(chat_id, texto, *a, **kw):
        if not corrio:
            corrio.append(True)
            # El barrido corre mientras el hilo espera a Telegram (y ya pasaron 3 minutos).
            with TestingSessionLocal() as s:
                avisos.tarea_avisos_pendientes(s, datetime.now(timezone.utc) + timedelta(minutes=3))
        return original(chat_id, texto, *a, **kw)

    monkeypatch.setattr(bot, "enviar", enviar_y_barrer)
    lee(lector, (15000, "15 mil", "comida", "almuerzo"))
    llega(mensaje(PEDRO_TG, "almuerzo 15 mil"))
    assert corrio
    assert len([t for t in bot.a(PEDRO_TG) if t.startswith("Anotado")]) == 1
    assert len(al_dueno(bot)) == 1
    (m,) = mensajes(db_session)
    assert all(e["message_id"] is not None for e in m.avisos)
    assert m.avisos_pendientes is False


def test_el_barrido_no_toca_lo_recien_guardado(escenario, db_session, bot, lector):
    """Lo que se guardó hace menos de 2 minutos lo está mandando su hilo."""
    m = TelegramMensaje(
        empresa_id=escenario["vinculo"].empresa_id, vinculo_id=escenario["vinculo"].id, bot_id=1,
        update_id=99, chat_id=PEDRO_TG, telegram_message_id=5, fecha_mensaje=datetime.now(timezone.utc),
        clase="texto", resultado=RESULTADO_ANOTADO,
    )
    db_session.add(m)
    db_session.flush()
    avisos.agregar(m, [avisos.entrada(avisos.ROL_CONDUCTOR, PEDRO_TG, "Anotado: almuerzo $15.000")])
    db_session.commit()
    with TestingSessionLocal() as s:
        avisos.tarea_avisos_pendientes(s, datetime.now(timezone.utc))
    assert bot.a(PEDRO_TG) == []
    with TestingSessionLocal() as s:
        avisos.tarea_avisos_pendientes(s, datetime.now(timezone.utc) + timedelta(minutes=3))
    assert bot.a(PEDRO_TG) == ["Anotado: almuerzo $15.000"]


# ============================================ nada de red con candados tomados
def test_el_dueno_escoge_el_viaje_y_la_edicion_sale_despues_del_commit(
    client, base_datos, db_session, bot, lector, monkeypatch
):
    """[Anotar en #…]: la edición del aviso del dueño sale cuando la transacción ya terminó
    (antes se llamaba a Telegram con el vínculo y el mensaje bloqueados con FOR UPDATE)."""
    h = pedro_sin_viaje(client, base_datos, db_session)
    otro_viaje(client, h, "Cali")
    lee(lector, (15000, "15 mil", "comida", "almuerzo"))
    llega(mensaje(PEDRO_TG, "almuerzo 15 mil"))
    (aviso,) = al_dueno(bot)

    sesiones = []

    def abrir():
        sesion = TestingSessionLocal()
        sesiones.append(sesion)
        return sesion

    con_transaccion_abierta = []
    original = bot.editar

    def editar(*a, **kw):
        con_transaccion_abierta.append(any(x.in_transaction() for x in sesiones))
        return original(*a, **kw)

    monkeypatch.setattr(procesador, "abrir_sesion", abrir)
    monkeypatch.setattr(bot, "editar", editar)
    llega(toque(DUENO_TG, aviso["botones"][0][0]["callback_data"]))
    assert valores(db_session) == [15000]
    assert con_transaccion_abierta == [False]


# ==================================================== el bot apagado para la empresa
def test_con_el_bot_apagado_los_botones_no_mueven_plata(escenario, db_session, bot, lector, monkeypatch):
    """Si se quita la empresa de TELEGRAM_EMPRESAS_HABILITADAS, un [Sí] a una pregunta
    abierta ya no anota (antes seguía) y la pregunta no se da por vencida mientras tanto."""
    lee(lector, (15, "15", "comida", "almuerzo"))
    llega(mensaje(PEDRO_TG, "almuerzo 15"))
    (m,) = mensajes(db_session)
    monkeypatch.setattr(settings, "TELEGRAM_EMPRESAS_HABILITADAS", "")
    si = next(i for i, o in enumerate(m.pregunta["opciones"]) if o["sentido"] == "si")
    llega(toque(PEDRO_TG, f"pq:{m.id.hex}:{m.n_pregunta}:{si}"))
    assert bot.callbacks[-1] == {"id": bot.callbacks[-1]["id"], "alerta": True,
                                 "texto": textos.no_puedo_anotar_ahora()}
    assert gastos_vigentes(db_session) == []
    atrasar(db_session, m.id, updated_at=25)
    correr(barrido.tarea_preguntas_vencidas)
    assert recargar(db_session, m.id).resultado == RESULTADO_PREGUNTA
