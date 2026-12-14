"""RESPUESTAS EN VOZ (ElevenLabs): si el conductor manda una nota de voz, el bot le
contesta con el texto (y sus botones) y DESPUÉS en voz.

Lo que se mide:
  · las cifras se dicen en palabras, bien dichas en español («veintiún mil pesos», «un
    millón de pesos», «ciento un mil»), y las fechas y los números de viaje se dicen
    como se hablan;
  · a ElevenLabs no le llega el nombre de la empresa ni el del conductor;
  · la voz sale solo si lo que se contesta es una nota de voz, una vez, después del
    texto, y nunca estorba: sin llave, sin cupo, con ElevenLabs caído o con Telegram que
    no la recibe, el texto sale igual y el update queda procesado;
  · el cupo diario de caracteres por empresa se cobra antes y se devuelve si la voz no
    se hizo;
  · el cliente de Telegram la manda como sendVoice multipart, y la llave de ElevenLabs
    nunca sale en un error.
"""
from __future__ import annotations

import json
from decimal import Decimal

import httpx
import pytest
from sqlalchemy import select

from app.core.config import settings
from app.core.fechas import hoy_colombia
from app.modules.telegram import habla, procesador, voz
from app.modules.telegram.cliente import TelegramClient, TelegramError
from app.modules.telegram.models import UPDATE_PROCESADO, HablaConsumo, TelegramUpdate
from tests.test_telegram_anotar import escenario, lee  # noqa: F401
from tests.test_telegram_procesador import (  # noqa: F401
    BOT_ID,
    DUENO_TG,
    PEDRO_TG,
    bot,
    lector,
    llega,
    mensaje,
)

OGG = b"OggS" + b"\x00" * 60
LLAVE = "llave-de-elevenlabs-que-no-sale"


# ================================================================ cifras en palabras
@pytest.mark.parametrize(
    "valor, dicho",
    [
        (1, "un peso"),
        (15, "quince pesos"),
        (21, "veintiún pesos"),
        (31, "treinta y un pesos"),
        (100, "cien pesos"),
        (101, "ciento un pesos"),
        (1000, "mil pesos"),
        (1500, "mil quinientos pesos"),
        (21000, "veintiún mil pesos"),
        (45500, "cuarenta y cinco mil quinientos pesos"),
        (100000, "cien mil pesos"),
        (101000, "ciento un mil pesos"),
        (1_000_000, "un millón de pesos"),
        (1_023_600, "un millón veintitrés mil seiscientos pesos"),
        (2_000_000, "dos millones de pesos"),
        (21_500_000, "veintiún millones quinientos mil pesos"),
        (Decimal("19500.50"), "diecinueve mil quinientos pesos con cincuenta centavos"),
        (-3000, "menos tres mil pesos"),
    ],
)
def test_las_cifras_se_dicen_en_palabras(valor, dicho):
    assert habla.pesos_en_palabras(valor) == dicho


def test_cero_y_las_cifras_enormes():
    assert habla.numero_en_palabras(0) == "cero"
    assert habla.numero_en_palabras(10**12) == str(10**12)


# ================================================================ el texto que se dice
def test_la_confirmacion_se_dice_sin_signos_ni_cifras_con_puntos():
    texto = (
        "Entendí: almuerzo $15.000 (ayer) – Puerto Boyacá. Anotado en el viaje #4.\n"
        "Le quedan $85.000 de viáticos."
    )
    assert habla.texto_para_hablar(texto) == (
        "Entendí: almuerzo quince mil pesos, ayer, Puerto Boyacá. Anotado en el viaje número 4. "
        "Le quedan ochenta y cinco mil pesos de viáticos."
    )


def test_cada_renglon_es_una_frase_y_las_vinetas_no_se_leen():
    texto = "Entendí:\n• peaje $12.300\n• almuerzo $18.000 (el 3 dic)\nAnotado."
    assert habla.texto_para_hablar(texto) == (
        "Entendí: peaje doce mil trescientos pesos. Almuerzo dieciocho mil pesos, el 3 de diciembre. "
        "Anotado."
    )


