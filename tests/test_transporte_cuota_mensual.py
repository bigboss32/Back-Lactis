"""LA CUOTA MENSUAL DE LA TURBO.

Lo que pidió el dueño: «un campo donde diga pago de la cuota de la turbo; es una cuota que
se paga cada mes». Se mide que:

  · el vehículo guarda desde cuándo (`cuota_desde`, cuyo día es el de cada mes) y por
    cuánto (`cuota_valor`) se paga la cuota;
  · el pago es un gasto general con categoría `cuota_turbo`: suma en el resumen como su
    propio rubro y baja la utilidad como cualquier gasto; en un viaje no se deja;
  · la campana avisa desde 5 días antes del vencimiento mientras falte el pago, cuenta
    las cuotas atrasadas y se calla al pagarlas (tarde o dos de una vez cuentan igual);
  · el día 31 vence el último día de los meses cortos.
"""
from datetime import date, timedelta
from decimal import Decimal

from app.core.fechas import hoy_colombia
from app.modules.transporte.service import vencimientos_de_cuota
from tests.conftest import auth_headers
from tests.test_transporte import API, crear_vehiculo, crear_viaje

D = Decimal


def ok(r, codigo=201) -> dict:
    assert r.status_code == codigo, r.text
    return r.json() if r.content else {}


def pagar_cuota(client, h, vid, fecha, valor="1500000"):
    return client.post(
        f"{API}/gastos",
        json={"vehiculo_id": vid, "fecha": fecha.isoformat(), "categoria": "cuota_turbo",
              "concepto": "Cuota de la turbo", "valor": valor},
        headers=h,
    )


def cuotas(client, h, vid=None) -> list[dict]:
    q = f"?vehiculo_id={vid}" if vid else ""
    return ok(client.get(f"{API}/alertas{q}", headers=h), 200)["cuotas"]


# ------------------------------------------------------------------ el calendario
def test_vencimientos_cada_mes_el_mismo_dia():
    assert vencimientos_de_cuota(date(2026, 11, 15), date(2027, 1, 20)) == [
        date(2026, 11, 15), date(2026, 12, 15), date(2027, 1, 15),
    ]
    # Justo el día del vencimiento cuenta; un día antes, no
    assert vencimientos_de_cuota(date(2026, 11, 15), date(2026, 12, 14)) == [date(2026, 11, 15)]
    assert vencimientos_de_cuota(date(2026, 11, 15), date(2026, 11, 14)) == []


def test_el_31_cae_el_ultimo_dia_de_los_meses_cortos():
    assert vencimientos_de_cuota(date(2027, 1, 31), date(2027, 4, 30)) == [
        date(2027, 1, 31), date(2027, 2, 28), date(2027, 3, 31), date(2027, 4, 30),
    ]
    # Bisiesto
    assert vencimientos_de_cuota(date(2028, 1, 31), date(2028, 2, 29))[-1] == date(2028, 2, 29)


# ------------------------------------------------------------------ el vehículo
def test_el_vehiculo_guarda_la_cuota_y_se_puede_quitar(client, base_datos):
    h = auth_headers(client, "admin.a")
    v = crear_vehiculo(client, h, cuota_desde="2026-12-15", cuota_valor="1500000")
    assert v["cuota_desde"] == "2026-12-15"
    assert D(v["cuota_valor"]) == D("1500000")

    v = ok(client.put(f"{API}/vehiculos/{v['id']}", json={"cuota_valor": "1600000.50"},
                      headers=h), 200)
    assert D(v["cuota_valor"]) == D("1600000.50")
    assert v["cuota_desde"] == "2026-12-15"

    v = ok(client.put(f"{API}/vehiculos/{v['id']}",
                      json={"cuota_desde": None, "cuota_valor": None}, headers=h), 200)
    assert v["cuota_desde"] is None and v["cuota_valor"] is None
    assert cuotas(client, h) == []

    # Una cuota de cero o negativa no es una cuota
    r = client.put(f"{API}/vehiculos/{v['id']}", json={"cuota_valor": "0"}, headers=h)
    assert r.status_code == 422


