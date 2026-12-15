"""PAGO DEL CONDUCTOR QUE SE LE QUEDA DEBIENDO, Y PRÉSTAMOS DE LA TURBO.

Lo que pidió el dueño: «ahora se le está pagando todo el mes completo al conductor, no por
viaje», y «poner en caja y deudas que se le prestó a alguien y queda debiendo eso a la
caja». Se mide, con cifras escritas a mano, que:

  · desde la fecha que dice el vehículo, el pago de cada viaje NO sale de la caja el día de
    salida: se le debe al conductor a su nombre (columna «pago de sus viajes»); los viajes
    de antes siguen como siempre; la utilidad del viaje es la misma;
  · al pagarle el mes (un pago suelto) baja la caja y la deuda;
  · lo que la turbo le presta a alguien sale de la caja y esa persona le queda debiendo; a
    un chofer se le descuenta de lo que se le debe; lo que devuelve vuelve a entrar;
  · nunca se paga ni se devuelve más de lo que se debe; nada deja una deuda pagada de más;
  · los desgloses suman exacto: posición, saldo de cada fila, flujo y serie.

LOS DATOS (la turbo ABC123, pago al conductor que se le debe desde el 01/12/2026):

    aporte de la quesera 20/11        $2.000.000
    viaje A sale 28/11, Yeffer, pago     $500.000   → sale de la caja (antes del 01/12)
    viaje B sale 05/12, Yeffer, pago     $600.000   → se le debe
    viaje C sale 10/12, Yeffer, pago     $600.000   → se le debe

    caja al 30/11 = 2.000.000 - 500.000 = 1.500.000 (y así se queda: B y C no salen)
    se le debe a Yeffer al 31/12 = 1.200.000
"""
from decimal import Decimal

from tests.conftest import auth_headers
from tests.test_transporte import API, crear_vehiculo, crear_viaje
from tests.test_transporte_caja import movimiento

D = Decimal
DESDE = "2026-12-01"


def ok(r, codigo=201) -> dict:
    assert r.status_code == codigo, r.text
    return r.json() if r.content else {}


def detalle(r) -> str:
    return r.json()["error"]["detail"]


def estado(client, h, hasta=None, vehiculo_id=None) -> dict:
    q = []
    if hasta:
        q.append(f"hasta={hasta}")
    if vehiculo_id:
        q.append(f"vehiculo_id={vehiculo_id}")
    return ok(client.get(f"{API}/caja/estado?{'&'.join(q)}", headers=h), 200)


def fila(e, contraparte, nombre=None) -> dict | None:
    for d in e["deudas"]:
        if d["contraparte"] == contraparte and (nombre is None or d["nombre"] == nombre):
            return d
    return None


def escenario(client, h) -> dict:
    vehiculo = crear_vehiculo(client, h, pago_conductor_se_debe_desde=DESDE)
    vid = vehiculo["id"]
    ok(movimiento(client, h, vid, "aporte", 2_000_000, "2026-11-20"))
    viajes = {
        clave: crear_viaje(
            client, h, vid, fecha_salida=salida, conductor_nombre="Yeffer",
            pago_conductor=str(pago),
        )
        for clave, salida, pago in (
            ("A", "2026-11-28", 500_000), ("B", "2026-12-05", 600_000),
            ("C", "2026-12-10", 600_000),
        )
    }
    return {"vehiculo": vehiculo, "vid": vid, **viajes}


def golden(e) -> None:
    """Todo desglose suma exacto la cifra grande."""
    positivos = sum((D(d["saldo"]) for d in e["deudas"] if D(d["saldo"]) > 0), D(0))
    negativos = sum((-D(d["saldo"]) for d in e["deudas"] if D(d["saldo"]) < 0), D(0))
    assert D(e["total_deuda"]) == positivos
    assert D(e["total_le_deben"]) == negativos
    assert D(e["posicion_neta"]) == (
        D(e["caja"]) + D(e["por_cobrar"]) + D(e["viaticos_en_poder"])
        + D(e["total_le_deben"]) - D(e["total_deuda"])
    )
    for d in e["deudas"]:
        assert D(d["saldo"]) == (
            D(d["prestado"]) + D(d["gastos_pagados"]) + D(d["pago_viajes"]) + D(d["devolvio"])
            - D(d["pagado"]) - D(d["le_presto"])
        )


