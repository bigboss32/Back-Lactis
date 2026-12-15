"""LOS VIÁTICOS DEL VIAJE: la plata que la caja le entrega al conductor por adelantado.

Lo que pidió el dueño: "al salir se le entrega plata al conductor (sale de la caja de la
turbo), se anota en qué se gastó uno a uno, y al final se ve si sobró (la devuelve y vuelve
a la caja) o si el conductor puso de su bolsillo (la turbo le debe)".

Se mide, con cifras escritas a mano (el dueño las verifica con calculadora), que:

  · la caja es verdad DÍA A DÍA: la entrega sale de la caja ese día, el gasto no la vuelve
    a sacar, la devolución vuelve a entrar; lo que el conductor tiene sin gastar sigue
    siendo de la turbo y cuenta en la posición;
  · lo que el conductor pone de más es deuda de la turbo desde el día en que lo gastado
    pasa lo entregado, en una fila PROPIA POR VIAJE, y se le paga con una ENTREGA más (que
    primero cubre lo que él puso); un pago suelto al chofer no la toca;
  · todo desglose suma EXACTO la cifra grande (la regla de oro, con viáticos);
  · una devolución nunca deja, en ningún día con devoluciones, devuelto más de lo que el
    conductor tenía; borrar una entrega tampoco;
  · con el viaje finalizado se rinden cuentas; con el anulado, nada; un viaje con viáticos
    no se borra ni se anula si tiene gastos de viáticos o plata sin devolver;
  · permisos, empresas, fechas futuras, rutas genéricas y LO DE ANTES NO CAMBIA NI UN PESO.

LOS DATOS COMUNES (julio de 2026, la turbo ABC123):

    aporte de la quesera 30/06  $2.000.000  → caja al 30/06: $2.000.000, sin deudas
    viaje Nº 1 Bogotá → Cali, sale el 10/07, conductor Yojan, pago $150.000 (caja, 10/07)
        flete a crédito (Alba Ricaute)  $1.200.000, abono de contado $700.000 el 10/07
        combustible  $350.000  paga la caja el 10/07

EJEMPLO A (sobran $40.000 y los devuelve):
    09/07 entrega $300.000 · 10/07 Hotel en Bogotá $120.000 · 11/07 Almuerzos $80.000
    12/07 Parqueadero y comida $60.000 · 13/07 devolución $40.000

    día    caja        sin gastar  debe   por cobrar  posición
    08/07  2.000.000           0       0          0   2.000.000
    09/07  1.700.000     300.000       0          0   2.000.000
    10/07  1.900.000     180.000       0    500.000   2.580.000
    11/07  1.900.000     100.000       0    500.000   2.500.000
    12/07  1.900.000      40.000       0    500.000   2.440.000
    13/07  1.940.000           0       0    500.000   2.440.000

    julio: entró 700.000 + 40.000 = 740.000; salió 350.000 + 150.000 + 300.000 = 800.000;
           caja 2.000.000 + 740.000 − 800.000 = 1.940.000
    ¿quién puso?: caja 500.000 + viáticos 260.000 = 760.000 = 610.000 gastos + 150.000
    viaje: 150.000 + 350.000 + 260.000 = 760.000; caja del viaje
           700.000 − 150.000 − 350.000 − 300.000 + 40.000 = −60.000; utilidad 440.000

EJEMPLO B (el conductor gasta de más y se le paga):
    09/07 entrega $300.000 · 10/07 Hotel en Bogotá $150.000 · 11/07 Almuerzos $120.000
    12/07 Hotel en Cali $80.000 → se pasa por $50.000 (la turbo le debe a Yojan, fila del
    viaje Nº 1) · 14/07 «Pagarle a Yojan» = entrega de $50.000 (la cubre)

    día    caja        sin gastar  debe     por cobrar  posición
    11/07  1.900.000      30.000        0     500.000   2.430.000
    12/07  1.900.000           0   50.000     500.000   2.350.000
    14/07  1.850.000           0        0     500.000   2.350.000

    B2: en vez de pagarle, el 13/07 se le entregan $100.000 más: cubren los $50.000 que
    puso y quedan $50.000 sin gastar. Caja 1.800.000 + 500.000 + 50.000 − 0 = 2.350.000.
"""
import uuid
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import event
from sqlalchemy.dialects import postgresql

from app.modules.transporte import viaticos_service
from app.modules.transporte.caja_repository import (
    HECHO_EGRESO,
    HECHO_VIATICOS_CUBIERTO,
    HECHO_VIATICOS_DEVOLUCION,
    HECHO_VIATICOS_ENTREGA,
    HECHO_VIATICOS_PUSO,
    Hecho,
    _contraparte_del_egreso,
    lo_que_puso_de_mas,
)
from app.modules.transporte.caja_service import (
    deudas_de,
    efecto_en_caja,
    efecto_en_deuda,
    efecto_en_poder,
)
from app.modules.transporte.service import (
    MENSAJE_ELIMINAR_VIAJE_CON_VIATICOS,
    MENSAJE_GASTO_DE_VIATICOS,
    MENSAJE_QUITAR_CONDUCTOR_CON_VIATICOS,
    MENSAJE_VEHICULO_CON_VIATICOS,
)
from app.modules.transporte.viaticos_service import (
    MENSAJE_DEVOLUCION_FUTURA,
    MENSAJE_ENTREGA_FUTURA,
    MENSAJE_FALTA_EN_QUE,
    MENSAJE_GASTO_NO_ENCONTRADO,
    MENSAJE_GASTO_VIATICO_FUTURO,
    MENSAJE_MOVIMIENTO_NO_ENCONTRADO,
    MENSAJE_VIATICOS_SIN_CONDUCTOR,
    MENSAJE_VIATICOS_VIAJE_ANULADO,
)
from tests.conftest import auth_headers, engine
from tests.test_transporte import (
    API,
    abonar,
    crear_cliente,
    crear_servicio,
    crear_vehiculo,
    crear_viaje,
)
from tests.test_transporte_caja import caja, escenario, gasto_de_viaje, movimiento
from tests.test_zzaudit_puertas_por_rol import usuario_con_rol

JULIO = "desde=2026-07-01&hasta=2026-07-31"
RANGOS = (
    ("desde=2026-07-01&hasta=2026-07-31", "dia"),
    ("desde=2026-06-01&hasta=2026-09-30", "semana"),
    ("desde=2026-01-01&hasta=2026-12-31", "mes"),
)
FOTO = {"file": ("recibo.png", b"png de mentira", "image/png")}


def D(valor) -> Decimal:
    """La plata del JSON como Decimal: exacta, sin floats."""
    return Decimal(str(valor))


def suma(*valores) -> Decimal:
    return sum((D(v) for v in valores), Decimal("0"))


# ==================================================================== ayudantes
def entregar(client, h, viaje_id, valor, fecha, concepto=None):
    payload = {"fecha": fecha, "valor": str(valor)}
    if concepto is not None:
        payload["concepto"] = concepto
    return client.post(f"{API}/viajes/{viaje_id}/viaticos/entregas", json=payload, headers=h)


def devolver(client, h, viaje_id, valor, fecha, concepto=None):
    payload = {"fecha": fecha, "valor": str(valor)}
    if concepto is not None:
        payload["concepto"] = concepto
    return client.post(f"{API}/viajes/{viaje_id}/viaticos/devoluciones", json=payload, headers=h)


def anotar(client, h, viaje_id, concepto, valor, fecha):
    return client.post(
        f"{API}/viajes/{viaje_id}/viaticos/gastos",
        json={"fecha": fecha, "concepto": concepto, "valor": str(valor)}, headers=h,
    )


def corregir(client, h, viaje_id, gasto_id, **campos):
    return client.put(f"{API}/viajes/{viaje_id}/viaticos/gastos/{gasto_id}", json=campos, headers=h)


def borrar_gasto(client, h, viaje_id, gasto_id):
    return client.delete(f"{API}/viajes/{viaje_id}/viaticos/gastos/{gasto_id}", headers=h)


def borrar_movimiento(client, h, viaje_id, movimiento_id):
    return client.delete(f"{API}/viajes/{viaje_id}/viaticos/movimientos/{movimiento_id}", headers=h)


def subir_foto(client, h, viaje_id, gasto_id):
    return client.post(
        f"{API}/viajes/{viaje_id}/viaticos/gastos/{gasto_id}/foto", files=FOTO, headers=h
    )


def ok(r, codigo=201) -> dict:
    assert r.status_code == codigo, r.text
    return r.json() if r.content else {}


def detalle(r) -> str:
    return r.json()["error"]["detail"]


def viaticos(client, h, viaje_id) -> dict:
    return ok(client.get(f"{API}/viajes/{viaje_id}/viaticos", headers=h), 200)


def estado_al(client, h, hasta=None) -> dict:
    ruta = f"{API}/caja/estado" + (f"?hasta={hasta}" if hasta else "")
    return ok(client.get(ruta, headers=h), 200)


def viaje_leido(client, h, viaje_id) -> dict:
    return ok(client.get(f"{API}/viajes/{viaje_id}", headers=h), 200)


