from datetime import datetime, timedelta, timezone
from app.core.fechas import hoy_colombia
from app.modules.telegram import textos
from tests.test_telegram_anotar import escenario, gastos_vigentes, lee  # noqa: F401
from tests.test_telegram_procesador import PEDRO_TG, bot, lector, llega, mensaje  # noqa: F401


def valores(db):
    return sorted(int(g.valor) for g in gastos_vigentes(db))


def test_v1_ok_tras_saldo_no_anota_el_duplicado(escenario, db_session, bot, lector):
    client, h, viaje = escenario["client"], escenario["h"], escenario["viaje"]
    r = client.post(
        f"/api/v1/transporte/viajes/{viaje['id']}/viaticos/gastos",
        json={"fecha": hoy_colombia().isoformat(), "concepto": "almuerzo", "valor": "15000"},
        headers=h,
    )
    assert r.status_code == 201, r.text
    lee(lector, (15000, "15 mil", "comida", "almuerzo"))
    llega(mensaje(PEDRO_TG, "almuerzo 15 mil"))
    assert "¿Lo anoto otra vez?" in bot.a(PEDRO_TG)[-1]
    llega(mensaje(PEDRO_TG, textos.TECLADO_CUANTO_ME_QUEDA))
    assert "¿Lo anoto otra vez?" not in bot.a(PEDRO_TG)[-1]
    lee(lector, tipo="otro")
    llega(mensaje(PEDRO_TG, "ok"))  # acuse del saldo
    assert valores(db_session) == [15000], "el 'ok' al saldo anoto el almuerzo otra vez"
