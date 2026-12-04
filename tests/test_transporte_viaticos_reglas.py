"""LAS REGLAS Y LA API DE LOS VIÁTICOS: revisión adversarial.

Cada prueba de aquí demostró un defecto (o cierra una guarda que nadie había probado). La
regla de la casa: NINGÚN MENSAJE AFIRMA ALGO FALSO y un botón previsible de la pantalla no
puede ser uno que el servidor siempre rechaza.

  · «La turbo no le debe nada a Yojan» era FALSO cuando Yojan puso de su bolsillo en los
    viáticos de un viaje (la turbo sí le debe: en la fila del viaje). Igual «supera lo que
    la turbo le debe a Yojan ($30.000)» cuando en total le debe $80.000.
  · Eliminar un viaje ANULADO con viáticos mandaba a «Elimínelos primero en «Viáticos del
    viaje»», donde todo da 422 porque el viaje está anulado: un camino siempre cerrado.
  · Anular con gastos de viáticos pedía «registre la devolución de la plata» aunque no se
    le hubiera entregado nada (o ya lo hubiera devuelto todo).
  · La regla de las entregas es POR DÍA (E3): con los totales la pantalla no puede saber
    qué entrega se puede borrar. El GET sirve `motivo_para_no_eliminar` (el mismo texto del
    DELETE) para no ofrecer un botón que siempre falla.
"""
from datetime import date

from app.modules.transporte import viaticos_service
from app.modules.transporte.viaticos_service import (
    MENSAJE_FALTA_EN_QUE,
    MENSAJE_GASTO_VIATICO_FUTURO,
    MENSAJE_VIATICOS_VIAJE_ANULADO,
)
from tests.conftest import auth_headers
from tests.test_transporte import API, crear_viaje
from tests.test_transporte_caja import gasto_de_viaje, movimiento
from tests.test_transporte_viaticos import (
    D,
    anotar,
    borrar_gasto,
    borrar_movimiento,
    corregir,
    detalle,
    devolver,
    entregar,
    escenario_a,
    escenario_b,
    estado_al,
    finalizar,
    ok,
    viaje_simple,
    viaticos,
)


def _pagar_a(client, h, vehiculo_id, valor, nombre="Yojan"):
    return movimiento(client, h, vehiculo_id, "pago", valor, "2026-07-14",
                      contraparte="conductor", contraparte_nombre=nombre)


# ============================================== el pago suelto no puede mentir
def test_un_pago_suelto_no_dice_que_no_se_le_debe_nada_si_puso_en_los_viaticos(client, base_datos):
    """Ejemplo B: Yojan puso $50.000 de su bolsillo en los viáticos del viaje Nº 1. La turbo
    SÍ le debe: decir «La turbo no le debe nada a Yojan» es falso. El mensaje dice lo que
    hay y cómo se paga (una entrega)."""
    h = auth_headers(client, "admin.a")
    datos = escenario_b(client, h, pagarle=False)
    veh, numero = datos["vehiculo"]["id"], datos["viaje"]["numero"]
    r = _pagar_a(client, h, veh, 50000)
    assert r.status_code == 422
    assert detalle(r) == (
        "La turbo no le debe nada a Yojan fuera de los viáticos. Lo que puso de su bolsillo "
        f"en los viáticos del viaje Nº {numero} ($50.000) se le paga con una entrega en "
        "«Viáticos del viaje»"
    )
    # El nombre se agrupa como siempre (mayúsculas y espacios no cuentan)
    r = _pagar_a(client, h, veh, 50000, nombre="  yojan ")
    assert r.status_code == 422 and "viaje Nº" in detalle(r)
    # Otro chofer sin nada: el mensaje de siempre
    r = _pagar_a(client, h, veh, 50000, nombre="Pedro")
    assert r.status_code == 422 and detalle(r) == "La turbo no le debe nada a Pedro"
    # Pagado con la entrega, ya no se menciona
    ok(entregar(client, h, datos["viaje"]["id"], 50000, "2026-07-14"))
    r = _pagar_a(client, h, veh, 50000)
    assert r.status_code == 422 and detalle(r) == "La turbo no le debe nada a Yojan"


