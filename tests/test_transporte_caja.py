"""LA CAJA Y LAS DEUDAS DE LA TURBO: lo que pidió el dueño.

"A veces la turbo no ha generado caja suficiente y toca prestarle, y a veces el chofer
pone de su bolsillo y se le tiene que regresar". Aquí se mide, con cifras escritas a mano
(el dueño las verifica con calculadora), que:

  · lo que pagó el chofer o la quesera NO sale de la caja, pero sí cuenta en la utilidad
    y deja a la turbo debiéndole a quien lo puso;
  · un pago no puede superar lo que se debe, y un préstamo ya pagado no se borra;
  · todo desglose suma EXACTO la cifra grande y cuadra con el resumen de rentabilidad.

EL ESCENARIO (julio de 2026, una turbo, un chofer "Yojan"):

    viaje 10/07  conductor Yojan, pago $200.000
        flete de contado (Don Pedro)  100 kg × $1.200   $120.000  → cobrado 10/07
        flete a crédito (cliente)      50 kg × $1.200    $60.000  → abono $20.000 el 12/07
        queso propio                   20 kg × $1.200    $24.000  → valor de referencia
        combustible    $150.000  paga la caja
        peajes          $30.000  paga el chofer (sin nombre: es el del viaje)
        viáticos        $20.000  paga la quesera
    mantenimiento 11/07  $50.000   paga la caja
    SOAT expedido 05/07 $100.000   paga la quesera
    préstamo de la quesera 09/07   $500.000
    pago a la quesera      20/07   $100.000
    reintegro al chofer    21/07    $30.000  (escrito "yojan " en minúscula)

LAS CIFRAS QUE SALEN:

    entradas   140.000 de cobros + 500.000 de préstamo                   = 640.000
    salidas    150.000 gastos + 200.000 conductor + 50.000 mantenimiento
               + 130.000 de pagos (100.000 + 30.000)                     = 530.000
    caja       640.000 − 530.000                                         = 110.000
    deuda      quesera 500.000 + 20.000 + 100.000 − 100.000              = 520.000
               Yojan 30.000 − 30.000                                     =       0
    por cobrar 60.000 − 20.000                                           =  40.000
    posición   110.000 + 40.000 − 520.000                                = −370.000
    egresos    caja 400.000 + chofer 30.000 + quesera 120.000            = 550.000
"""
import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest

from app.modules.transporte.caja_service import (
    granularidad_para,
    inicio_del_tramo,
    siguiente_tramo,
)
from tests.conftest import auth_headers
from tests.test_transporte import (
    API,
    abonar,
    crear_cliente,
    crear_servicio,
    crear_vehiculo,
    crear_viaje,
    detalle_error,
)
from tests.test_zzaudit_puertas_por_rol import usuario_con_rol

D = Decimal
RANGO = "desde=2026-07-01&hasta=2026-07-31"


def plata(valor) -> float:
    return float(valor)


def movimiento(client, headers, vehiculo_id, tipo, valor, fecha="2026-07-15", **campos):
    payload = {"vehiculo_id": vehiculo_id, "fecha": fecha, "tipo": tipo, "valor": str(valor), **campos}
    return client.post(f"{API}/caja/movimientos", json=payload, headers=headers)


def gasto_de_viaje(client, headers, viaje_id, categoria, valor, fecha="2026-07-10", **campos):
    r = client.post(
        f"{API}/viajes/{viaje_id}/gastos",
        json={"fecha": fecha, "categoria": categoria, "valor": str(valor), **campos},
        headers=headers,
    )
    assert r.status_code == 201, r.text
    return r.json()


def escenario(client, headers) -> dict:
    """El escenario del encabezado, armado por la API como lo haría el dueño."""
    vehiculo = crear_vehiculo(client, headers)
    cliente = crear_cliente(client, headers)
    viaje = crear_viaje(
        client, headers, vehiculo["id"], conductor_nombre="Yojan", pago_conductor="200000"
    )
    crear_servicio(
        client, headers, viaje["id"], cliente_nombre="Don Pedro", kilos="100",
        pagado_de_contado=True,
    )
    credito = crear_servicio(client, headers, viaje["id"], cliente_id=cliente["id"], kilos="50")
    crear_servicio(client, headers, viaje["id"], es_interno=True, kilos="20")
    r = abonar(client, headers, credito["id"], fecha="2026-07-12", valor="20000")
    assert r.status_code == 200, r.text

    gasto_de_viaje(client, headers, viaje["id"], "combustible", 150000)
    gasto_de_viaje(client, headers, viaje["id"], "peajes", 30000, pagado_por="conductor")
    gasto_de_viaje(client, headers, viaje["id"], "viaticos", 20000, pagado_por="quesera")
    r = client.post(
        f"{API}/mantenimientos",
        json={"vehiculo_id": vehiculo["id"], "fecha": "2026-07-11",
              "descripcion": "Cambio de aceite", "valor": "50000"},
        headers=headers,
    )
    assert r.status_code == 201, r.text
    r = client.post(
        f"{API}/documentos",
        json={"vehiculo_id": vehiculo["id"], "tipo": "soat", "fecha_expedicion": "2026-07-05",
              "fecha_vencimiento": "2027-07-05", "valor": "100000", "pagado_por": "quesera"},
        headers=headers,
    )
    assert r.status_code == 201, r.text

    for tipo, valor, fecha, extra in (
        ("prestamo", 500000, "2026-07-09", {}),
        ("pago", 100000, "2026-07-20", {}),
        ("pago", 30000, "2026-07-21", {"contraparte": "conductor", "contraparte_nombre": "yojan "}),
    ):
        r = movimiento(client, headers, vehiculo["id"], tipo, valor, fecha, **extra)
        assert r.status_code == 201, r.text
    return {"vehiculo": vehiculo, "viaje": viaje, "cliente": cliente}


