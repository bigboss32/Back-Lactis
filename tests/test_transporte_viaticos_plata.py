"""LA PLATA DE LOS VIÁTICOS, DÍA A DÍA: revisión adversarial con cifras escritas a mano.

Un escenario con todo lo que puede torcer la caja a la vez: dos vehículos, dos viajes del
mismo conductor, entregas en varios días, un gasto anotado tarde con fecha anterior a una
devolución, «pagarle» con una entrega, un viaje finalizado que sigue rindiendo cuentas, un
viaje anulado con entrega y devolución, y un viaje «futuro» (sale el 20/07) al que se le
entrega antes de salir. Se compara cada corte (del 07/07 al 21/07), con y sin filtro de
vehículo, contra la tabla de abajo y contra un modelo independiente.

    turbo A (ABC123): aporte 30/06 $2.000.000      turbo B (BCD234): aporte 30/06 $1.000.000

    Viaje Nº 1 (A, Yojan, sale 10/07)
        08/07 entrega 100.000 · 10/07 entrega 100.000 · 11/07 gasto 150.000
        12/07 devolución 50.000 (tenía 50.000) · DESPUÉS se anota un peaje de 30.000 del 11/07
        → el 12/07 devolvió 30.000 más de lo que tenía: la turbo le debe 30.000 desde el 12/07
        14/07 «pagarle» = entrega de 30.000 (la cubre)
    Viaje Nº 2 (B, Yojan, sale 12/07)
        12/07 entrega 200.000 · 13/07 gasto 250.000 (puso 50.000) · se finaliza el 14/07
        14/07 gasto 10.000 con el viaje finalizado (puso 60.000 en total; no se le ha pagado)
    Viaje Nº 3 (A, Pedro, sale 15/07)
        13/07 entrega 80.000 · 16/07 devolución 80.000 · se ANULA
    Viaje Nº 4 (B, Pedro, sale 20/07; flete a crédito $1.000.000)
        15/07 entrega 120.000 · 15/07 gasto 20.000 (antes de salir)

    (miles)  caja A  caja B  caja   sin gastar  debe  por cobrar  posición
    07/07    2.000   1.000   3.000        0       0        0      3.000
    08/07    1.900   1.000   2.900      100       0        0      3.000
    10/07    1.800   1.000   2.800      200       0        0      3.000
    11/07    1.800   1.000   2.800       20       0        0      2.820
    12/07    1.850     800   2.650      200      30        0      2.820
    13/07    1.770     800   2.570       80      80        0      2.570
    14/07    1.740     800   2.540       80      60        0      2.560
    15/07    1.740     680   2.420      180      60        0      2.540
    16/07    1.820     680   2.500      100      60        0      2.540
    20/07    1.820     680   2.500      100      60    1.000      3.540

    Posición = 3.000 − gastos de viáticos hasta ese día (+ el flete desde el 20/07).
    Julio: entró 50 + 80 = 130 (devueltos); salió 230 + 200 + 80 + 120 = 630 (entregados);
           caja 3.000 + 130 − 630 = 2.500; ¿quién puso? viáticos 180 + 260 + 20 = 460.
"""
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

import pytest

from app.modules.transporte.viaticos_service import MENSAJE_VIATICOS_VIAJE_ANULADO
from tests.conftest import auth_headers
from tests.test_transporte import API, crear_cliente, crear_servicio, crear_vehiculo, crear_viaje
from tests.test_transporte_caja import caja, movimiento
from tests.test_transporte_viaticos import (
    D,
    anotar,
    borrar_gasto,
    borrar_movimiento,
    corregir,
    detalle,
    devolver,
    entregar,
    estado_al,
    filas_de_viaticos,
    finalizar,
    la_regla_de_oro_con_viaticos,
    ok,
    resumen,
    viaje_leido,
    viaje_simple,
    viaticos,
)

JULIO = "desde=2026-07-01&hasta=2026-07-31"
MIL = 1000