def test_ni_emojis_ni_comillas_ni_flechas():
    dicho = habla.texto_para_hablar("✅ Viaje #3, Bogotá → Puerto Boyacá: «listo»")
    assert dicho == "Viaje número 3, Bogotá a Puerto Boyacá: listo."


def test_las_cifras_sin_signo_tambien_y_los_numeros_sueltos_quedan():
    assert habla.texto_para_hablar("Van 12.500 y 3 recibos") == "Van doce mil quinientos y 3 recibos."


def test_el_nombre_de_la_empresa_no_se_dice():
    texto = "Lleva $45.500 puestos de su bolsillo: Quesera El Prado se los debe."
    dicho = habla.texto_para_hablar(texto, quitar=["Quesera El Prado S.A.S.", "Quesera El Prado"])
    assert dicho == "Lleva cuarenta y cinco mil quinientos pesos puestos de su bolsillo: la empresa se los debe."


def test_el_nombre_del_conductor_se_calla_y_no_queda_una_coma_suelta():
    dicho = habla.texto_para_hablar("Listo, Pedro. Pedrosa queda igual.", callar=["Pedro Pérez", "Pedro"])
    assert dicho == "Listo. Pedrosa queda igual."


def test_una_respuesta_larga_se_corta_al_final_de_una_frase():
    texto = " ".join(f"Frase número {i} del resumen de hoy." for i in range(60))
    dicho = habla.texto_para_hablar(texto)
    assert len(dicho) <= habla.MAX_CARACTERES_POR_RESPUESTA
    assert dicho.endswith(".")


# ================================================================ ElevenLabs
def _con_transporte(monkeypatch, handler):
    monkeypatch.setattr(habla, "_transporte", httpx.MockTransport(handler))
    monkeypatch.setattr(settings, "ELEVENLABS_API_KEY", LLAVE)
    monkeypatch.setattr(settings, "ELEVENLABS_VOZ_ID", "voz123")
    monkeypatch.setattr(settings, "ELEVENLABS_MODELO", "eleven_flash_v2_5")


def test_sintetizar_pide_ogg_en_espanol_con_la_llave_en_el_encabezado(monkeypatch):
    pedidos: list[httpx.Request] = []

    def handler(peticion: httpx.Request) -> httpx.Response:
        pedidos.append(peticion)
        return httpx.Response(200, content=OGG, headers={"content-type": "audio/ogg"})

    _con_transporte(monkeypatch, handler)
    assert habla.sintetizar("hola") == OGG
    (p,) = pedidos
    assert p.url.path == "/v1/text-to-speech/voz123"
    assert p.url.params["output_format"] == "opus_48000_64"
    assert p.headers["xi-api-key"] == LLAVE
    assert LLAVE not in str(p.url)
    assert json.loads(p.content) == {
        "text": "hola", "model_id": "eleven_flash_v2_5", "language_code": "es",
        "voice_settings": habla.AJUSTES_DE_VOZ,
    }
    assert 0.5 <= habla.AJUSTES_DE_VOZ["stability"] <= 0.8 and habla.AJUSTES_DE_VOZ["style"] == 0


def test_a_multilingual_v2_no_se_le_manda_el_idioma(monkeypatch):
    """ElevenLabs no admite `language_code` en Multilingual v2: mandárselo puede dejar al
    bot sin voz. Solo va a los modelos que lo admiten."""
    pedidos: list[httpx.Request] = []

    def handler(peticion: httpx.Request) -> httpx.Response:
        pedidos.append(peticion)
        return httpx.Response(200, content=OGG, headers={"content-type": "audio/ogg"})

    _con_transporte(monkeypatch, handler)
    monkeypatch.setattr(settings, "ELEVENLABS_MODELO", "eleven_multilingual_v2")
    assert habla.sintetizar("hola") == OGG
    assert json.loads(pedidos[0].content) == {
        "text": "hola", "model_id": "eleven_multilingual_v2", "voice_settings": habla.AJUSTES_DE_VOZ,
    }
    # Vacío: el modelo por defecto, tampoco con idioma
    monkeypatch.setattr(settings, "ELEVENLABS_MODELO", "  ")
    habla.sintetizar("hola")
    assert "language_code" not in json.loads(pedidos[1].content)
    assert json.loads(pedidos[1].content)["model_id"] == "eleven_multilingual_v2"
    for modelo in ("eleven_flash_v2_5", "eleven_turbo_v2_5", "eleven_v3"):
        assert habla.admite_idioma(modelo), modelo
    for modelo in ("eleven_multilingual_v2", "eleven_monolingual_v1", "eleven_multilingual_v1", ""):
        assert not habla.admite_idioma(modelo), modelo