def resumen(client, h, rango=JULIO) -> dict:
    return ok(client.get(f"{API}/resumen-mensual?{rango}", headers=h), 200)


def filas_de_viaticos(estado: dict) -> list[dict]:
    return [d for d in estado["deudas"] if d["contraparte"] == "viaticos"]


def finalizar(client, h, viaje_id, fecha="2026-07-13"):
    return ok(client.post(f"{API}/viajes/{viaje_id}/finalizar", json={"fecha_regreso": fecha},
                          headers=h), 200)


def base_comun(client, h) -> dict:
    """Los datos comunes del encabezado: la caja en $2.000.000 y el viaje Nº 1."""
    vehiculo = crear_vehiculo(client, h)
    assert movimiento(client, h, vehiculo["id"], "aporte", 2000000, "2026-06-30").status_code == 201
    cliente = crear_cliente(client, h)
    viaje = crear_viaje(
        client, h, vehiculo["id"], conductor_nombre="Yojan", pago_conductor="150000",
        origen="Bogotá", destino="Cali", fecha_salida="2026-07-10",
    )
    flete = crear_servicio(
        client, h, viaje["id"], cliente_id=cliente["id"], tipo_cobro="precio_fijo",
        valor_total="1200000",
    )
    assert abonar(client, h, flete["id"], fecha="2026-07-10", valor="700000").status_code == 200
    gasto_de_viaje(client, h, viaje["id"], "combustible", 350000, "2026-07-10")
    return {"vehiculo": vehiculo, "viaje": viaje, "cliente": cliente}


def escenario_a(client, h, con_devolucion=True) -> dict:
    datos = base_comun(client, h)
    vid = datos["viaje"]["id"]
    datos["entrega"] = ok(entregar(client, h, vid, 300000, "2026-07-09", "En efectivo"))
    datos["hotel"] = ok(anotar(client, h, vid, "Hotel en Bogotá", 120000, "2026-07-10"))
    datos["almuerzos"] = ok(anotar(client, h, vid, "Almuerzos", 80000, "2026-07-11"))
    datos["parqueadero"] = ok(anotar(client, h, vid, "Parqueadero y comida", 60000, "2026-07-12"))
    if con_devolucion:
        datos["devolucion"] = ok(devolver(client, h, vid, 40000, "2026-07-13"))
    return datos


def escenario_b(client, h, pagarle=True) -> dict:
    datos = base_comun(client, h)
    vid = datos["viaje"]["id"]
    datos["entrega"] = ok(entregar(client, h, vid, 300000, "2026-07-09"))
    datos["hotel"] = ok(anotar(client, h, vid, "Hotel en Bogotá", 150000, "2026-07-10"))
    datos["almuerzos"] = ok(anotar(client, h, vid, "Almuerzos", 120000, "2026-07-11"))
    datos["hotel_cali"] = ok(anotar(client, h, vid, "Hotel en Cali", 80000, "2026-07-12"))
    if pagarle:
        datos["pago"] = ok(entregar(
            client, h, vid, 50000, "2026-07-14", "Se le pagó lo que puso de su bolsillo"
        ))
    return datos


def escenario_b2(client, h) -> dict:
    datos = escenario_b(client, h, pagarle=False)
    datos["otra_entrega"] = ok(entregar(client, h, datos["viaje"]["id"], 100000, "2026-07-13"))
    return datos


def viaje_simple(client, h, conductor="Yojan", aporte=True, placa=None, **campos) -> dict:
    """Una turbo con $2.000.000 en la caja y un viaje sin fletes ni gastos."""
    vehiculo = crear_vehiculo(client, h, placa=placa or f"T{uuid.uuid4().hex[:5].upper()}")
    if aporte:
        assert movimiento(client, h, vehiculo["id"], "aporte", 2000000, "2026-06-30").status_code == 201
    if conductor is not None:
        campos["conductor_nombre"] = conductor
    viaje = crear_viaje(client, h, vehiculo["id"], fecha_salida="2026-07-10", **campos)
    return {"vehiculo": vehiculo, "viaje": viaje}


# ============================================================ la regla de oro
def la_regla_de_oro_con_viaticos(client, h, rango) -> dict:
    """TODAS las identidades de la sección 1.7 del diseño (con la fila de viáticos por
    viaje), al centavo."""
    c = caja(client, h, rango)
    res = resumen(client, h, rango)
    e, s, p, est = c["entradas"], c["salidas"], c["egresos_por_pagador"], c["estado"]
    # 1. Flujo
    assert D(e["total"]) == suma(
        e["cobros_fletes"], e["prestamos"], e["aportes"], e["ajustes"], e["viaticos_devueltos"]
    )
    assert D(s["total"]) == suma(
        s["gastos"], s["pago_conductores"], s["mantenimientos"], s["documentos"],
        s["pagos_deudas"], s["retiros"], s["ajustes"], s["viaticos_entregados"],
    )
    assert D(c["caja_final"]) == D(c["caja_inicial"]) + D(e["total"]) - D(s["total"])
    assert D(c["caja_final"]) == D(est["caja"])
    # 2. ¿Quién puso? = lo que el resumen llama gastos del período
    assert D(p["total"]) == suma(p["caja"], p["conductor"], p["quesera"], p["proveedor"], p["viaticos"])
    assert D(p["total"]) == suma(
        res["total_gastos"], res["total_pago_conductores"], res["total_mantenimientos"],
        res["total_documentos"],
    )
    # 3. Posición
    assert D(est["posicion_neta"]) == (
        D(est["caja"]) + D(est["por_cobrar"]) + D(est["viaticos_en_poder"]) - D(est["total_deuda"])
    )
    assert D(est["total_deuda"]) == suma(*(d["saldo"] for d in est["deudas"]))
    assert D(est["viaticos_en_poder"]) == suma(*(v["por_devolver"] for v in est["viaticos_por_viaje"]))
    for d in est["deudas"]:
        assert D(d["saldo"]) == D(d["prestado"]) + D(d["gastos_pagados"]) - D(d["pagado"])
        if d["contraparte"] == "viaticos":
            assert D(d["saldo"]) >= 0 and d["viaje_id"] and d["viaje_numero"]
    # 4. Serie
    serie = c["serie"]
    assert suma(*(x["entradas"] for x in serie)) == D(e["total"])
    assert suma(*(x["salidas"] for x in serie)) == D(s["total"])
    assert D(serie[-1]["saldo"]) == D(c["caja_final"])
    assert D(serie[-1]["deuda"]) == D(est["total_deuda"])
    assert suma(*(v for x in serie for v in x["egresos_por_rubro"].values())) == D(p["total"])
    saldo = D(c["caja_inicial"])
    for punto in serie:
        saldo += D(punto["entradas"]) - D(punto["salidas"])
        assert D(punto["saldo"]) == saldo, punto["periodo"]
    # 5 y 6. Por viaje y en la pantalla de viáticos
    viajes = ok(client.get(f"{API}/viajes?page_size=200", headers=h), 200)["items"]
    for v in viajes:
        assert D(v["total_gastos_viaje"]) == suma(
            v["pago_conductor"], v["gastos_pagados_caja"], v["puesto_por_conductor"],
            v["puesto_por_quesera"], v["puesto_por_proveedor"], v["viaticos_gastados"],
        )
        assert D(v["caja_del_viaje"]) == (
            D(v["total_cobrado"]) - D(v["pago_conductor"]) - D(v["gastos_pagados_caja"])
            - D(v["viaticos_entregados"]) + D(v["viaticos_devueltos"])
        )
        assert D(v["viaticos_saldo"]) == (
            D(v["viaticos_entregados"]) - D(v["viaticos_gastados"]) - D(v["viaticos_devueltos"])
        )
        assert D(v["viaticos_saldo"]) == D(v["viaticos_por_devolver"]) - D(v["viaticos_puesto_de_mas"])
        pantalla = viaticos(client, h, v["id"])
        assert suma(*(g["valor"] for g in pantalla["gastos"])) == D(pantalla["gastado"])
        assert suma(*(m["valor"] for m in pantalla["movimientos"] if m["tipo"] == "entrega")) == D(
            pantalla["entregado"])
        assert suma(*(m["valor"] for m in pantalla["movimientos"] if m["tipo"] == "devolucion")) == D(
            pantalla["devuelto"])
        assert D(pantalla["saldo"]) == D(v["viaticos_saldo"])
        # En la tabla de gastos del detalle: los normales + los de viáticos + el pago = total
        detalle_v = viaje_leido(client, h, v["id"])
        assert suma(*(g["valor"] for g in detalle_v["gastos"]), detalle_v["pago_conductor"]) == D(
            v["total_gastos_viaje"])
    # 7. Cruces, con el corte en hoy (sin corte)
    hoy = estado_al(client, h)
    assert D(hoy["viaticos_en_poder"]) == suma(*(v["viaticos_por_devolver"] for v in viajes))
    por_viaje = {d["viaje_id"]: D(d["saldo"]) for d in filas_de_viaticos(hoy)}
    for v in viajes:
        assert por_viaje.get(v["id"], Decimal("0")) == D(v["viaticos_puesto_de_mas"])
    return c