def caja(client, headers, rango=RANGO, extra=""):
    r = client.get(f"{API}/caja?{rango}{extra}", headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


# ================================================================== las cifras
def test_la_caja_y_las_deudas_dan_las_cifras_del_escenario(client, base_datos):
    headers = auth_headers(client, "admin.a")
    escenario(client, headers)
    c = caja(client, headers)

    assert plata(c["caja_inicial"]) == 0
    assert plata(c["entradas"]["cobros_fletes"]) == 140_000
    assert plata(c["entradas"]["prestamos"]) == 500_000
    assert plata(c["entradas"]["total"]) == 640_000
    s = c["salidas"]
    assert plata(s["gastos"]) == 150_000
    assert plata(s["pago_conductores"]) == 200_000
    assert plata(s["mantenimientos"]) == 50_000
    assert plata(s["documentos"]) == 0  # lo pagó la quesera, no la caja
    assert plata(s["pagos_deudas"]) == 130_000
    assert plata(s["retiros"]) == 0
    assert plata(s["total"]) == 530_000
    assert plata(c["variacion"]) == 110_000
    assert plata(c["caja_final"]) == 110_000

    e = c["estado"]
    assert plata(e["caja"]) == 110_000 == plata(c["caja_final"])
    assert plata(e["por_cobrar"]) == 40_000
    assert plata(e["total_deuda"]) == 520_000
    assert plata(e["posicion_neta"]) == -370_000

    por_nombre = {(d["contraparte"], d["nombre"]): d for d in e["deudas"]}
    quesera = por_nombre[("quesera", None)]
    assert plata(quesera["prestado"]) == 500_000
    assert plata(quesera["gastos_pagados"]) == 120_000  # 20.000 de viáticos + 100.000 del SOAT
    assert plata(quesera["pagado"]) == 100_000
    assert plata(quesera["saldo"]) == 520_000
    # "yojan " y "Yojan" son el mismo chofer: el nombre que quedó es el del viaje
    yojan = por_nombre[("conductor", "Yojan")]
    assert plata(yojan["gastos_pagados"]) == 30_000
    assert plata(yojan["pagado"]) == 30_000
    assert plata(yojan["saldo"]) == 0
    assert len(e["deudas"]) == 2

    p = c["egresos_por_pagador"]
    assert (plata(p["caja"]), plata(p["conductor"]), plata(p["quesera"])) == (400_000, 30_000, 120_000)
    assert plata(p["total"]) == 550_000


def test_la_regla_de_oro_los_desgloses_suman_la_cifra_grande(client, base_datos):
    headers = auth_headers(client, "admin.a")
    escenario(client, headers)
    c = caja(client, headers)
    e, s, deudas = c["entradas"], c["salidas"], c["estado"]["deudas"]

    assert plata(e["total"]) == plata(e["cobros_fletes"]) + plata(e["prestamos"]) + plata(e["aportes"])
    assert plata(s["total"]) == sum(
        plata(s[k]) for k in
        ("gastos", "pago_conductores", "mantenimientos", "documentos", "pagos_deudas", "retiros")
    )
    assert plata(c["caja_final"]) == plata(c["caja_inicial"]) + plata(e["total"]) - plata(s["total"])
    for d in deudas:
        assert plata(d["saldo"]) == plata(d["prestado"]) + plata(d["gastos_pagados"]) - plata(d["pagado"])
    estado = c["estado"]
    assert plata(estado["total_deuda"]) == sum(plata(d["saldo"]) for d in deudas)
    assert plata(estado["posicion_neta"]) == (
        plata(estado["caja"]) + plata(estado["por_cobrar"]) - plata(estado["total_deuda"])
    )


def test_los_egresos_por_pagador_suman_lo_mismo_que_el_resumen(client, base_datos):
    """La caja y el resumen de rentabilidad hablan del MISMO período: lo que el resumen
    llama gastos + conductores + mantenimientos + documentos es lo que la caja reparte
    entre quien puso la plata. Y el 'por cobrar' es el mismo de la tarjeta del resumen."""
    headers = auth_headers(client, "admin.a")
    escenario(client, headers)
    c = caja(client, headers)
    resumen = client.get(f"{API}/resumen-mensual?{RANGO}", headers=headers).json()

    egresos_resumen = (
        plata(resumen["total_gastos"]) + plata(resumen["total_pago_conductores"])
        + plata(resumen["total_mantenimientos"]) + plata(resumen["total_documentos"])
    )
    assert egresos_resumen == 550_000
    assert plata(c["egresos_por_pagador"]["total"]) == egresos_resumen
    assert plata(c["estado"]["por_cobrar"]) == plata(resumen["por_cobrar"]) == 40_000
    # Quién pagó no cambia la utilidad: ingresos 204.000 (120+60+24) − 550.000
    assert plata(resumen["utilidad_neta"]) == 204_000 - 550_000


@pytest.mark.parametrize("rango, esperada", [
    ("desde=2026-07-01&hasta=2026-07-31", "dia"),        # 31 días
    ("desde=2026-06-01&hasta=2026-09-30", "semana"),     # 122 días
    ("desde=2026-01-01&hasta=2026-12-31", "mes"),        # 365 días
])
def test_la_serie_suma_lo_mismo_que_el_flujo_en_cada_granularidad(client, base_datos, rango, esperada):
    headers = auth_headers(client, "admin.a")
    escenario(client, headers)
    c = caja(client, headers, rango)

    assert c["granularidad"] == esperada
    serie = c["serie"]
    assert serie, "la serie no puede venir vacía"
    assert sum(plata(p["entradas"]) for p in serie) == plata(c["entradas"]["total"]) == 640_000
    assert sum(plata(p["salidas"]) for p in serie) == plata(c["salidas"]["total"]) == 530_000
    # El último punto ES la caja y la deuda al corte
    assert plata(serie[-1]["saldo"]) == plata(c["caja_final"]) == 110_000
    assert plata(serie[-1]["deuda"]) == plata(c["estado"]["total_deuda"]) == 520_000
    # Cada saldo es el anterior más lo que entró menos lo que salió en el tramo
    saldo = plata(c["caja_inicial"])
    for punto in serie:
        saldo += plata(punto["entradas"]) - plata(punto["salidas"])
        assert plata(punto["saldo"]) == saldo
    # Los egresos por rubro de la serie suman los egresos del período (lo pague quien lo pague)
    rubros: dict[str, float] = {}
    for punto in serie:
        for rubro, valor in punto["egresos_por_rubro"].items():
            rubros[rubro] = rubros.get(rubro, 0) + plata(valor)
    assert sum(rubros.values()) == plata(c["egresos_por_pagador"]["total"]) == 550_000
    assert rubros == {
        "combustible": 150_000, "peajes": 30_000, "viaticos": 20_000,
        "pago_conductor": 200_000, "mantenimiento": 50_000, "documento": 100_000,
    }
    # Los tramos van seguidos y sin repetirse
    periodos = [p["periodo"] for p in serie]
    assert periodos == sorted(set(periodos))


def test_la_caja_inicial_es_lo_acumulado_antes_del_periodo(client, base_datos):
    """Si se consulta solo la segunda mitad de julio, la caja arranca en lo que había el
    día anterior y el final sigue siendo el mismo: no se pierde ni se cuenta dos veces."""
    headers = auth_headers(client, "admin.a")
    escenario(client, headers)
    todo = caja(client, headers)
    mitad = caja(client, headers, "desde=2026-07-16&hasta=2026-07-31")

    # Hasta el 15/07: cobros 140.000 + préstamo 500.000 − 150.000 − 200.000 − 50.000
    assert plata(mitad["caja_inicial"]) == 240_000
    assert plata(mitad["entradas"]["total"]) == 0
    assert plata(mitad["salidas"]["total"]) == 130_000  # los dos pagos
    assert plata(mitad["caja_final"]) == plata(todo["caja_final"]) == 110_000
    assert plata(mitad["estado"]["total_deuda"]) == 520_000
    assert plata(mitad["serie"][0]["deuda"]) == 650_000  # antes de pagar: 520.000 + 130.000


def test_el_corte_manda_la_caja_antes_de_los_pagos(client, base_datos):
    """Al corte del 15/07 todavía no se han hecho los pagos: la caja es de 240.000 y se
    debe 650.000; la cartera también es la de esa fecha (el abono del 12/07 ya cuenta)."""
    headers = auth_headers(client, "admin.a")
    escenario(client, headers)
    r = client.get(f"{API}/caja/estado?hasta=2026-07-15", headers=headers)
    assert r.status_code == 200, r.text
    e = r.json()
    assert plata(e["caja"]) == 240_000
    assert plata(e["total_deuda"]) == 650_000
    assert plata(e["por_cobrar"]) == 40_000
    # Y al corte del 11/07 el abono de 20.000 (12/07) todavía no había llegado
    e = client.get(f"{API}/caja/estado?hasta=2026-07-11", headers=headers).json()
    assert plata(e["por_cobrar"]) == 40_000 + 20_000
    # Sin corte cuenta todo lo registrado
    e = client.get(f"{API}/caja/estado", headers=headers).json()
    assert e["hasta"] is None
    assert plata(e["caja"]) == 110_000


# ====================================================== lo que pone el chofer
def test_lo_que_paga_el_chofer_no_sale_de_la_caja_pero_cuenta_en_la_utilidad(client, base_datos):
    headers = auth_headers(client, "admin.a")
    vehiculo = crear_vehiculo(client, headers)
    viaje = crear_viaje(client, headers, vehiculo["id"], conductor_nombre="Yojan")
    antes = client.get(f"{API}/viajes/{viaje['id']}", headers=headers).json()

    gasto = gasto_de_viaje(client, headers, viaje["id"], "combustible", 80000, pagado_por="conductor")
    assert gasto["pagado_por"] == "conductor"
    assert gasto["pagado_por_nombre"] == "Yojan"  # el del viaje, sin pedírselo

    c = caja(client, headers)
    assert plata(c["caja_final"]) == 0  # la caja no se movió
    assert plata(c["estado"]["total_deuda"]) == 80_000
    assert c["estado"]["deudas"][0]["nombre"] == "Yojan"
    # …pero el gasto SÍ existe: baja la utilidad como cualquier otro
    despues = client.get(f"{API}/viajes/{viaje['id']}", headers=headers).json()
    assert plata(despues["utilidad"]) == plata(antes["utilidad"]) - 80_000
    assert plata(despues["total_gastos_viaje"]) == 80_000
    assert plata(despues["puesto_por_conductor"]) == 80_000
    assert plata(despues["gastos_pagados_caja"]) == 0

    # Se le regresa en dos partes, nunca más de lo que se le debe
    contra = {"contraparte": "conductor", "contraparte_nombre": "yojan"}
    assert movimiento(client, headers, vehiculo["id"], "pago", 50000, **contra).status_code == 201
    r = movimiento(client, headers, vehiculo["id"], "pago", 40000, **contra)
    assert r.status_code == 422
    assert "supera" in detalle_error(r) and "yojan" in detalle_error(r)
    assert "$30.000" in r.json()["error"]["detail"]  # lo que de verdad se le debe
    assert movimiento(client, headers, vehiculo["id"], "pago", 30000, **contra).status_code == 201
    c = caja(client, headers)
    assert plata(c["estado"]["total_deuda"]) == 0
    assert plata(c["caja_final"]) == -80_000  # lo reintegrado sí salió de la caja


def test_la_plata_del_viaje_suma_el_total_de_gastos(client, base_datos):
    headers = auth_headers(client, "admin.a")
    datos = escenario(client, headers)
    v = client.get(f"{API}/viajes/{datos['viaje']['id']}", headers=headers).json()

    assert plata(v["total_cobrado"]) == 140_000  # el queso propio no cobra
    assert plata(v["gastos_pagados_caja"]) == 150_000
    assert plata(v["puesto_por_conductor"]) == 30_000
    assert plata(v["puesto_por_quesera"]) == 20_000
    assert plata(v["total_gastos_viaje"]) == 400_000
    assert plata(v["total_gastos_viaje"]) == (
        plata(v["pago_conductor"]) + plata(v["gastos_pagados_caja"])
        + plata(v["puesto_por_conductor"]) + plata(v["puesto_por_quesera"])
    )
    # Lo que el viaje le dejó a la caja: 140.000 cobrados − 150.000 − 200.000 del conductor
    assert plata(v["caja_del_viaje"]) == -210_000
    # El listado trae lo mismo, sin otra vuelta
    fila = client.get(f"{API}/viajes", headers=headers).json()["items"][0]
    for campo in ("total_cobrado", "gastos_pagados_caja", "puesto_por_conductor",
                  "puesto_por_quesera", "caja_del_viaje"):
        assert plata(fila[campo]) == plata(v[campo])


def test_el_chofer_se_agrupa_sin_mayusculas_ni_espacios(client, base_datos):
    headers = auth_headers(client, "admin.a")
    vehiculo = crear_vehiculo(client, headers)
    for nombre, valor in (("Yojan Pérez", 10000), ("  yojan   pérez ", 5000), ("YOJAN PÉREZ", 1000)):
        r = client.post(
            f"{API}/gastos",
            json={"vehiculo_id": vehiculo["id"], "fecha": "2026-07-10", "categoria": "peajes",
                  "valor": str(valor), "pagado_por": "conductor", "pagado_por_nombre": nombre},
            headers=headers,
        )
        assert r.status_code == 201, r.text
    deudas = caja(client, headers)["estado"]["deudas"]
    assert len(deudas) == 1
    assert deudas[0]["nombre"] == "Yojan Pérez"  # como lo escribieron la primera vez
    assert plata(deudas[0]["saldo"]) == 16_000


def test_si_pago_el_chofer_hace_falta_su_nombre(client, base_datos):
    """Un gasto general no tiene viaje de donde sacar el conductor, y un viaje puede no
    tener conductor: sin nombre no se sabe a quién se le debe."""
    headers = auth_headers(client, "admin.a")
    vehiculo = crear_vehiculo(client, headers)
    r = client.post(
        f"{API}/gastos",
        json={"vehiculo_id": vehiculo["id"], "fecha": "2026-07-10", "categoria": "lavada",
              "valor": "20000", "pagado_por": "conductor"},
        headers=headers,
    )
    assert r.status_code == 422
    assert "nombre del chofer" in detalle_error(r)

    viaje_sin_conductor = crear_viaje(client, headers, vehiculo["id"])
    r = client.post(
        f"{API}/viajes/{viaje_sin_conductor['id']}/gastos",
        json={"fecha": "2026-07-10", "categoria": "peajes", "valor": "9000",
              "pagado_por": "conductor"},
        headers=headers,
    )
    assert r.status_code == 422
    assert "nombre del chofer" in detalle_error(r)
    assert caja(client, headers)["estado"]["deudas"] == []

    # Con el nombre escrito, sí; y en el mantenimiento también
    r = client.post(
        f"{API}/mantenimientos",
        json={"vehiculo_id": vehiculo["id"], "fecha": "2026-07-10", "descripcion": "Llanta",
              "valor": "70000", "pagado_por": "conductor", "pagado_por_nombre": "Yojan"},
        headers=headers,
    )
    assert r.status_code == 201, r.text
    assert plata(caja(client, headers)["estado"]["deudas"][0]["saldo"]) == 70_000


def test_editar_un_gasto_sin_tocar_el_pagador_lo_conserva(client, base_datos):
    headers = auth_headers(client, "admin.a")
    vehiculo = crear_vehiculo(client, headers)
    viaje = crear_viaje(client, headers, vehiculo["id"], conductor_nombre="Yojan")
    gasto = gasto_de_viaje(client, headers, viaje["id"], "peajes", 30000, pagado_por="conductor")

    # Un PUT que solo corrige el valor (un cliente que no sabe del pagador)
    r = client.put(f"{API}/gastos/{gasto['id']}", json={"valor": "35000"}, headers=headers)
    assert r.status_code == 200, r.text
    assert r.json()["pagado_por"] == "conductor"
    assert r.json()["pagado_por_nombre"] == "Yojan"
    assert plata(caja(client, headers)["estado"]["total_deuda"]) == 35_000

    # Pasarlo a la caja limpia el nombre y la deuda desaparece, la caja baja
    r = client.put(f"{API}/gastos/{gasto['id']}", json={"pagado_por": "caja"}, headers=headers)
    assert r.status_code == 200, r.text
    assert r.json()["pagado_por"] == "caja" and r.json()["pagado_por_nombre"] is None
    c = caja(client, headers)
    assert plata(c["estado"]["total_deuda"]) == 0
    assert plata(c["caja_final"]) == -35_000


def test_lo_viejo_sigue_igual_sin_pagador(client, base_datos):
    """Un gasto creado como siempre (sin decir quién pagó) sale de la caja."""
    headers = auth_headers(client, "admin.a")
    vehiculo = crear_vehiculo(client, headers)
    viaje = crear_viaje(client, headers, vehiculo["id"])
    gasto = gasto_de_viaje(client, headers, viaje["id"], "combustible", 60000)
    assert gasto["pagado_por"] == "caja" and gasto["pagado_por_nombre"] is None
    c = caja(client, headers)
    assert plata(c["caja_final"]) == -60_000
    assert c["estado"]["deudas"] == []


# ====================================================== préstamos, aportes y retiros
def test_un_pago_no_puede_superar_la_deuda_con_la_quesera(client, base_datos):
    headers = auth_headers(client, "admin.a")
    vehiculo = crear_vehiculo(client, headers)

    # Sin deuda no hay nada que pagar
    r = movimiento(client, headers, vehiculo["id"], "pago", 1000)
    assert r.status_code == 422
    assert "no le debe nada" in detalle_error(r)

    assert movimiento(client, headers, vehiculo["id"], "prestamo", 300000).status_code == 201
    r = movimiento(client, headers, vehiculo["id"], "pago", 300001)
    assert r.status_code == 422
    assert "supera" in detalle_error(r) and "$300.000" in r.json()["error"]["detail"]
    assert movimiento(client, headers, vehiculo["id"], "pago", 300000).status_code == 201
    # Saldada: otro peso ya no
    assert movimiento(client, headers, vehiculo["id"], "pago", 1).status_code == 422


def test_aporte_y_retiro_mueven_la_caja_sin_tocar_las_deudas(client, base_datos):
    headers = auth_headers(client, "admin.a")
    vehiculo = crear_vehiculo(client, headers)
    assert movimiento(client, headers, vehiculo["id"], "aporte", 400000).status_code == 201
    assert movimiento(client, headers, vehiculo["id"], "retiro", 150000).status_code == 201
    c = caja(client, headers)
    assert plata(c["entradas"]["aportes"]) == 400_000
    assert plata(c["salidas"]["retiros"]) == 150_000
    assert plata(c["caja_final"]) == 250_000
    assert plata(c["estado"]["total_deuda"]) == 0 and c["estado"]["deudas"] == []

    # Son siempre de la quesera: pedirlos "del chofer" se rechaza
    r = movimiento(client, headers, vehiculo["id"], "aporte", 1000, contraparte="conductor",
                   contraparte_nombre="Yojan")
    assert r.status_code == 422
    # Un retiro puede dejar la caja en negativo: es lo que se registró, no se esconde
    assert movimiento(client, headers, vehiculo["id"], "retiro", 900000).status_code == 201
    assert plata(caja(client, headers)["caja_final"]) == -650_000


def test_un_prestamo_con_chofer_exige_nombre_y_valor_positivo(client, base_datos):
    headers = auth_headers(client, "admin.a")
    vehiculo = crear_vehiculo(client, headers)
    r = movimiento(client, headers, vehiculo["id"], "prestamo", 5000, contraparte="conductor")
    assert r.status_code == 422 and "nombre del chofer" in detalle_error(r)
    for malo in ("0", "-100"):
        assert movimiento(client, headers, vehiculo["id"], "prestamo", malo).status_code == 422
    r = movimiento(client, headers, vehiculo["id"], "prestamo", 5000, contraparte="conductor",
                   contraparte_nombre="  Don   Luis ")
    assert r.status_code == 201, r.text
    assert r.json()["contraparte_nombre"] == "Don Luis"
    assert r.json()["vehiculo_placa"] == "ABC123"


def test_un_prestamo_ya_pagado_no_se_borra_hasta_borrar_el_pago(client, base_datos):
    headers = auth_headers(client, "admin.a")
    vehiculo = crear_vehiculo(client, headers)
    prestamo = movimiento(client, headers, vehiculo["id"], "prestamo", 200000).json()
    pago = movimiento(client, headers, vehiculo["id"], "pago", 120000).json()

    r = client.delete(f"{API}/caja/movimientos/{prestamo['id']}", headers=headers)
    assert r.status_code == 422
    assert "elimine primero los pagos" in detalle_error(r)
    assert plata(caja(client, headers)["estado"]["total_deuda"]) == 80_000  # no se movió nada

    # Borrar el pago devuelve la deuda; ahora sí se puede borrar el préstamo
    assert client.delete(f"{API}/caja/movimientos/{pago['id']}", headers=headers).status_code == 204
    assert plata(caja(client, headers)["estado"]["total_deuda"]) == 200_000
    assert client.delete(f"{API}/caja/movimientos/{prestamo['id']}", headers=headers).status_code == 204
    c = caja(client, headers)
    assert plata(c["caja_final"]) == 0 and plata(c["estado"]["total_deuda"]) == 0


def test_los_movimientos_se_listan_con_filtros(client, base_datos):
    headers = auth_headers(client, "admin.a")
    escenario(client, headers)
    todos = client.get(f"{API}/caja/movimientos", headers=headers).json()
    assert todos["total"] == 3
    assert [m["fecha"] for m in todos["items"]] == ["2026-07-21", "2026-07-20", "2026-07-09"]

    pagos = client.get(f"{API}/caja/movimientos?tipo=pago", headers=headers).json()
    assert pagos["total"] == 2
    chofer = client.get(f"{API}/caja/movimientos?contraparte=conductor", headers=headers).json()
    assert chofer["total"] == 1 and chofer["items"][0]["contraparte_nombre"] == "yojan"
    rango = client.get(
        f"{API}/caja/movimientos?desde=2026-07-10&hasta=2026-07-20", headers=headers
    ).json()
    assert rango["total"] == 1 and plata(rango["items"][0]["valor"]) == 100_000


def test_un_vehiculo_con_movimientos_no_se_elimina(client, base_datos):
    headers = auth_headers(client, "admin.a")
    vehiculo = crear_vehiculo(client, headers)
    mov = movimiento(client, headers, vehiculo["id"], "prestamo", 1000).json()
    r = client.delete(f"{API}/vehiculos/{vehiculo['id']}", headers=headers)
    # Nombra solo lo que hay (antes decía "préstamos o pagos" aunque no hubiera pagos)
    assert r.status_code == 422 and "con préstamos en su cuenta" in r.json()["error"]["detail"]
    assert client.delete(f"{API}/caja/movimientos/{mov['id']}", headers=headers).status_code == 204
    assert client.delete(f"{API}/vehiculos/{vehiculo['id']}", headers=headers).status_code == 204


# ================================================== lo anulado y lo borrado no cuenta
def test_un_viaje_anulado_sale_de_la_caja(client, base_datos):
    headers = auth_headers(client, "admin.a")
    vehiculo = crear_vehiculo(client, headers)
    viaje = crear_viaje(client, headers, vehiculo["id"], pago_conductor="100000")
    gasto_de_viaje(client, headers, viaje["id"], "combustible", 50000)
    gasto_de_viaje(client, headers, viaje["id"], "peajes", 20000, pagado_por="quesera")
    assert plata(caja(client, headers)["caja_final"]) == -150_000
    assert plata(caja(client, headers)["estado"]["total_deuda"]) == 20_000

    assert client.post(f"{API}/viajes/{viaje['id']}/anular", headers=headers).status_code == 200
    c = caja(client, headers)
    assert plata(c["caja_final"]) == 0
    assert plata(c["estado"]["total_deuda"]) == 0


def test_un_gasto_eliminado_deja_de_contar(client, base_datos):
    headers = auth_headers(client, "admin.a")
    vehiculo = crear_vehiculo(client, headers)
    viaje = crear_viaje(client, headers, vehiculo["id"], conductor_nombre="Yojan")
    gasto = gasto_de_viaje(client, headers, viaje["id"], "peajes", 30000, pagado_por="conductor")
    assert plata(caja(client, headers)["estado"]["total_deuda"]) == 30_000
    assert client.delete(f"{API}/gastos/{gasto['id']}", headers=headers).status_code == 204
    assert plata(caja(client, headers)["estado"]["total_deuda"]) == 0


def test_filtrar_por_vehiculo_no_mezcla_las_cajas(client, base_datos):
    headers = auth_headers(client, "admin.a")
    uno = crear_vehiculo(client, headers, placa="AAA111")
    otro = crear_vehiculo(client, headers, placa="BBB222")
    movimiento(client, headers, uno["id"], "prestamo", 100000)
    movimiento(client, headers, otro["id"], "prestamo", 40000)

    assert plata(caja(client, headers)["estado"]["total_deuda"]) == 140_000
    assert plata(caja(client, headers, extra=f"&vehiculo_id={uno['id']}")["caja_final"]) == 100_000
    assert plata(caja(client, headers, extra=f"&vehiculo_id={otro['id']}")["caja_final"]) == 40_000
    # La deuda de un vehículo no le sirve al otro para pagar
    r = movimiento(client, headers, otro["id"], "pago", 50000)
    assert r.status_code == 422 and "$40.000" in r.json()["error"]["detail"]


# ===================================================================== el análisis
def test_el_analisis_trae_cada_viaje_y_cada_cliente(client, base_datos):
    headers = auth_headers(client, "admin.a")
    datos = escenario(client, headers)
    r = client.get(f"{API}/analisis?{RANGO}", headers=headers)
    assert r.status_code == 200, r.text
    a = r.json()

    assert len(a["viajes"]) == 1
    v = a["viajes"][0]
    detalle = client.get(f"{API}/viajes/{datos['viaje']['id']}", headers=headers).json()
    assert v["numero"] == 1 and v["conductor_nombre"] == "Yojan" and v["vehiculo_placa"] == "ABC123"
    assert plata(v["kilos"]) == 170  # 100 + 50 + 20 de queso propio
    assert v["kilometros"] is None  # sin odómetros no se inventan kilómetros
    for campo in ("total_ingresos", "total_gastos_viaje", "utilidad", "total_cobrado",
                  "saldo_cartera", "caja_del_viaje"):
        assert plata(v[campo]) == plata(detalle[campo]), campo

    por_nombre = {c["cliente_nombre"]: c for c in a["clientes"]}
    assert set(por_nombre) == {"Don Pedro", "Alba Ricaute", "Queso propio"}
    assert plata(por_nombre["Don Pedro"]["facturado"]) == 120_000
    assert plata(por_nombre["Don Pedro"]["saldo"]) == 0
    assert plata(por_nombre["Alba Ricaute"]["facturado"]) == 60_000
    assert plata(por_nombre["Alba Ricaute"]["abonado"]) == 20_000
    assert plata(por_nombre["Alba Ricaute"]["saldo"]) == 40_000
    assert por_nombre["Alba Ricaute"]["cliente_id"] == datos["cliente"]["id"]
    interno = por_nombre["Queso propio"]
    assert interno["es_interno"] and plata(interno["facturado"]) == 24_000
    assert plata(interno["abonado"]) == 0 and plata(interno["saldo"]) == 0
    assert a["clientes"][-1]["es_interno"]  # el queso propio va al final

    # La regla de oro: lo facturado a los clientes es el ingreso del resumen
    resumen = client.get(f"{API}/resumen-mensual?{RANGO}", headers=headers).json()
    assert sum(plata(c["facturado"]) for c in a["clientes"]) == plata(resumen["total_ingresos"]) == 204_000
    assert sum(plata(x["total_ingresos"]) for x in a["viajes"]) == plata(resumen["total_ingresos"])


def test_el_analisis_calcula_los_kilometros_y_deja_fuera_lo_anulado(client, base_datos):
    headers = auth_headers(client, "admin.a")
    vehiculo = crear_vehiculo(client, headers)
    cliente = crear_cliente(client, headers)
    bueno = crear_viaje(client, headers, vehiculo["id"], odometro_salida="1000")
    crear_servicio(client, headers, bueno["id"], cliente_id=cliente["id"], kilos="10")
    r = client.post(
        f"{API}/viajes/{bueno['id']}/finalizar", json={"odometro_regreso": "1350"}, headers=headers
    )
    assert r.status_code == 200, r.text
    anulado = crear_viaje(client, headers, vehiculo["id"])
    crear_servicio(client, headers, anulado["id"], cliente_id=cliente["id"], kilos="99")
    assert client.post(f"{API}/viajes/{anulado['id']}/anular", headers=headers).status_code == 200

    a = client.get(f"{API}/analisis?{RANGO}", headers=headers).json()
    assert [v["numero"] for v in a["viajes"]] == [1]
    assert plata(a["viajes"][0]["kilometros"]) == 350
    assert len(a["clientes"]) == 1 and plata(a["clientes"][0]["facturado"]) == 12_000


def test_los_ocasionales_se_agrupan_por_nombre_en_el_analisis(client, base_datos):
    headers = auth_headers(client, "admin.a")
    vehiculo = crear_vehiculo(client, headers)
    viaje = crear_viaje(client, headers, vehiculo["id"])
    for nombre in ("Don Pedro", " don  pedro "):
        crear_servicio(client, headers, viaje["id"], cliente_nombre=nombre, kilos="10",
                       pagado_de_contado=True)
    clientes = client.get(f"{API}/analisis?{RANGO}", headers=headers).json()["clientes"]
    assert len(clientes) == 1
    assert clientes[0]["servicios"] == 2 and plata(clientes[0]["facturado"]) == 24_000


# ================================================================ rangos y permisos
@pytest.mark.parametrize("ruta", ["caja", "analisis"])
def test_un_rango_al_reves_o_absurdo_se_rechaza(client, base_datos, ruta):
    headers = auth_headers(client, "admin.a")
    r = client.get(f"{API}/{ruta}?desde=2026-07-31&hasta=2026-07-01", headers=headers)
    assert r.status_code == 422 and "posterior" in detalle_error(r)
    r = client.get(f"{API}/{ruta}?desde=1900-01-01&hasta=2026-07-01", headers=headers)
    assert r.status_code == 422 and "20 años" in detalle_error(r)


def test_el_vehiculo_de_otra_empresa_no_existe(client, base_datos):
    headers_a = auth_headers(client, "admin.a")
    headers_b = auth_headers(client, "admin.b")
    ajeno = crear_vehiculo(client, headers_b, placa="BBB222")
    escenario(client, headers_a)

    assert movimiento(client, headers_a, ajeno["id"], "prestamo", 1000).status_code == 404
    for ruta in (f"caja?{RANGO}", f"caja/estado", f"analisis?{RANGO}"):
        sep = "&" if "?" in ruta else "?"
        r = client.get(f"{API}/{ruta}{sep}vehiculo_id={ajeno['id']}", headers=headers_a)
        assert r.status_code == 404, ruta
    # Y la otra empresa no ve nada de lo de A
    c = caja(client, headers_b)
    assert plata(c["caja_final"]) == 0 and c["estado"]["deudas"] == []
    assert client.get(f"{API}/caja/movimientos", headers=headers_b).json()["total"] == 0
    assert client.get(f"{API}/analisis?{RANGO}", headers=headers_b).json()["viajes"] == []


def test_los_permisos_de_la_caja(client, base_datos, db_session):
    empresa = base_datos["empresa_a"].id
    admin = auth_headers(client, "admin.a")
    vehiculo = crear_vehiculo(client, admin)
    prestamo = movimiento(client, admin, vehiculo["id"], "prestamo", 5000).json()

    # El Auxiliar registra (transporte:crear) pero NO borra plata registrada
    usuario_con_rol(db_session, empresa, "aux.caja", "Auxiliar")
    aux = auth_headers(client, "aux.caja")
    assert movimiento(client, aux, vehiculo["id"], "prestamo", 1000).status_code == 201
    assert client.delete(f"{API}/caja/movimientos/{prestamo['id']}", headers=aux).status_code == 403
    assert client.get(f"{API}/caja?{RANGO}", headers=aux).status_code == 200

    # Quien solo consulta, consulta
    usuario_con_rol(db_session, empresa, "con.caja", "Consulta")
    consulta = auth_headers(client, "con.caja")
    assert client.get(f"{API}/caja?{RANGO}", headers=consulta).status_code == 200
    assert client.get(f"{API}/caja/movimientos", headers=consulta).status_code == 200
    assert client.get(f"{API}/analisis?{RANGO}", headers=consulta).status_code == 200
    assert movimiento(client, consulta, vehiculo["id"], "prestamo", 1000).status_code == 403

    # El rol de reventa no entra al transporte
    usuario_con_rol(db_session, empresa, "rev.caja", "Reventa")
    rev = auth_headers(client, "rev.caja")
    for ruta in (f"caja?{RANGO}", "caja/estado", "caja/movimientos", f"analisis?{RANGO}"):
        assert client.get(f"{API}/{ruta}", headers=rev).status_code == 403, ruta
    assert movimiento(client, rev, vehiculo["id"], "prestamo", 1000).status_code == 403


# ===================================== lo que halló la revisión independiente
def gasto_general(client, headers, vehiculo_id, valor, nombre="Yojan", **campos):
    """Un gasto del vehículo (sin viaje) que puso el chofer de su bolsillo."""
    r = client.post(
        f"{API}/gastos",
        json={"vehiculo_id": vehiculo_id, "fecha": "2026-07-10", "categoria": "peajes",
              "valor": str(valor), "pagado_por": "conductor", "pagado_por_nombre": nombre,
              **campos},
        headers=headers,
    )
    assert r.status_code == 201, r.text
    return r.json()


def pagar_al_chofer(client, headers, vehiculo_id, valor, nombre="Yojan"):
    r = movimiento(client, headers, vehiculo_id, "pago", valor, contraparte="conductor",
                   contraparte_nombre=nombre)
    assert r.status_code == 201, r.text
    return r.json()


def deuda_del_chofer(client, headers, nombre="Yojan") -> float:
    deudas = caja(client, headers, extra="")["estado"]["deudas"]
    return next((plata(d["saldo"]) for d in deudas if d["nombre"] == nombre), 0.0)


def test_no_se_puede_borrar_ni_achicar_un_gasto_que_el_chofer_ya_cobro(client, base_datos):
    """Pagarle al chofer los $50.000 del peaje y DESPUÉS borrar ese peaje dejaba una deuda
    de −$50.000. El orden de las cosas no debe decidir si la cuenta cuadra."""
    headers = auth_headers(client, "admin.a")
    vehiculo = crear_vehiculo(client, headers)
    gasto = gasto_general(client, headers, vehiculo["id"], 50000)
    pago = pagar_al_chofer(client, headers, vehiculo["id"], 50000)

    r = client.delete(f"{API}/gastos/{gasto['id']}", headers=headers)
    assert r.status_code == 422 and "no se puede hacer este cambio" in detalle_error(r)
    r = client.put(f"{API}/gastos/{gasto['id']}", json={"valor": "20000"}, headers=headers)
    assert r.status_code == 422
    r = client.put(f"{API}/gastos/{gasto['id']}", json={"pagado_por": "caja"}, headers=headers)
    assert r.status_code == 422
    # Nada quedó a medias: el gasto sigue ahí con su valor y la deuda en cero
    assert plata(client.get(f"{API}/gastos/{gasto['id']}", headers=headers).json()["valor"]) == 50_000
    assert deuda_del_chofer(client, headers) == 0

    # Subirlo sí se puede (la deuda crece), y también borrarlo si antes se borra el pago
    r = client.put(f"{API}/gastos/{gasto['id']}", json={"valor": "80000"}, headers=headers)
    assert r.status_code == 200, r.text
    assert deuda_del_chofer(client, headers) == 30_000
    r = client.put(f"{API}/gastos/{gasto['id']}", json={"valor": "50000"}, headers=headers)
    assert r.status_code == 200, r.text
    assert client.delete(f"{API}/caja/movimientos/{pago['id']}", headers=headers).status_code == 204
    assert client.delete(f"{API}/gastos/{gasto['id']}", headers=headers).status_code == 204
    assert deuda_del_chofer(client, headers) == 0


def test_lo_mismo_con_un_mantenimiento_y_un_documento_que_puso_otro(client, base_datos):
    headers = auth_headers(client, "admin.a")
    vehiculo = crear_vehiculo(client, headers)
    r = client.post(
        f"{API}/mantenimientos",
        json={"vehiculo_id": vehiculo["id"], "fecha": "2026-07-10", "descripcion": "Llanta",
              "valor": "70000", "pagado_por": "conductor", "pagado_por_nombre": "Yojan"},
        headers=headers,
    )
    assert r.status_code == 201, r.text
    mantenimiento = r.json()
    r = client.post(
        f"{API}/documentos",
        json={"vehiculo_id": vehiculo["id"], "tipo": "soat", "fecha_expedicion": "2026-07-05",
              "fecha_vencimiento": "2027-07-05", "valor": "100000", "pagado_por": "quesera"},
        headers=headers,
    )
    assert r.status_code == 201, r.text
    documento = r.json()
    pagar_al_chofer(client, headers, vehiculo["id"], 70000)
    r = movimiento(client, headers, vehiculo["id"], "pago", 100000)
    assert r.status_code == 201, r.text

    for ruta, objeto in (("mantenimientos", mantenimiento), ("documentos", documento)):
        r = client.delete(f"{API}/{ruta}/{objeto['id']}", headers=headers)
        assert r.status_code == 422 and "no se puede hacer este cambio" in detalle_error(r), ruta
        r = client.put(f"{API}/{ruta}/{objeto['id']}", json={"valor": "10"}, headers=headers)
        assert r.status_code == 422, ruta
        r = client.put(f"{API}/{ruta}/{objeto['id']}", json={"pagado_por": "caja"}, headers=headers)
        assert r.status_code == 422, ruta


def test_no_se_anula_ni_se_borra_un_viaje_cuyo_gasto_del_chofer_ya_se_pago(client, base_datos):
    headers = auth_headers(client, "admin.a")
    vehiculo = crear_vehiculo(client, headers)
    viaje = crear_viaje(client, headers, vehiculo["id"], conductor_nombre="Yojan")
    gasto_de_viaje(client, headers, viaje["id"], "peajes", 40000, pagado_por="conductor")
    pago = pagar_al_chofer(client, headers, vehiculo["id"], 40000)

    r = client.post(f"{API}/viajes/{viaje['id']}/anular", headers=headers)
    assert r.status_code == 422 and "no se puede hacer este cambio" in detalle_error(r)
    r = client.delete(f"{API}/viajes/{viaje['id']}", headers=headers)
    assert r.status_code == 422 and "no se puede hacer este cambio" in detalle_error(r)
    # Quedó vivo, con su gasto, y la deuda sigue en cero
    assert client.get(f"{API}/viajes/{viaje['id']}", headers=headers).json()["estado"] == "en_curso"
    assert plata(caja(client, headers)["egresos_por_pagador"]["conductor"]) == 40_000
    assert deuda_del_chofer(client, headers) == 0

    # Borrado el pago, anularlo es limpio: la deuda y el gasto desaparecen juntos
    assert client.delete(f"{API}/caja/movimientos/{pago['id']}", headers=headers).status_code == 204
    r = client.post(f"{API}/viajes/{viaje['id']}/anular", headers=headers)
    assert r.status_code == 200, r.text
    assert caja(client, headers)["estado"]["deudas"] == []


def test_un_viaje_sin_gastos_de_otros_se_anula_sin_estorbos(client, base_datos):
    """La guarda solo entra cuando hay plata ajena de por medio."""
    headers = auth_headers(client, "admin.a")
    vehiculo = crear_vehiculo(client, headers)
    viaje = crear_viaje(client, headers, vehiculo["id"])
    gasto_de_viaje(client, headers, viaje["id"], "combustible", 100000)
    movimiento(client, headers, vehiculo["id"], "prestamo", 500000)
    assert client.post(f"{API}/viajes/{viaje['id']}/anular", headers=headers).status_code == 200


def test_un_vehiculo_con_gastos_que_puso_el_chofer_no_se_elimina(client, base_datos):
    headers = auth_headers(client, "admin.a")
    vehiculo = crear_vehiculo(client, headers)
    gasto = gasto_general(client, headers, vehiculo["id"], 30000)
    r = client.delete(f"{API}/vehiculos/{vehiculo['id']}", headers=headers)
    assert r.status_code == 422 and "pagó el chofer" in detalle_error(r)
    assert client.delete(f"{API}/gastos/{gasto['id']}", headers=headers).status_code == 204
    assert client.delete(f"{API}/vehiculos/{vehiculo['id']}", headers=headers).status_code == 204


def test_el_mismo_chofer_con_la_tilde_escrita_de_dos_maneras_es_una_sola_deuda(client, base_datos):
    """"é" puede ser una letra o una "e" más un acento suelto: se ven igual y no son
    iguales. Un nombre pegado desde otro programa no puede partir al chofer en dos."""
    compuesto = "Yojan Pérez"
    descompuesto = "Yojan Pérez"
    assert compuesto != descompuesto
    headers = auth_headers(client, "admin.a")
    vehiculo = crear_vehiculo(client, headers)
    gasto_general(client, headers, vehiculo["id"], 10000, nombre=compuesto)
    gasto_general(client, headers, vehiculo["id"], 5000, nombre=descompuesto)
    deudas = caja(client, headers)["estado"]["deudas"]
    assert len(deudas) == 1 and plata(deudas[0]["saldo"]) == 15_000
    assert deudas[0]["nombre"] == compuesto  # y se guarda en la forma de una sola pieza

    # El pago, escrito de la otra manera, también encuentra la misma deuda
    pagar_al_chofer(client, headers, vehiculo["id"], 15000, nombre=descompuesto)
    assert deuda_del_chofer(client, headers, nombre=compuesto) == 0


def test_un_documento_pagado_por_otro_exige_fecha_de_expedicion(client, base_datos):
    """Sin esa fecha el documento no tiene día en que contar y la deuda desaparecería."""
    headers = auth_headers(client, "admin.a")
    vehiculo = crear_vehiculo(client, headers)
    base = {"vehiculo_id": vehiculo["id"], "tipo": "soat", "valor": "100000",
            "fecha_vencimiento": "2027-07-05"}
    r = client.post(f"{API}/documentos", json={**base, "pagado_por": "quesera"}, headers=headers)
    assert r.status_code == 422 and "fecha de expedición" in detalle_error(r)
    # Pagado por la caja, o sin plata de por medio, sigue siendo válido sin expedición
    r = client.post(f"{API}/documentos", json=base, headers=headers)
    assert r.status_code == 201, r.text
    documento = r.json()
    # ...pero no se le puede poner después un pagador que no sea la caja, sin la fecha
    r = client.put(f"{API}/documentos/{documento['id']}", json={"pagado_por": "quesera"}, headers=headers)
    assert r.status_code == 422 and "fecha de expedición" in detalle_error(r)
    r = client.put(
        f"{API}/documentos/{documento['id']}",
        json={"pagado_por": "quesera", "fecha_expedicion": "2026-07-05"}, headers=headers,
    )
    assert r.status_code == 200, r.text
    assert plata(caja(client, headers, rango="desde=2026-07-01&hasta=2026-07-31")
                 ["estado"]["total_deuda"]) == 100_000


def test_la_plata_en_cero_sale_con_sus_dos_decimales(client, base_datos):
    headers = auth_headers(client, "admin.a")
    crear_vehiculo(client, headers)
    r = client.get(f"{API}/caja/estado", headers=headers)
    assert r.status_code == 200, r.text
    estado = r.json()
    for campo in ("caja", "total_deuda", "por_cobrar", "posicion_neta"):
        assert estado[campo] == "0.00", campo
    c = caja(client, headers)
    assert c["entradas"]["total"] == "0.00" and c["salidas"]["total"] == "0.00"
    assert c["egresos_por_pagador"]["total"] == "0.00"


@pytest.mark.parametrize("ruta", ["caja", "analisis"])
@pytest.mark.parametrize(
    "rango",
    [
        "desde=2026-01-01&hasta=9999-12-31",
        "desde=0001-01-01&hasta=2026-07-01",
        "desde=2100-01-01&hasta=2101-01-01",
        "desde=1899-12-01&hasta=1899-12-31",
    ],
)
def test_una_fecha_fuera_de_siglo_es_un_422_y_no_un_500(client, base_datos, ruta, rango):
    """9999-12-31 desbordaba el calendario al armar el último tramo."""
    headers = auth_headers(client, "admin.a")
    r = client.get(f"{API}/{ruta}?{rango}", headers=headers)
    assert r.status_code == 422, r.text
    assert "entre los años" in detalle_error(r)


def test_un_abono_con_tres_decimales_se_redondea_a_dos(client, base_datos):
    headers = auth_headers(client, "admin.a")
    vehiculo = crear_vehiculo(client, headers)
    cliente = crear_cliente(client, headers)
    viaje = crear_viaje(client, headers, vehiculo["id"])
    servicio = crear_servicio(client, headers, viaje["id"], cliente_id=cliente["id"], kilos="50")

    r = abonar(client, headers, servicio["id"], fecha="2026-07-12", valor="100.004")
    assert r.status_code == 200, r.text
    assert plata(r.json()["abonado"]) == 100.00
    r = abonar(client, headers, servicio["id"], fecha="2026-07-12", valor="0.004")
    assert r.status_code == 422  # redondeado es cero: no hay abono que registrar
    assert plata(caja(client, headers)["estado"]["por_cobrar"]) == 59_900


def test_el_pago_de_contado_sigue_la_fecha_de_salida_si_la_corrigen(client, base_datos):
    """El flete de contado se cobra el día que sale el viaje. Si digitaron mal esa fecha
    y la corrigen, el cobro tiene que irse con ella: la caja no puede seguir mostrando
    la plata en el día equivocado."""
    headers = auth_headers(client, "admin.a")
    vehiculo = crear_vehiculo(client, headers)
    viaje = crear_viaje(client, headers, vehiculo["id"], fecha_salida="2026-07-10")
    crear_servicio(client, headers, viaje["id"], cliente_nombre="Don Pedro", kilos="100",
                   pagado_de_contado=True)
    # Y un abono digitado a mano a otra fecha, que no se debe mover
    cliente = crear_cliente(client, headers)
    credito = crear_servicio(client, headers, viaje["id"], cliente_id=cliente["id"], kilos="50")
    assert abonar(client, headers, credito["id"], fecha="2026-07-15", valor="10000").status_code == 200

    r = client.put(f"{API}/viajes/{viaje['id']}", json={"fecha_salida": "2026-07-12"}, headers=headers)
    assert r.status_code == 200, r.text

    antes = caja(client, headers, rango="desde=2026-07-01&hasta=2026-07-11")
    assert plata(antes["entradas"]["cobros_fletes"]) == 0
    despues = caja(client, headers, rango="desde=2026-07-12&hasta=2026-07-14")
    assert plata(despues["entradas"]["cobros_fletes"]) == 120_000  # el de contado, ya el 12
    ultimo = caja(client, headers, rango="desde=2026-07-15&hasta=2026-07-15")
    assert plata(ultimo["entradas"]["cobros_fletes"]) == 10_000  # el abono a mano, intacto


def test_la_cuenta_se_bloquea_por_vehiculo_y_en_orden():
    """En Postgres dos pagos simultáneos del mismo chofer pasaban los dos la guardia: el
    bloqueo hace que el segundo espere. Aquí no hay concurrencia real (SQLite ignora el
    FOR UPDATE), así que se comprueba lo que SÍ se puede: que se emite un SELECT ... FOR
    UPDATE por vehículo, sin repetir y siempre en el mismo orden."""
    from types import SimpleNamespace

    from sqlalchemy.dialects import postgresql

    from app.modules.transporte.caja_service import bloquear_cuenta

    class EspiaDB:
        def __init__(self):
            self.sentencias = []

        def execute(self, sentencia):
            self.sentencias.append(sentencia)
            return SimpleNamespace(all=lambda: [])

    a, b = uuid.UUID(int=1), uuid.UUID(int=2)
    ctx = SimpleNamespace(empresa_id=uuid.uuid4())
    db = EspiaDB()
    bloquear_cuenta(db, ctx, [b, None, a, b])
    assert len(db.sentencias) == 2
    sql = [str(s.compile(dialect=postgresql.dialect())) for s in db.sentencias]
    assert all("FOR UPDATE" in texto for texto in sql)
    parametros = [list(s.compile(dialect=postgresql.dialect()).params.values()) for s in db.sentencias]
    assert [p[0] for p in parametros] == [a, b]  # siempre en el mismo orden


# ================================================== el administrador también presta
def deudas_por_contraparte(client, headers) -> dict:
    return {
        (d["contraparte"], d["nombre"]): plata(d["saldo"])
        for d in caja(client, headers)["estado"]["deudas"]
    }


def test_el_administrador_puede_prestarle_a_la_turbo_y_es_una_deuda_aparte(client, base_datos):
    headers = auth_headers(client, "admin.a")
    vehiculo = crear_vehiculo(client, headers)
    r = movimiento(client, headers, vehiculo["id"], "prestamo", 300000, contraparte="admin",
                   contraparte_nombre="ignorado")
    assert r.status_code == 201, r.text
    assert r.json()["contraparte"] == "admin" and r.json()["contraparte_nombre"] is None
    assert movimiento(client, headers, vehiculo["id"], "prestamo", 500000).status_code == 201
    peaje = gasto_general(client, headers, vehiculo["id"], 40000)  # lo puso Yojan
    assert peaje["pagado_por"] == "conductor"

    # Cada uno es su propia deuda, y todas suman el total de la turbo
    assert deudas_por_contraparte(client, headers) == {
        ("admin", None): 300_000, ("quesera", None): 500_000, ("conductor", "Yojan"): 40_000,
    }
    estado = caja(client, headers)["estado"]
    assert plata(estado["total_deuda"]) == 840_000
    assert plata(estado["caja"]) == 800_000  # 300.000 + 500.000 prestados; el peaje lo puso Yojan

    # Un pago al administrador solo baja SU deuda
    r = movimiento(client, headers, vehiculo["id"], "pago", 100000, contraparte="admin")
    assert r.status_code == 201, r.text
    assert deudas_por_contraparte(client, headers)[("admin", None)] == 200_000
    assert deudas_por_contraparte(client, headers)[("quesera", None)] == 500_000


def test_no_se_le_paga_al_administrador_mas_de_lo_que_se_le_debe(client, base_datos):
    headers = auth_headers(client, "admin.a")
    vehiculo = crear_vehiculo(client, headers)
    r = movimiento(client, headers, vehiculo["id"], "pago", 1000, contraparte="admin")
    assert r.status_code == 422 and "no le debe nada al administrador" in detalle_error(r)

    movimiento(client, headers, vehiculo["id"], "prestamo", 50000, contraparte="admin")
    movimiento(client, headers, vehiculo["id"], "prestamo", 900000)  # la quesera: no cuenta aquí
    r = movimiento(client, headers, vehiculo["id"], "pago", 60000, contraparte="admin")
    assert r.status_code == 422 and "le debe al administrador" in detalle_error(r)
    assert movimiento(client, headers, vehiculo["id"], "pago", 50000, contraparte="admin").status_code == 201


def test_el_prestamo_del_administrador_ya_pagado_no_se_borra(client, base_datos):
    headers = auth_headers(client, "admin.a")
    vehiculo = crear_vehiculo(client, headers)
    prestamo = movimiento(client, headers, vehiculo["id"], "prestamo", 80000, contraparte="admin").json()
    pago = movimiento(client, headers, vehiculo["id"], "pago", 30000, contraparte="admin").json()
    r = client.delete(f"{API}/caja/movimientos/{prestamo['id']}", headers=headers)
    assert r.status_code == 422 and "al administrador" in detalle_error(r)
    assert client.delete(f"{API}/caja/movimientos/{pago['id']}", headers=headers).status_code == 204
    assert client.delete(f"{API}/caja/movimientos/{prestamo['id']}", headers=headers).status_code == 204


def test_aporte_retiro_y_contrapartes_raras_se_rechazan(client, base_datos):
    headers = auth_headers(client, "admin.a")
    vehiculo = crear_vehiculo(client, headers)
    for tipo in ("aporte", "retiro"):
        r = movimiento(client, headers, vehiculo["id"], tipo, 1000, contraparte="admin")
        assert r.status_code == 422, tipo
    r = movimiento(client, headers, vehiculo["id"], "prestamo", 1000, contraparte="socio")
    assert r.status_code == 422


def test_los_movimientos_se_filtran_por_el_administrador(client, base_datos):
    headers = auth_headers(client, "admin.a")
    vehiculo = crear_vehiculo(client, headers)
    movimiento(client, headers, vehiculo["id"], "prestamo", 1000, contraparte="admin")
    movimiento(client, headers, vehiculo["id"], "prestamo", 2000)
    r = client.get(f"{API}/caja/movimientos?contraparte=admin", headers=headers)
    assert r.status_code == 200
    assert [plata(m["valor"]) for m in r.json()["items"]] == [1000]


# ============================================== eliminar viajes desde la lista
def viaje_cobrado(client, headers):
    """Un viaje de la turbo con un flete de contado ($120.000) y uno a crédito con un abono
    de $20.000 (queda por cobrar $40.000): $140.000 cobrados en total."""
    vehiculo = crear_vehiculo(client, headers)
    cliente = crear_cliente(client, headers)
    viaje = crear_viaje(client, headers, vehiculo["id"], conductor_nombre="Yojan")
    crear_servicio(client, headers, viaje["id"], cliente_nombre="Don Pedro", kilos="100",
                   pagado_de_contado=True)
    credito = crear_servicio(client, headers, viaje["id"], cliente_id=cliente["id"], kilos="50")
    assert abonar(client, headers, credito["id"], fecha="2026-07-12", valor="20000").status_code == 200
    return vehiculo, viaje


def test_un_viaje_con_abonos_solo_se_elimina_si_se_pide_con_sus_abonos(client, base_datos):
    headers = auth_headers(client, "admin.a")
    vehiculo, viaje = viaje_cobrado(client, headers)
    antes = caja(client, headers)["estado"]
    assert plata(antes["caja"]) == 140_000 and plata(antes["por_cobrar"]) == 40_000

    # Por omisión se protege la plata recibida, y el mensaje dice cuánta es y qué hacer
    r = client.delete(f"{API}/viajes/{viaje['id']}", headers=headers)
    assert r.status_code == 422
    assert "$140.000" in r.json()["error"]["detail"] and "abonos" in detalle_error(r)
    assert client.get(f"{API}/viajes/{viaje['id']}", headers=headers).status_code == 200
    r = client.delete(f"{API}/viajes/{viaje['id']}?con_abonos=false", headers=headers)
    assert r.status_code == 422

    # Confirmado "con sus abonos": el viaje se va y su plata deja de contar en todos lados
    r = client.delete(f"{API}/viajes/{viaje['id']}?con_abonos=true", headers=headers)
    assert r.status_code == 204, r.text
    assert client.get(f"{API}/viajes/{viaje['id']}", headers=headers).status_code == 404
    assert client.get(f"{API}/viajes?page_size=50", headers=headers).json()["total"] == 0
    despues = caja(client, headers)["estado"]
    assert plata(despues["caja"]) == 0 and plata(despues["por_cobrar"]) == 0
    assert plata(caja(client, headers)["entradas"]["cobros_fletes"]) == 0
    # Y el vehículo, sin viajes, ya se puede eliminar
    assert client.delete(f"{API}/vehiculos/{vehiculo['id']}", headers=headers).status_code == 204


def test_un_viaje_sin_abonos_se_elimina_con_o_sin_la_confirmacion(client, base_datos):
    headers = auth_headers(client, "admin.a")
    vehiculo = crear_vehiculo(client, headers)
    en_curso = crear_viaje(client, headers, vehiculo["id"])
    anulado = crear_viaje(client, headers, vehiculo["id"])
    assert client.post(f"{API}/viajes/{anulado['id']}/anular", headers=headers).status_code == 200
    assert client.delete(f"{API}/viajes/{en_curso['id']}", headers=headers).status_code == 204
    assert client.delete(f"{API}/viajes/{anulado['id']}?con_abonos=true", headers=headers).status_code == 204
    assert client.get(f"{API}/viajes?page_size=50", headers=headers).json()["total"] == 0


def test_eliminar_un_viaje_con_abonos_tambien_respeta_la_deuda_con_el_chofer(client, base_datos):
    """La confirmación de abonos no se salta la otra guarda: si el viaje tiene un gasto que
    puso el chofer y ya se le pagó, borrarlo dejaría la deuda en negativo."""
    headers = auth_headers(client, "admin.a")
    vehiculo, viaje = viaje_cobrado(client, headers)
    gasto_de_viaje(client, headers, viaje["id"], "peajes", 40000, pagado_por="conductor")
    pagar_al_chofer(client, headers, vehiculo["id"], 40000)
    r = client.delete(f"{API}/viajes/{viaje['id']}?con_abonos=true", headers=headers)
    assert r.status_code == 422 and "no se puede hacer este cambio" in detalle_error(r)
    assert client.get(f"{API}/viajes/{viaje['id']}", headers=headers).status_code == 200
    # Nada se movió: cobros $140.000 menos los $40.000 que ya se le pagaron al chofer
    assert plata(caja(client, headers)["estado"]["caja"]) == 100_000


def test_quien_no_puede_eliminar_tampoco_con_la_confirmacion(client, base_datos, db_session):
    empresa = base_datos["empresa_a"].id
    admin = auth_headers(client, "admin.a")
    _, viaje = viaje_cobrado(client, admin)
    usuario_con_rol(db_session, empresa, "aux.viajes", "Auxiliar")
    aux = auth_headers(client, "aux.viajes")
    r = client.delete(f"{API}/viajes/{viaje['id']}?con_abonos=true", headers=aux)
    assert r.status_code == 403
    assert client.get(f"{API}/viajes/{viaje['id']}", headers=admin).status_code == 200


# ============================================================ funciones puras
def test_los_tramos_de_las_graficas():
    miercoles = date(2026, 7, 15)
    assert inicio_del_tramo(miercoles, "dia") == miercoles
    assert inicio_del_tramo(miercoles, "semana") == date(2026, 7, 13)  # lunes
    assert inicio_del_tramo(date(2026, 7, 19), "semana") == date(2026, 7, 13)  # domingo
    assert inicio_del_tramo(miercoles, "mes") == date(2026, 7, 1)
    assert siguiente_tramo(date(2026, 7, 13), "semana") == date(2026, 7, 20)
    assert siguiente_tramo(date(2026, 11, 1), "mes") == date(2026, 12, 1)
    assert siguiente_tramo(date(2026, 12, 1), "mes") == date(2027, 1, 1)
    assert siguiente_tramo(date(2026, 12, 31), "dia") == date(2027, 1, 1)


def test_la_granularidad_depende_de_la_duracion_del_rango():
    inicio = date(2026, 1, 1)
    assert granularidad_para(inicio, inicio) == "dia"
    assert granularidad_para(inicio, inicio + timedelta(days=44)) == "dia"   # 45 días
    assert granularidad_para(inicio, inicio + timedelta(days=45)) == "semana"  # 46 días
    assert granularidad_para(inicio, inicio + timedelta(days=199)) == "semana"  # 200 días
    assert granularidad_para(inicio, inicio + timedelta(days=200)) == "mes"    # 201 días