# ======================================================= el pago que se le queda debiendo
def test_desde_la_fecha_del_vehiculo_el_pago_se_le_debe_y_no_sale_de_la_caja(
    client, base_datos
):
    h = auth_headers(client, "admin.a")
    datos = escenario(client, h)
    assert datos["vehiculo"]["pago_conductor_se_debe_desde"] == DESDE
    for dia, caja in (("2026-11-27", 2_000_000), ("2026-11-28", 1_500_000),
                      ("2026-12-05", 1_500_000), ("2026-12-31", 1_500_000)):
        assert D(estado(client, h, dia)["caja"]) == D(caja), dia
    e = estado(client, h, "2026-12-31")
    yeffer = fila(e, "conductor", "Yeffer")
    assert (D(yeffer["pago_viajes"]), D(yeffer["gastos_pagados"]), D(yeffer["saldo"])) == (
        D(1_200_000), D(0), D(1_200_000))
    assert D(e["total_deuda"]) == D(1_200_000)
    golden(e)
    # Al 06/12 solo se le debe el viaje B
    assert D(fila(estado(client, h, "2026-12-06"), "conductor", "Yeffer")["saldo"]) == D(600_000)


def test_el_viaje_dice_que_se_le_debe_y_la_utilidad_no_cambia(client, base_datos):
    h = auth_headers(client, "admin.a")
    datos = escenario(client, h)
    a = ok(client.get(f"{API}/viajes/{datos['A']['id']}", headers=h), 200)
    b = ok(client.get(f"{API}/viajes/{datos['B']['id']}", headers=h), 200)
    assert (a["pago_conductor_se_debe"], D(a["pago_conductor_de_caja"])) == (False, D(500_000))
    assert (b["pago_conductor_se_debe"], D(b["pago_conductor_de_caja"])) == (True, D(0))
    # Es gasto del viaje igual: la utilidad no depende de cuándo se le pague
    assert (D(b["total_gastos_viaje"]), D(b["utilidad"])) == (D(600_000), D(-600_000))
    # Pero no salió de la caja: el viaje no le quitó nada
    assert (D(a["caja_del_viaje"]), D(b["caja_del_viaje"])) == (D(-500_000), D(0))


def test_el_flujo_no_cuenta_el_pago_debido_como_salida_y_si_por_quien_lo_puso(
    client, base_datos
):
    h = auth_headers(client, "admin.a")
    escenario(client, h)
    c = ok(client.get(f"{API}/caja?desde=2026-11-01&hasta=2026-12-31", headers=h), 200)
    assert D(c["salidas"]["pago_conductores"]) == D(500_000)
    p = c["egresos_por_pagador"]
    assert D(p["caja"]) == D(500_000)
    # Lo que se le debe de sus viajes va aparte: no lo puso de su bolsillo
    assert D(p["conductor"]) == D(0)
    assert D(p["pago_debido"]) == D(1_200_000)
    assert D(p["total"]) == D(1_700_000) == sum(
        D(p[k]) for k in ("caja", "conductor", "quesera", "proveedor", "viaticos", "pago_debido")
    )
    assert D(c["caja_final"]) == D(1_500_000)
    assert D(c["serie"][-1]["deuda"]) == D(c["estado"]["total_deuda"]) == D(1_200_000)


def test_pagarle_el_mes_baja_la_caja_y_la_deuda(client, base_datos):
    h = auth_headers(client, "admin.a")
    datos = escenario(client, h)
    vid = datos["vid"]
    r = movimiento(client, h, vid, "pago", 1_300_000, "2026-12-31",
                   contraparte="conductor", contraparte_nombre="Yeffer")
    assert r.status_code == 422
    assert "supera lo que la turbo le debe a Yeffer ($1.200.000)" in detalle(r)
    ok(movimiento(client, h, vid, "pago", 1_200_000, "2026-12-31",
                  contraparte="conductor", contraparte_nombre="yeffer "))
    e = estado(client, h, "2026-12-31")
    assert D(e["caja"]) == D(300_000)
    assert D(fila(e, "conductor", "Yeffer")["saldo"]) == D(0)
    golden(e)


