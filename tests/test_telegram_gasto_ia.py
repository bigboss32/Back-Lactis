"""«Gasto en IA» (GET /transporte/telegram/gasto-ia): cuánto se gasta en IA, estimado.

Lo que se cuida:
- solo lee lo de la empresa del contexto y pide transporte:consultar;
- el costo de cada lectura sale de SUS tokens y del precio del modelo que respondió ese
  día (con la caché a su precio), y el de las notas de voz de los segundos de audio;
- ElevenLabs es la parte del plan mensual que representan los créditos gastados;
- lo que no se puede calcular sale como None (nunca 0) y el total dice que es un piso;
- hoy, el mes en curso y los últimos días, cada uno con lo suyo.
"""
from datetime import date, datetime, timezone

import pytest

from app.core.config import settings
from app.modules.telegram import gasto_ia
from app.modules.telegram.gasto_ia import creditos_por_caracter, precio_gemini
from app.modules.telegram.models import (
    HablaConsumo,
    IaConsumo,
    TelegramMensaje,
    TelegramVinculo,
)
from tests.conftest import auth_headers
from tests.test_telegram_vinculos import usuario_con_rol

URL = "/api/v1/transporte/telegram/gasto-ia"
HOY = date(2026, 12, 5)
PRECIOS = {
    "gemini-3-flash-preview": [
        {"desde": "2025-01-01", "entrada": 0.50, "audio": 1.00, "salida": 3.00, "cache": 0.05},
    ],
    "gemini-3.8-flash": [
        {"desde": "2025-01-01", "entrada": 0.75, "audio": 0.75, "salida": 3.75, "cache": 0.075},
        {"desde": "2027-01-01", "entrada": 1.50, "audio": 1.50, "salida": 7.50, "cache": 0.15},
    ],
}


@pytest.fixture()
def precios(monkeypatch):
    """Precios fijos para que las cuentas no dependan del .env, y hoy = 5 dic 2026."""
    monkeypatch.setattr(gasto_ia, "hoy_colombia", lambda: HOY)
    monkeypatch.setattr(settings, "GEMINI_PRECIOS_USD_MILLON", PRECIOS)
    monkeypatch.setattr(settings, "GEMINI_TOKENS_POR_SEGUNDO_AUDIO", 32)
    monkeypatch.setattr(settings, "GEMINI_MODELO", "gemini-flash-latest")
    monkeypatch.setattr(settings, "ELEVENLABS_MODELO", "eleven_multilingual_v2")
    monkeypatch.setattr(settings, "ELEVENLABS_PLAN_USD_MES", 22.0)
    monkeypatch.setattr(settings, "ELEVENLABS_CREDITOS_MES", 110_000)
    monkeypatch.setattr(settings, "TASA_COP_POR_USD", 4000.0)
    monkeypatch.setattr(settings, "HABLA_MAX_CARACTERES_DIA_EMPRESA", 6000)
    # Gemini lee y transcribe (valores de mentira: nada sale a internet)
    monkeypatch.setattr(settings, "IA_PROVEEDOR", "gemini")
    monkeypatch.setattr(settings, "VOZ_PROVEEDOR", "gemini")
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "no-es-una-llave")


_update = iter(range(1, 10_000))


def _vinculo(db, empresa):
    v = TelegramVinculo(
        empresa_id=empresa.id, tipo="conductor", conductor_nombre="Pedro Pérez",
        conductor_clave=f"pedro perez {empresa.id}", telegram_user_id=5000 + next(_update),
        chat_id=1, estado="activo",
    )
    db.add(v)
    db.flush()
    return v