def test_un_pago_de_mas_no_dice_que_se_le_debe_menos_de_lo_que_se_le_debe(client, base_datos):
    """B1: la turbo le debe a Yojan $30.000 por un peaje y $50.000 por los viáticos del
    viaje Nº 1 ($80.000 en total). «supera lo que la turbo le debe a Yojan ($30.000)» es
    falso: se dice «fuera de los viáticos» y dónde está lo demás."""
    h = auth_headers(client, "admin.a")
    datos = escenario_b(client, h, pagarle=False)
    veh, numero = datos["vehiculo"]["id"], datos["viaje"]["numero"]
    otro = crear_viaje(client, h, veh, conductor_nombre="Yojan", fecha_salida="2026-07-05")
    gasto_de_viaje(client, h, otro["id"], "peajes", 30000, "2026-07-05", pagado_por="conductor")
    r = _pagar_a(client, h, veh, 50000)
    assert r.status_code == 422
    assert detalle(r) == (
        "El pago ($50.000) supera lo que la turbo le debe a Yojan fuera de los viáticos "
        f"($30.000). Lo que puso de su bolsillo en los viáticos del viaje Nº {numero} "
        "($50.000) se le paga con una entrega en «Viáticos del viaje»"
    )
    assert _pagar_a(client, h, veh, 30000).status_code == 201


def test_con_dos_viajes_el_mensaje_nombra_los_dos_y_suma(client, base_datos):
    h = auth_headers(client, "admin.a")
    datos = viaje_simple(client, h)
    veh, uno = datos["vehiculo"]["id"], datos["viaje"]
    dos = crear_viaje(client, h, veh, conductor_nombre="Yojan", fecha_salida="2026-07-12")
    ok(anotar(client, h, uno["id"], "Almuerzo", 20000, "2026-07-10"))
    ok(anotar(client, h, dos["id"], "Hotel", 70000, "2026-07-12"))
    r = _pagar_a(client, h, veh, 10000)
    assert detalle(r) == (
        "La turbo no le debe nada a Yojan fuera de los viáticos. Lo que puso de su bolsillo "
        f"en los viáticos de los viajes Nº {uno['numero']} y Nº {dos['numero']} ($90.000) se "
        "le paga con una entrega en «Viáticos del viaje»"
    )


# ===================================================== eliminar un viaje anulado
def test_eliminar_un_viaje_anulado_con_viaticos_no_manda_a_un_camino_cerrado(client, base_datos):
    """Anulado con entrega y devolución de $300.000: el viaje no se puede borrar (la caja
    dejaría de mostrar esa plata), y sus viáticos ya no se tocan. El mensaje no puede
    decirle que los elimine en «Viáticos del viaje»: allá todo da 422."""
    h = auth_headers(client, "admin.a")
    vid = viaje_simple(client, h)["viaje"]["id"]
    entrega = ok(entregar(client, h, vid, 300000, "2026-07-09"))
    ok(devolver(client, h, vid, 300000, "2026-07-10"))
    ok(client.post(f"{API}/viajes/{vid}/anular", headers=h), 200)
    esperado = (
        "Este viaje está anulado, pero a Yojan se le entregaron $300.000 de viáticos y los "
        "devolvió: esa plata sí pasó por la caja en sus fechas. Por eso el viaje no se puede "
        "eliminar: la caja dejaría de mostrarla"
    )
    for ruta in (f"{API}/viajes/{vid}", f"{API}/viajes/{vid}?con_abonos=true"):
        r = client.delete(ruta, headers=h)
        assert r.status_code == 422 and detalle(r) == esperado
    # Y es verdad que en «Viáticos del viaje» no se puede
    r = borrar_movimiento(client, h, vid, entrega["id"])
    assert r.status_code == 422 and detalle(r) == MENSAJE_VIATICOS_VIAJE_ANULADO
    assert D(estado_al(client, h, "2026-07-09")["caja"]) == 1700000


