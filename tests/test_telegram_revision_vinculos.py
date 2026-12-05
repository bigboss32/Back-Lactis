"""Lo que encontró la revisión en los vínculos del bot y quedó arreglado.

- El botón [Desvincular] solo le llega a quien puede desvincular.
- Abrir el enlace propio no deja al dueño sin avisos antes de confirmar que es suyo.
- «Pedro Perez» (sin tilde, escrito en el celular) y «Pedro Pérez» son el mismo conductor.
- El conductor que abre otra vez su enlace ya usado, o lo pega en el chat, sabe que ya
  está vinculado (antes: «Ese enlace no sirve…» o una lectura de Claude).
- Quien fue conductor y lo desvincularon no recibe «Todavía no está vinculado».
- Los avisos de la página respetan el sonido; un «sí» escrito a «¿Los anoto ahí?» no se
  lee como un gasto; un conductor desvinculado mientras se leía queda registrado.

Los valores se escriben a mano. Nada sale a internet: Telegram y Claude son falsos.
"""
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from app.core.fechas import hoy_colombia
from app.modules.notificaciones.models import Notificacion
from app.modules.telegram import anotador, barrido, procesador, textos, vinculos_service
from app.modules.telegram.models import (
    MOTIVO_VINCULO_INACTIVO,
    RESULTADO_NO_ANOTADO,
    VINCULO_ACTIVO,
    VINCULO_PENDIENTE,
    VINCULO_USUARIO,
    TelegramMensaje,
    TelegramVinculo,
)
from app.modules.telegram.vinculos_service import (
    CANJE_CONDUCTOR,
    CANJE_YA_VINCULADO,
    AvisoTelegram,
    canjear_codigo,
    duenos_para_avisar,
    viajes_en_curso_de,
)
from tests.conftest import auth_headers
from tests.test_telegram_anotar import escenario, gastos_vigentes, lee, mensajes  # noqa: F401
from tests.test_telegram_barrido import correr, sin_viaje, viaje_de_pedro  # noqa: F401
from tests.test_telegram_procesador import (  # noqa: F401 - bot y lector son fixtures
    BOT,
    DUENO_TG,
    PEDRO_TG,
    bot,
    lector,
    llega,
    mensaje,
    vincular_conductor,
    vincular_dueno,
)
from tests.test_telegram_vinculos import generar, usuario_con_rol
from tests.test_transporte import crear_vehiculo, crear_viaje

TG = "/api/v1/transporte/telegram"
CONSULTA_TG = 7005


def canjear(db, codigo, telegram_user_id, **kw):
    resultado = canjear_codigo(db, codigo, telegram_user_id=telegram_user_id, chat_id=telegram_user_id, **kw)
    db.commit()
    return resultado


# ===================================================== [Desvincular] (A7)
def test_el_boton_desvincular_solo_le_llega_a_quien_puede_desvincular(client, base_datos, db_session, bot):
    """Un dueño con rol Consulta recibe «Pedro Pérez vinculó su Telegram», pero sin el
    botón [Desvincular] (siempre le contestaba «Usted no puede desvincular a este
    conductor.») y con a quién pedírselo."""
    vincular_dueno(db_session, base_datos["empresa_a"], base_datos["admin_a"])
    consulta = usuario_con_rol(db_session, base_datos["empresa_a"], "Consulta", "solo.mira")
    vincular_dueno(db_session, base_datos["empresa_a"], consulta, telegram_user_id=CONSULTA_TG)
    h = auth_headers(client, "admin.a")
    resultado = canjear(db_session, generar(client, h, "Pedro Pérez")["codigo"], PEDRO_TG,
                        telegram_usuario="pedrito")
    assert resultado.resultado == CANJE_CONDUCTOR
    por_chat = {a.chat_id: a for a in resultado.avisos}
    assert por_chat[DUENO_TG].botones[0][0]["text"] == "Desvincular"
    assert por_chat[DUENO_TG].texto.endswith("Si no fue él, toque Desvincular.")
    assert por_chat[CONSULTA_TG].botones is None
    assert por_chat[CONSULTA_TG].texto == (
        "Pedro Pérez vinculó su Telegram (@pedrito) como conductor. Si no fue él, pídale a "
        "quien administra Lactis que lo desvincule."
    )


