"""ADELANTOS AL CONDUCTOR: una parte del pago del conductor de un viaje que se le da antes.

Lo que pidió el dueño: «la turbo le adelantó al chofer algo». Se mide, con cifras escritas
a mano, que:

  · la caja es verdad DÍA A DÍA: cada adelanto sale de la caja el día que se le dio y solo
    el resto del pago sale el día de salida; el total que sale es el mismo pago;
  · la utilidad y los gastos del viaje NO cambian (el pago es el mismo);
  · nunca se adelanta más que lo que falta del pago, ni se baja el pago por debajo de lo
    adelantado; sin pago anotado no hay adelanto; nada con fecha futura;
  · un viaje con adelantos no se anula, no se borra ni se cambia de vehículo;
  · permisos y empresas.

LOS DATOS (julio de 2026, la turbo ABC123):

    aporte de la quesera 30/06  $1.000.000
    viaje Nº 1 sale el 10/07, conductor Yojan, pago $300.000
    adelanto $100.000 el 05/07 · adelanto $50.000 el 08/07 → el resto, $150.000, el 10/07

    día    caja
    04/07  1.000.000
    05/07    900.000
    08/07    850.000
    10/07    700.000   (sin adelantos también daría 700.000: solo cambian los días)
"""
from decimal import Decimal

from app.modules.transporte.adelantos_service import (
    MENSAJE_ADELANTO_FUTURO,
    MENSAJE_ADELANTO_NO_ENCONTRADO,
    MENSAJE_ADELANTO_VIAJE_ANULADO,
)
from app.modules.transporte.service import MENSAJE_VEHICULO_CON_ADELANTOS
from tests.conftest import auth_headers
from tests.test_transporte import API, crear_vehiculo, crear_viaje
from tests.test_transporte_caja import movimiento
from tests.test_zzaudit_puertas_por_rol import usuario_con_rol

D = Decimal


def ok(r, codigo=201) -> dict:
    assert r.status_code == codigo, r.text
    return r.json() if r.content else {}


def detalle(r) -> str:
    return r.json()["error"]["detail"]


def adelantar(client, h, viaje_id, valor, fecha, concepto=None):
    payload = {"fecha": fecha, "valor": str(valor)}
    if concepto is not None:
        payload["concepto"] = concepto
    return client.post(f"{API}/viajes/{viaje_id}/adelantos-conductor", json=payload, headers=h)


def borrar(client, h, viaje_id, adelanto_id):
    return client.delete(f"{API}/viajes/{viaje_id}/adelantos-conductor/{adelanto_id}", headers=h)


def caja_al(client, h, hasta) -> Decimal:
    e = ok(client.get(f"{API}/caja/estado?hasta={hasta}", headers=h), 200)
    return D(e["caja"])


def leer(client, h, viaje_id) -> dict:
    return ok(client.get(f"{API}/viajes/{viaje_id}", headers=h), 200)


def escenario(client, h) -> dict:
    vehiculo = crear_vehiculo(client, h)
    ok(movimiento(client, h, vehiculo["id"], "aporte", 1_000_000, "2026-06-30"))
    viaje = crear_viaje(
        client, h, vehiculo["id"], conductor_nombre="Yojan", pago_conductor="300000"
    )
    primero = ok(adelantar(client, h, viaje["id"], 100_000, "2026-07-05", "  en   efectivo "))
    segundo = ok(adelantar(client, h, viaje["id"], 50_000, "2026-07-08"))
    return {"vehiculo": vehiculo, "viaje": viaje, "primero": primero, "segundo": segundo}


# ================================================================== las cifras
def test_la_caja_baja_el_dia_de_cada_adelanto_y_el_resto_el_dia_de_salida(client, base_datos):
    h = auth_headers(client, "admin.a")
    escenario(client, h)
    for dia, esperada in (
        ("2026-07-04", 1_000_000),
        ("2026-07-05", 900_000),
        ("2026-07-07", 900_000),
        ("2026-07-08", 850_000),
        ("2026-07-09", 850_000),
        ("2026-07-10", 700_000),
        ("2026-12-01", 700_000),
    ):
        assert caja_al(client, h, dia) == D(esperada), dia