def dias(desde: date, hasta: date):
    d = desde
    while d <= hasta:
        yield d
        d += timedelta(days=1)


# ============================================================ el escenario
def escenario_variantes(client, h) -> dict:
    a = crear_vehiculo(client, h, placa="ABC123")
    b = crear_vehiculo(client, h, placa="BCD234")
    assert movimiento(client, h, a["id"], "aporte", 2000000, "2026-06-30").status_code == 201
    assert movimiento(client, h, b["id"], "aporte", 1000000, "2026-06-30").status_code == 201
    v1 = crear_viaje(client, h, a["id"], conductor_nombre="Yojan", fecha_salida="2026-07-10")
    v2 = crear_viaje(client, h, b["id"], conductor_nombre="  yojan ", fecha_salida="2026-07-12")
    v3 = crear_viaje(client, h, a["id"], conductor_nombre="Pedro", fecha_salida="2026-07-15")
    v4 = crear_viaje(client, h, b["id"], conductor_nombre="Pedro", fecha_salida="2026-07-20")
    cliente = crear_cliente(client, h)
    crear_servicio(client, h, v4["id"], cliente_id=cliente["id"], tipo_cobro="precio_fijo",
                   valor_total="1000000")

    # Viaje Nº 1
    ok(entregar(client, h, v1["id"], 100000, "2026-07-08"))
    ok(entregar(client, h, v1["id"], 100000, "2026-07-10"))
    ok(anotar(client, h, v1["id"], "Hotel", 150000, "2026-07-11"))
    ok(devolver(client, h, v1["id"], 50000, "2026-07-12"))
    ok(anotar(client, h, v1["id"], "Peaje sin recibo", 30000, "2026-07-11"))  # anotado tarde
    ok(entregar(client, h, v1["id"], 30000, "2026-07-14", "Se le pagó lo que puso de su bolsillo"))
    # Viaje Nº 2
    ok(entregar(client, h, v2["id"], 200000, "2026-07-12"))
    ok(anotar(client, h, v2["id"], "Hotel y comidas", 250000, "2026-07-13"))
    finalizar(client, h, v2["id"], "2026-07-14")
    ok(anotar(client, h, v2["id"], "Taxi", 10000, "2026-07-14"))
    # Viaje Nº 3
    ok(entregar(client, h, v3["id"], 80000, "2026-07-13"))
    ok(devolver(client, h, v3["id"], 80000, "2026-07-16"))
    ok(client.post(f"{API}/viajes/{v3['id']}/anular", headers=h), 200)
    # Viaje Nº 4
    ok(entregar(client, h, v4["id"], 120000, "2026-07-15"))
    ok(anotar(client, h, v4["id"], "Almuerzo antes de salir", 20000, "2026-07-15"))
    return {"a": a, "b": b, "v1": v1, "v2": v2, "v3": v3, "v4": v4}


# (miles) día: (caja, sin gastar, debe, por cobrar, posición) — todos, A y B
TABLA = {
    "todos": {
        "2026-07-07": (3000, 0, 0, 0, 3000),
        "2026-07-08": (2900, 100, 0, 0, 3000),
        "2026-07-10": (2800, 200, 0, 0, 3000),
        "2026-07-11": (2800, 20, 0, 0, 2820),
        "2026-07-12": (2650, 200, 30, 0, 2820),
        "2026-07-13": (2570, 80, 80, 0, 2570),
        "2026-07-14": (2540, 80, 60, 0, 2560),
        "2026-07-15": (2420, 180, 60, 0, 2540),
        "2026-07-16": (2500, 100, 60, 0, 2540),
        "2026-07-20": (2500, 100, 60, 1000, 3540),
    },
    "a": {
        "2026-07-07": (2000, 0, 0, 0, 2000),
        "2026-07-08": (1900, 100, 0, 0, 2000),
        "2026-07-10": (1800, 200, 0, 0, 2000),
        "2026-07-11": (1800, 20, 0, 0, 1820),
        "2026-07-12": (1850, 0, 30, 0, 1820),
        "2026-07-13": (1770, 80, 30, 0, 1820),
        "2026-07-14": (1740, 80, 0, 0, 1820),
        "2026-07-16": (1820, 0, 0, 0, 1820),
    },
    "b": {
        "2026-07-11": (1000, 0, 0, 0, 1000),
        "2026-07-12": (800, 200, 0, 0, 1000),
        "2026-07-13": (800, 0, 50, 0, 750),
        "2026-07-14": (800, 0, 60, 0, 740),
        "2026-07-15": (680, 100, 60, 0, 720),
        "2026-07-20": (680, 100, 60, 1000, 1720),
    },
}