def _lectura(db, empresa, vinculo, creado, *, modelo="gemini-3-flash-preview", entrada=0,
             salida=0, cache=0, llamadas=1, proveedor="gemini"):
    uso = {"modelo": modelo, "entrada": entrada, "salida": salida, "cache_leida": cache,
           "llamadas": llamadas}
    if proveedor:
        uso["proveedor"] = proveedor
    n = next(_update)
    db.add(TelegramMensaje(
        empresa_id=empresa.id, vinculo_id=vinculo.id, bot_id=1, update_id=n, chat_id=1,
        telegram_message_id=n, fecha_mensaje=creado, clase="texto", texto="peaje 12",
        resultado="anotado", ia_modelo=modelo, ia_uso=uso, created_at=creado,
    ))


def _consumo(db, empresa, dia, *, lecturas=0, segundos=0, caracteres=0, creditos=None):
    db.add(IaConsumo(empresa_id=empresa.id, dia=dia, lecturas=lecturas, segundos_voz=segundos))
    if caracteres:
        db.add(HablaConsumo(empresa_id=empresa.id, dia=dia, caracteres=caracteres, creditos=creditos))


def _utc(y, m, d, h=17):
    return datetime(y, m, d, h, tzinfo=timezone.utc)  # 12 m. en Colombia


# ============================================================== precios puros
def test_el_precio_es_el_del_modelo_y_el_del_dia():
    import app.core.config as config

    original = config.settings.GEMINI_PRECIOS_USD_MILLON
    config.settings.GEMINI_PRECIOS_USD_MILLON = PRECIOS
    try:
        assert precio_gemini("gemini-3.8-flash", date(2026, 12, 31))["salida"] == 3.75
        assert precio_gemini("gemini-3.8-flash", date(2027, 1, 1))["salida"] == 7.50
        # Una versión fechada del mismo modelo vale; otro modelo con el mismo comienzo, no.
        assert precio_gemini("gemini-3.8-flash-001", HOY)["entrada"] == 0.75
        assert precio_gemini("gemini-3.8-flash-lite", HOY) is None
        assert precio_gemini("models/gemini-3-flash-preview", HOY)["audio"] == 1.00
        # El alias no tiene precio propio y Claude tampoco: no se inventa uno.
        assert precio_gemini("gemini-flash-latest", HOY) is None
        assert precio_gemini("claude-opus-5-5", HOY) is None
        assert precio_gemini(None, HOY) is None
        # Un precio mal escrito en el .env no tumba la página
        config.settings.GEMINI_PRECIOS_USD_MILLON = {"gemini-x": [{"desde": "ayer", "entrada": 1}]}
        assert precio_gemini("gemini-x", HOY) is None
    finally:
        config.settings.GEMINI_PRECIOS_USD_MILLON = original


def test_los_creditos_de_elevenlabs_dependen_del_modelo():
    assert creditos_por_caracter("eleven_multilingual_v2") == 1.0
    assert creditos_por_caracter("eleven_v3") == 1.0
    assert creditos_por_caracter("eleven_flash_v2_5") == 0.5
    assert creditos_por_caracter("eleven_turbo_v2_5") == 0.5


def test_los_valores_por_defecto_estan_documentados():
    # Los de fábrica: Creator de ElevenLabs y precios de Gemini con su tramo de 2027.
    from app.core.config import Settings

    fabrica = Settings(_env_file=None)
    assert fabrica.ELEVENLABS_PLAN_USD_MES == 22.0 and fabrica.ELEVENLABS_CREDITOS_MES == 121_000
    assert fabrica.GEMINI_TOKENS_POR_SEGUNDO_AUDIO == 32
    assert fabrica.TASA_COP_POR_USD > 0
    assert set(fabrica.GEMINI_PRECIOS_USD_MILLON) == {"gemini-3-flash-preview", "gemini-3.8-flash"}