def test_el_flujo_cuenta_los_adelantos_como_pago_a_conductores(client, base_datos):
    h = auth_headers(client, "admin.a")
    escenario(client, h)
    # Antes de salir: solo el primer adelanto
    c = ok(client.get(f"{API}/caja?desde=2026-07-01&hasta=2026-07-06", headers=h), 200)
    assert D(c["salidas"]["pago_conductores"]) == D(100_000)
    assert D(c["salidas"]["total"]) == D(100_000)
    assert D(c["caja_final"]) == D(900_000)
    # Todo julio: los dos adelantos y el resto = el pago entero
    c = ok(client.get(f"{API}/caja?desde=2026-07-01&hasta=2026-07-31", headers=h), 200)
    assert D(c["salidas"]["pago_conductores"]) == D(300_000)
    assert D(c["egresos_por_pagador"]["caja"]) == D(300_000)
    assert D(c["caja_final"]) == D(c["caja_inicial"]) + D(c["entradas"]["total"]) - D(
        c["salidas"]["total"]
    )
    # Del 08 al 31: el segundo adelanto y el resto
    c = ok(client.get(f"{API}/caja?desde=2026-07-08&hasta=2026-07-31", headers=h), 200)
    assert D(c["caja_inicial"]) == D(900_000)
    assert D(c["salidas"]["pago_conductores"]) == D(200_000)
    # La serie suma lo mismo que el flujo
    assert sum(D(p["salidas"]) for p in c["serie"]) == D(c["salidas"]["total"])


def test_el_viaje_muestra_lo_adelantado_y_la_utilidad_no_cambia(client, base_datos):
    h = auth_headers(client, "admin.a")
    datos = escenario(client, h)
    v = leer(client, h, datos["viaje"]["id"])
    assert D(v["pago_conductor"]) == D(300_000)
    assert D(v["adelantado_conductor"]) == D(150_000)
    assert D(v["pago_conductor_restante"]) == D(150_000)
    assert D(v["pago_conductor"]) == D(v["adelantado_conductor"]) + D(v["pago_conductor_restante"])
    assert D(v["total_gastos_viaje"]) == D(300_000)
    assert D(v["utilidad"]) == D(-300_000)
    assert D(v["caja_del_viaje"]) == D(-300_000)
    adelantos = v["adelantos_conductor"]
    assert [(a["fecha"], D(a["valor"])) for a in adelantos] == [
        ("2026-07-05", D(100_000)), ("2026-07-08", D(50_000)),
    ]
    assert adelantos[0]["concepto"] == "en efectivo"
    # La lista de viajes también trae las dos partes
    fila = ok(client.get(f"{API}/viajes", headers=h), 200)["items"][0]
    assert D(fila["adelantado_conductor"]) == D(150_000)
    assert D(fila["pago_conductor_restante"]) == D(150_000)


def test_borrar_un_adelanto_devuelve_esa_parte_al_dia_de_salida(client, base_datos):
    h = auth_headers(client, "admin.a")
    datos = escenario(client, h)
    vid = datos["viaje"]["id"]
    ok(borrar(client, h, vid, datos["primero"]["id"]), 204)
    assert caja_al(client, h, "2026-07-05") == D(1_000_000)
    assert caja_al(client, h, "2026-07-08") == D(950_000)
    assert caja_al(client, h, "2026-07-10") == D(700_000)
    v = leer(client, h, vid)
    assert D(v["adelantado_conductor"]) == D(50_000)
    assert len(v["adelantos_conductor"]) == 1
    # Borrado dos veces: ya no existe
    r = borrar(client, h, vid, datos["primero"]["id"])
    assert r.status_code == 404 and detalle(r) == MENSAJE_ADELANTO_NO_ENCONTRADO


def test_se_puede_adelantar_todo_el_pago(client, base_datos):
    h = auth_headers(client, "admin.a")
    datos = escenario(client, h)
    vid = datos["viaje"]["id"]
    ok(adelantar(client, h, vid, "150000.00", "2026-07-09"))
    v = leer(client, h, vid)
    assert D(v["pago_conductor_restante"]) == D(0)
    assert caja_al(client, h, "2026-07-09") == D(700_000)
    assert caja_al(client, h, "2026-07-10") == D(700_000)