@pytest.mark.parametrize("armar", [escenario_a, escenario_b, escenario_b2],
                         ids=["A", "B", "B2"])
@pytest.mark.parametrize("rango, granularidad", RANGOS, ids=["dia", "semana", "mes"])
def test_la_regla_de_oro_con_viaticos(client, base_datos, armar, rango, granularidad):
    h = auth_headers(client, "admin.a")
    armar(client, h)
    c = la_regla_de_oro_con_viaticos(client, h, rango)
    assert c["granularidad"] == granularidad


# ================================================================ el ejemplo A
DIA_A_DIA_A = [
    # día, caja, sin gastar, debe, por cobrar, posición
    ("2026-07-08", 2000000, 0, 0, 0, 2000000),
    ("2026-07-09", 1700000, 300000, 0, 0, 2000000),
    ("2026-07-10", 1900000, 180000, 0, 500000, 2580000),
    ("2026-07-11", 1900000, 100000, 0, 500000, 2500000),
    ("2026-07-12", 1900000, 40000, 0, 500000, 2440000),
    ("2026-07-13", 1940000, 0, 0, 500000, 2440000),
]


def test_ejemplo_a_la_caja_dia_a_dia(client, base_datos):
    h = auth_headers(client, "admin.a")
    datos = escenario_a(client, h)
    for dia, caja_, sin_gastar, debe, por_cobrar, posicion in DIA_A_DIA_A:
        e = estado_al(client, h, dia)
        assert (D(e["caja"]), D(e["viaticos_en_poder"]), D(e["total_deuda"]),
                D(e["por_cobrar"]), D(e["posicion_neta"])) == (
            caja_, sin_gastar, debe, por_cobrar, posicion), dia
        assert e["deudas"] == []  # Yojan nunca puso de su bolsillo
    # Quién tiene la plata y de qué viaje
    e = estado_al(client, h, "2026-07-12")
    assert e["viaticos_por_viaje"] == [{
        "viaje_id": datos["viaje"]["id"], "viaje_numero": 1, "conductor": "Yojan",
        "por_devolver": "40000.00",
    }]
    assert estado_al(client, h, "2026-07-13")["viaticos_por_viaje"] == []
    # Comprobación: 2.000.000 + utilidad 440.000 = 2.440.000
    assert D(viaje_leido(client, h, datos["viaje"]["id"])["utilidad"]) == 440000


def test_ejemplo_a_el_flujo_de_julio_quien_puso_y_la_serie(client, base_datos):
    h = auth_headers(client, "admin.a")
    escenario_a(client, h)
    c = caja(client, h, JULIO)
    assert D(c["caja_inicial"]) == 2000000
    e, s = c["entradas"], c["salidas"]
    assert (D(e["cobros_fletes"]), D(e["viaticos_devueltos"]), D(e["total"])) == (700000, 40000, 740000)
    assert (D(s["gastos"]), D(s["pago_conductores"]), D(s["viaticos_entregados"]), D(s["total"])) == (
        350000, 150000, 300000, 800000)
    assert D(s["pagos_deudas"]) == 0
    assert D(c["caja_final"]) == 1940000 == D(c["estado"]["caja"])
    p = c["egresos_por_pagador"]
    assert (D(p["caja"]), D(p["viaticos"]), D(p["total"])) == (500000, 260000, 760000)
    assert (D(p["conductor"]), D(p["quesera"]), D(p["proveedor"])) == (0, 0, 0)

    # La serie diaria: la tabla del encabezado
    serie = {x["periodo"]: x for x in c["serie"]}
    esperado = {
        "2026-07-09": (0, 300000, 1700000, 0),
        "2026-07-10": (700000, 500000, 1900000, 0),
        "2026-07-11": (0, 0, 1900000, 0),
        "2026-07-12": (0, 0, 1900000, 0),
        "2026-07-13": (40000, 0, 1940000, 0),
    }
    for dia, (entro, salio, saldo, deuda) in esperado.items():
        x = serie[dia]
        assert (D(x["entradas"]), D(x["salidas"]), D(x["saldo"]), D(x["deuda"])) == (
            entro, salio, saldo, deuda), dia
    rubros = {dia: {k: D(v) for k, v in serie[dia]["egresos_por_rubro"].items()}
              for dia in ("2026-07-10", "2026-07-11", "2026-07-12")}
    assert rubros == {
        "2026-07-10": {"combustible": 350000, "pago_conductor": 150000, "viaticos": 120000},
        "2026-07-11": {"viaticos": 80000},
        "2026-07-12": {"viaticos": 60000},
    }


def test_ejemplo_a_el_viaje_el_resumen_y_la_pantalla(client, base_datos):
    h = auth_headers(client, "admin.a")
    datos = escenario_a(client, h)
    vid = datos["viaje"]["id"]
    v = viaje_leido(client, h, vid)
    assert D(v["total_gastos_viaje"]) == 760000
    assert (D(v["pago_conductor"]), D(v["gastos_pagados_caja"]), D(v["viaticos_gastados"])) == (
        150000, 350000, 260000)
    assert D(v["caja_del_viaje"]) == -60000
    assert (v["viaticos_entregados"], v["viaticos_devueltos"]) == ("300000.00", "40000.00")
    assert (v["viaticos_saldo"], v["viaticos_por_devolver"], v["viaticos_puesto_de_mas"]) == (
        "0.00", "0.00", "0.00")
    assert (D(v["total_ingresos"]), D(v["utilidad"]), D(v["saldo_cartera"])) == (1200000, 440000, 500000)
    # El detalle trae los gastos de viáticos con su pagador (el front los agrupa)
    assert sorted(g["pagado_por"] for g in v["gastos"]) == ["caja", "viaticos", "viaticos", "viaticos"]
    # La lista es igual al detalle
    fila = next(x for x in client.get(f"{API}/viajes", headers=h).json()["items"] if x["id"] == vid)
    for campo in ("total_gastos_viaje", "caja_del_viaje", "viaticos_entregados", "viaticos_gastados",
                  "viaticos_devueltos", "viaticos_saldo", "viaticos_por_devolver",
                  "viaticos_puesto_de_mas"):
        assert fila[campo] == v[campo], campo

    r = resumen(client, h)
    assert {k: D(x) for k, x in r["gastos_por_categoria"].items()} == {
        "combustible": 350000, "viaticos": 260000}
    assert (D(r["total_gastos"]), D(r["total_pago_conductores"]), D(r["utilidad_neta"])) == (
        610000, 150000, 440000)

    pantalla = viaticos(client, h, vid)
    assert (pantalla["entregado"], pantalla["gastado"], pantalla["devuelto"]) == (
        "300000.00", "260000.00", "40000.00")
    assert (pantalla["saldo"], pantalla["por_devolver"], pantalla["puesto_de_mas"]) == (
        "0.00", "0.00", "0.00")
    assert pantalla["viaticos_como_gasto_normal"] == "0.00"
    assert (pantalla["numero"], pantalla["estado"], pantalla["conductor_nombre"]) == (1, "en_curso", "Yojan")
    assert (pantalla["vehiculo_placa"], pantalla["origen"], pantalla["destino"]) == ("ABC123", "Bogotá", "Cali")
    assert [g["concepto"] for g in pantalla["gastos"]] == [
        "Hotel en Bogotá", "Almuerzos", "Parqueadero y comida"]
    assert all(g["pagado_por"] == "viaticos" and g["categoria"] == "viaticos" for g in pantalla["gastos"])
    assert [(m["tipo"], m["valor"], m["concepto"]) for m in pantalla["movimientos"]] == [
        ("entrega", "300000.00", "En efectivo"), ("devolucion", "40000.00", None)]


def test_ejemplo_a_con_dos_entregas_da_lo_mismo(client, base_datos):
    """200.000 el 09/07 y 100.000 el 11/07: las mismas cifras finales del ejemplo A."""
    h = auth_headers(client, "admin.a")
    datos = base_comun(client, h)
    vid = datos["viaje"]["id"]
    ok(entregar(client, h, vid, 200000, "2026-07-09"))
    ok(anotar(client, h, vid, "Hotel en Bogotá", 120000, "2026-07-10"))
    ok(entregar(client, h, vid, 100000, "2026-07-11"))
    ok(anotar(client, h, vid, "Almuerzos", 80000, "2026-07-11"))
    ok(anotar(client, h, vid, "Parqueadero y comida", 60000, "2026-07-12"))
    ok(devolver(client, h, vid, 40000, "2026-07-13"))
    e = estado_al(client, h, "2026-07-10")
    assert (D(e["caja"]), D(e["viaticos_en_poder"])) == (2000000, 80000)
    c = caja(client, h, JULIO)
    assert D(c["caja_final"]) == 1940000
    assert D(c["salidas"]["viaticos_entregados"]) == 300000
    pantalla = viaticos(client, h, vid)
    assert (pantalla["entregado"], pantalla["gastado"], pantalla["saldo"]) == (
        "300000.00", "260000.00", "0.00")
    assert len(pantalla["movimientos"]) == 3
    assert D(viaje_leido(client, h, vid)["caja_del_viaje"]) == -60000