def test_el_cambio_de_telegram_queda_en_la_campanita(client, base_datos, db_session, bot):
    """A15: «el Telegram de Pedro cambió» pide acción, así que también queda en Lactis."""
    h = auth_headers(client, "admin.a")
    canjear(db_session, generar(client, h, "Pedro Pérez")["codigo"], PEDRO_TG)
    canjear(db_session, generar(client, h, "Pedro Pérez")["codigo"], 5002, telegram_usuario="nuevo")
    (nota,) = db_session.scalars(select(Notificacion)).all()
    assert nota.usuario_id == base_datos["admin_a"].id
    assert "cambió a @nuevo" in nota.mensaje


# ================================================== el Telegram propio (A8)
def test_abrir_el_enlace_propio_no_quita_los_avisos_hasta_confirmar(client, base_datos, db_session, bot):
    """El dueño tiene su Telegram activo y genera «Vincular mi Telegram». Otra persona abre
    el enlace: queda un pendiente, pero el Telegram del dueño SIGUE recibiendo los avisos.
    El dueño toca «No soy yo» y no pierde nada (antes se quedaba sin ningún Telegram)."""
    h = auth_headers(client, "admin.a")
    vincular_dueno(db_session, base_datos["empresa_a"], base_datos["admin_a"])
    codigo = client.post(f"{TG}/codigos/mio", headers=h).json()["codigo"]
    canjear(db_session, codigo, 8888, telegram_usuario="extrano")
    estados = sorted(v.estado for v in db_session.scalars(
        select(TelegramVinculo).where(TelegramVinculo.deleted_at.is_(None))).all())
    assert estados == [VINCULO_ACTIVO, VINCULO_PENDIENTE]
    assert [v.chat_id for v in duenos_para_avisar(db_session, base_datos["empresa_a"].id)] == [DUENO_TG]
    assert client.get(TG, headers=h).json()["mi_vinculo"]["estado"] == "pendiente"

    assert client.post(f"{TG}/vinculos/mio/desvincular", headers=h).status_code == 204  # «No soy yo»
    assert [v.chat_id for v in duenos_para_avisar(db_session, base_datos["empresa_a"].id)] == [DUENO_TG]
    assert client.get(TG, headers=h).json()["mi_vinculo"]["estado"] == "activo"


def test_al_confirmar_el_nuevo_se_cae_el_viejo_y_se_le_avisa(client, base_datos, db_session, bot):
    """Cambia de celular: al confirmar el Telegram nuevo, el viejo deja de recibir y se le
    dice a ese chat."""
    h = auth_headers(client, "admin.a")
    vincular_dueno(db_session, base_datos["empresa_a"], base_datos["admin_a"])
    enviados = []

    class Falso:
        def enviar(self, chat_id, texto, botones=None, responder_a=None, silencioso=False):
            enviados.append((chat_id, texto))

    import pytest

    mp = pytest.MonkeyPatch()
    mp.setattr(vinculos_service, "_nuevo_cliente", lambda: Falso())
    try:
        codigo = client.post(f"{TG}/codigos/mio", headers=h).json()["codigo"]
        canjear(db_session, codigo, 7777, telegram_usuario="celular_nuevo")
        assert client.post(f"{TG}/vinculos/mio/confirmar", headers=h).status_code == 200
    finally:
        mp.undo()
    assert [v.chat_id for v in duenos_para_avisar(db_session, base_datos["empresa_a"].id)] == [7777]
    assert (DUENO_TG, "Ya no le llegan aquí los avisos de Quesera A.") in enviados
    assert (7777, textos.dueno_confirmado()) in enviados