def test_el_modelo_por_defecto_es_el_estable_en_espanol():
    from app.core.config import Settings

    assert Settings.model_fields["ELEVENLABS_MODELO"].default == "eleven_multilingual_v2"


def test_un_error_de_elevenlabs_no_lleva_la_llave(monkeypatch):
    def handler(peticion):
        return httpx.Response(401, json={"detail": {"status": "quota_exceeded", "message": LLAVE}})

    _con_transporte(monkeypatch, handler)
    with pytest.raises(habla.HablaFallida) as exc:
        habla.sintetizar("hola")
    assert "401" in str(exc.value) and "quota_exceeded" in str(exc.value)
    assert LLAVE not in str(exc.value)


def test_si_no_devuelve_ogg_no_sirve(monkeypatch):
    _con_transporte(monkeypatch, lambda p: httpx.Response(200, content=b"ID3mp3"))
    with pytest.raises(habla.HablaFallida):
        habla.sintetizar("hola")


def test_la_red_caida_es_habla_fallida(monkeypatch):
    def handler(peticion):
        raise httpx.ConnectError("sin red")

    _con_transporte(monkeypatch, handler)
    with pytest.raises(habla.HablaFallida):
        habla.sintetizar("hola")


def test_sin_llave_no_se_llama(monkeypatch):
    monkeypatch.setattr(settings, "ELEVENLABS_API_KEY", "")
    assert settings.habla_configurada is False
    with pytest.raises(habla.HablaFallida):
        habla.sintetizar("hola")


# ================================================================ sendVoice
def test_enviar_voz_va_como_multipart_con_el_audio(monkeypatch):
    monkeypatch.setattr(settings, "TELEGRAM_BOT_TOKEN", "123:token-de-prueba")
    pedidos: list[httpx.Request] = []

    def handler(peticion: httpx.Request) -> httpx.Response:
        pedidos.append(peticion)
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 55}})

    cliente = TelegramClient(transport=httpx.MockTransport(handler))
    assert cliente.enviar_voz(777, OGG, responder_a=9, silencioso=True) == 55
    (p,) = pedidos
    assert p.url.path.endswith("/sendVoice")
    assert p.headers["content-type"].startswith("multipart/form-data")
    cuerpo = p.content
    assert OGG in cuerpo and b'name="voice"' in cuerpo
    assert b'name="chat_id"\r\n\r\n777' in cuerpo
    assert b'name="disable_notification"\r\n\r\ntrue' in cuerpo
    assert b'"message_id": 9' in cuerpo and b"allow_sending_without_reply" in cuerpo


# ================================================================ en el bot
@pytest.fixture()
def con_voz(monkeypatch, bot):
    """ElevenLabs «configurado»: la voz no sale a la red; queda lo que se dijo y cuándo
    (cuántos textos se habían mandado ya)."""
    monkeypatch.setattr(settings, "ELEVENLABS_API_KEY", LLAVE)
    monkeypatch.setattr(settings, "ELEVENLABS_VOZ_ID", "voz123")
    monkeypatch.setattr(settings, "HABLA_MAX_CARACTERES_DIA_EMPRESA", 6000)
    dichos: list[str] = []
    voces: list[dict] = []

    def sintetizar(texto):
        dichos.append(texto)
        return OGG

    def enviar_voz(chat_id, audio, responder_a=None, *, silencioso=False):
        voces.append({"chat_id": chat_id, "audio": audio, "silencioso": silencioso,
                      "textos_antes": len(bot.enviados)})
        return 5000 + len(voces)

    monkeypatch.setattr(habla, "sintetizar", sintetizar)
    bot.enviar_voz = enviar_voz
    return {"dichos": dichos, "voces": voces}