# ================================================================ el ejemplo B
def test_ejemplo_b_se_pasa_y_la_turbo_le_debe_en_la_fila_del_viaje(client, base_datos):
    h = auth_headers(client, "admin.a")
    datos = escenario_b(client, h, pagarle=False)
    vid = datos["viaje"]["id"]
    e = estado_al(client, h, "2026-07-11")
    assert (D(e["caja"]), D(e["viaticos_en_poder"]), D(e["total_deuda"]), D(e["posicion_neta"])) == (
        1900000, 30000, 0, 2430000)
    e = estado_al(client, h, "2026-07-12")
    assert (D(e["caja"]), D(e["viaticos_en_poder"]), D(e["total_deuda"]), D(e["posicion_neta"])) == (
        1900000, 0, 50000, 2350000)
    assert e["deudas"] == [{
        "contraparte": "viaticos", "nombre": "Yojan", "prestado": "0.00",
        "gastos_pagados": "50000.00", "pagado": "0.00", "pago_viajes": "0.00",
        "le_presto": "0.00", "devolvio": "0.00", "saldo": "50000.00",
        "viaje_id": vid, "viaje_numero": 1,
    }]
    pantalla = viaticos(client, h, vid)
    assert (pantalla["saldo"], pantalla["por_devolver"], pantalla["puesto_de_mas"]) == (
        "-50000.00", "0.00", "50000.00")
    v = viaje_leido(client, h, vid)
    assert (D(v["total_gastos_viaje"]), D(v["utilidad"]), v["viaticos_puesto_de_mas"]) == (
        850000, 350000, "50000.00")


def test_ejemplo_b_pagarle_es_una_entrega_y_un_pago_suelto_no_toca_la_fila(client, base_datos):
    """E1: lo que el conductor puso de más NO se paga con «Pagar deuda» (un pago suelto al
    chofer no lo ve); se le paga con una entrega en «Viáticos del viaje», que lo cubre el
    mismo día: la caja baja y la deuda baja."""
    h = auth_headers(client, "admin.a")
    datos = escenario_b(client, h, pagarle=False)
    vid, veh = datos["viaje"]["id"], datos["vehiculo"]["id"]
    r = movimiento(client, h, veh, "pago", 50000, "2026-07-14", contraparte="conductor",
                   contraparte_nombre="Yojan")
    assert r.status_code == 422 and detalle(r) == (
        "La turbo no le debe nada a Yojan fuera de los viáticos. Lo que puso de su bolsillo "
        f"en los viáticos del viaje Nº {datos['viaje']['numero']} ($50.000) se le paga con una "
        "entrega en «Viáticos del viaje»"
    )

    ok(entregar(client, h, vid, 50000, "2026-07-14", "Se le pagó lo que puso de su bolsillo"))
    e = estado_al(client, h, "2026-07-14")
    assert (D(e["caja"]), D(e["viaticos_en_poder"]), D(e["total_deuda"]), D(e["posicion_neta"])) == (
        1850000, 0, 0, 2350000)
    (fila,) = filas_de_viaticos(e)
    assert (fila["gastos_pagados"], fila["pagado"], fila["saldo"]) == ("50000.00", "50000.00", "0.00")
    # Al 13/07 todavía se le debía (la serie no se reescribe)
    assert D(estado_al(client, h, "2026-07-13")["total_deuda"]) == 50000

    c = caja(client, h, JULIO)
    s = c["salidas"]
    assert (D(s["viaticos_entregados"]), D(s["pagos_deudas"]), D(s["total"])) == (350000, 0, 850000)
    assert D(c["caja_final"]) == 1850000
    p = c["egresos_por_pagador"]
    assert (D(p["caja"]), D(p["viaticos"]), D(p["total"])) == (500000, 350000, 850000)
    serie = {x["periodo"]: x for x in c["serie"]}
    assert D(serie["2026-07-12"]["deuda"]) == 50000 and D(serie["2026-07-14"]["deuda"]) == 0
    assert D(resumen(client, h)["utilidad_neta"]) == 350000

    pantalla = viaticos(client, h, vid)
    assert (pantalla["entregado"], pantalla["gastado"], pantalla["saldo"], pantalla["puesto_de_mas"]) == (
        "350000.00", "350000.00", "0.00", "0.00")
    v = viaje_leido(client, h, vid)
    assert D(v["caja_del_viaje"]) == 700000 - 150000 - 350000 - 350000


def test_variante_b1_con_otras_deudas_del_chofer_son_dos_filas(client, base_datos):
    """Yojan pagó además un peaje de $30.000 de su bolsillo en el viaje Nº 2: esa deuda va
    en su fila de siempre (se le paga con «Pagar deuda», hasta $30.000) y lo de los
    viáticos del viaje Nº 1 en la suya."""
    h = auth_headers(client, "admin.a")
    datos = escenario_b(client, h, pagarle=False)
    veh = datos["vehiculo"]["id"]
    otro = crear_viaje(client, h, veh, conductor_nombre="Yojan", fecha_salida="2026-07-05")
    gasto_de_viaje(client, h, otro["id"], "peajes", 30000, "2026-07-05", pagado_por="conductor")
    e = estado_al(client, h, "2026-07-13")
    por_llave = {(d["contraparte"], d["nombre"]): D(d["saldo"]) for d in e["deudas"]}
    assert por_llave == {("viaticos", "Yojan"): 50000, ("conductor", "Yojan"): 30000}
    assert D(e["total_deuda"]) == 80000

    r = movimiento(client, h, veh, "pago", 50000, "2026-07-14", contraparte="conductor",
                   contraparte_nombre="Yojan")
    assert r.status_code == 422
    assert detalle(r) == (
        "El pago ($50.000) supera lo que la turbo le debe a Yojan fuera de los viáticos "
        f"($30.000). Lo que puso de su bolsillo en los viáticos del viaje Nº "
        f"{datos['viaje']['numero']} ($50.000) se le paga con una entrega en «Viáticos del viaje»"
    )
    assert movimiento(client, h, veh, "pago", 30000, "2026-07-14", contraparte="conductor",
                      contraparte_nombre="Yojan").status_code == 201
    e = estado_al(client, h)
    por_llave = {(d["contraparte"], d["nombre"]): D(d["saldo"]) for d in e["deudas"]}
    assert por_llave == {("viaticos", "Yojan"): 50000, ("conductor", "Yojan"): 0}


def test_variante_b2_una_entrega_posterior_cubre_primero_lo_que_puso(client, base_datos):
    h = auth_headers(client, "admin.a")
    datos = escenario_b2(client, h)
    vid = datos["viaje"]["id"]
    e = estado_al(client, h, "2026-07-13")
    assert (D(e["caja"]), D(e["viaticos_en_poder"]), D(e["total_deuda"]), D(e["posicion_neta"])) == (
        1800000, 50000, 0, 2350000)
    (fila,) = filas_de_viaticos(e)
    assert (fila["gastos_pagados"], fila["pagado"], fila["saldo"]) == ("50000.00", "50000.00", "0.00")
    # Estable por prefijo: al 12/07 se le debía, como antes de la entrega
    assert D(estado_al(client, h, "2026-07-12")["total_deuda"]) == 50000
    pantalla = viaticos(client, h, vid)
    assert (pantalla["saldo"], pantalla["por_devolver"], pantalla["puesto_de_mas"]) == (
        "50000.00", "50000.00", "0.00")
    assert estado_al(client, h)["viaticos_por_viaje"][0]["por_devolver"] == "50000.00"


# =========================================================== las devoluciones
def test_la_devolucion_no_supera_lo_que_tenia_ese_dia(client, base_datos):
    h = auth_headers(client, "admin.a")
    datos = escenario_a(client, h, con_devolucion=False)
    vid = datos["viaje"]["id"]
    r = devolver(client, h, vid, 60000, "2026-07-13")
    assert r.status_code == 422
    assert detalle(r) == (
        "No se puede devolver $60.000: según lo anotado, al 13/07/2026 Yojan tenía $40.000 de "
        "viáticos sin gastar"
    )
    r = devolver(client, h, vid, 10000, "2026-07-08")
    assert r.status_code == 422
    assert detalle(r) == (
        "No se puede devolver $10.000: según lo anotado, al 08/07/2026 Yojan no tenía viáticos "
        "sin gastar de este viaje"
    )
    assert viaticos(client, h, vid)["devuelto"] == "0.00"  # no quedó nada guardado
    # Con el viaje FINALIZADO sí se registra (el conductor rinde cuentas al volver)
    finalizar(client, h, vid)
    ok(devolver(client, h, vid, 40000, "2026-07-13"))
    assert viaticos(client, h, vid)["saldo"] == "0.00"


def test_e3_una_devolucion_repetida_con_fecha_anterior_se_rechaza(client, base_datos):
    """El hueco de la crítica: la devolución del 13/07 ya está y la anotan otra vez con
    fecha 12/07. Al 12/07 tenía $40.000, pero al 13/07 ya no le quedaría nada."""
    h = auth_headers(client, "admin.a")
    datos = escenario_a(client, h)
    vid = datos["viaje"]["id"]
    r = devolver(client, h, vid, 40000, "2026-07-12")
    assert r.status_code == 422
    assert detalle(r) == (
        "No se puede devolver $40.000: según lo anotado, al 13/07/2026 Yojan no tenía viáticos "
        "sin gastar de este viaje"
    )
    assert viaticos(client, h, vid)["devuelto"] == "40000.00"
    assert D(estado_al(client, h)["caja"]) == 1940000