def cifras(e: dict) -> tuple:
    return tuple(
        D(e[k]) / MIL
        for k in ("caja", "viaticos_en_poder", "total_deuda", "por_cobrar", "posicion_neta")
    )


def test_variantes_la_caja_dia_a_dia_con_y_sin_filtro_de_vehiculo(client, base_datos):
    h = auth_headers(client, "admin.a")
    datos = escenario_variantes(client, h)
    for quien, tabla in TABLA.items():
        filtro = "" if quien == "todos" else f"&vehiculo_id={datos[quien]['id']}"
        for dia, esperado in tabla.items():
            r = client.get(f"{API}/caja/estado?hasta={dia}{filtro}", headers=h)
            e = ok(r, 200)
            assert cifras(e) == esperado, (quien, dia)
            # La posición se cumple con lo que dice el mismo JSON
            assert D(e["posicion_neta"]) == (
                D(e["caja"]) + D(e["por_cobrar"]) + D(e["viaticos_en_poder"]) - D(e["total_deuda"])
            )
            # Y la caja del flujo que termina ese día es la del estado
            c = caja(client, h, f"desde=2026-07-01&hasta={dia}", filtro)
            assert D(c["caja_final"]) == D(e["caja"]) == D(c["serie"][-1]["saldo"]), (quien, dia)
            assert D(c["serie"][-1]["deuda"]) == D(e["total_deuda"]), (quien, dia)


def test_variantes_quien_debe_y_quien_tiene_la_plata_en_cada_corte(client, base_datos):
    h = auth_headers(client, "admin.a")
    datos = escenario_variantes(client, h)
    n1, n2, n3, n4 = (datos[k]["numero"] for k in ("v1", "v2", "v3", "v4"))

    def filas(dia):
        e = estado_al(client, h, dia)
        deudas = [(d["nombre"], d["viaje_numero"], D(d["gastos_pagados"]), D(d["pagado"]),
                   D(d["saldo"])) for d in filas_de_viaticos(e)]
        poder = [(v["conductor"], v["viaje_numero"], D(v["por_devolver"]))
                 for v in e["viaticos_por_viaje"]]
        return deudas, poder

    assert filas("2026-07-11") == ([], [("Yojan", n1, 20000)])
    # El 12/07 devolvió 50.000 cuando, con el peaje anotado tarde, solo tenía 20.000
    assert filas("2026-07-12") == ([("Yojan", n1, 30000, 0, 30000)], [("yojan", n2, 200000)])
    assert filas("2026-07-13") == (
        [("yojan", n2, 50000, 0, 50000), ("Yojan", n1, 30000, 0, 30000)],
        [("Pedro", n3, 80000)],
    )
    assert filas("2026-07-14") == (
        [("yojan", n2, 60000, 0, 60000), ("Yojan", n1, 30000, 30000, 0)],
        [("Pedro", n3, 80000)],
    )
    assert filas("2026-07-16") == (
        [("yojan", n2, 60000, 0, 60000), ("Yojan", n1, 30000, 30000, 0)],
        [("Pedro", n4, 100000)],
    )
    # Ningún pago suelto puede apuntar a la fila del viaje Nº 2 (Yojan no tiene otra deuda)
    r = movimiento(client, h, datos["b"]["id"], "pago", 10000, "2026-07-20",
                   contraparte="conductor", contraparte_nombre="Yojan")
    assert r.status_code == 422 and detalle(r) == (
        "La turbo no le debe nada a Yojan fuera de los viáticos. Lo que puso de su bolsillo "
        f"en los viáticos del viaje Nº {n2} ($60.000) se le paga con una entrega en "
        "«Viáticos del viaje»"
    )