# ===================================================================== endpoint
def test_hoy_por_servicio_con_tokens_cache_voz_y_caracteres(client, base_datos, db_session, precios):
    empresa = base_datos["empresa_a"]
    v = _vinculo(db_session, empresa)
    # 10.000 de entrada (2.000 de ellos de la caché) y 1.000 de salida
    _lectura(db_session, empresa, v, _utc(2026, 12, 5), entrada=10_000, cache=2_000, salida=1_000)
    _consumo(db_session, empresa, HOY, lecturas=1, segundos=60, caracteres=500)
    db_session.commit()

    r = client.get(URL, headers=auth_headers(client, "admin.a"))
    assert r.status_code == 200, r.text
    datos = r.json()
    hoy = datos["hoy"]
    g = hoy["gemini"]
    assert g["lecturas"] == 1 and g["lecturas_con_tokens"] == 1 and g["lecturas_sin_tokens"] == 0
    assert (g["tokens_entrada"], g["tokens_cache"], g["tokens_salida"]) == (8_000, 2_000, 1_000)
    # (8.000 × 0,50 + 2.000 × 0,05 + 1.000 × 3,00) / 1.000.000
    assert g["lecturas_usd"] == pytest.approx(0.0071)
    # 60 s × 32 tokens × 1,00 USD por millón (precio de audio del modelo de las lecturas)
    assert g["segundos_voz"] == 60
    assert g["voz_usd"] == pytest.approx(0.00192)
    assert datos["modelo_voz"] == "gemini-3-flash-preview"
    assert g["completo"] is True
    e = hoy["elevenlabs"]
    # 500 caracteres × 1 crédito; el plan: 22 USD por 110.000 créditos
    assert e["caracteres"] == 500 and e["creditos"] == 500
    assert e["usd"] == pytest.approx(0.1)
    assert hoy["total_usd"] == pytest.approx(0.0071 + 0.00192 + 0.1)
    assert hoy["total_cop"] == pytest.approx((0.0071 + 0.00192 + 0.1) * 4000, abs=0.01)
    assert hoy["completo"] is True
    assert datos["habla_tope_dia"] == 6000 and datos["habla_creditos_mes"] == 110_000
    assert datos["ia_servicio"] == "Google (Gemini)" and datos["voz_servicio"] == "Google (Gemini)"
    assert datos["modelos_gemini"] == ["gemini-3-flash-preview"]


def test_el_mes_y_los_dias_hacia_atras(client, base_datos, db_session, precios):
    empresa = base_datos["empresa_a"]
    v = _vinculo(db_session, empresa)
    _lectura(db_session, empresa, v, _utc(2026, 12, 1), entrada=1_000_000)  # 0,50 USD
    _consumo(db_session, empresa, date(2026, 12, 1), lecturas=1)
    # 30 de noviembre: sale en los últimos días, pero no es de este mes
    _lectura(db_session, empresa, v, _utc(2026, 11, 30), entrada=2_000_000)  # 1,00 USD
    _consumo(db_session, empresa, date(2026, 11, 30), lecturas=1, caracteres=1100)
    # El 4 de diciembre a las 11 p. m. de Colombia ya es el 5 en UTC: cuenta para el 4
    _lectura(db_session, empresa, v, datetime(2026, 12, 5, 4, tzinfo=timezone.utc), salida=100_000)
    _consumo(db_session, empresa, date(2026, 12, 4), lecturas=1)
    db_session.commit()

    datos = client.get(URL, headers=auth_headers(client, "admin.a")).json()
    assert datos["hoy"]["total_usd"] == 0 and datos["hoy"]["gemini"]["lecturas"] == 0
    assert datos["mes"]["desde"] == "2026-12-01" and datos["mes"]["hasta"] == "2026-12-05"
    assert datos["mes"]["gemini"]["lecturas"] == 2
    assert datos["mes"]["gemini"]["lecturas_usd"] == pytest.approx(0.5 + 0.3)
    assert datos["mes"]["elevenlabs"]["caracteres"] == 0
    dias = {d["desde"]: d for d in datos["dias"]}
    assert list(dias) == [
        "2026-12-05", "2026-12-04", "2026-12-03", "2026-12-02", "2026-12-01", "2026-11-30", "2026-11-29",
    ]
    assert dias["2026-12-04"]["gemini"]["lecturas_usd"] == pytest.approx(0.3)
    assert dias["2026-11-30"]["gemini"]["lecturas_usd"] == pytest.approx(1.0)
    assert dias["2026-11-30"]["elevenlabs"]["usd"] == pytest.approx(0.22)
    assert dias["2026-12-03"]["total_usd"] == 0 and dias["2026-12-03"]["completo"] is True


