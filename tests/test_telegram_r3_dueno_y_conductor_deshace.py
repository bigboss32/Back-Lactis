from datetime import datetime, timedelta, timezone
from sqlalchemy import select
from app.modules.telegram import textos
from app.modules.transporte.models import VehiculoGasto
from tests.conftest import auth_headers
from tests.test_telegram_anotar import gastos_vigentes, lee, mensajes  # noqa: F401
from tests.test_telegram_procesador import PEDRO_TG, bot, lector, llega, mensaje, toque, viaje_con_viaticos, vincular_conductor, vincular_dueno  # noqa: F401


def test_v9_dueno_conductor_no_puede_deshacer_lo_suyo_a_las_49h(client, base_datos, db_session, bot, lector):
    vincular_conductor(db_session, base_datos["empresa_a"])
    vincular_dueno(db_session, base_datos["empresa_a"], base_datos["admin_a"], telegram_user_id=PEDRO_TG)
    h = auth_headers(client, "admin.a")
    viaje_con_viaticos(client, h, "100000")
    lee(lector, (15000, "15 mil", "comida", "almuerzo"))
    llega(mensaje(PEDRO_TG, "almuerzo 15 mil"))
    (m,) = mensajes(db_session)
    assert len(gastos_vigentes(db_session)) == 1
    for g in db_session.scalars(select(VehiculoGasto)).all():
        g.created_at = datetime.now(timezone.utc) - timedelta(hours=49)
    db_session.commit()
    llega(toque(PEDRO_TG, f"dz:{m.id.hex}", message_id=1001))
    llega(toque(PEDRO_TG, f"dz2:{m.id.hex}", message_id=1001))
    assert bot.callbacks[-1]["texto"] != textos.conductor_no_puede_deshacer()
    assert gastos_vigentes(db_session) == []
