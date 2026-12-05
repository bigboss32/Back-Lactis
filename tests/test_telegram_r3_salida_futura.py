from datetime import timedelta
from app.core.fechas import hoy_colombia
from app.modules.telegram.models import PREGUNTA_FECHA, RESULTADO_ANOTADO, TelegramMensaje
from tests.conftest import auth_headers
from tests.test_telegram_anotar import lee, mensajes
from tests.test_telegram_barrido import recargar
from tests.test_telegram_procesador import PEDRO_TG, bot, lector, llega, mensaje, toque, vincular_conductor, vincular_dueno  # noqa: F401
from tests.test_transporte import crear_vehiculo, crear_viaje


def test_h7_boton_de_salida_futura(client, base_datos, db_session, bot, lector):
    vincular_conductor(db_session, base_datos["empresa_a"])
    vincular_dueno(db_session, base_datos["empresa_a"], base_datos["admin_a"])
    h = auth_headers(client, "admin.a")
    salida = hoy_colombia() + timedelta(days=3)
    crear_viaje(client, h, crear_vehiculo(client, h)["id"], conductor_nombre="Pedro Pérez",
                fecha_salida=salida.isoformat(), origen="San José", destino="Bogotá")
    lee(lector, (12500, "12500", "peaje", "peaje"))
    llega(mensaje(PEDRO_TG, "peaje 12500"))
    (m,) = mensajes(db_session)
    assert m.pregunta["clase"] == PREGUNTA_FECHA, m.pregunta
    texto_pregunta = m.pregunta["texto"]
    primero = m.pregunta["opciones"][0]["valor"]
    llega(toque(PEDRO_TG, f"pq:{m.id.hex}:{m.n_pregunta}:0"))
    m = recargar(db_session, TelegramMensaje, m.id)
    assert m.resultado == RESULTADO_ANOTADO, (texto_pregunta, primero, m.resultado, m.motivo, bot.a(PEDRO_TG)[-1])