def test_cada_dia_vale_los_creditos_que_guardo_no_los_del_modelo_de_hoy(client, base_datos, db_session, precios):
    """El 3 se habló con Flash (0,5 créditos por carácter) y hoy con Multilingual v2: el 3
    no se cuenta al doble. Una fila sin créditos (de antes) se estima con el de hoy."""
    empresa = base_datos["empresa_a"]
    _consumo(db_session, empresa, date(2026, 12, 3), caracteres=1000, creditos=500.0)
    _consumo(db_session, empresa, date(2026, 12, 4), caracteres=300)
    _consumo(db_session, empresa, HOY, caracteres=200, creditos=200.0)
    db_session.commit()

    datos = client.get(URL, headers=auth_headers(client, "admin.a")).json()
    dias = {d["desde"]: d for d in datos["dias"]}
    assert dias["2026-12-03"]["elevenlabs"]["creditos"] == 500
    assert dias["2026-12-03"]["elevenlabs"]["usd"] == pytest.approx(0.1)  # 500 × 22 / 110.000
    assert dias["2026-12-04"]["elevenlabs"]["creditos"] == 300
    mes = datos["mes"]["elevenlabs"]
    assert mes["caracteres"] == 1500 and mes["creditos"] == 1000
    assert mes["usd"] == pytest.approx(0.2)


def test_la_voz_con_dias_sin_precio_dice_que_es_un_piso(client, base_datos, db_session, precios, monkeypatch):
    """El modelo de la voz solo tiene precio desde el 3: el 1 no se puede estimar y lo
    del mes es «al menos»."""
    monkeypatch.setattr(
        settings, "GEMINI_PRECIOS_USD_MILLON",
        {**PRECIOS, "gemini-nuevo": [{"desde": "2026-12-03", "entrada": 1, "audio": 1, "salida": 1}]},
    )
    empresa = base_datos["empresa_a"]
    v = _vinculo(db_session, empresa)
    _lectura(db_session, empresa, v, _utc(2026, 12, 5), modelo="gemini-nuevo", entrada=10)
    _consumo(db_session, empresa, date(2026, 12, 1), segundos=30)
    _consumo(db_session, empresa, HOY, lecturas=1, segundos=60)
    db_session.commit()

    datos = client.get(URL, headers=auth_headers(client, "admin.a")).json()
    assert datos["hoy"]["gemini"]["voz_completa"] is True
    mes = datos["mes"]["gemini"]
    assert mes["voz_completa"] is False and mes["completo"] is False
    assert mes["voz_usd"] == pytest.approx(60 * 32 / 1_000_000)


def test_solo_lo_de_la_empresa_del_contexto(client, base_datos, db_session, precios):
    otra = base_datos["empresa_b"]
    v = _vinculo(db_session, otra)
    _lectura(db_session, otra, v, _utc(2026, 12, 5), entrada=1_000_000)
    _consumo(db_session, otra, HOY, lecturas=5, segundos=30, caracteres=900)
    db_session.commit()

    datos = client.get(URL, headers=auth_headers(client, "admin.a")).json()
    hoy = datos["hoy"]
    assert hoy["gemini"]["lecturas"] == 0 and hoy["gemini"]["lecturas_con_tokens"] == 0
    assert hoy["gemini"]["segundos_voz"] == 0 and hoy["elevenlabs"]["caracteres"] == 0
    assert hoy["total_usd"] == 0
    assert datos["modelos_gemini"] == []

    datos_b = client.get(URL, headers=auth_headers(client, "admin.b")).json()
    assert datos_b["hoy"]["gemini"]["lecturas"] == 5
    assert datos_b["hoy"]["elevenlabs"]["caracteres"] == 900