def test_ya_pagado_no_se_borra_ni_se_baja_el_pago_ni_se_quita_la_fecha(client, base_datos):
    h = auth_headers(client, "admin.a")
    datos = escenario(client, h)
    vid = datos["vid"]
    ok(movimiento(client, h, vid, "pago", 1_200_000, "2026-12-31",
                  contraparte="conductor", contraparte_nombre="Yeffer"))
    esperado = "a Yeffer la turbo ya le pagó $1.200.000"
    # Bajar el pago de un viaje
    r = client.put(f"{API}/viajes/{datos['C']['id']}", json={"pago_conductor": "100000"},
                   headers=h)
    assert r.status_code == 422 and esperado in detalle(r), r.text
    # Anularlo
    r = client.post(f"{API}/viajes/{datos['C']['id']}/anular", headers=h)
    assert r.status_code == 422 and esperado in detalle(r), r.text
    # Quitar la fecha del vehículo (los pagos volverían a salir de la caja)
    r = client.put(f"{API}/vehiculos/{vid}", json={"pago_conductor_se_debe_desde": None},
                   headers=h)
    assert r.status_code == 422 and esperado in detalle(r), r.text
    # Subir el pago sí se puede: se le debe más
    ok(client.put(f"{API}/viajes/{datos['C']['id']}", json={"pago_conductor": "650000"},
                  headers=h), 200)
    assert D(fila(estado(client, h), "conductor", "Yeffer")["saldo"]) == D(50_000)


def test_sin_pagos_la_fecha_del_vehiculo_se_puede_mover(client, base_datos):
    h = auth_headers(client, "admin.a")
    datos = escenario(client, h)
    ok(client.put(f"{API}/vehiculos/{datos['vid']}",
                  json={"pago_conductor_se_debe_desde": "2026-12-06"}, headers=h), 200)
    e = estado(client, h, "2026-12-31")
    assert D(e["caja"]) == D(900_000)  # el viaje B volvió a salir de la caja
    assert D(fila(e, "conductor", "Yeffer")["saldo"]) == D(600_000)
    ok(client.put(f"{API}/vehiculos/{datos['vid']}",
                  json={"pago_conductor_se_debe_desde": None}, headers=h), 200)
    e = estado(client, h, "2026-12-31")
    assert D(e["caja"]) == D(300_000) and fila(e, "conductor", "Yeffer") is None


# ============================================================== préstamos de la turbo
def test_lo_que_se_le_presta_al_chofer_se_descuenta_de_lo_que_se_le_debe(client, base_datos):
    h = auth_headers(client, "admin.a")
    datos = escenario(client, h)
    vid = datos["vid"]
    ok(movimiento(client, h, vid, "prestamo_dado", 100_000, "2026-12-15",
                  contraparte="conductor", contraparte_nombre="Yeffer"))
    e = estado(client, h, "2026-12-31")
    assert D(e["caja"]) == D(1_400_000)
    yeffer = fila(e, "conductor", "Yeffer")
    assert (D(yeffer["le_presto"]), D(yeffer["saldo"])) == (D(100_000), D(1_100_000))
    golden(e)
    c = ok(client.get(f"{API}/caja?desde=2026-12-01&hasta=2026-12-31", headers=h), 200)
    assert D(c["salidas"]["prestamos_dados"]) == D(100_000)
    assert D(c["salidas"]["total"]) == D(100_000)
    # Se le paga lo que queda: el préstamo ya está descontado
    r = movimiento(client, h, vid, "pago", 1_200_000, "2026-12-31",
                   contraparte="conductor", contraparte_nombre="Yeffer")
    assert r.status_code == 422 and "($1.100.000)" in detalle(r)
    # Y no "devuelve" un préstamo que ya se le descontó
    r = movimiento(client, h, vid, "devolucion", 100_000, "2026-12-31",
                   contraparte="conductor", contraparte_nombre="Yeffer")
    assert r.status_code == 422
    assert detalle(r) == (
        "Yeffer no le debe nada a la turbo: es la turbo la que le debe $1.100.000, ya "
        "descontado lo que se le prestó"
    )
    ok(movimiento(client, h, vid, "pago", 1_100_000, "2026-12-31",
                  contraparte="conductor", contraparte_nombre="Yeffer"))
    e = estado(client, h, "2026-12-31")
    assert D(e["caja"]) == D(300_000) and D(fila(e, "conductor", "Yeffer")["saldo"]) == D(0)