# ================================================================= anular (E4)
def test_anular_con_gastos_sin_plata_entregada_no_pide_una_devolucion(client, base_datos):
    """Gasto de $20.000 sin ninguna entrega (Yojan puso de su bolsillo): no hay plata que
    devolver. Ni cuando ya devolvió todo lo entregado y el gasto se anotó tarde."""
    h = auth_headers(client, "admin.a")
    vid = viaje_simple(client, h)["viaje"]["id"]
    gasto = ok(anotar(client, h, vid, "Almuerzo", 20000, "2026-07-10"))
    r = client.post(f"{API}/viajes/{vid}/anular", headers=h)
    assert r.status_code == 422
    assert detalle(r) == (
        "No se puede anular: este viaje tiene $20.000 en gastos de viáticos. Si el viaje se "
        "hizo, aunque sea en parte, finalícelo en vez de anularlo. Si no se hizo, elimine "
        "esos gastos en «Viáticos del viaje»"
    )
    # Se hace lo que dice y se anula
    ok(borrar_gasto(client, h, vid, gasto["id"]), 204)
    ok(client.post(f"{API}/viajes/{vid}/anular", headers=h), 200)

    vid = viaje_simple(client, h)["viaje"]["id"]
    ok(entregar(client, h, vid, 100000, "2026-07-09"))
    ok(devolver(client, h, vid, 100000, "2026-07-10"))
    gasto = ok(anotar(client, h, vid, "Peaje", 30000, "2026-07-09"))  # tarde
    r = client.post(f"{API}/viajes/{vid}/anular", headers=h)
    assert detalle(r).endswith("elimine esos gastos en «Viáticos del viaje»")
    ok(borrar_gasto(client, h, vid, gasto["id"]), 204)
    ok(client.post(f"{API}/viajes/{vid}/anular", headers=h), 200)


def test_anular_con_gastos_y_plata_en_la_mano_si_pide_la_devolucion(client, base_datos):
    h = auth_headers(client, "admin.a")
    vid = viaje_simple(client, h)["viaje"]["id"]
    ok(entregar(client, h, vid, 100000, "2026-07-09"))
    gasto = ok(anotar(client, h, vid, "Almuerzo", 20000, "2026-07-10"))
    r = client.post(f"{API}/viajes/{vid}/anular", headers=h)
    assert detalle(r).endswith(
        "elimine esos gastos en «Viáticos del viaje» y registre la devolución de la plata"
    )
    ok(borrar_gasto(client, h, vid, gasto["id"]), 204)
    ok(devolver(client, h, vid, 100000, "2026-07-10"))
    ok(client.post(f"{API}/viajes/{vid}/anular", headers=h), 200)


# ================================== la pantalla sabe qué entrega se puede borrar
def test_el_get_dice_que_entrega_no_se_puede_borrar_con_el_mismo_texto(client, base_datos):
    """Entregas de $100.000 (09/07) y $200.000 (12/07), devolución de $100.000 el 10/07.
    Con los totales (300.000 − 100.000 ≥ 100.000) la pantalla creería que la primera se
    puede borrar, y el servidor siempre la rechaza: el GET lo dice, con el mismo texto."""
    h = auth_headers(client, "admin.a")
    vid = viaje_simple(client, h)["viaje"]["id"]
    primera = ok(entregar(client, h, vid, 100000, "2026-07-09"))
    segunda = ok(entregar(client, h, vid, 200000, "2026-07-12"))
    devolucion = ok(devolver(client, h, vid, 100000, "2026-07-10"))
    assert primera["motivo_para_no_eliminar"] is None  # el POST no lo calcula
    motivos = {m["id"]: m["motivo_para_no_eliminar"] for m in viaticos(client, h, vid)["movimientos"]}
    r = borrar_movimiento(client, h, vid, primera["id"])
    assert r.status_code == 422 and motivos[primera["id"]] == detalle(r)
    assert motivos[segunda["id"]] is None and motivos[devolucion["id"]] is None
    # Con el viaje FINALIZADO la devolución se sigue pudiendo borrar (E2), y entonces la
    # primera entrega también
    finalizar(client, h, vid)
    ok(borrar_movimiento(client, h, vid, devolucion["id"]), 204)
    pantalla = viaticos(client, h, vid)
    assert all(m["motivo_para_no_eliminar"] is None for m in pantalla["movimientos"])
    ok(borrar_movimiento(client, h, vid, primera["id"]), 204)