def test_variantes_el_flujo_el_resumen_los_viajes_y_las_pantallas(client, base_datos):
    h = auth_headers(client, "admin.a")
    datos = escenario_variantes(client, h)
    c = caja(client, h, JULIO)
    assert D(c["caja_inicial"]) == 3000000
    assert (D(c["entradas"]["viaticos_devueltos"]), D(c["entradas"]["total"])) == (130000, 130000)
    assert (D(c["salidas"]["viaticos_entregados"]), D(c["salidas"]["total"])) == (630000, 630000)
    assert D(c["caja_final"]) == 2500000
    p = c["egresos_por_pagador"]
    assert (D(p["viaticos"]), D(p["caja"]), D(p["total"])) == (460000, 0, 460000)
    res = resumen(client, h)
    assert D(res["total_gastos"]) == 460000
    # Por vehículo: el flujo de A y el de B suman el de todos
    fa = caja(client, h, JULIO, f"&vehiculo_id={datos['a']['id']}")
    fb = caja(client, h, JULIO, f"&vehiculo_id={datos['b']['id']}")
    assert (D(fa["caja_final"]), D(fb["caja_final"])) == (1820000, 680000)
    assert (D(fa["salidas"]["viaticos_entregados"]), D(fb["salidas"]["viaticos_entregados"])) == (
        310000, 320000)
    assert (D(fa["egresos_por_pagador"]["viaticos"]), D(fb["egresos_por_pagador"]["viaticos"])) == (
        180000, 280000)

    esperado = {  # entregado, gastado, devuelto, saldo, por devolver, puesto, caja del viaje
        "v1": (230000, 180000, 50000, 0, 0, 0, -180000),
        "v2": (200000, 260000, 0, -60000, 0, 60000, -200000),
        "v3": (80000, 0, 80000, 0, 0, 0, 0),
        "v4": (120000, 20000, 0, 100000, 100000, 0, -120000),
    }
    listado = {v["id"]: v for v in ok(client.get(f"{API}/viajes?page_size=50", headers=h), 200)["items"]}
    for clave, cifras_ in esperado.items():
        vid = datos[clave]["id"]
        for fuente in (listado[vid], viaje_leido(client, h, vid)):
            assert tuple(D(fuente[k]) for k in (
                "viaticos_entregados", "viaticos_gastados", "viaticos_devueltos", "viaticos_saldo",
                "viaticos_por_devolver", "viaticos_puesto_de_mas", "caja_del_viaje",
            )) == cifras_, clave
        pantalla = viaticos(client, h, vid)
        assert tuple(D(pantalla[k]) for k in (
            "entregado", "gastado", "devuelto", "saldo", "por_devolver", "puesto_de_mas",
        )) == cifras_[:6], clave
    for rango in (JULIO, "desde=2026-06-01&hasta=2026-09-30", "desde=2026-01-01&hasta=2026-12-31"):
        la_regla_de_oro_con_viaticos(client, h, rango)