def test_e3_el_caso_extremo_de_devolver_dos_veces_todo(client, base_datos):
    h = auth_headers(client, "admin.a")
    vid = viaje_simple(client, h)["viaje"]["id"]
    ok(entregar(client, h, vid, 300000, "2026-07-09"))
    ok(devolver(client, h, vid, 300000, "2026-07-12"))
    r = devolver(client, h, vid, 300000, "2026-07-10")
    assert r.status_code == 422
    assert "al 12/07/2026 Yojan no tenía viáticos sin gastar" in detalle(r)
    pantalla = viaticos(client, h, vid)
    assert (pantalla["devuelto"], pantalla["saldo"]) == ("300000.00", "0.00")


def test_e3_no_se_borra_la_entrega_que_dejaria_una_devolucion_sin_plata(client, base_datos):
    """Entregas de $100.000 (09/07) y $200.000 (12/07), devolución de $100.000 el 10/07:
    sin la primera entrega, la devolución del 10/07 se habría hecho sin plata en la mano."""
    h = auth_headers(client, "admin.a")
    vid = viaje_simple(client, h)["viaje"]["id"]
    primera = ok(entregar(client, h, vid, 100000, "2026-07-09"))
    segunda = ok(entregar(client, h, vid, 200000, "2026-07-12"))
    ok(devolver(client, h, vid, 100000, "2026-07-10"))
    r = borrar_movimiento(client, h, vid, primera["id"])
    assert r.status_code == 422
    assert detalle(r) == (
        "No se puede eliminar esta entrega: sin ella, la devolución del 10/07/2026 sería mayor "
        "que lo que Yojan tenía sin gastar. Elimine primero esa devolución"
    )
    # La del 12/07 sí: es posterior a la devolución
    ok(borrar_movimiento(client, h, vid, segunda["id"]), 204)
    pantalla = viaticos(client, h, vid)
    assert (pantalla["entregado"], pantalla["devuelto"], pantalla["saldo"]) == (
        "100000.00", "100000.00", "0.00")


def test_e3_un_gasto_anotado_tarde_si_se_permite_y_la_turbo_le_debe(client, base_datos):
    """Los gastos no pasan por la regla de las devoluciones: un recibo de $30.000 del 12/07
    que aparece después de la devolución deja que Yojan puso $30.000 de más desde el 13/07."""
    h = auth_headers(client, "admin.a")
    datos = escenario_a(client, h)
    vid = datos["viaje"]["id"]
    ok(anotar(client, h, vid, "Peaje sin recibo", 30000, "2026-07-12"))
    assert estado_al(client, h, "2026-07-12")["deudas"] == []
    (fila,) = filas_de_viaticos(estado_al(client, h, "2026-07-13"))
    assert fila["saldo"] == "30000.00"
    pantalla = viaticos(client, h, vid)
    assert (pantalla["saldo"], pantalla["puesto_de_mas"]) == ("-30000.00", "30000.00")


# ================================================== borrar o corregir después
def test_borrar_un_gasto_despues_de_la_devolucion_deja_plata_sin_gastar(client, base_datos):
    h = auth_headers(client, "admin.a")
    datos = escenario_a(client, h)
    vid = datos["viaje"]["id"]
    ok(borrar_gasto(client, h, vid, datos["almuerzos"]["id"]), 204)
    pantalla = viaticos(client, h, vid)
    assert (pantalla["saldo"], pantalla["por_devolver"]) == ("80000.00", "80000.00")
    e = estado_al(client, h)
    assert (D(e["caja"]), D(e["viaticos_en_poder"])) == (1940000, 80000)
    assert D(viaje_leido(client, h, vid)["utilidad"]) == 520000


def test_despues_de_pagarle_corregir_o_borrar_un_gasto_deja_plata_sin_gastar(client, base_datos):
    """E1: como el pago fue una entrega, bajar o borrar un gasto después no deja ninguna
    deuda en negativo: el conductor queda con esa plata de la turbo sin gastar."""
    h = auth_headers(client, "admin.a")
    datos = escenario_b(client, h)
    vid = datos["viaje"]["id"]
    r = corregir(client, h, vid, datos["hotel_cali"]["id"], valor="30000")
    assert ok(r, 200)["valor"] == "30000.00"
    assert viaticos(client, h, vid)["saldo"] == "50000.00"
    ok(borrar_gasto(client, h, vid, datos["hotel_cali"]["id"]), 204)
    pantalla = viaticos(client, h, vid)
    assert (pantalla["saldo"], pantalla["por_devolver"], pantalla["puesto_de_mas"]) == (
        "80000.00", "80000.00", "0.00")
    e = estado_al(client, h)
    assert filas_de_viaticos(e) == [] and D(e["viaticos_en_poder"]) == 80000
    assert D(e["caja"]) == 1850000


def test_corregir_un_gasto_de_viaticos(client, base_datos):
    h = auth_headers(client, "admin.a")
    datos = escenario_a(client, h)
    vid, gid = datos["viaje"]["id"], datos["hotel"]["id"]
    g = ok(corregir(client, h, vid, gid, concepto="  Hotel   en Bogotá (2 noches) ", fecha="2026-07-11"), 200)
    assert (g["concepto"], g["fecha"], g["valor"]) == ("Hotel en Bogotá (2 noches)", "2026-07-11", "120000.00")
    r = corregir(client, h, vid, gid, concepto="   ")
    assert r.status_code == 422 and detalle(r) == MENSAJE_FALTA_EN_QUE
    # Un nulo en el valor o la fecha no cambia nada
    g = ok(corregir(client, h, vid, gid, valor=None, fecha=None), 200)
    assert (g["valor"], g["fecha"]) == ("120000.00", "2026-07-11")
    # El concepto es obligatorio al anotar
    r = anotar(client, h, vid, "  ", 1000, "2026-07-12")
    assert r.status_code == 422 and detalle(r) == MENSAJE_FALTA_EN_QUE


# ================================================================ fechas futuras
def test_ninguna_fecha_de_viaticos_puede_ser_futura(client, base_datos, monkeypatch):
    h = auth_headers(client, "admin.a")
    vid = viaje_simple(client, h)["viaje"]["id"]
    monkeypatch.setattr(viaticos_service, "hoy_colombia", lambda: date(2026, 7, 10))
    r = entregar(client, h, vid, 300000, "2026-07-11")
    assert r.status_code == 422 and detalle(r) == MENSAJE_ENTREGA_FUTURA
    ok(entregar(client, h, vid, 300000, "2026-07-10"))
    r = anotar(client, h, vid, "Almuerzo", 20000, "2026-07-11")
    assert r.status_code == 422 and detalle(r) == MENSAJE_GASTO_VIATICO_FUTURO
    gasto = ok(anotar(client, h, vid, "Almuerzo", 20000, "2026-07-10"))
    r = devolver(client, h, vid, 1000, "2026-07-11")
    assert r.status_code == 422 and detalle(r) == MENSAJE_DEVOLUCION_FUTURA
    r = corregir(client, h, vid, gasto["id"], fecha="2026-07-11")
    assert r.status_code == 422 and detalle(r) == MENSAJE_GASTO_VIATICO_FUTURO


# ===================================================================== conductor
def test_sin_conductor_no_hay_viaticos(client, base_datos):
    h = auth_headers(client, "admin.a")
    vid = viaje_simple(client, h, conductor=None)["viaje"]["id"]
    r = entregar(client, h, vid, 100000, "2026-07-09")
    assert r.status_code == 422 and detalle(r) == MENSAJE_VIATICOS_SIN_CONDUCTOR
    r = anotar(client, h, vid, "Almuerzo", 20000, "2026-07-10")
    assert r.status_code == 422 and detalle(r) == MENSAJE_VIATICOS_SIN_CONDUCTOR
    assert viaticos(client, h, vid)["conductor_nombre"] is None


def test_el_conductor_y_el_vehiculo_de_un_viaje_con_viaticos(client, base_datos):
    h = auth_headers(client, "admin.a")
    datos = escenario_b(client, h, pagarle=False)
    vid = datos["viaje"]["id"]
    for vacio in ("", "   ", None):
        r = client.put(f"{API}/viajes/{vid}", json={"conductor_nombre": vacio}, headers=h)
        assert r.status_code == 422 and detalle(r) == MENSAJE_QUITAR_CONDUCTOR_CON_VIATICOS
    # Cambiarlo por otro sí: lo de los viáticos (la fila del viaje) pasa a su nombre
    ok(client.put(f"{API}/viajes/{vid}", json={"conductor_nombre": "Pedro"}, headers=h), 200)
    (fila,) = filas_de_viaticos(estado_al(client, h))
    assert (fila["nombre"], fila["saldo"], fila["viaje_numero"]) == ("Pedro", "50000.00", 1)
    # Con gastos (los de viáticos también lo son), el vehículo no cambia
    otro = crear_vehiculo(client, h, placa="XYZ999")
    r = client.put(f"{API}/viajes/{vid}", json={"vehiculo_id": otro["id"]}, headers=h)
    assert r.status_code == 422
    assert detalle(r) == "No se puede cambiar el vehículo de un viaje con gastos registrados"