# =================================================================== las reglas
def test_no_se_adelanta_mas_de_lo_que_falta_del_pago(client, base_datos):
    h = auth_headers(client, "admin.a")
    datos = escenario(client, h)
    r = adelantar(client, h, datos["viaje"]["id"], "150000.01", "2026-07-09")
    assert r.status_code == 422
    assert detalle(r) == (
        "No se puede adelantar $150.000,01: el pago del conductor en este viaje es "
        "$300.000 y ya se le adelantaron $150.000, así que falta $150.000. Si se le va a "
        "pagar más, cambie primero el pago (use «Editar» del viaje)"
    )


def test_sin_pago_anotado_no_hay_adelanto(client, base_datos):
    h = auth_headers(client, "admin.a")
    vehiculo = crear_vehiculo(client, h)
    viaje = crear_viaje(client, h, vehiculo["id"], conductor_nombre="Yojan")
    r = adelantar(client, h, viaje["id"], 1000, "2026-07-09")
    assert r.status_code == 422
    assert "no tiene anotado cuánto se le paga al conductor" in detalle(r)
    # Con el pago anotado, uno de más (y sin adelantos antes) dice solo el pago
    ok(client.put(f"{API}/viajes/{viaje['id']}", json={"pago_conductor": "1000"}, headers=h), 200)
    r = adelantar(client, h, viaje["id"], 2000, "2026-07-09")
    assert detalle(r).startswith(
        "No se puede adelantar $2.000: el pago del conductor en este viaje es $1.000. "
    )


def test_no_se_adelanta_con_fecha_futura_ni_en_un_viaje_anulado(client, base_datos):
    h = auth_headers(client, "admin.a")
    vehiculo = crear_vehiculo(client, h)
    viaje = crear_viaje(client, h, vehiculo["id"], pago_conductor="100000")
    r = adelantar(client, h, viaje["id"], 1000, "2099-01-01")
    assert r.status_code == 422 and detalle(r) == MENSAJE_ADELANTO_FUTURO
    ok(client.post(f"{API}/viajes/{viaje['id']}/anular", headers=h), 200)
    r = adelantar(client, h, viaje["id"], 1000, "2026-07-09")
    assert r.status_code == 422 and detalle(r) == MENSAJE_ADELANTO_VIAJE_ANULADO


def test_con_el_viaje_finalizado_se_adelanta_y_el_mensaje_dice_reabrir(client, base_datos):
    h = auth_headers(client, "admin.a")
    vehiculo = crear_vehiculo(client, h)
    viaje = crear_viaje(client, h, vehiculo["id"], pago_conductor="100000")
    ok(client.post(f"{API}/viajes/{viaje['id']}/finalizar", json={"fecha_regreso": "2026-07-12"},
                   headers=h), 200)
    ok(adelantar(client, h, viaje["id"], 40_000, "2026-07-09"))
    r = adelantar(client, h, viaje["id"], 70_000, "2026-07-09")
    assert r.status_code == 422
    assert detalle(r).endswith("(reabra el viaje y use «Editar»)")


def test_el_pago_no_baja_de_lo_adelantado(client, base_datos):
    h = auth_headers(client, "admin.a")
    datos = escenario(client, h)
    vid = datos["viaje"]["id"]
    r = client.put(f"{API}/viajes/{vid}", json={"pago_conductor": "149999.99"}, headers=h)
    assert r.status_code == 422
    assert detalle(r) == (
        "A Yojan ya se le adelantaron $150.000 de este viaje: el pago no puede quedar en "
        "menos. Si el adelanto estaba mal, elimínelo primero"
    )
    ok(client.put(f"{API}/viajes/{vid}", json={"pago_conductor": "150000"}, headers=h), 200)
    assert D(leer(client, h, vid)["pago_conductor_restante"]) == D(0)
    # Subirlo sí se puede, y el resto sale el día de salida
    ok(client.put(f"{API}/viajes/{vid}", json={"pago_conductor": "400000"}, headers=h), 200)
    assert caja_al(client, h, "2026-07-10") == D(600_000)
    # Editar otra cosa no toca el pago
    ok(client.put(f"{API}/viajes/{vid}", json={"destino": "Bogotá"}, headers=h), 200)