def test_si_ese_telegram_era_de_otro_usuario_el_otro_se_entera_en_lactis(client, base_datos, db_session, bot):
    """El Telegram 7001 traía los avisos de otro usuario de la empresa. El admin lo vincula
    como suyo: al confirmar, el del otro se cae y al otro le queda la notificación."""
    otro = usuario_con_rol(db_session, base_datos["empresa_a"], "Consulta", "otro.usuario")
    vincular_dueno(db_session, base_datos["empresa_a"], otro)
    h = auth_headers(client, "admin.a")
    codigo = client.post(f"{TG}/codigos/mio", headers=h).json()["codigo"]
    canjear(db_session, codigo, DUENO_TG, telegram_usuario="eldueno")
    # Hasta confirmar, el otro sigue recibiendo
    assert [v.usuario_id for v in duenos_para_avisar(db_session, base_datos["empresa_a"].id)] == [otro.id]
    assert client.post(f"{TG}/vinculos/mio/confirmar", headers=h).status_code == 200
    assert [v.usuario_id for v in duenos_para_avisar(db_session, base_datos["empresa_a"].id)] == [
        base_datos["admin_a"].id]
    nota = db_session.scalars(select(Notificacion).where(Notificacion.usuario_id == otro.id)).one()
    assert nota.mensaje == "Su Telegram @eldueno ya no le trae los avisos: lo vinculó otro usuario de la empresa."


# ================================================================ tildes (nombres)
def test_pedro_perez_sin_tilde_es_el_mismo_conductor(client, base_datos, db_session, bot, lector):
    """El dueño genera el enlace desde el celular escribiendo «Pedro Perez» y el viaje dice
    «Pedro Pérez». Antes cada gasto salía «No tiene un viaje en curso a su nombre»."""
    vincular_conductor(db_session, base_datos["empresa_a"], nombre="Pedro Perez")
    h = auth_headers(client, "admin.a")
    viaje = crear_viaje(client, h, crear_vehiculo(client, h)["id"], conductor_nombre="Pedro Pérez",
                        fecha_salida=hoy_colombia().isoformat(), origen="San José", destino="Bogotá")
    vinculo = db_session.scalars(select(TelegramVinculo)).one()
    assert [str(v.id) for v in viajes_en_curso_de(db_session, vinculo)] == [viaje["id"]]
    lee(lector, (15000, "15 mil", "comida", "almuerzo"))
    llega(mensaje(PEDRO_TG, "almuerzo 15 mil"))
    assert [int(g.valor) for g in gastos_vigentes(db_session)] == [15000]


def test_un_codigo_sin_tilde_reemplaza_al_vinculo_con_tilde(client, base_datos, db_session, bot):
    """A7: con «Pedro Pérez» vinculado, un enlace para «pedro perez» es el mismo conductor:
    el canje da de baja el viejo (antes quedaban DOS vínculos activos)."""
    h = auth_headers(client, "admin.a")
    canjear(db_session, generar(client, h, "Pedro Pérez")["codigo"], PEDRO_TG)
    creado = generar(client, h, "pedro perez")
    assert creado["ya_vinculado"] is True
    canjear(db_session, creado["codigo"], 5002)
    vivos = db_session.scalars(select(TelegramVinculo).where(TelegramVinculo.deleted_at.is_(None))).all()
    assert [v.telegram_user_id for v in vivos] == [5002]


# ====================================================== el enlace ya usado (U2)
def test_el_conductor_que_abre_otra_vez_su_enlace_sabe_que_ya_esta(client, base_datos, db_session, bot):
    """Pedro ya quedó vinculado y vuelve a abrir el enlace de WhatsApp «a ver si quedó».
    Antes: «Ese enlace no sirve: ya se usó…» y lo mandaba a pedir otro."""
    h = auth_headers(client, "admin.a")
    codigo = generar(client, h, "Pedro Pérez")["codigo"]
    canjear(db_session, codigo, PEDRO_TG)
    otra_vez = canjear(db_session, codigo, PEDRO_TG)
    assert otra_vez.resultado == CANJE_YA_VINCULADO
    assert otra_vez.respuesta == "Ya está vinculado a Quesera A. Mándeme los gastos aquí."
    assert otra_vez.teclado_fijo is True
    # Otro Telegram con ese mismo enlace: ese sí no sirve
    assert canjear(db_session, codigo, 5009).respuesta == textos.codigo_invalido()