# ================================================= un modelo independiente
def modelo(eventos, hasta: date, vehiculo=None) -> dict:
    """La caja, lo sin gastar y la deuda de viáticos calculados aparte, sin el motor: por
    viaje, S = entregado − gastado − devuelto acumulado; sin gastar = max(0, S); deuda =
    max(0, −S); caja = base − entregado + devuelto."""
    caja_ = Decimal("0")
    por_viaje = defaultdict(lambda: Decimal("0"))
    for (fecha, veh, viaje, tipo, valor) in eventos:
        if fecha > hasta or (vehiculo and veh != vehiculo):
            continue
        if tipo == "base":
            caja_ += valor
        elif tipo == "entrega":
            caja_ -= valor
            por_viaje[viaje] += valor
        elif tipo == "devolucion":
            caja_ += valor
            por_viaje[viaje] -= valor
        elif tipo == "gasto":
            por_viaje[viaje] -= valor
    poder = sum((s for s in por_viaje.values() if s > 0), Decimal("0"))
    deuda = sum((-s for s in por_viaje.values() if s < 0), Decimal("0"))
    return {"caja": caja_, "poder": poder, "deuda": deuda}


def test_variantes_contra_un_modelo_independiente_cada_dia(client, base_datos):
    h = auth_headers(client, "admin.a")
    datos = escenario_variantes(client, h)
    a, b = datos["a"]["id"], datos["b"]["id"]
    E = [
        (date(2026, 6, 30), a, None, "base", D(2000000)),
        (date(2026, 6, 30), b, None, "base", D(1000000)),
        (date(2026, 7, 8), a, 1, "entrega", D(100000)), (date(2026, 7, 10), a, 1, "entrega", D(100000)),
        (date(2026, 7, 11), a, 1, "gasto", D(150000)), (date(2026, 7, 11), a, 1, "gasto", D(30000)),
        (date(2026, 7, 12), a, 1, "devolucion", D(50000)), (date(2026, 7, 14), a, 1, "entrega", D(30000)),
        (date(2026, 7, 12), b, 2, "entrega", D(200000)), (date(2026, 7, 13), b, 2, "gasto", D(250000)),
        (date(2026, 7, 14), b, 2, "gasto", D(10000)),
        (date(2026, 7, 13), a, 3, "entrega", D(80000)), (date(2026, 7, 16), a, 3, "devolucion", D(80000)),
        (date(2026, 7, 15), b, 4, "entrega", D(120000)), (date(2026, 7, 15), b, 4, "gasto", D(20000)),
    ]
    for vehiculo in (None, a, b):
        filtro = f"&vehiculo_id={vehiculo}" if vehiculo else ""
        for dia in dias(date(2026, 7, 7), date(2026, 7, 21)):
            e = ok(client.get(f"{API}/caja/estado?hasta={dia}{filtro}", headers=h), 200)
            m = modelo(E, dia, vehiculo)
            assert (D(e["caja"]), D(e["viaticos_en_poder"]), D(e["total_deuda"])) == (
                m["caja"], m["poder"], m["deuda"]), (vehiculo, dia)


# ====================================================== el JSON: nunca "0" ni "-0"
CAMPOS_NUEVOS_VIAJE = (
    "viaticos_entregados", "viaticos_gastados", "viaticos_devueltos", "viaticos_saldo",
    "viaticos_por_devolver", "viaticos_puesto_de_mas", "caja_del_viaje",
)


def _recorrer(nodo, camino=""):
    if isinstance(nodo, dict):
        for k, v in nodo.items():
            yield from _recorrer(v, f"{camino}.{k}")
    elif isinstance(nodo, list):
        for i, v in enumerate(nodo):
            yield from _recorrer(v, f"{camino}[{i}]")
    else:
        yield camino, nodo