def _nota_de_voz(monkeypatch, transcripcion="almuerzo quince mil"):
    monkeypatch.setattr(settings, "OPENAI_API_KEY", "llave-falsa")
    monkeypatch.setattr(voz, "transcribir", lambda audio, mime, **kw: voz.Transcripcion(transcripcion, 5))


def _llega_voz(bot, file_id="V1"):
    bot.archivos[file_id] = b"o" * 100
    datos = mensaje(PEDRO_TG, None, voice={"file_id": file_id, "file_unique_id": f"U{file_id}",
                                          "duration": 5, "file_size": 100, "mime_type": "audio/ogg"})
    return datos, llega(datos)


def _caracteres(db) -> int:
    db.expire_all()
    return sum(c.caracteres for c in db.scalars(select(HablaConsumo)).all())


def test_a_una_nota_de_voz_se_le_contesta_con_el_texto_y_despues_en_voz(
    escenario, db_session, bot, lector, con_voz, monkeypatch
):
    _nota_de_voz(monkeypatch)
    lee(lector, (15000, "quince mil", "comida", "almuerzo"))
    _, estado = _llega_voz(bot)
    assert estado == UPDATE_PROCESADO

    (texto,) = bot.a(PEDRO_TG)
    assert "Anotado" in texto and "$15.000" in texto
    # Una sola voz, al conductor, sin sonido, DESPUÉS de su texto (el del dueño no se dice)
    (v,) = con_voz["voces"]
    assert v["chat_id"] == PEDRO_TG and v["audio"] == OGG and v["silencioso"] is True
    indice_texto = next(i for i, e in enumerate(bot.enviados) if e["chat_id"] == PEDRO_TG)
    assert v["textos_antes"] > indice_texto
    (dicho,) = con_voz["dichos"]
    assert "quince mil pesos" in dicho and "ochenta y cinco mil pesos" in dicho
    assert "$" not in dicho and "Quesera A" not in dicho
    # El cupo cobró exactamente lo que se dijo
    assert _caracteres(db_session) == len(dicho)


def test_cuanto_me_queda_por_voz_tambien_se_contesta_en_voz(
    escenario, db_session, bot, lector, con_voz, monkeypatch
):
    _nota_de_voz(monkeypatch, "cuánto me queda")
    lee(lector, tipo="consulta_saldo")
    _llega_voz(bot, "V2")
    (texto,) = bot.a(PEDRO_TG)
    (dicho,) = con_voz["dichos"]
    assert "cien mil pesos" in dicho and "$" not in dicho and "$100.000" in texto
    assert len(con_voz["voces"]) == 1


def test_a_un_texto_no_se_le_contesta_en_voz(escenario, db_session, bot, lector, con_voz):
    lee(lector, (15000, "15 mil", "comida", "almuerzo"))
    llega(mensaje(PEDRO_TG, "almuerzo 15 mil"))
    assert len(bot.a(PEDRO_TG)) == 1
    assert con_voz["voces"] == [] and con_voz["dichos"] == []
    assert _caracteres(db_session) == 0


def test_sin_llave_de_elevenlabs_todo_sigue_igual(escenario, db_session, bot, lector, con_voz, monkeypatch):
    monkeypatch.setattr(settings, "ELEVENLABS_API_KEY", "")
    _nota_de_voz(monkeypatch)
    lee(lector, (15000, "quince mil", "comida", "almuerzo"))
    _, estado = _llega_voz(bot, "V3")
    assert estado == UPDATE_PROCESADO and len(bot.a(PEDRO_TG)) == 1
    assert con_voz["voces"] == []


def test_sin_cupo_no_hay_voz_y_no_se_cobra(escenario, db_session, bot, lector, con_voz, monkeypatch):
    monkeypatch.setattr(settings, "HABLA_MAX_CARACTERES_DIA_EMPRESA", 10)
    _nota_de_voz(monkeypatch)
    lee(lector, (15000, "quince mil", "comida", "almuerzo"))
    _, estado = _llega_voz(bot, "V4")
    assert estado == UPDATE_PROCESADO and len(bot.a(PEDRO_TG)) == 1
    assert con_voz["voces"] == [] and con_voz["dichos"] == []
    assert _caracteres(db_session) == 0