def test_un_viaje_con_adelantos_no_se_anula_ni_se_borra_ni_cambia_de_vehiculo(client, base_datos):
    h = auth_headers(client, "admin.a")
    datos = escenario(client, h)
    vid = datos["viaje"]["id"]
    r = client.post(f"{API}/viajes/{vid}/anular", headers=h)
    assert r.status_code == 422
    assert detalle(r) == (
        "No se puede anular: a Yojan se le adelantaron $150.000 de su pago en este viaje, y "
        "es plata que salió de la caja. Si el viaje se hizo, finalícelo en vez de anularlo. "
        "Si el adelanto no va, elimínelo primero (en «Pago al conductor» del viaje)"
    )
    for confirmar in ("", "?con_abonos=true"):
        r = client.delete(f"{API}/viajes/{vid}{confirmar}", headers=h)
        assert r.status_code == 422
        assert detalle(r).startswith("No se puede eliminar: a Yojan se le adelantaron")
    otro = crear_vehiculo(client, h, placa="XYZ987")
    r = client.put(f"{API}/viajes/{vid}", json={"vehiculo_id": otro["id"]}, headers=h)
    assert r.status_code == 422 and detalle(r) == MENSAJE_VEHICULO_CON_ADELANTOS

    # Sin adelantos, se anula como siempre
    ok(borrar(client, h, vid, datos["primero"]["id"]), 204)
    ok(borrar(client, h, vid, datos["segundo"]["id"]), 204)
    ok(client.post(f"{API}/viajes/{vid}/anular", headers=h), 200)
    assert caja_al(client, h, "2026-07-31") == D(1_000_000)


# ============================================================ permisos y empresas
def test_otra_empresa_no_ve_ni_toca_los_adelantos(client, base_datos):
    h = auth_headers(client, "admin.a")
    datos = escenario(client, h)
    vid = datos["viaje"]["id"]
    hb = auth_headers(client, "admin.b")
    assert adelantar(client, hb, vid, 1000, "2026-07-09").status_code == 404
    assert borrar(client, hb, vid, datos["primero"]["id"]).status_code == 404
    # Ni con un viaje propio y el adelanto de otro
    vb = crear_viaje(client, hb, crear_vehiculo(client, hb)["id"], pago_conductor="1000")
    assert borrar(client, hb, vb["id"], datos["primero"]["id"]).status_code == 404
    assert len(leer(client, h, vid)["adelantos_conductor"]) == 2


def test_los_permisos_de_los_adelantos(client, base_datos, db_session):
    empresa = base_datos["empresa_a"].id
    admin = auth_headers(client, "admin.a")
    datos = escenario(client, admin)
    vid, aid = datos["viaje"]["id"], datos["primero"]["id"]

    usuario_con_rol(db_session, empresa, "con.adel", "Consulta")
    consulta = auth_headers(client, "con.adel")
    assert adelantar(client, consulta, vid, 1000, "2026-07-09").status_code == 403
    assert borrar(client, consulta, vid, aid).status_code == 403

    usuario_con_rol(db_session, empresa, "aux.adel", "Auxiliar")
    aux = auth_headers(client, "aux.adel")
    ok(adelantar(client, aux, vid, 1000, "2026-07-09"))
    assert borrar(client, aux, vid, aid).status_code == 403

    ok(borrar(client, admin, vid, aid), 204)
    assert client.post(f"{API}/viajes/{vid}/adelantos-conductor",
                       json={"fecha": "2026-07-09", "valor": "1"}).status_code in (401, 403)


def test_el_valor_tiene_que_ser_positivo(client, base_datos):
    h = auth_headers(client, "admin.a")
    datos = escenario(client, h)
    for valor in ("0", "-5"):
        assert adelantar(client, h, datos["viaje"]["id"], valor, "2026-07-09").status_code == 422
