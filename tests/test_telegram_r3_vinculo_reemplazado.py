from datetime import datetime, timezone
from app.core.fechas import hoy_colombia
from app.modules.telegram.models import BAJA_REEMPLAZADO, TelegramVinculo
from tests.conftest import auth_headers
from tests.test_telegram_anotar import al_dueno, gastos_vigentes, lee  # noqa: F401
from tests.test_telegram_procesador import DUENO_TG, PEDRO_TG, bot, lector, llega, mensaje, toque, vincular_conductor, vincular_dueno  # noqa: F401
from tests.test_transporte import crear_vehiculo, crear_viaje


def test_v4_guardado_de_vinculo_reemplazado_el_dueno_no_puede_anotarlo(client, base_datos, db_session, bot, lector):
    viejo = vincular_conductor(db_session, base_datos["empresa_a"])
    vincular_dueno(db_session, base_datos["empresa_a"], base_datos["admin_a"])
    h = auth_headers(client, "admin.a")
    otro = crear_viaje(client, h, crear_vehiculo(client, h)["id"], conductor_nombre="Juan Gómez",
                       fecha_salida=hoy_colombia().isoformat(), origen="San José", destino="Medellín")
    lee(lector, (80000, "80 mil", "hospedaje", "hotel"))
    llega(mensaje(PEDRO_TG, "hotel 80 mil"))
    (aviso,) = al_dueno(bot)
    (boton,) = aviso["botones"][0]
    viejo = db_session.get(TelegramVinculo, viejo.id)
    viejo.motivo_baja = BAJA_REEMPLAZADO
    viejo.deleted_at = datetime.now(timezone.utc)
    db_session.commit()
    vincular_conductor(db_session, base_datos["empresa_a"])
    llega(toque(DUENO_TG, boton["callback_data"]))
    respuesta = bot.callbacks[-1]["texto"]
    assert len(gastos_vigentes(db_session)) == 1, f"boton rechazado con: {respuesta!r}"
    assert str(gastos_vigentes(db_session)[0].viaje_id) == otro["id"]