def test_si_elevenlabs_falla_el_cupo_se_devuelve(escenario, db_session, bot, lector, con_voz, monkeypatch):
    def falla(texto):
        raise habla.HablaFallida("HTTP 500")

    monkeypatch.setattr(habla, "sintetizar", falla)
    _nota_de_voz(monkeypatch)
    lee(lector, (15000, "quince mil", "comida", "almuerzo"))
    _, estado = _llega_voz(bot, "V5")
    assert estado == UPDATE_PROCESADO and len(bot.a(PEDRO_TG)) == 1
    assert con_voz["voces"] == []
    assert _caracteres(db_session) == 0


def test_si_telegram_no_recibe_la_voz_el_update_queda_bien(
    escenario, db_session, bot, lector, con_voz, monkeypatch
):
    def no_la_recibe(*a, **k):
        raise TelegramError("sendVoice", 400, "Bad Request: VOICE_MESSAGES_FORBIDDEN")

    bot.enviar_voz = no_la_recibe
    _nota_de_voz(monkeypatch)
    lee(lector, (15000, "quince mil", "comida", "almuerzo"))
    datos, estado = _llega_voz(bot, "V6")
    assert estado == UPDATE_PROCESADO and len(bot.a(PEDRO_TG)) == 1
    db_session.expire_all()
    assert db_session.get(TelegramUpdate, (BOT_ID, datos["update_id"])).respondido is True


def test_el_cupo_es_por_empresa_y_por_dia_y_se_suma(escenario, db_session, bot, lector, con_voz, monkeypatch):
    _nota_de_voz(monkeypatch)
    lee(lector, (15000, "quince mil", "comida", "almuerzo"))
    _llega_voz(bot, "V7")
    lee(lector, (8000, "ocho mil", "comida", "tinto"))
    _llega_voz(bot, "V8")
    assert len(con_voz["voces"]) == 2
    db_session.expire_all()
    (fila,) = db_session.scalars(select(HablaConsumo)).all()
    assert fila.dia == hoy_colombia()
    assert fila.caracteres == sum(len(d) for d in con_voz["dichos"])


def test_cada_dia_guarda_los_creditos_del_modelo_con_que_se_hablo(escenario, db_session, monkeypatch):
    """Si se cambia de modelo, los días de antes siguen valiendo lo que gastaron: Flash
    0,5 créditos por carácter, Multilingual v2 1."""
    from datetime import timedelta

    empresa_id = escenario["vinculo"].empresa_id
    monkeypatch.setattr(settings, "HABLA_MAX_CARACTERES_DIA_EMPRESA", 6000)
    hoy = hoy_colombia()
    ayer = hoy - timedelta(days=1)
    monkeypatch.setattr(settings, "ELEVENLABS_MODELO", "eleven_flash_v2_5")
    assert habla.reservar_caracteres(db_session, empresa_id, 400, ayer)
    monkeypatch.setattr(settings, "ELEVENLABS_MODELO", "eleven_multilingual_v2")
    assert habla.reservar_caracteres(db_session, empresa_id, 300, hoy)
    assert habla.reservar_caracteres(db_session, empresa_id, 100, hoy)
    habla.devolver_caracteres(db_session, empresa_id, 100, hoy)
    db_session.expire_all()
    filas = {f.dia: f for f in db_session.scalars(select(HablaConsumo)).all()}
    assert (filas[ayer].caracteres, filas[ayer].creditos) == (400, 200.0)
    assert (filas[hoy].caracteres, filas[hoy].creditos) == (300, 300.0)
    # Lo que no cabe en el tope no suma ni caracteres ni créditos
    assert not habla.reservar_caracteres(db_session, empresa_id, 6000, hoy)
    db_session.expire_all()
    assert db_session.get(HablaConsumo, (empresa_id, hoy)).creditos == 300.0