def test_ningun_menos_cero_en_ninguna_respuesta_y_los_campos_nuevos_con_dos_decimales(
    client, base_datos
):
    h = auth_headers(client, "admin.a")
    datos = escenario_variantes(client, h)
    vacio = viaje_simple(client, h, aporte=False)["viaje"]  # sin nada: todo en "0.00"
    respuestas = [
        caja(client, h, JULIO),
        estado_al(client, h, "2026-07-14"),
        estado_al(client, h, "2026-07-07"),
        resumen(client, h),
        ok(client.get(f"{API}/viajes?page_size=50", headers=h), 200),
    ]
    for clave in ("v1", "v2", "v3", "v4"):
        respuestas += [viaje_leido(client, h, datos[clave]["id"]), viaticos(client, h, datos[clave]["id"])]
    respuestas += [viaje_leido(client, h, vacio["id"]), viaticos(client, h, vacio["id"])]
    for r in respuestas:
        for camino, valor in _recorrer(r):
            assert not (isinstance(valor, str) and valor.startswith("-") and _es_cero(valor)), camino
    for v in ok(client.get(f"{API}/viajes?page_size=50", headers=h), 200)["items"]:
        for campo in CAMPOS_NUEVOS_VIAJE:
            assert v[campo].endswith(".00") or "." in v[campo], (campo, v[campo])
    pantalla = viaticos(client, h, vacio["id"])
    for campo in ("entregado", "gastado", "devuelto", "saldo", "por_devolver", "puesto_de_mas",
                  "viaticos_como_gasto_normal"):
        assert pantalla[campo] == "0.00", campo
    leido = viaje_leido(client, h, vacio["id"])
    for campo in CAMPOS_NUEVOS_VIAJE:
        assert leido[campo] == "0.00", campo
    e = estado_al(client, h, "2026-07-14")
    for d in filas_de_viaticos(e):
        for campo in ("prestado", "gastos_pagados", "pagado", "saldo"):
            assert "." in d[campo] and not _es_cero_mal(d[campo]), (campo, d[campo])
    # Sin un solo viático al corte, los renglones nuevos de la caja dicen "0.00"
    c = caja(client, h, "desde=2026-07-01&hasta=2026-07-07")
    assert (c["entradas"]["viaticos_devueltos"], c["salidas"]["viaticos_entregados"],
            c["egresos_por_pagador"]["viaticos"], c["estado"]["viaticos_en_poder"]) == (
        "0.00", "0.00", "0.00", "0.00")


def _es_cero(valor: str) -> bool:
    try:
        return D(valor) == 0
    except Exception:  # noqa: BLE001 - no es plata
        return False


def _es_cero_mal(valor: str) -> bool:
    return valor in ("0", "-0") or (valor.startswith("-") and _es_cero(valor))


# ============================================ la serie desde cualquier día del mes
def test_variantes_la_serie_empezando_a_mitad_del_viaje_es_la_del_estado(client, base_datos):
    """Cortar el período a mitad de un viaje (con lo puesto de más ya en la deuda) no
    corre ninguna cifra: la caja inicial es la del día anterior y cada punto de la serie
    es la caja y la deuda de ese día."""
    h = auth_headers(client, "admin.a")
    datos = escenario_variantes(client, h)
    estados = {}
    for vehiculo in (None, datos["a"]["id"], datos["b"]["id"]):
        filtro = f"&vehiculo_id={vehiculo}" if vehiculo else ""
        for dia in dias(date(2026, 7, 6), date(2026, 7, 21)):
            estados[(vehiculo, dia)] = ok(
                client.get(f"{API}/caja/estado?hasta={dia}{filtro}", headers=h), 200)
        for desde in dias(date(2026, 7, 7), date(2026, 7, 21)):
            c = caja(client, h, f"desde={desde}&hasta=2026-07-21", filtro)
            previo = estados[(vehiculo, desde - timedelta(days=1))]
            assert D(c["caja_inicial"]) == D(previo["caja"]), (vehiculo, desde)
            for punto in c["serie"]:
                e = estados[(vehiculo, date.fromisoformat(punto["periodo"]))]
                assert (D(punto["saldo"]), D(punto["deuda"])) == (
                    D(e["caja"]), D(e["total_deuda"])), (vehiculo, desde, punto["periodo"])