def test_el_get_de_un_viaje_anulado_dice_que_nada_se_borra(client, base_datos):
    h = auth_headers(client, "admin.a")
    vid = viaje_simple(client, h)["viaje"]["id"]
    ok(entregar(client, h, vid, 50000, "2026-07-09"))
    ok(devolver(client, h, vid, 50000, "2026-07-09"))
    ok(client.post(f"{API}/viajes/{vid}/anular", headers=h), 200)
    motivos = {m["motivo_para_no_eliminar"] for m in viaticos(client, h, vid)["movimientos"]}
    assert motivos == {MENSAJE_VIATICOS_VIAJE_ANULADO}


def test_un_gasto_tarde_antes_de_la_devolucion_traba_las_entregas_previas(client, base_datos):
    """E3 con S negativo: devolvió todo el 13/07 y aparece un recibo del 12/07 por $30.000.
    Ninguna entrega anterior al 13/07 se puede borrar (empeoraría lo que ya se devolvió de
    más); el GET lo dice y el DELETE lo cumple. Una entrega posterior sí se borra."""
    h = auth_headers(client, "admin.a")
    datos = escenario_a(client, h)
    vid = datos["viaje"]["id"]
    ok(anotar(client, h, vid, "Peaje sin recibo", 30000, "2026-07-12"))
    tarde = ok(entregar(client, h, vid, 30000, "2026-07-14", "Se le pagó lo que puso"))
    motivos = {m["id"]: m["motivo_para_no_eliminar"] for m in viaticos(client, h, vid)["movimientos"]}
    assert motivos[datos["entrega"]["id"]] == (
        "No se puede eliminar esta entrega: sin ella, la devolución del 13/07/2026 sería mayor "
        "que lo que Yojan tenía sin gastar. Elimine primero esa devolución"
    )
    assert motivos[tarde["id"]] is None
    r = borrar_movimiento(client, h, vid, datos["entrega"]["id"])
    assert r.status_code == 422 and detalle(r) == motivos[datos["entrega"]["id"]]
    ok(borrar_movimiento(client, h, vid, tarde["id"]), 204)


# ============================================== guardas de entrada (no se rompen)
def test_valores_y_conceptos_raros(client, base_datos, monkeypatch):
    h = auth_headers(client, "admin.a")
    vid = viaje_simple(client, h)["viaje"]["id"]
    ruta = f"{API}/viajes/{vid}/viaticos"
    for valor in ("0.004", "0", "-1", "1000000000000", "abc"):  # 0.004 se redondea a 0.00
        r = client.post(f"{ruta}/entregas", json={"fecha": "2026-07-09", "valor": valor}, headers=h)
        assert r.status_code == 422, valor
    assert client.post(f"{ruta}/entregas", json={"fecha": "2026-07-09", "valor": "999999999999.99"},
                       headers=h).status_code == 201
    m = ok(client.post(f"{ruta}/entregas", json={"fecha": "2026-07-09", "valor": "100.005"}, headers=h))
    assert m["valor"] == "100.01"
    for concepto in (None, "", "    ", "\t \n"):
        payload = {"fecha": "2026-07-10", "valor": "1000"}
        if concepto is not None:
            payload["concepto"] = concepto
        r = client.post(f"{ruta}/gastos", json=payload, headers=h)
        assert r.status_code == 422 and detalle(r) == MENSAJE_FALTA_EN_QUE, repr(concepto)
    gasto = ok(anotar(client, h, vid, "  Almuerzo   con   el  ayudante ", 1000, "2026-07-10"))
    assert gasto["concepto"] == "Almuerzo con el ayudante"
    r = client.post(f"{ruta}/gastos", json={"fecha": "2026-07-10", "valor": "1", "concepto": "x" * 201},
                    headers=h)
    assert r.status_code == 422
    for campos in ({"concepto": "  "}, {"concepto": None}):
        r = corregir(client, h, vid, gasto["id"], **campos)
        assert r.status_code == 422 and detalle(r) == MENSAJE_FALTA_EN_QUE
    assert corregir(client, h, vid, gasto["id"], valor="1000.001").json()["valor"] == "1000.00"
    monkeypatch.setattr(viaticos_service, "hoy_colombia", lambda: date(2026, 7, 10))
    r = corregir(client, h, vid, gasto["id"], fecha="2026-07-11", valor="5")
    assert r.status_code == 422 and detalle(r) == MENSAJE_GASTO_VIATICO_FUTURO
    assert viaticos(client, h, vid)["gastado"] == "1000.00"  # nada a medias