def test_una_fila_de_antes_de_los_creditos_se_completa_con_el_modelo_de_hoy(escenario, db_session, monkeypatch):
    empresa_id = escenario["vinculo"].empresa_id
    monkeypatch.setattr(settings, "HABLA_MAX_CARACTERES_DIA_EMPRESA", 6000)
    monkeypatch.setattr(settings, "ELEVENLABS_MODELO", "eleven_flash_v2_5")
    hoy = hoy_colombia()
    db_session.add(HablaConsumo(empresa_id=empresa_id, dia=hoy, caracteres=200, creditos=None))
    db_session.commit()
    assert habla.reservar_caracteres(db_session, empresa_id, 100, hoy)
    db_session.expire_all()
    fila = db_session.get(HablaConsumo, (empresa_id, hoy))
    assert (fila.caracteres, fila.creditos) == (300, 150.0)
    # Devolver nunca deja créditos negativos
    monkeypatch.setattr(settings, "ELEVENLABS_MODELO", "eleven_multilingual_v2")
    habla.devolver_caracteres(db_session, empresa_id, 300, hoy)
    db_session.expire_all()
    fila = db_session.get(HablaConsumo, (empresa_id, hoy))
    assert (fila.caracteres, fila.creditos) == (0, 0.0)


def test_responder_en_voz_quita_la_empresa_y_el_conductor(escenario, db_session, bot, con_voz):
    vinculo = escenario["vinculo"]
    ok = habla.responder_en_voz(
        db_session, bot, empresa_id=vinculo.empresa_id, chat_id=PEDRO_TG,
        texto="Listo, Pedro. Lleva $5.000 de su bolsillo: Quesera A se los debe.",
        vinculo_id=vinculo.id,
    )
    assert ok is True
    (dicho,) = con_voz["dichos"]
    assert dicho == "Listo. Lleva cinco mil pesos de su bolsillo: la empresa se los debe."


def test_responder_en_voz_nunca_lanza(escenario, db_session, bot, con_voz, monkeypatch):
    def revienta(*a, **k):
        raise RuntimeError("cualquier cosa")

    monkeypatch.setattr(habla, "texto_para_hablar", revienta)
    assert habla.responder_en_voz(
        db_session, bot, empresa_id=escenario["vinculo"].empresa_id, chat_id=PEDRO_TG, texto="hola"
    ) is False


def test_el_estado_de_la_pagina_dice_quien_hace_la_voz(escenario, monkeypatch):
    client, h = escenario["client"], escenario["h"]
    monkeypatch.setattr(settings, "ELEVENLABS_API_KEY", "")
    assert client.get("/api/v1/transporte/telegram", headers=h).json()["habla_servicio"] is None
    monkeypatch.setattr(settings, "ELEVENLABS_API_KEY", LLAVE)
    assert client.get("/api/v1/transporte/telegram", headers=h).json()["habla_servicio"] == "ElevenLabs"


# ================================================================ la migración
def test_la_migracion_crea_la_tabla_del_modelo_y_es_la_unica_cabeza():
    """Si el modelo y la migración difieren, producción (alembic) y las pruebas
    (create_all) hablan de tablas distintas."""
    import importlib.util
    from pathlib import Path

    from alembic.config import Config
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from alembic.script import ScriptDirectory
    from sqlalchemy import create_engine, text
    from sqlalchemy.pool import StaticPool

    import app.models_registry  # noqa: F401
    from app.core.database import Base

    back = Path(__file__).resolve().parents[1]
    script = ScriptDirectory.from_config(Config(str(back / "alembic.ini")))
    assert len(script.get_heads()) == 1 and "c7e2b5a9d4f1" in {r.revision for r in script.walk_revisions()}
    ruta = back / "alembic" / "versions" / "c7e2b5a9d4f1_respuestas_en_voz.py"
    spec = importlib.util.spec_from_file_location("migracion_respuestas_en_voz", ruta)
    migracion = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migracion)
    assert migracion.down_revision == "a9c4e2f7b1d8"

    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine)
    with engine.begin() as conn:
        conn.execute(text("DROP TABLE habla_consumo"))
        forma_antes = {
            t[0] for t in conn.execute(text("SELECT name FROM sqlite_master WHERE type='table'"))
        }
        with Operations.context(MigrationContext.configure(conn)):
            migracion.upgrade()
            _migracion_creditos().upgrade()
        columnas = {c[1]: c for c in conn.execute(text("PRAGMA table_info(habla_consumo)"))}
        tablas = {t[0] for t in conn.execute(text("SELECT name FROM sqlite_master WHERE type='table'"))}
    assert tablas == forma_antes | {"habla_consumo"}
    del_modelo = {c.name: c for c in HablaConsumo.__table__.columns}
    assert set(columnas) == set(del_modelo)
    for nombre, columna in del_modelo.items():
        _, _, _, no_nula, default, pk = columnas[nombre]
        assert bool(no_nula) == (not columna.nullable), nombre
        assert (default is not None) == (columna.server_default is not None), nombre
        assert bool(pk) == columna.primary_key, nombre
    with engine.begin() as conn:
        with Operations.context(MigrationContext.configure(conn)):
            _migracion_creditos().downgrade()
            migracion.downgrade()
        tablas = {t[0] for t in conn.execute(text("SELECT name FROM sqlite_master WHERE type='table'"))}
    assert tablas == forma_antes
    Base.metadata.drop_all(bind=engine)