# ===================================== operaciones al azar contra el modelo
def _lo_anotado(client, h, viajes) -> list:
    """Los eventos vivos de cada viaje, leídos de la pantalla de viáticos."""
    eventos = []
    for vid, veh in viajes:
        p = viaticos(client, h, vid)
        for m in p["movimientos"]:
            eventos.append((date.fromisoformat(m["fecha"]), veh, vid, m["tipo"], D(m["valor"])))
        for g in p["gastos"]:
            eventos.append((date.fromisoformat(g["fecha"]), veh, vid, "gasto", D(g["valor"])))
    return eventos


def _saldo(eventos, vid, dia) -> Decimal:
    s = Decimal("0")
    for fecha, _veh, viaje, tipo, valor in eventos:
        if viaje == vid and fecha <= dia:
            s += valor if tipo == "entrega" else -valor
    return s


def _e3_rechaza(antes, despues, vid, dias_devolucion) -> bool:
    return any(
        _saldo(despues, vid, t) < min(_saldo(antes, vid, t), Decimal("0"))
        for t in dias_devolucion
    )


@pytest.mark.parametrize("semilla", [7, 21, 1984])
def test_operaciones_al_azar_la_caja_es_verdad_cada_dia(client, base_datos, semilla):
    import random

    azar = random.Random(semilla)
    h = auth_headers(client, "admin.a")
    a = crear_vehiculo(client, h, placa="ABC123")
    b = crear_vehiculo(client, h, placa="BCD234")
    base = [(date(2026, 6, 30), a["id"], None, "base", D(2000000)),
            (date(2026, 6, 30), b["id"], None, "base", D(1000000))]
    assert movimiento(client, h, a["id"], "aporte", 2000000, "2026-06-30").status_code == 201
    assert movimiento(client, h, b["id"], "aporte", 1000000, "2026-06-30").status_code == 201
    viajes = [
        (crear_viaje(client, h, a["id"], conductor_nombre="Yojan", fecha_salida="2026-07-08")["id"], a["id"]),
        (crear_viaje(client, h, b["id"], conductor_nombre="Yojan", fecha_salida="2026-07-10")["id"], b["id"]),
        (crear_viaje(client, h, a["id"], conductor_nombre="Pedro", fecha_salida="2026-07-12")["id"], a["id"]),
    ]

    def un_dia():
        return f"2026-07-{azar.randint(5, 18):02d}"

    for _ in range(45):
        vid, veh = azar.choice(viajes)
        antes = _lo_anotado(client, h, viajes)
        pantalla = viaticos(client, h, vid)
        op = azar.choice(["entrega", "entrega", "gasto", "gasto", "devolucion", "devolucion",
                          "corregir", "borrar_gasto", "borrar_mov", "finalizar", "anular",
                          "conductor"])
        valor = azar.randint(1, 15) * 10000
        if pantalla["estado"] == "anulado":
            # De solo lectura: cualquier escritura se rechaza y la plata no se mueve
            r = entregar(client, h, vid, valor, un_dia())
            assert r.status_code == 422 and detalle(r) == MENSAJE_VIATICOS_VIAJE_ANULADO
            continue
        if op == "anular":
            gastado, saldo = D(pantalla["gastado"]), D(pantalla["saldo"])
            r = client.post(f"{API}/viajes/{vid}/anular", headers=h)
            assert r.status_code == (422 if gastado > 0 or saldo != 0 else 200), r.text
        elif op == "conductor" and pantalla["estado"] == "en_curso":
            nuevo = azar.choice(["Yojan", "Pedro", " yojan  ", "Luis"])
            ok(client.put(f"{API}/viajes/{vid}", json={"conductor_nombre": nuevo}, headers=h), 200)
        elif op == "entrega":
            ok(entregar(client, h, vid, valor, un_dia()))
        elif op == "gasto":
            ok(anotar(client, h, vid, "Algo", valor, un_dia()))
        elif op == "devolucion":
            dia = un_dia()
            f = date.fromisoformat(dia)
            despues = [*antes, (f, veh, vid, "devolucion", D(valor))]
            dias_dev = {e[0] for e in antes if e[2] == vid and e[3] == "devolucion" and e[0] >= f} | {f}
            r = devolver(client, h, vid, valor, dia)
            esperado = 422 if _e3_rechaza(antes, despues, vid, dias_dev) else 201
            assert r.status_code == esperado, (dia, valor, r.text)
        elif op == "corregir" and pantalla["gastos"]:
            g = azar.choice(pantalla["gastos"])
            ok(corregir(client, h, vid, g["id"], valor=str(valor), fecha=un_dia()), 200)
        elif op == "borrar_gasto" and pantalla["gastos"]:
            ok(borrar_gasto(client, h, vid, azar.choice(pantalla["gastos"])["id"]), 204)
        elif op == "borrar_mov" and pantalla["movimientos"]:
            m = azar.choice(pantalla["movimientos"])
            r = borrar_movimiento(client, h, vid, m["id"])
            if m["tipo"] == "entrega":
                f = date.fromisoformat(m["fecha"])
                despues = list(antes)
                despues.remove((f, veh, vid, "entrega", D(m["valor"])))
                dias_dev = {e[0] for e in antes if e[2] == vid and e[3] == "devolucion" and e[0] >= f}
                esperado = 422 if _e3_rechaza(antes, despues, vid, dias_dev) else 204
            else:
                esperado = 204
            assert r.status_code == esperado, (m, r.text)
        elif op == "finalizar":
            if pantalla["estado"] == "en_curso":
                finalizar(client, h, vid, "2026-07-18")
            else:
                ok(client.post(f"{API}/viajes/{vid}/reabrir", headers=h), 200)

    eventos = base + _lo_anotado(client, h, viajes)
    # Invariante: en cada día con devoluciones lo devuelto no pasa lo entregado
    for vid, _veh in viajes:
        for t in {e[0] for e in eventos if e[2] == vid and e[3] == "devolucion"}:
            entregado = sum((e[4] for e in eventos if e[2] == vid and e[3] == "entrega" and e[0] <= t), Decimal("0"))
            devuelto = sum((e[4] for e in eventos if e[2] == vid and e[3] == "devolucion" and e[0] <= t), Decimal("0"))
            assert devuelto <= entregado, (vid, t)
    for vehiculo in (None, a["id"], b["id"]):
        filtro = f"&vehiculo_id={vehiculo}" if vehiculo else ""
        for dia in dias(date(2026, 7, 4), date(2026, 7, 19)):
            e = ok(client.get(f"{API}/caja/estado?hasta={dia}{filtro}", headers=h), 200)
            m = modelo(eventos, dia, vehiculo)
            assert (D(e["caja"]), D(e["viaticos_en_poder"]), D(e["total_deuda"])) == (
                m["caja"], m["poder"], m["deuda"]), (vehiculo, dia)
            assert D(e["posicion_neta"]) == (
                D(e["caja"]) + D(e["por_cobrar"]) + D(e["viaticos_en_poder"]) - D(e["total_deuda"]))
            for d in filas_de_viaticos(e):
                assert D(d["saldo"]) >= 0 and D(d["gastos_pagados"]) - D(d["pagado"]) == D(d["saldo"])
    for rango in (JULIO, "desde=2026-06-01&hasta=2026-09-30"):
        la_regla_de_oro_con_viaticos(client, h, rango)


def test_variantes_la_regla_de_oro_en_cada_corte_a_mitad_de_los_viajes(client, base_datos):
    h = auth_headers(client, "admin.a")
    escenario_variantes(client, h)
    for hasta in dias(date(2026, 7, 7), date(2026, 7, 21)):
        for desde in {"2026-07-01", min("2026-07-12", str(hasta)), str(hasta)}:
            la_regla_de_oro_con_viaticos(client, h, f"desde={desde}&hasta={hasta}")