def test_sin_cuota_nada_avisa(client, base_datos):
    h = auth_headers(client, "admin.a")
    crear_vehiculo(client, h)
    assert cuotas(client, h) == []


# ------------------------------------------------------------------ el pago
def test_la_cuota_es_su_propio_rubro_en_el_resumen(client, base_datos):
    h = auth_headers(client, "admin.a")
    vid = crear_vehiculo(client, h)["id"]
    ok(pagar_cuota(client, h, vid, date(2026, 12, 15)))
    ok(client.post(
        f"{API}/gastos",
        json={"vehiculo_id": vid, "fecha": "2026-12-16", "categoria": "lavada", "valor": "30000"},
        headers=h,
    ))
    r = ok(client.get(f"{API}/resumen-mensual?desde=2026-12-01&hasta=2026-12-31", headers=h), 200)
    assert {k: D(v) for k, v in r["gastos_por_categoria"].items()} == {
        "cuota_turbo": D("1500000"), "lavada": D("30000"),
    }
    assert D(r["total_gastos"]) == D("1530000")
    assert D(r["utilidad_neta"]) == D("-1530000")


def test_la_cuota_no_va_en_un_viaje(client, base_datos):
    h = auth_headers(client, "admin.a")
    vid = crear_vehiculo(client, h)["id"]
    viaje = crear_viaje(client, h, vid)
    mensaje = "La cuota de la turbo es un gasto general del vehículo: no va en un viaje"

    r = client.post(f"{API}/gastos", json={
        "vehiculo_id": vid, "viaje_id": viaje["id"], "fecha": "2026-07-10",
        "categoria": "cuota_turbo", "valor": "1500000",
    }, headers=h)
    assert r.status_code == 422 and r.json()["error"]["detail"] == mensaje

    r = client.post(f"{API}/viajes/{viaje['id']}/gastos", json={
        "fecha": "2026-07-10", "categoria": "cuota_turbo", "valor": "1500000",
    }, headers=h)
    assert r.status_code == 422 and r.json()["error"]["detail"] == mensaje

    # Ni pasando un gasto del viaje a cuota, ni llevando la cuota a un viaje
    gasto = ok(client.post(f"{API}/viajes/{viaje['id']}/gastos", json={
        "fecha": "2026-07-10", "categoria": "peajes", "valor": "20000",
    }, headers=h))
    r = client.put(f"{API}/gastos/{gasto['id']}", json={"categoria": "cuota_turbo"}, headers=h)
    assert r.status_code == 422 and r.json()["error"]["detail"] == mensaje
    cuota = ok(pagar_cuota(client, h, vid, date(2026, 7, 10)))
    r = client.put(f"{API}/gastos/{cuota['id']}", json={"viaje_id": viaje["id"]}, headers=h)
    assert r.status_code == 422 and r.json()["error"]["detail"] == mensaje


# ------------------------------------------------------------------ la campana
def test_avisa_desde_cinco_dias_antes(client, base_datos):
    h = auth_headers(client, "admin.a")
    hoy = hoy_colombia()
    # Vence dentro de 6 días: todavía no suena
    v = crear_vehiculo(client, h, cuota_desde=(hoy + timedelta(days=6)).isoformat(),
                       cuota_valor="1500000")
    assert cuotas(client, h) == []

    # Dentro de 5: suena «por vencer», con su valor
    ok(client.put(f"{API}/vehiculos/{v['id']}",
                  json={"cuota_desde": (hoy + timedelta(days=5)).isoformat()}, headers=h), 200)
    [alerta] = cuotas(client, h)
    assert alerta["estado"] == "por_vencer"
    assert alerta["dias_restantes"] == 5
    assert alerta["cuotas_sin_pagar"] == 1
    assert D(alerta["valor_cuota"]) == D("1500000")
    assert alerta["vehiculo_placa"] == "ABC123"

    # Pagada (antes de vencer): se calla
    ok(pagar_cuota(client, h, v["id"], hoy))
    assert cuotas(client, h) == []