def test_el_conductor_que_pega_su_enlace_no_gasta_una_lectura(client, base_datos, db_session, bot, lector):
    """Pegó el enlace en el chat: se contesta que ya está vinculado, sin leerlo con Claude
    como si fuera un gasto."""
    import tests.test_telegram_vinculos  # noqa: F401 - el generar usa la API

    vincular_dueno(db_session, base_datos["empresa_a"], base_datos["admin_a"])
    h = auth_headers(client, "admin.a")
    codigo = generar(client, h, "Pedro Pérez")["codigo"]
    llega(mensaje(PEDRO_TG, f"/start {codigo}"))
    llega(mensaje(PEDRO_TG, f"https://t.me/{BOT}?start={codigo}"))
    assert lector.llamadas == []
    assert bot.a(PEDRO_TG)[-1] == "Ya está vinculado a Quesera A. Mándeme los gastos aquí."
    assert bot.enviados[-1]["teclado"] is not None


# ============================================ el conductor desvinculado escribe (U2)
def test_el_desvinculado_no_recibe_todavia_no_esta_vinculado(base_datos, db_session, bot, lector):
    """Pedro fue conductor y lo desvincularon. Escribe: «Ya no está vinculado a Quesera A…»
    (antes «Todavía no está vinculado», que no es cierto). Y lo que se le contestó cuando
    era conductor no cuenta para el tope de 3 respuestas: antes su segundo mensaje quedaba
    sin respuesta."""
    vinculo = vincular_conductor(db_session, base_datos["empresa_a"])
    for texto in ("Cuánto me queda", "Cuánto me queda", "Cuánto me queda"):
        llega(mensaje(PEDRO_TG, texto))
    vinculo.deleted_at = datetime.now(timezone.utc)
    vinculo.motivo_baja = "desvinculado"
    db_session.commit()
    antes = len(bot.a(PEDRO_TG))
    llega(mensaje(PEDRO_TG, "almuerzo 15 mil"))
    llega(mensaje(PEDRO_TG, "almuerzo 15 mil"))
    assert bot.a(PEDRO_TG)[antes:] == [
        "Ya no está vinculado a Quesera A. Si fue un error, pídale al dueño un enlace nuevo."
    ] * 2
    assert lector.llamadas == []


# ===================================================== los avisos de la página
def test_los_avisos_de_la_pagina_respetan_el_sonido(monkeypatch, bot):
    """`mandar_avisos` (el router) mandaba todo con sonido aunque el aviso dijera que no."""
    mandados = []

    class Falso:
        def enviar(self, chat_id, texto, botones=None, responder_a=None, silencioso=False):
            mandados.append((chat_id, silencioso))

    monkeypatch.setattr(vinculos_service, "_nuevo_cliente", lambda: Falso())
    vinculos_service.mandar_avisos([AvisoTelegram(1, "a", con_sonido=False), AvisoTelegram(2, "b")])
    assert mandados == [(1, True), (2, False)]


# =================================================== «¿Los anoto ahí?» escrito (U7)
def test_si_escrito_a_los_anoto_ahi_no_se_lee_como_gasto(sin_viaje, db_session, bot, lector):  # noqa: F811
    """El barrido le preguntó «¿Los anoto ahí?» con botones. Pedro escribe «sí»: no se le
    lee a Claude como un gasto nuevo; se le pide que toque el botón."""
    viaje_de_pedro(sin_viaje["client"], sin_viaje["h"])
    correr(barrido.tarea_gastos_sin_anotar)
    llamadas = len(lector.llamadas)
    llega(mensaje(PEDRO_TG, "sí"))
    assert len(lector.llamadas) == llamadas
    assert bot.a(PEDRO_TG)[-1] == textos.toque_un_boton()
    assert gastos_vigentes(db_session) == []


# =========================================== desvinculado mientras Claude leía
def test_desvinculado_mientras_se_leia_queda_registrado_sin_respuesta(escenario, db_session, bot, lector, monkeypatch):  # noqa: F811
    """Lo desvincularon justo mientras Claude leía su mensaje: no se anota nada, no se le
    contesta nada, y el mensaje queda registrado como no anotado (antes no quedaba rastro)."""
    lee(lector, (15000, "15 mil", "comida", "almuerzo"))
    original = anotador._tomar_vinculo

    def desvinculado(db, vinculo_id):
        v = original(db, vinculo_id)
        v.deleted_at = datetime.now(timezone.utc)
        return v

    monkeypatch.setattr(anotador, "_tomar_vinculo", desvinculado)
    llega(mensaje(PEDRO_TG, "almuerzo 15 mil"))
    (m,) = mensajes(db_session)
    assert (m.resultado, m.motivo) == (RESULTADO_NO_ANOTADO, MOTIVO_VINCULO_INACTIVO)
    assert gastos_vigentes(db_session) == []
    assert bot.a(PEDRO_TG) == []
    assert procesador is not None and VINCULO_USUARIO and TelegramMensaje and timedelta


