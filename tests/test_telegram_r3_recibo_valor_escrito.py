from decimal import Decimal
from app.core.config import settings
from app.modules.telegram import textos
from tests.test_telegram_anotar import escenario, gastos_vigentes, lee  # noqa: F401
from tests.test_telegram_procesador import JPEG, PEDRO_TG, bot, lector, llega, mensaje  # noqa: F401


def test_h10_del_recibo_con_valor_escrito(escenario, db_session, bot, lector, monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "UPLOADS_DIR", str(tmp_path))
    bot.archivos["F1"] = JPEG
    foto = [{"file_id": "F1", "file_unique_id": "U1", "file_size": len(JPEG)}]
    lee(lector, (None, None, "comida", "almuerzo"), falta="ilegible")
    llega(mensaje(PEDRO_TG, None, photo=foto))
    assert bot.a(PEDRO_TG)[-1] == textos.pregunta_ilegible()
    llega(mensaje(PEDRO_TG, "25000"))
    assert [gg.valor for gg in gastos_vigentes(db_session)] == [Decimal("25000")]
    conf = bot.a(PEDRO_TG)[-1]
    assert not conf.startswith("Del recibo: total"), conf
