from app.core.fechas import hoy_colombia
from app.modules.telegram import lectura
from app.modules.telegram.models import RESULTADO_ANOTADO
from tests.conftest import auth_headers
from tests.test_telegram_anotar import mensajes
from tests.test_telegram_procesador import DUENO_TG, PEDRO_TG, bot, lector, llega, mensaje, vincular_conductor, vincular_dueno  # noqa: F401
from tests.test_transporte import crear_vehiculo, crear_viaje


def test_fiado_aparte_anota_lo_demas_y_avisa_al_dueno(client, base_datos, db_session, bot, lector):
    vincular_conductor(db_session, base_datos["empresa_a"])
    vincular_dueno(db_session, base_datos["empresa_a"], base_datos["admin_a"])
    h = auth_headers(client, "admin.a")
    crear_viaje(client, h, crear_vehiculo(client, h)["id"], conductor_nombre="Pedro Pérez",
                fecha_salida=hoy_colombia().isoformat())
    lector.lectura = lectura.LecturaMensaje.model_validate({
        "tipo": "gastos", "forma_pago": "no_dice", "falta": "nada", "completa_anterior": False, "nota": None,
        "gastos": [
            {"valor_cop": 15000, "valor_literal": "15 mil", "categoria": "comida", "concepto": "almuerzo",
             "lugar": None, "fecha": None, "forma_pago": "no_dice"},
            {"valor_cop": 800000, "valor_literal": "800 mil", "categoria": "combustible", "concepto": "ACPM",
             "lugar": None, "fecha": None, "forma_pago": "fiado"},
        ],
    })
    llega(mensaje(PEDRO_TG, "almuerzo 15 mil y el ACPM 800 mil quedó fiado"))
    (m,) = mensajes(db_session)
    assert m.resultado == RESULTADO_ANOTADO, m.pregunta
    al_conductor = bot.a(PEDRO_TG)[-1]
    assert "almuerzo $15.000" in al_conductor and "No anoté ACPM $800.000" in al_conductor, al_conductor
    al_dueno = bot.a(DUENO_TG)
    assert any("ACPM $800.000" in t and "fiado" in t for t in al_dueno), al_dueno