def test_con_solo_entregas_el_vehiculo_tampoco_cambia(client, base_datos):
    h = auth_headers(client, "admin.a")
    vid = viaje_simple(client, h)["viaje"]["id"]
    ok(entregar(client, h, vid, 100000, "2026-07-09"))
    otro = crear_vehiculo(client, h, placa="XYZ999")
    r = client.put(f"{API}/viajes/{vid}", json={"vehiculo_id": otro["id"]}, headers=h)
    assert r.status_code == 422 and detalle(r) == MENSAJE_VEHICULO_CON_VIATICOS
    # Un viaje sin viáticos se edita como siempre (también quitarle el conductor)
    libre = viaje_simple(client, h, aporte=False)["viaje"]
    ok(client.put(f"{API}/viajes/{libre['id']}", json={"conductor_nombre": None}, headers=h), 200)
    ok(client.put(f"{API}/viajes/{libre['id']}", json={"vehiculo_id": otro["id"]}, headers=h), 200)


# ============================================================ estados del viaje
def test_e2_con_el_viaje_finalizado_se_rinden_cuentas(client, base_datos):
    h = auth_headers(client, "admin.a")
    datos = escenario_a(client, h, con_devolucion=False)
    vid = datos["viaje"]["id"]
    finalizar(client, h, vid)
    otra = ok(entregar(client, h, vid, 20000, "2026-07-13"))
    gasto = ok(anotar(client, h, vid, "Lavada de manos", 5000, "2026-07-13"))
    ok(corregir(client, h, vid, gasto["id"], valor="6000"), 200)
    ok(subir_foto(client, h, vid, gasto["id"]), 200)
    ok(borrar_gasto(client, h, vid, gasto["id"]), 204)
    ok(borrar_movimiento(client, h, vid, otra["id"]), 204)
    devolucion = ok(devolver(client, h, vid, 40000, "2026-07-13"))
    ok(borrar_movimiento(client, h, vid, devolucion["id"]), 204)
    ok(devolver(client, h, vid, 40000, "2026-07-13"))
    assert viaticos(client, h, vid)["estado"] == "finalizado"
    assert viaticos(client, h, vid)["saldo"] == "0.00"
    # Los gastos NORMALES del viaje siguen con su regla de siempre
    r = client.post(f"{API}/viajes/{vid}/gastos",
                    json={"fecha": "2026-07-13", "categoria": "peajes", "valor": "1000"}, headers=h)
    assert r.status_code == 422 and "finalizado" in detalle(r)


def test_e4_anular_un_viaje_con_viaticos(client, base_datos):
    h = auth_headers(client, "admin.a")
    datos = viaje_simple(client, h)
    vid = datos["viaje"]["id"]
    entrega = ok(entregar(client, h, vid, 300000, "2026-07-09"))
    gasto = ok(anotar(client, h, vid, "Hotel", 120000, "2026-07-10"))
    r = client.post(f"{API}/viajes/{vid}/anular", headers=h)
    assert r.status_code == 422
    assert detalle(r) == (
        "No se puede anular: este viaje tiene $120.000 en gastos de viáticos. Si el viaje se "
        "hizo, aunque sea en parte, finalícelo en vez de anularlo. Si no se hizo, elimine esos "
        "gastos en «Viáticos del viaje» y registre la devolución de la plata"
    )
    ok(borrar_gasto(client, h, vid, gasto["id"]), 204)
    r = client.post(f"{API}/viajes/{vid}/anular", headers=h)
    assert r.status_code == 422
    assert detalle(r) == (
        "No se puede anular: según lo anotado, Yojan todavía tiene $300.000 de viáticos de este "
        "viaje. Registre primero la devolución en «Viáticos del viaje»"
    )
    ok(devolver(client, h, vid, 300000, "2026-07-10"))
    v = ok(client.post(f"{API}/viajes/{vid}/anular", headers=h), 200)
    assert v["estado"] == "anulado"
    assert (v["viaticos_entregados"], v["viaticos_devueltos"]) == ("300000.00", "300000.00")
    # Las entregas y devoluciones de un viaje anulado SIGUEN en la caja: fueron plata de verdad
    assert D(estado_al(client, h, "2026-07-09")["caja"]) == 1700000
    assert D(estado_al(client, h, "2026-07-10")["caja"]) == 2000000
    c = caja(client, h, JULIO)
    assert (D(c["salidas"]["viaticos_entregados"]), D(c["entradas"]["viaticos_devueltos"])) == (
        300000, 300000)
    assert D(c["caja_final"]) == 2000000
    # Y la pantalla queda de solo lectura
    assert viaticos(client, h, vid)["estado"] == "anulado"
    for r in (
        entregar(client, h, vid, 1000, "2026-07-11"),
        devolver(client, h, vid, 1000, "2026-07-11"),
        anotar(client, h, vid, "Almuerzo", 1000, "2026-07-11"),
        borrar_movimiento(client, h, vid, entrega["id"]),
    ):
        assert r.status_code == 422 and detalle(r) == MENSAJE_VIATICOS_VIAJE_ANULADO


def test_un_viaje_con_viaticos_no_se_elimina(client, base_datos):
    h = auth_headers(client, "admin.a")
    vid = viaje_simple(client, h)["viaje"]["id"]
    gasto = ok(anotar(client, h, vid, "Almuerzo", 20000, "2026-07-10"))
    for ruta in (f"{API}/viajes/{vid}", f"{API}/viajes/{vid}?con_abonos=true"):
        r = client.delete(ruta, headers=h)
        assert r.status_code == 422 and detalle(r) == MENSAJE_ELIMINAR_VIAJE_CON_VIATICOS
    entrega = ok(entregar(client, h, vid, 50000, "2026-07-09"))
    ok(borrar_gasto(client, h, vid, gasto["id"]), 204)
    r = client.delete(f"{API}/viajes/{vid}", headers=h)
    assert r.status_code == 422 and detalle(r) == MENSAJE_ELIMINAR_VIAJE_CON_VIATICOS
    # Sin ningún viático vivo, se elimina como siempre
    ok(borrar_movimiento(client, h, vid, entrega["id"]), 204)
    ok(client.delete(f"{API}/viajes/{vid}", headers=h), 204)


# ============================================================= rutas genéricas
def test_las_rutas_de_siempre_no_tocan_un_gasto_de_viaticos(client, base_datos):
    h = auth_headers(client, "admin.a")
    datos = escenario_a(client, h)
    vid, veh, gid = datos["viaje"]["id"], datos["vehiculo"]["id"], datos["hotel"]["id"]
    for r in (
        client.put(f"{API}/gastos/{gid}", json={"valor": "1"}, headers=h),
        client.delete(f"{API}/gastos/{gid}", headers=h),
        client.post(f"{API}/gastos/{gid}/adjunto", files=FOTO, headers=h),
    ):
        assert r.status_code == 422 and detalle(r) == MENSAJE_GASTO_DE_VIATICOS
    assert viaticos(client, h, vid)["gastado"] == "260000.00"
    # 'viaticos' no se escoge como pagador en ningún formulario
    combustible = next(g for g in viaje_leido(client, h, vid)["gastos"] if g["categoria"] == "combustible")
    assert client.put(f"{API}/gastos/{combustible['id']}", json={"pagado_por": "viaticos"},
                      headers=h).status_code == 422
    assert client.post(f"{API}/gastos", json={
        "vehiculo_id": veh, "fecha": "2026-07-10", "categoria": "peajes", "valor": "1000",
        "pagado_por": "viaticos"}, headers=h).status_code == 422
    assert client.post(f"{API}/mantenimientos", json={
        "vehiculo_id": veh, "fecha": "2026-07-11", "descripcion": "Frenos", "valor": "1000",
        "pagado_por": "viaticos"}, headers=h).status_code == 422
    assert client.post(f"{API}/documentos", json={
        "vehiculo_id": veh, "tipo": "soat", "fecha_expedicion": "2026-07-05",
        "fecha_vencimiento": "2027-07-05", "valor": "1000", "pagado_por": "viaticos"},
        headers=h).status_code == 422
    # Los gastos del viaje sí los listan, con su pagador
    lista = ok(client.get(f"{API}/viajes/{vid}/gastos", headers=h), 200)
    assert sum(1 for g in lista if g["pagado_por"] == "viaticos") == 3
    # Un gasto normal con categoría «Viáticos» se sigue anotando como siempre
    gasto_de_viaje(client, h, vid, "viaticos", 20000, "2026-07-10", pagado_por="quesera")


