import json
import pytest
from app.modules.telegram import lectura


class _RespG:
    def __init__(self, texto):
        self.texto, self.fin, self.bloqueo = texto, 'STOP', None
        self.entrada = self.salida = self.cache_leida = 0
        self.modelo, self.request_id, self.rechazada = 'gemini', None, False


@pytest.mark.parametrize('fecha', ['04/12/2026', ''])
def test_f9_gemini_fecha_mal_formada_bota_la_lectura(monkeypatch, fecha):
    from app.modules.telegram import gemini
    salida = json.dumps({'tipo': 'gastos', 'gastos': [{'valor_cop': 15000, 'valor_literal': '15 mil',
        'categoria': 'comida', 'concepto': 'almuerzo', 'lugar': None, 'fecha': fecha}],
        'forma_pago': 'no_dice', 'falta': 'nada', 'completa_anterior': False, 'nota': None})
    monkeypatch.setattr(gemini, 'generar', lambda *a, **k: _RespG(salida))
    leida, _ = lectura._leer_con_gemini([{'type': 'text', 'text': 'x'}], None)
    assert leida.gastos[0].valor_cop == 15000