def _migracion_creditos():
    """La que después le agregó a habla_consumo los créditos de cada día."""
    import importlib.util
    from pathlib import Path

    ruta = Path(__file__).resolve().parents[1] / "alembic" / "versions" / "e6b2d9f4a7c1_creditos_de_la_voz_por_dia.py"
    spec = importlib.util.spec_from_file_location("migracion_creditos_de_la_voz", ruta)
    modulo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modulo)
    return modulo


def test_la_migracion_de_los_creditos_cuelga_de_los_invitados_y_conserva_lo_que_habia():
    """Sube la columna en NULL (las filas de antes no saben su modelo) sin tocar los
    caracteres; bajarla la quita y deja la tabla como estaba."""
    from alembic.config import Config
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from alembic.script import ScriptDirectory
    from pathlib import Path
    from sqlalchemy import create_engine, text
    from sqlalchemy.pool import StaticPool

    import app.models_registry  # noqa: F401
    from app.core.database import Base

    back = Path(__file__).resolve().parents[1]
    script = ScriptDirectory.from_config(Config(str(back / "alembic.ini")))
    # Una sola cabeza, y esta migración en la historia (las que vienen después cuelgan de ella)
    assert len(script.get_heads()) == 1 and "e6b2d9f4a7c1" in {r.revision for r in script.walk_revisions()}
    migracion = _migracion_creditos()
    assert (migracion.revision, migracion.down_revision) == ("e6b2d9f4a7c1", "d8f3a6c1e5b2")

    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine)
    with engine.begin() as conn:
        with Operations.context(MigrationContext.configure(conn)):
            migracion.downgrade()
        conn.execute(text("PRAGMA foreign_keys=OFF"))
        conn.execute(text(
            "INSERT INTO habla_consumo (empresa_id, dia, caracteres) "
            "VALUES ('0123456789abcdef0123456789abcdef', '2026-12-04', 450)"
        ))
        with Operations.context(MigrationContext.configure(conn)):
            migracion.upgrade()
        columnas = {c[1]: c for c in conn.execute(text("PRAGMA table_info(habla_consumo)"))}
        filas = conn.execute(text("SELECT dia, caracteres, creditos FROM habla_consumo")).all()
    assert columnas["creditos"][3] == 0  # admite NULL
    assert [tuple(f) for f in filas] == [("2026-12-04", 450, None)]
    with engine.begin() as conn:
        with Operations.context(MigrationContext.configure(conn)):
            migracion.downgrade()
        columnas = {c[1] for c in conn.execute(text("PRAGMA table_info(habla_consumo)"))}
        filas = conn.execute(text("SELECT dia, caracteres FROM habla_consumo")).all()
    assert columnas == {"empresa_id", "dia", "caracteres"}
    assert [tuple(f) for f in filas] == [("2026-12-04", 450)]
    Base.metadata.drop_all(bind=engine)