def test_los_ids_ajenos_dan_404(client, base_datos):
    h = auth_headers(client, "admin.a")
    datos = escenario_a(client, h)
    vid = datos["viaje"]["id"]
    otro = viaje_simple(client, h, aporte=False)["viaje"]["id"]
    ajena = ok(entregar(client, h, otro, 1000, "2026-07-09"))
    gasto_ajeno = ok(anotar(client, h, otro, "Almuerzo", 1000, "2026-07-10"))
    r = borrar_movimiento(client, h, vid, ajena["id"])
    assert r.status_code == 404 and detalle(r) == MENSAJE_MOVIMIENTO_NO_ENCONTRADO
    combustible = next(g for g in viaje_leido(client, h, vid)["gastos"] if g["categoria"] == "combustible")
    for gid in (gasto_ajeno["id"], combustible["id"], str(uuid.uuid4())):
        for r in (corregir(client, h, vid, gid, valor="1"), borrar_gasto(client, h, vid, gid),
                  subir_foto(client, h, vid, gid)):
            assert r.status_code == 404 and detalle(r) == MENSAJE_GASTO_NO_ENCONTRADO
    nadie = str(uuid.uuid4())
    assert client.get(f"{API}/viajes/{nadie}/viaticos", headers=h).status_code == 404
    assert entregar(client, h, nadie, 1000, "2026-07-09").status_code == 404
    # Un viaje borrado tampoco existe
    borrado = viaje_simple(client, h, aporte=False)["viaje"]["id"]
    ok(client.delete(f"{API}/viajes/{borrado}", headers=h), 204)
    assert client.get(f"{API}/viajes/{borrado}/viaticos", headers=h).status_code == 404
    assert entregar(client, h, borrado, 1000, "2026-07-09").status_code == 404


# ========================================================= lo de antes, igual
def test_lo_de_antes_no_cambia_ni_un_peso(client, base_datos):
    """El escenario de `test_transporte_caja.py` (con un gasto viejo de categoría «Viáticos»
    que pagó la quesera): las mismas cifras de siempre y los renglones nuevos en $0,00."""
    h = auth_headers(client, "admin.a")
    datos = escenario(client, h)
    c = caja(client, h, JULIO)
    assert (D(c["entradas"]["total"]), D(c["salidas"]["total"]), D(c["caja_final"])) == (
        640000, 530000, 110000)
    est = c["estado"]
    assert (D(est["total_deuda"]), D(est["por_cobrar"]), D(est["posicion_neta"])) == (
        520000, 40000, -370000)
    assert D(c["egresos_por_pagador"]["total"]) == 550000
    assert (c["entradas"]["viaticos_devueltos"], c["salidas"]["viaticos_entregados"],
            c["egresos_por_pagador"]["viaticos"], est["viaticos_en_poder"]) == (
        "0.00", "0.00", "0.00", "0.00")
    assert est["viaticos_por_viaje"] == [] and filas_de_viaticos(est) == []
    quesera = next(d for d in est["deudas"] if d["contraparte"] == "quesera")
    assert (quesera["gastos_pagados"], quesera["saldo"]) == ("120000.00", "520000.00")
    assert all(d["viaje_id"] is None and d["viaje_numero"] is None for d in est["deudas"])

    v = viaje_leido(client, h, datos["viaje"]["id"])
    assert D(v["caja_del_viaje"]) == -210000 and D(v["total_gastos_viaje"]) == 400000
    for campo in ("viaticos_entregados", "viaticos_gastados", "viaticos_devueltos", "viaticos_saldo",
                  "viaticos_por_devolver", "viaticos_puesto_de_mas"):
        assert v[campo] == "0.00", campo
    # El gasto viejo de «Viáticos» no entra en la liquidación: se menciona aparte
    pantalla = viaticos(client, h, datos["viaje"]["id"])
    assert (pantalla["entregado"], pantalla["gastado"], pantalla["devuelto"], pantalla["saldo"]) == (
        "0.00", "0.00", "0.00", "0.00")
    assert pantalla["viaticos_como_gasto_normal"] == "20000.00"
    assert pantalla["gastos"] == [] and pantalla["movimientos"] == []
    serie = caja(client, h, JULIO)["serie"]
    rubros: dict[str, Decimal] = {}
    for punto in serie:
        for rubro, valor in punto["egresos_por_rubro"].items():
            rubros[rubro] = rubros.get(rubro, Decimal("0")) + D(valor)
    assert rubros["viaticos"] == 20000


# ============================================================ funciones puras
VEH = uuid.UUID(int=7)
UNO, DOS = uuid.UUID(int=1), uuid.UUID(int=2)


def hecho(tipo, dia, valor, viaje=UNO, pagador="caja", nombre="Yojan", numero=1) -> Hecho:
    return Hecho(fecha=date(2026, 7, dia), tipo=tipo, valor=Decimal(valor), vehiculo_id=VEH,
                 pagador=pagador, nombre=nombre, viaje_id=viaje, viaje_numero=numero)


def gasto_v(dia, valor, viaje=UNO) -> Hecho:
    return hecho(HECHO_EGRESO, dia, valor, viaje=viaje, pagador="viaticos")


HECHOS_B2 = [
    hecho(HECHO_VIATICOS_ENTREGA, 9, "300000.00"),
    gasto_v(10, "150000.00"), gasto_v(11, "120000.00"), gasto_v(12, "80000.00"),
    hecho(HECHO_VIATICOS_ENTREGA, 13, "100000.00"),
]


def test_lo_que_puso_de_mas_por_dia_y_estable_por_prefijo():
    todo = lo_que_puso_de_mas(HECHOS_B2)
    assert [(x.fecha.day, x.tipo, x.valor) for x in todo] == [
        (12, HECHO_VIATICOS_PUSO, Decimal("50000.00")),
        (13, HECHO_VIATICOS_CUBIERTO, Decimal("50000.00")),
    ]
    assert all(x.contraparte == "viaticos" and x.nombre == "Yojan" and x.viaje_id == UNO
               and x.viaje_numero == 1 for x in todo)
    for corte in range(8, 15):
        prefijo = lo_que_puso_de_mas([x for x in HECHOS_B2 if x.fecha.day <= corte])
        assert prefijo == [x for x in todo if x.fecha.day <= corte], corte
    # Signos: siempre positivos y nunca "-0"
    assert all(x.valor > 0 and not str(x.valor).startswith("-") for x in todo)


def test_lo_que_puso_de_mas_el_mismo_dia_se_compensa_y_cada_viaje_va_aparte():
    assert lo_que_puso_de_mas([hecho(HECHO_VIATICOS_ENTREGA, 9, "100"), gasto_v(9, "100")]) == []
    (solo,) = lo_que_puso_de_mas([hecho(HECHO_VIATICOS_ENTREGA, 9, "100"), gasto_v(9, "150")])
    assert (solo.tipo, solo.valor) == (HECHO_VIATICOS_PUSO, Decimal("50"))
    # Dos viajes del mismo conductor: lo que sobró en uno no paga lo que puso en el otro
    hechos = [
        hecho(HECHO_VIATICOS_ENTREGA, 9, "100", viaje=UNO), gasto_v(10, "150", viaje=UNO),
        hecho(HECHO_VIATICOS_ENTREGA, 9, "100", viaje=DOS, numero=2), gasto_v(10, "50", viaje=DOS),
    ]
    (puso,) = lo_que_puso_de_mas(hechos)
    assert (puso.viaje_id, puso.valor) == (UNO, Decimal("50"))
    # La devolución también cuenta como lo que sale; sin viaje no se mira nada
    (dev,) = lo_que_puso_de_mas([hecho(HECHO_VIATICOS_DEVOLUCION, 9, "10")])
    assert (dev.tipo, dev.valor) == (HECHO_VIATICOS_PUSO, Decimal("10"))
    assert lo_que_puso_de_mas([hecho(HECHO_VIATICOS_ENTREGA, 9, "10", viaje=None)]) == []
    # Un gasto normal del viaje (otro pagador) no es de los viáticos
    assert lo_que_puso_de_mas([hecho(HECHO_EGRESO, 9, "10", pagador="caja")]) == []


def test_el_efecto_de_cada_hecho_nuevo():
    casos = [
        # hecho, caja, deuda, sin gastar
        (hecho(HECHO_VIATICOS_ENTREGA, 9, "300"), -300, 0, 300),
        (gasto_v(10, "120"), 0, 0, -120),
        (hecho(HECHO_VIATICOS_DEVOLUCION, 13, "40"), 40, 0, -40),
        (hecho(HECHO_VIATICOS_PUSO, 12, "50"), 0, 50, 50),
        (hecho(HECHO_VIATICOS_CUBIERTO, 13, "50"), 0, -50, -50),
    ]
    for h, en_caja, en_deuda, en_poder in casos:
        assert (efecto_en_caja(h), efecto_en_deuda(h), efecto_en_poder(h)) == (
            en_caja, en_deuda, en_poder), h.tipo
        # Solo los gastos mueven la posición neta (caja + sin gastar − deuda)
        movimiento_posicion = efecto_en_caja(h) + efecto_en_poder(h) - efecto_en_deuda(h)
        assert movimiento_posicion == (-120 if h.tipo == HECHO_EGRESO else 0), h.tipo
    assert _contraparte_del_egreso("viaticos", "x") == (None, None)
    # Lo de antes no cambia
    assert efecto_en_poder(hecho(HECHO_EGRESO, 9, "10", pagador="caja")) == 0
    assert efecto_en_deuda(hecho(HECHO_EGRESO, 9, "10", pagador="conductor")) == 10


