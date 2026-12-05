import uuid
from datetime import datetime, timedelta, timezone

from app.core.fechas import hoy_colombia
from app.modules.telegram import barrido
from app.modules.telegram.models import AVISO_VIAJE_FINALIZADO, TelegramAvisoViaje, TelegramVinculo
from app.modules.transporte.models import Viaje
from tests.test_telegram_anotar import escenario  # noqa: F401
from tests.test_telegram_barrido import correr, recargar
from tests.test_telegram_procesador import PEDRO_TG, bot, lector  # noqa: F401
from tests.test_transporte import crear_vehiculo, crear_viaje

API = "/api/v1/transporte"


def ahora():
    return datetime.now(timezone.utc)


def test_h2_viajes_sin_vinculo_tapan_el_aviso_de_cierre(escenario, db_session, bot, monkeypatch):
    monkeypatch.setattr(barrido, "MAX_POR_TAREA", 2)  # el mismo efecto que 50 viajes
    client, h, viaje = escenario["client"], escenario["h"], escenario["viaje"]
    hoy = hoy_colombia().isoformat()
    juanes = []
    for i in range(2):
        otro = crear_viaje(client, h, crear_vehiculo(client, h, placa=f"JUA00{i}")["id"],
                           conductor_nombre="Juan Gómez", fecha_salida=hoy, destino="Medellín")
        assert client.post(f"{API}/viajes/{otro['id']}/finalizar", json={}, headers=h).status_code == 200
        juanes.append(uuid.UUID(otro["id"]))
    assert client.post(f"{API}/viajes/{viaje['id']}/finalizar", json={}, headers=h).status_code == 200
    db_session.expire_all()
    for i, vid in enumerate(juanes):
        db_session.get(Viaje, vid).updated_at = ahora() - timedelta(hours=2 - i)
    db_session.get(Viaje, uuid.UUID(viaje["id"])).updated_at = ahora() - timedelta(minutes=1)
    db_session.get(TelegramVinculo, escenario["vinculo"].id).vinculado_en = ahora() - timedelta(days=1)
    db_session.commit()
    bot.enviados.clear()
    for _ in range(5):
        correr(barrido.tarea_viajes_cerrados)
    assert recargar(db_session, TelegramAvisoViaje, (uuid.UUID(viaje["id"]), AVISO_VIAJE_FINALIZADO)) is not None
    assert len(bot.a(PEDRO_TG)) == 1