# ===================================== lo que no se pudo anotar llega a la campanita (A15)
def test_sin_ia_queda_en_la_campanita_una_vez_al_dia(base_datos, db_session, bot, lector, monkeypatch):
    """Sin la llave de Claude, Pedro manda dos gastos. Si ningún dueño tiene Telegram,
    nadie se enteraba: ahora queda UNA notificación en Lactis por día."""
    from app.core.config import settings

    monkeypatch.setattr(settings, "ANTHROPIC_API_KEY", "")
    vincular_conductor(db_session, base_datos["empresa_a"])
    llega(mensaje(PEDRO_TG, "almuerzo 15 mil"))
    llega(mensaje(PEDRO_TG, "peaje 12500"))
    (nota,) = db_session.scalars(select(Notificacion)).all()
    assert nota.usuario_id == base_datos["admin_a"].id
    assert nota.referencia == f"tg:sin_ia:{hoy_colombia().isoformat()}:{base_datos['admin_a'].id}"


def test_suscripcion_bloqueada_queda_en_la_campanita(base_datos, db_session, bot, lector):
    vincular_conductor(db_session, base_datos["empresa_a"])
    base_datos["empresa_a"].deleted_at = datetime.now(timezone.utc)
    db_session.commit()
    llega(mensaje(PEDRO_TG, "almuerzo 15 mil"))
    assert len(db_session.scalars(select(Notificacion)).all()) == 1


# ============================================================ arranque (pendiente 7)
def test_la_app_arranca_sin_anthropic_sin_segno_y_sin_llaves():
    """Importar app.main con anthropic y segno sin instalar y sin las llaves del bot ni de
    Claude: la app arranca; solo el bot queda sin leer."""
    import os
    import subprocess
    import sys
    from pathlib import Path

    codigo = (
        "import sys\n"
        "sys.modules['anthropic'] = None\n"
        "sys.modules['segno'] = None\n"
        "import app.main\n"
        "print('ok')\n"
    )
    entorno = {**os.environ, "ANTHROPIC_API_KEY": "", "TELEGRAM_BOT_TOKEN": "",
               "TELEGRAM_WEBHOOK_SECRET": "", "TELEGRAM_BOT_USERNAME": ""}
    salida = subprocess.run([sys.executable, "-c", codigo], cwd=Path(__file__).resolve().parents[1],
                            capture_output=True, text=True, env=entorno)
    assert salida.returncode == 0, salida.stderr[-800:]
    assert salida.stdout.strip().endswith("ok")


# ================================================ ronda 2: campanita y «Sus avisos»
def test_la_campanita_del_cambio_de_telegram_respeta_quien_puede_desvincular(client, base_datos, db_session, bot):
    """A15 del cambio de Telegram (A7): al administrador, que sí puede desvincular, la
    campanita no le dice «pídale a quien administra Lactis»; a quien solo consulta, sí."""
    consulta = usuario_con_rol(db_session, base_datos["empresa_a"], "Consulta", "solo.mira")
    h = auth_headers(client, "admin.a")
    canjear(db_session, generar(client, h, "Pedro Pérez")["codigo"], PEDRO_TG)
    canjear(db_session, generar(client, h, "Pedro Pérez")["codigo"], 5002, telegram_usuario="nuevo")
    notas = {n.usuario_id: n.mensaje for n in db_session.scalars(select(Notificacion)).all()}
    assert notas[base_datos["admin_a"].id] == (
        "El Telegram de Pedro Pérez cambió a @nuevo. Si no fue él, desvincúlelo en Lactis."
    )
    assert notas[consulta.id] == (
        "El Telegram de Pedro Pérez cambió a @nuevo. Si no fue él, pídale a quien administra "
        "Lactis que lo desvincule."
    )