def test_cuenta_las_atrasadas_y_se_calla_al_ponerse_al_dia(client, base_datos):
    h = auth_headers(client, "admin.a")
    hoy = hoy_colombia()
    # La primera cuota venció hace dos meses y algo: van tres vencidas (o cuatro, si la
    # de este mes ya está dentro de los 5 días de aviso)
    primera = (hoy.replace(day=1) - timedelta(days=50)).replace(day=10)
    vid = crear_vehiculo(client, h, cuota_desde=primera.isoformat())["id"]
    esperadas = vencimientos_de_cuota(primera, hoy + timedelta(days=5))

    [alerta] = cuotas(client, h)
    assert alerta["estado"] == "vencido"
    assert alerta["fecha_vencimiento"] == primera.isoformat()
    assert alerta["dias_restantes"] == (primera - hoy).days
    assert alerta["cuotas_sin_pagar"] == len(esperadas)
    assert alerta["valor_cuota"] is None

    # Se paga UNA, tarde (hoy): falta la siguiente
    ok(pagar_cuota(client, h, vid, hoy))
    [alerta] = cuotas(client, h)
    assert alerta["fecha_vencimiento"] == esperadas[1].isoformat()
    assert alerta["cuotas_sin_pagar"] == len(esperadas) - 1

    # Un pago borrado deja de contar
    pagos = [ok(pagar_cuota(client, h, vid, hoy)) for _ in esperadas[1:]]
    assert cuotas(client, h) == []
    ok(client.delete(f"{API}/gastos/{pagos[-1]['id']}", headers=h), 204)
    assert cuotas(client, h)[0]["cuotas_sin_pagar"] == 1

    # Un pago de antes del mes de la primera cuota no cuenta (era de otra época)
    ok(pagar_cuota(client, h, vid, primera.replace(day=1) - timedelta(days=1)))
    assert cuotas(client, h)[0]["cuotas_sin_pagar"] == 1


def test_cada_vehiculo_con_su_cuota(client, base_datos):
    h = auth_headers(client, "admin.a")
    hoy = hoy_colombia()
    a = crear_vehiculo(client, h, cuota_desde=(hoy - timedelta(days=3)).isoformat())
    b = crear_vehiculo(client, h, placa="XYZ987", cuota_desde=hoy.isoformat())
    # La cuota de A no paga la de B
    ok(pagar_cuota(client, h, a["id"], hoy))
    [alerta] = cuotas(client, h)
    assert alerta["vehiculo_id"] == b["id"]
    assert alerta["dias_restantes"] == 0 and alerta["estado"] == "por_vencer"
    assert cuotas(client, h, a["id"]) == []
    assert len(cuotas(client, h, b["id"])) == 1


def test_la_campana_avisa_una_vez_por_vencimiento(client, base_datos):
    h = auth_headers(client, "admin.a")
    hoy = hoy_colombia()
    vence = hoy - timedelta(days=2)
    crear_vehiculo(client, h, cuota_desde=vence.isoformat(), cuota_valor="1500000")

    def generar() -> int:
        r = ok(client.post("/api/v1/notificaciones/generar-alertas", headers=h), 200)
        return r["detalle"]["cuota_turbo"]

    assert generar() == 1
    assert generar() == 0  # ya está pendiente: no se repite
    notas = ok(client.get("/api/v1/notificaciones?page_size=50", headers=h), 200)["items"]
    [nota] = [n for n in notas if n["tipo"] == "cuota_turbo"]
    assert nota["titulo"] == "Cuota de La Turbo sin pagar"
    assert nota["mensaje"] == f"Venció el {vence.strftime('%d/%m/%Y')} ($1.500.000)"