def test_lo_que_no_se_puede_calcular_no_sale_en_cero(client, base_datos, db_session, precios, monkeypatch):
    empresa = base_datos["empresa_a"]
    v = _vinculo(db_session, empresa)
    # Una lectura de un modelo sin precio y otra de Claude
    _lectura(db_session, empresa, v, _utc(2026, 12, 5), modelo="gemini-9-ultra", entrada=5_000)
    _lectura(db_session, empresa, v, _utc(2026, 12, 5), modelo="claude-opus-5-5", entrada=5_000,
             proveedor=None)
    _consumo(db_session, empresa, HOY, lecturas=2, segundos=20)
    db_session.commit()
    # Las notas de voz las transcribe OpenAI: Lactis no tiene su precio
    monkeypatch.setattr(settings, "VOZ_PROVEEDOR", "openai")
    monkeypatch.setattr(settings, "OPENAI_API_KEY", "no-es-una-llave")

    datos = client.get(URL, headers=auth_headers(client, "admin.a")).json()
    g = datos["hoy"]["gemini"]
    assert g["lecturas_sin_precio"] == 2
    assert g["lecturas_usd"] is None and g["voz_usd"] is None and g["usd"] is None
    assert g["completo"] is False
    assert datos["hoy"]["total_usd"] is None and datos["hoy"]["total_cop"] is None
    assert datos["hoy"]["completo"] is False
    assert "gemini-9-ultra" in datos["motivo_sin_precio_lecturas"]
    assert datos["motivo_sin_precio_voz"] == "Las notas de voz las pasa a texto OpenAI, y Lactis no tiene su precio."
    # Los tokens de Claude no se mezclan con los de Gemini
    assert g["tokens_entrada"] == 5_000


def test_lecturas_sin_tokens_dejan_el_numero_como_piso(client, base_datos, db_session, precios):
    empresa = base_datos["empresa_a"]
    v = _vinculo(db_session, empresa)
    _lectura(db_session, empresa, v, _utc(2026, 12, 5), entrada=1_000_000)
    # Tres llamadas cobradas y solo una dejó sus tokens (reintentos, fallas)
    _consumo(db_session, empresa, HOY, lecturas=3)
    db_session.commit()

    g = client.get(URL, headers=auth_headers(client, "admin.a")).json()["hoy"]["gemini"]
    assert g["lecturas"] == 3 and g["lecturas_sin_tokens"] == 2
    assert g["lecturas_usd"] == pytest.approx(0.5)
    assert g["completo"] is False


def test_voz_sin_lecturas_que_digan_el_modelo(client, base_datos, db_session, precios):
    empresa = base_datos["empresa_a"]
    _consumo(db_session, empresa, HOY, segundos=45)
    db_session.commit()

    datos = client.get(URL, headers=auth_headers(client, "admin.a")).json()
    assert datos["hoy"]["gemini"]["voz_usd"] is None
    assert datos["hoy"]["total_usd"] is None
    assert "gemini-flash-latest" in datos["motivo_sin_precio_voz"]


def test_pide_transporte_consultar(client, base_datos, db_session, precios):
    empresa = base_datos["empresa_a"]
    usuario_con_rol(db_session, empresa, "Consulta", "mira.transporte")
    usuario_con_rol(db_session, empresa, "Producción", "sin.transporte")
    assert client.get(URL, headers=auth_headers(client, "sin.transporte")).status_code == 403
    assert client.get(URL, headers=auth_headers(client, "mira.transporte")).status_code == 200
    assert client.get(URL).status_code == 401
