import threading
import time

from app.modules.telegram import lectura
from app.modules.telegram.models import RESULTADO_PREGUNTA
from tests.test_telegram_anotar import escenario, gastos_vigentes, mensajes  # noqa: F401
from tests.test_telegram_procesador import PEDRO_TG, bot, lector, llega, mensaje  # noqa: F401


def _lectura(gastos, falta, completa=False):
    return lectura.LecturaMensaje.model_validate({
        "tipo": "gastos", "forma_pago": "el_conductor", "falta": falta, "completa_anterior": completa,
        "nota": None,
        "gastos": [{"valor_cop": v, "valor_literal": lit, "categoria": cat, "concepto": c,
                    "lugar": None, "fecha": None} for v, lit, cat, c in gastos],
    })


def test_h5_dos_mensajes_seguidos_se_atienden_en_fila(escenario, db_session, bot, monkeypatch):
    almuerzo = _lectura([(None, None, "comida", "almuerzo")], "valor")
    junto = _lectura([(15000, "15 mil", "comida", "almuerzo")], "nada", completa=True)
    uso = {"modelo": "x", "request_id": "r", "llamadas": 1}
    llamadas = []
    segundo = mensaje(PEDRO_TG, "15 mil")
    hilo = threading.Thread(target=llega, args=(segundo,))

    def leer(contenido, *, antes_de_cada_llamada=None):
        if antes_de_cada_llamada is not None:
            antes_de_cada_llamada()
        llamadas.append(repr(contenido))
        if len(llamadas) == 1:
            # Mientras la IA lee «almuerzo», llega «15 mil» por otro hilo del webhook.
            hilo.start()
            time.sleep(0.5)
            return almuerzo, uso
        return junto, uso

    monkeypatch.setattr(lectura, "leer", leer)
    llega(mensaje(PEDRO_TG, "almuerzo"))
    hilo.join(timeout=30)
    assert not hilo.is_alive()
    # «15 mil» esperó su turno y contestó la pregunta del almuerzo (U3, sin otra lectura).
    assert len(llamadas) == 1
    abiertas = [x for x in mensajes(db_session) if x.resultado == RESULTADO_PREGUNTA]
    assert abiertas == []
    assert [int(g.valor) for g in gastos_vigentes(db_session)] == [15000]