def test_deudas_de_una_fila_por_viaje_con_lo_cubierto_en_pagado():
    hechos = [*HECHOS_B2, *lo_que_puso_de_mas(HECHOS_B2)]
    # Otra deuda del mismo chofer, por su nombre: NO se mezcla con la de los viáticos
    hechos.append(Hecho(fecha=date(2026, 7, 5), tipo=HECHO_EGRESO, valor=Decimal("30000.00"),
                        vehiculo_id=VEH, pagador="conductor", contraparte="conductor",
                        nombre="yojan "))
    filas = {(d.contraparte, d.nombre): d for d in deudas_de(hechos)}
    assert set(filas) == {("viaticos", "Yojan"), ("conductor", "yojan")}
    de_viaticos = next(d for d in filas.values() if d.contraparte == "viaticos")
    assert (de_viaticos.gastos_pagados, de_viaticos.pagado, de_viaticos.saldo) == (
        Decimal("50000.00"), Decimal("50000.00"), Decimal("0.00"))
    assert (de_viaticos.viaje_id, de_viaticos.viaje_numero) == (UNO, 1)
    del_chofer = next(d for d in filas.values() if d.contraparte == "conductor")
    assert del_chofer.saldo == Decimal("30000.00") and del_chofer.viaje_id is None


# ==================================================================== candados
def test_las_escrituras_toman_la_cuenta_del_vehiculo_sin_join(client, base_datos):
    """En Postgres, dos entregas o devoluciones a la vez tienen que esperar una a la otra:
    se toma la fila del VEHÍCULO (SELECT vehiculos.id ... FOR UPDATE, sin JOIN). Nunca un
    FOR UPDATE sobre `viajes` (su vehículo es lazy='joined' y Postgres rechaza un FOR
    UPDATE con LEFT JOIN). SQLite ignora el FOR UPDATE, así que se mira la sentencia que
    sale hacia la base, compilada para Postgres."""
    h = auth_headers(client, "admin.a")
    vid = viaje_simple(client, h)["viaje"]["id"]
    capturadas: list[str] = []

    def espia(conn, sentencia, *args, **kwargs):
        if getattr(sentencia, "_for_update_arg", None) is not None:
            capturadas.append(str(sentencia.compile(dialect=postgresql.dialect())))

    event.listen(engine, "before_execute", espia)
    try:
        def tomadas(respuesta, codigo):
            ok(respuesta, codigo)
            sql = list(capturadas)
            capturadas.clear()
            assert any("FROM vehiculos" in s for s in sql), sql
            for s in sql:
                assert "FOR UPDATE" in s and "JOIN" not in s and "FROM viajes" not in s, s
        entrega = client.post(f"{API}/viajes/{vid}/viaticos/entregas",
                              json={"fecha": "2026-07-09", "valor": "300000"}, headers=h)
        tomadas(entrega, 201)
        devolucion = devolver(client, h, vid, 1000, "2026-07-10")
        tomadas(devolucion, 201)
        gasto = anotar(client, h, vid, "Almuerzo", 2000, "2026-07-10")
        tomadas(gasto, 201)
        gid = gasto.json()["id"]
        tomadas(corregir(client, h, vid, gid, valor="3000"), 200)
        tomadas(subir_foto(client, h, vid, gid), 200)
        tomadas(borrar_gasto(client, h, vid, gid), 204)
        tomadas(borrar_movimiento(client, h, vid, devolucion.json()["id"]), 204)
        tomadas(devolver(client, h, vid, 300000, "2026-07-10"), 201)
        # Anular toma los fletes y luego la cuenta: ninguno sobre `viajes`
        ok(client.post(f"{API}/viajes/{vid}/anular", headers=h), 200)
        assert any("FROM vehiculos" in s for s in capturadas), capturadas
        assert all("FROM viajes" not in s and "JOIN" not in s for s in capturadas), capturadas
    finally:
        event.remove(engine, "before_execute", espia)


# ============================================================ empresas y roles
def test_otra_empresa_no_ve_ni_toca_los_viaticos(client, base_datos):
    ha = auth_headers(client, "admin.a")
    hb = auth_headers(client, "admin.b")
    datos = escenario_a(client, ha)
    vid, gid, mid = datos["viaje"]["id"], datos["hotel"]["id"], datos["entrega"]["id"]
    for r in (
        client.get(f"{API}/viajes/{vid}/viaticos", headers=hb),
        entregar(client, hb, vid, 1000, "2026-07-09"),
        devolver(client, hb, vid, 1000, "2026-07-13"),
        anotar(client, hb, vid, "Almuerzo", 1000, "2026-07-10"),
        corregir(client, hb, vid, gid, valor="1"),
        borrar_gasto(client, hb, vid, gid),
        borrar_movimiento(client, hb, vid, mid),
        subir_foto(client, hb, vid, gid),
    ):
        assert r.status_code == 404, r.text
    eb = estado_al(client, hb)
    assert (eb["caja"], eb["viaticos_en_poder"], eb["deudas"]) == ("0.00", "0.00", [])
    pantalla = viaticos(client, ha, vid)
    assert (pantalla["entregado"], pantalla["gastado"], pantalla["devuelto"]) == (
        "300000.00", "260000.00", "40000.00")
    # El superadmin opera con el header de la empresa
    hs = auth_headers(client, "superadmin")
    con_empresa = {**hs, "X-Empresa-Id": str(base_datos["empresa_a"].id)}
    assert client.get(f"{API}/viajes/{vid}/viaticos", headers=con_empresa).status_code == 200
    ok(entregar(client, con_empresa, vid, 1000, "2026-07-13"))
    assert client.get(f"{API}/viajes/{vid}/viaticos", headers=hs).status_code == 422


def test_los_permisos_de_los_viaticos(client, base_datos, db_session):
    empresa = base_datos["empresa_a"].id
    admin = auth_headers(client, "admin.a")
    datos = escenario_a(client, admin)
    vid, gid, mid = datos["viaje"]["id"], datos["hotel"]["id"], datos["devolucion"]["id"]

    usuario_con_rol(db_session, empresa, "con.viat", "Consulta")
    consulta = auth_headers(client, "con.viat")
    assert client.get(f"{API}/viajes/{vid}/viaticos", headers=consulta).status_code == 200
    for r in (
        entregar(client, consulta, vid, 1000, "2026-07-13"),
        devolver(client, consulta, vid, 1000, "2026-07-13"),
        anotar(client, consulta, vid, "Almuerzo", 1000, "2026-07-13"),
        subir_foto(client, consulta, vid, gid),
        corregir(client, consulta, vid, gid, valor="1"),
        borrar_gasto(client, consulta, vid, gid),
        borrar_movimiento(client, consulta, vid, mid),
    ):
        assert r.status_code == 403, r.text

    # El Auxiliar (o el conductor con su usuario) anota y sube su recibo; no corrige ni borra
    usuario_con_rol(db_session, empresa, "aux.viat", "Auxiliar")
    aux = auth_headers(client, "aux.viat")
    ok(entregar(client, aux, vid, 1000, "2026-07-13"))
    ok(devolver(client, aux, vid, 1000, "2026-07-13"))
    nuevo = ok(anotar(client, aux, vid, "Almuerzo", 1000, "2026-07-13"))
    ok(subir_foto(client, aux, vid, nuevo["id"]), 200)
    r = subir_foto(client, aux, vid, nuevo["id"])  # cambiar una foto que ya está: editar
    assert r.status_code == 403
    assert corregir(client, aux, vid, gid, valor="1").status_code == 403
    assert borrar_gasto(client, aux, vid, gid).status_code == 403
    assert borrar_movimiento(client, aux, vid, mid).status_code == 403

    # El Supervisor corrige (y cambia la foto) pero no borra
    usuario_con_rol(db_session, empresa, "sup.viat", "Supervisor")
    sup = auth_headers(client, "sup.viat")
    ok(corregir(client, sup, vid, nuevo["id"], valor="1500"), 200)
    ok(subir_foto(client, sup, vid, nuevo["id"]), 200)
    assert borrar_gasto(client, sup, vid, nuevo["id"]).status_code == 403
    assert borrar_movimiento(client, sup, vid, mid).status_code == 403

    # El administrador, todo
    ok(borrar_gasto(client, admin, vid, nuevo["id"]), 204)
    ok(borrar_movimiento(client, admin, vid, mid), 204)

    # El rol de reventa no entra; sin sesión, nada
    usuario_con_rol(db_session, empresa, "rev.viat", "Reventa")
    rev = auth_headers(client, "rev.viat")
    assert client.get(f"{API}/viajes/{vid}/viaticos", headers=rev).status_code == 403
    assert client.get(f"{API}/viajes/{vid}/viaticos").status_code in (401, 403)
    assert client.post(f"{API}/viajes/{vid}/viaticos/entregas",
                       json={"fecha": "2026-07-13", "valor": "1"}).status_code in (401, 403)