def _activo_y_pendiente(client, db_session, base_datos):
    """El admin tiene su Telegram activo (7001) y alguien abrió su enlace propio (8888)."""
    h = auth_headers(client, "admin.a")
    activo = vincular_dueno(db_session, base_datos["empresa_a"], base_datos["admin_a"])
    codigo = client.post(f"{TG}/codigos/mio", headers=h).json()["codigo"]
    pendiente_id = canjear(db_session, codigo, 8888, telegram_usuario="extrano").vinculo_id
    return h, activo.id, pendiente_id


def test_con_un_pendiente_la_pagina_tambien_recibe_el_activo(client, base_datos, db_session, bot):
    """F16: el pendiente convive con el activo. La página recibe los dos: el pendiente en
    `mi_vinculo` (como antes) y el que trae los avisos en `mi_vinculo_activo`."""
    h, activo_id, pendiente_id = _activo_y_pendiente(client, db_session, base_datos)
    e = client.get(TG, headers=h).json()
    assert e["mi_vinculo"]["id"] == str(pendiente_id)
    assert e["mi_vinculo"]["estado"] == "pendiente"
    assert e["mi_vinculo"]["confirmar_antes_de"] is not None
    assert e["mi_vinculo_activo"]["id"] == str(activo_id)
    assert e["mi_vinculo_activo"]["estado"] == "activo"
    assert e["mi_vinculo_activo"]["telegram_usuario"] == "eldueno"
    assert e["mi_vinculo_activo"]["confirmar_antes_de"] is None


def test_sin_pendiente_el_activo_va_en_los_dos_campos(client, base_datos, db_session, bot):
    h = auth_headers(client, "admin.a")
    activo = vincular_dueno(db_session, base_datos["empresa_a"], base_datos["admin_a"])
    e = client.get(TG, headers=h).json()
    assert e["mi_vinculo"]["id"] == e["mi_vinculo_activo"]["id"] == str(activo.id)


def test_solo_pendiente_no_hay_activo(client, base_datos, db_session, bot):
    h = auth_headers(client, "admin.a")
    codigo = client.post(f"{TG}/codigos/mio", headers=h).json()["codigo"]
    canjear(db_session, codigo, 8888)
    e = client.get(TG, headers=h).json()
    assert e["mi_vinculo"]["estado"] == "pendiente"
    assert e["mi_vinculo_activo"] is None