def test_un_prestamo_a_otra_persona_queda_debiendose_a_la_turbo(client, base_datos):
    h = auth_headers(client, "admin.a")
    vehiculo = crear_vehiculo(client, h)
    vid = vehiculo["id"]
    ok(movimiento(client, h, vid, "aporte", 1_000_000, "2026-12-01"))
    r = movimiento(client, h, vid, "prestamo_dado", 200_000, "2026-12-02",
                   contraparte="persona")
    assert r.status_code == 422 and detalle(r) == "Escriba el nombre de la persona"
    prestamo = ok(movimiento(client, h, vid, "prestamo_dado", 200_000, "2026-12-02",
                             contraparte="persona", contraparte_nombre=" Pedro  Pérez"))
    e = estado(client, h)
    pedro = fila(e, "persona", "Pedro Pérez")
    assert (D(pedro["saldo"]), D(e["total_le_deben"]), D(e["total_deuda"])) == (
        D(-200_000), D(200_000), D(0))
    assert (D(e["caja"]), D(e["posicion_neta"])) == (D(800_000), D(1_000_000))
    golden(e)
    # A la turbo nadie le paga lo que Pedro le debe
    r = movimiento(client, h, vid, "pago", 1, "2026-12-03",
                   contraparte="persona", contraparte_nombre="Pedro Pérez")
    assert r.status_code == 422
    assert "le debe $200.000 a la turbo" in detalle(r)
    # Devuelve de más: no
    r = movimiento(client, h, vid, "devolucion", 250_000, "2026-12-03",
                   contraparte="persona", contraparte_nombre="Pedro Pérez")
    assert r.status_code == 422
    assert detalle(r) == (
        "La devolución ($250.000) supera lo que Pedro Pérez le debe a la turbo ($200.000)"
    )
    devolucion = ok(movimiento(client, h, vid, "devolucion", 150_000, "2026-12-03",
                               contraparte="persona", contraparte_nombre="pedro pérez"))
    e = estado(client, h)
    assert (D(e["caja"]), D(e["total_le_deben"])) == (D(950_000), D(50_000))
    c = ok(client.get(f"{API}/caja?desde=2026-12-01&hasta=2026-12-31", headers=h), 200)
    assert D(c["entradas"]["prestamos_devueltos"]) == D(150_000)
    assert D(c["caja_final"]) == D(950_000)
    # El préstamo no se borra mientras haya devoluciones
    r = client.delete(f"{API}/caja/movimientos/{prestamo['id']}", headers=h)
    assert r.status_code == 422
    assert "Pedro Pérez ya devolvió $150.000" in detalle(r)
    ok(client.delete(f"{API}/caja/movimientos/{devolucion['id']}", headers=h), 204)
    ok(client.delete(f"{API}/caja/movimientos/{prestamo['id']}", headers=h), 204)
    e = estado(client, h)
    assert D(e["caja"]) == D(1_000_000) and D(e["total_le_deben"]) == D(0)


def test_un_prestamo_no_hace_parecer_pagado_de_mas_lo_que_no_lo_esta(client, base_datos):
    """El chofer debe a la turbo un préstamo (saldo negativo): borrar un gasto suyo que
    nadie le ha pagado se puede; la guardia mira lo pagado, no el préstamo."""
    h = auth_headers(client, "admin.a")
    vehiculo = crear_vehiculo(client, h)
    vid = vehiculo["id"]
    ok(movimiento(client, h, vid, "aporte", 1_000_000, "2026-07-01"))
    viaje = crear_viaje(client, h, vid, conductor_nombre="Yeffer")
    gasto = ok(client.post(
        f"{API}/viajes/{viaje['id']}/gastos",
        json={"fecha": "2026-07-10", "categoria": "peajes", "valor": "30000",
              "pagado_por": "conductor", "pagado_por_nombre": "Yeffer"},
        headers=h,
    ))
    ok(movimiento(client, h, vid, "prestamo_dado", 100_000, "2026-07-11",
                  contraparte="conductor", contraparte_nombre="Yeffer"))
    assert D(fila(estado(client, h), "conductor", "Yeffer")["saldo"]) == D(-70_000)
    ok(client.delete(f"{API}/gastos/{gasto['id']}", headers=h), 204)
    assert D(fila(estado(client, h), "conductor", "Yeffer")["saldo"]) == D(-100_000)


def test_la_serie_cuenta_solo_lo_que_debe_la_turbo(client, base_datos):
    h = auth_headers(client, "admin.a")
    datos = escenario(client, h)
    ok(movimiento(client, h, datos["vid"], "prestamo_dado", 300_000, "2026-12-20",
                  contraparte="persona", contraparte_nombre="Pedro"))
    c = ok(client.get(f"{API}/caja?desde=2026-12-01&hasta=2026-12-31", headers=h), 200)
    # Lo que Pedro le debe no le resta a lo que la turbo le debe a Yeffer
    assert D(c["serie"][-1]["deuda"]) == D(c["estado"]["total_deuda"]) == D(1_200_000)
    assert D(c["estado"]["total_le_deben"]) == D(300_000)
    assert D(c["serie"][-1]["saldo"]) == D(c["caja_final"]) == D(1_200_000)
    golden(c["estado"])