def test_cambiar_los_avisos_con_un_pendiente_cambia_el_activo(client, base_datos, db_session, bot):
    """Antes cambiaba el pendiente y el Telegram que de verdad recibe seguía igual."""
    h, activo_id, pendiente_id = _activo_y_pendiente(client, db_session, base_datos)
    r = client.patch(f"{TG}/vinculos/mio", json={"avisos_modo": "resumen"}, headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["id"] == str(activo_id)
    assert r.json()["avisos_modo"] == "resumen"
    db_session.expire_all()
    assert db_session.get(TelegramVinculo, activo_id).avisos_modo == "resumen"
    # El pendiente también: si lo confirma, la preferencia no se pierde.
    assert db_session.get(TelegramVinculo, pendiente_id).avisos_modo == "resumen"


def test_el_pendiente_nace_con_la_preferencia_del_activo(client, base_datos, db_session, bot):
    h = auth_headers(client, "admin.a")
    activo = vincular_dueno(db_session, base_datos["empresa_a"], base_datos["admin_a"])
    activo.avisos_modo = "ninguno"
    db_session.commit()
    codigo = client.post(f"{TG}/codigos/mio", headers=h).json()["codigo"]
    pendiente_id = canjear(db_session, codigo, 8888).vinculo_id
    db_session.expire_all()
    assert db_session.get(TelegramVinculo, pendiente_id).avisos_modo == "ninguno"


def test_dejar_de_recibir_con_un_pendiente_quita_el_activo(client, base_datos, db_session, bot):
    """«Dejar de recibir» apunta al Telegram que recibe (por su id), no al pendiente."""
    h, activo_id, pendiente_id = _activo_y_pendiente(client, db_session, base_datos)
    r = client.post(f"{TG}/vinculos/mio/desvincular", params={"vinculo_id": str(activo_id)}, headers=h)
    assert r.status_code == 204, r.text
    db_session.expire_all()
    assert db_session.get(TelegramVinculo, activo_id).deleted_at is not None
    assert db_session.get(TelegramVinculo, pendiente_id).deleted_at is None
    e = client.get(TG, headers=h).json()
    assert e["mi_vinculo"]["id"] == str(pendiente_id)
    assert e["mi_vinculo_activo"] is None


def test_no_soy_yo_quita_el_pendiente_y_no_el_activo(client, base_datos, db_session, bot):
    h, activo_id, pendiente_id = _activo_y_pendiente(client, db_session, base_datos)
    r = client.post(f"{TG}/vinculos/mio/desvincular", params={"vinculo_id": str(pendiente_id)}, headers=h)
    assert r.status_code == 204, r.text
    db_session.expire_all()
    assert db_session.get(TelegramVinculo, pendiente_id).deleted_at is not None
    assert db_session.get(TelegramVinculo, activo_id).deleted_at is None


def test_no_soy_yo_sobre_un_pendiente_que_ya_no_esta_no_quita_el_activo(client, base_datos, db_session, bot):
    """El pendiente ya se cayó (otra pestaña, o el barrido de los 30 minutos). «No soy yo»
    con su id contesta 404 y el Telegram activo sigue recibiendo (antes se lo quitaba)."""
    h, activo_id, pendiente_id = _activo_y_pendiente(client, db_session, base_datos)
    assert client.post(f"{TG}/vinculos/mio/desvincular", params={"vinculo_id": str(pendiente_id)},
                       headers=h).status_code == 204
    r = client.post(f"{TG}/vinculos/mio/desvincular", params={"vinculo_id": str(pendiente_id)}, headers=h)
    assert r.status_code == 404, r.text
    db_session.expire_all()
    assert db_session.get(TelegramVinculo, activo_id).deleted_at is None


def test_desvincular_por_id_no_toca_el_telegram_de_otro_usuario(client, base_datos, db_session, bot):
    otro = usuario_con_rol(db_session, base_datos["empresa_a"], "Consulta", "otro.usuario")
    ajeno = vincular_dueno(db_session, base_datos["empresa_a"], otro, telegram_user_id=7444)
    h = auth_headers(client, "admin.a")
    vincular_dueno(db_session, base_datos["empresa_a"], base_datos["admin_a"])
    r = client.post(f"{TG}/vinculos/mio/desvincular", params={"vinculo_id": str(ajeno.id)}, headers=h)
    assert r.status_code == 404, r.text
    db_session.expire_all()
    assert db_session.get(TelegramVinculo, ajeno.id).deleted_at is None


def test_confirmar_un_pendiente_que_ya_no_esta_no_dice_que_quedo(client, base_datos, db_session, bot):
    """Confirmar con el id de un pendiente que ya se cayó: 404, no «listo» con el activo."""
    h, activo_id, pendiente_id = _activo_y_pendiente(client, db_session, base_datos)
    assert client.post(f"{TG}/vinculos/mio/desvincular", params={"vinculo_id": str(pendiente_id)},
                       headers=h).status_code == 204
    r = client.post(f"{TG}/vinculos/mio/confirmar", params={"vinculo_id": str(pendiente_id)}, headers=h)
    assert r.status_code == 404, r.text


def test_confirmar_por_id_el_pendiente(client, base_datos, db_session, bot):
    h, activo_id, pendiente_id = _activo_y_pendiente(client, db_session, base_datos)
    r = client.post(f"{TG}/vinculos/mio/confirmar", params={"vinculo_id": str(pendiente_id)}, headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["id"] == str(pendiente_id) and r.json()["estado"] == "activo"
    # Doble clic: el mismo id, ya activo, no hace nada.
    r = client.post(f"{TG}/vinculos/mio/confirmar", params={"vinculo_id": str(pendiente_id)}, headers=h)
    assert r.status_code == 200, r.text
    db_session.expire_all()
    assert db_session.get(TelegramVinculo, activo_id).deleted_at is not None
    e = client.get(TG, headers=h).json()
    assert e["mi_vinculo"]["id"] == e["mi_vinculo_activo"]["id"] == str(pendiente_id)
