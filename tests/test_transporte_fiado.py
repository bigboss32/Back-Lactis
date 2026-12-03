"""LO FIADO: gastos que nadie ha pagado todavía y quedan como deuda.

Lo que pidió el dueño: "también hay gastos que no se pagan y quedan como deuda". El
combustible que se fía en la bomba, el arreglo que el taller deja para después: el gasto
EXISTE (cuenta en la utilidad del viaje y del mes), pero no salió plata de ninguna parte.
La turbo queda debiéndole a ese proveedor, por su nombre, hasta que le pague.

Se mide, con cifras escritas a mano (el dueño las verifica con calculadora), que:

  · un egreso con pagador 'proveedor' exige el nombre de a quién se le debe (y NO se
    rellena con el conductor del viaje);
  · NO sale de la caja, sube la deuda con ese proveedor (agrupando mayúsculas, espacios y
    tildes) y cuenta en la utilidad igual que cualquier otro gasto;
  · se le paga con un movimiento 'pago' (sale de la caja), nunca más de lo que se le debe,
    y a un proveedor no se le presta, ni se le aporta, ni se le retira;
  · borrar, achicar o anular algo fiado que ya se pagó en parte no deja la deuda en negativo;
  · todo desglose suma EXACTO la cifra grande, y lo de antes no cambia ni un peso.

EL ESCENARIO (julio de 2026, una turbo, un chofer "Yojan"):

    viaje 10/07  conductor Yojan, pago $200.000
        flete de contado (Don Pedro)  100 kg × $1.200   $120.000  → cobrado 10/07
        combustible   $150.000,00   FIADO en "Bomba Texaco"
        peajes         $30.000,00   paga la caja
        lavada         $12.345,67   FIADO en "  bomba   TEXACO " (la misma bomba)
    mantenimiento 11/07   $80.000   FIADO en "Taller Don José"
    SOAT expedido 05/07  $100.000   FIADO en "Seguros La Previsora"
    préstamo de la quesera   09/07  $500.000
    pago a la Bomba Texaco   20/07  $100.000  (escrito "BOMBA texaco")
    pago al Taller Don José  21/07   $80.000  (todo lo que se le debía)

LAS CIFRAS QUE SALEN:

    entradas   120.000 de cobros + 500.000 de préstamo                       = 620.000,00
    salidas    30.000 peajes + 200.000 conductor + 180.000 de pagos          = 410.000,00
    caja       620.000 − 410.000                                             = 210.000,00
    deuda      quesera 500.000                                               = 500.000,00
               Bomba Texaco 150.000 + 12.345,67 − 100.000                    =  62.345,67
               Taller Don José 80.000 − 80.000                               =       0,00
               Seguros La Previsora 100.000                                  = 100.000,00
               total                                                         = 662.345,67
    posición   210.000 + 0 por cobrar − 662.345,67                           = −452.345,67
    egresos    caja 230.000 + chofer 0 + quesera 0 + fiado 342.345,67        = 572.345,67
    viaje      200.000 conductor + 30.000 caja + 0 + 0 + 162.345,67 fiado    = 392.345,67
               caja del viaje: 120.000 cobrados − 30.000 − 200.000           = −110.000,00
"""
from decimal import Decimal

from app.modules.transporte.caja_repository import HECHO_EGRESO, Hecho, _contraparte_del_egreso
from app.modules.transporte.caja_service import efecto_en_caja, efecto_en_deuda
from tests.conftest import auth_headers
from tests.test_transporte import (
    API,
    crear_servicio,
    crear_vehiculo,
    crear_viaje,
    detalle_error,
)
from tests.test_transporte_caja import caja, escenario, gasto_de_viaje, movimiento

RANGO = "desde=2026-07-01&hasta=2026-07-31"
FALTA_PROVEEDOR = "escriba a quién se le quedó debiendo"
SOLO_PAGO = "a un proveedor solo se le paga lo que se le quedó debiendo"


def D(valor) -> Decimal:
    """La plata del JSON como Decimal: con centavos, una suma de floats puede no dar exacto."""
    return Decimal(str(valor))


def fiado(nombre: str) -> dict:
    return {"pagado_por": "proveedor", "pagado_por_nombre": nombre}


def gasto_general(client, headers, vehiculo_id, valor, fecha="2026-07-10", **campos):
    return client.post(
        f"{API}/gastos",
        json={"vehiculo_id": vehiculo_id, "fecha": fecha, "categoria": "combustible",
              "valor": str(valor), **campos},
        headers=headers,
    )


def mantenimiento(client, headers, vehiculo_id, valor, **campos):
    return client.post(
        f"{API}/mantenimientos",
        json={"vehiculo_id": vehiculo_id, "fecha": "2026-07-11", "descripcion": "Frenos",
              "valor": str(valor), **campos},
        headers=headers,
    )


def documento(client, headers, vehiculo_id, valor, **campos):
    payload = {"vehiculo_id": vehiculo_id, "tipo": "soat", "fecha_expedicion": "2026-07-05",
               "fecha_vencimiento": "2027-07-05", "valor": str(valor), **campos}
    return client.post(f"{API}/documentos", json=payload, headers=headers)


def pagar_al_proveedor(client, headers, vehiculo_id, valor, nombre, fecha="2026-07-20"):
    return movimiento(client, headers, vehiculo_id, "pago", valor, fecha,
                      contraparte="proveedor", contraparte_nombre=nombre)


def deudas(client, headers) -> dict:
    """{(contraparte, nombre): saldo} de todo lo registrado."""
    r = client.get(f"{API}/caja/estado", headers=headers)
    assert r.status_code == 200, r.text
    return {(d["contraparte"], d["nombre"]): D(d["saldo"]) for d in r.json()["deudas"]}


def estado(client, headers) -> dict:
    r = client.get(f"{API}/caja/estado", headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


def escenario_fiado(client, headers) -> dict:
    """El escenario del encabezado, armado por la API como lo haría el dueño."""
    vehiculo = crear_vehiculo(client, headers)
    viaje = crear_viaje(
        client, headers, vehiculo["id"], conductor_nombre="Yojan", pago_conductor="200000"
    )
    crear_servicio(client, headers, viaje["id"], cliente_nombre="Don Pedro", kilos="100",
                   pagado_de_contado=True)
    combustible = gasto_de_viaje(client, headers, viaje["id"], "combustible", "150000.00",
                                 **fiado("Bomba Texaco"))
    gasto_de_viaje(client, headers, viaje["id"], "peajes", "30000.00")
    lavada = gasto_de_viaje(client, headers, viaje["id"], "lavada", "12345.67",
                            **fiado("  bomba   TEXACO "))
    r = mantenimiento(client, headers, vehiculo["id"], "80000", **fiado("Taller Don José"))
    assert r.status_code == 201, r.text
    taller = r.json()
    r = documento(client, headers, vehiculo["id"], "100000", **fiado("Seguros La Previsora"))
    assert r.status_code == 201, r.text
    soat = r.json()

    assert movimiento(client, headers, vehiculo["id"], "prestamo", 500000, "2026-07-09").status_code == 201
    r = pagar_al_proveedor(client, headers, vehiculo["id"], 100000, "BOMBA texaco", "2026-07-20")
    assert r.status_code == 201, r.text
    pago_bomba = r.json()
    r = pagar_al_proveedor(client, headers, vehiculo["id"], 80000, "taller don josé", "2026-07-21")
    assert r.status_code == 201, r.text
    return {"vehiculo": vehiculo, "viaje": viaje, "combustible": combustible, "lavada": lavada,
            "taller": taller, "soat": soat, "pago_bomba": pago_bomba}


# ================================================================== las cifras
def test_el_escenario_fiado_da_las_cifras_del_encabezado(client, base_datos):
    headers = auth_headers(client, "admin.a")
    escenario_fiado(client, headers)
    c = caja(client, headers)

    assert D(c["entradas"]["cobros_fletes"]) == D("120000")
    assert D(c["entradas"]["prestamos"]) == D("500000")
    assert D(c["entradas"]["total"]) == D("620000")
    s = c["salidas"]
    # Lo fiado NO salió de la caja: ni el combustible, ni la lavada, ni el taller, ni el SOAT
    assert D(s["gastos"]) == D("30000")
    assert D(s["pago_conductores"]) == D("200000")
    assert D(s["mantenimientos"]) == D("0")
    assert D(s["documentos"]) == D("0")
    # Lo que sí salió: lo que se les pagó a la bomba y al taller
    assert D(s["pagos_deudas"]) == D("180000")
    assert D(s["total"]) == D("410000")
    assert D(c["caja_final"]) == D("210000")

    e = c["estado"]
    assert D(e["caja"]) == D("210000")
    assert D(e["por_cobrar"]) == D("0")
    assert D(e["total_deuda"]) == D("662345.67")
    assert D(e["posicion_neta"]) == D("-452345.67")

    por_nombre = {(d["contraparte"], d["nombre"]): d for d in e["deudas"]}
    assert set(por_nombre) == {
        ("quesera", None), ("proveedor", "Bomba Texaco"), ("proveedor", "Taller Don José"),
        ("proveedor", "Seguros La Previsora"),
    }
    bomba = por_nombre[("proveedor", "Bomba Texaco")]  # como la escribieron la primera vez
    assert D(bomba["prestado"]) == D("0")
    assert D(bomba["gastos_pagados"]) == D("162345.67")  # 150.000 + 12.345,67 fiados
    assert D(bomba["pagado"]) == D("100000")
    assert D(bomba["saldo"]) == D("62345.67")
    taller = por_nombre[("proveedor", "Taller Don José")]
    assert (D(taller["gastos_pagados"]), D(taller["pagado"]), D(taller["saldo"])) == (
        D("80000"), D("80000"), D("0"),
    )
    assert D(por_nombre[("proveedor", "Seguros La Previsora")]["saldo"]) == D("100000")
    assert D(por_nombre[("quesera", None)]["saldo"]) == D("500000")

    p = c["egresos_por_pagador"]
    assert D(p["caja"]) == D("230000")
    assert D(p["conductor"]) == D("0") and D(p["quesera"]) == D("0")
    assert D(p["proveedor"]) == D("342345.67")
    assert D(p["total"]) == D("572345.67")


def test_la_regla_de_oro_con_lo_fiado(client, base_datos):
    """Cada desglose suma EXACTO (al centavo) la cifra grande."""
    headers = auth_headers(client, "admin.a")
    escenario_fiado(client, headers)
    c = caja(client, headers)
    e = c["estado"]

    p = c["egresos_por_pagador"]
    assert D(p["total"]) == D(p["caja"]) + D(p["conductor"]) + D(p["quesera"]) + D(p["proveedor"])
    for d in e["deudas"]:
        assert D(d["saldo"]) == D(d["prestado"]) + D(d["gastos_pagados"]) - D(d["pagado"])
    assert D(e["total_deuda"]) == sum((D(d["saldo"]) for d in e["deudas"]), Decimal("0"))
    assert D(e["posicion_neta"]) == D(e["caja"]) + D(e["por_cobrar"]) - D(e["total_deuda"])
    assert D(c["caja_final"]) == (
        D(c["caja_inicial"]) + D(c["entradas"]["total"]) - D(c["salidas"]["total"])
    )
    # La gráfica: el último punto ES la caja y la deuda al corte, y los rubros suman los egresos
    serie = c["serie"]
    assert D(serie[-1]["saldo"]) == D(c["caja_final"])
    assert D(serie[-1]["deuda"]) == D(e["total_deuda"])
    rubros: dict[str, Decimal] = {}
    for punto in serie:
        for rubro, valor in punto["egresos_por_rubro"].items():
            rubros[rubro] = rubros.get(rubro, Decimal("0")) + D(valor)
    assert rubros == {
        "combustible": D("150000"), "peajes": D("30000"), "lavada": D("12345.67"),
        "pago_conductor": D("200000"), "mantenimiento": D("80000"), "documento": D("100000"),
    }
    assert sum(rubros.values(), Decimal("0")) == D(p["total"])


def test_lo_fiado_cuenta_en_el_resumen_como_cualquier_gasto(client, base_datos):
    """Quién pagó (o que no haya pagado nadie) no cambia la utilidad."""
    headers = auth_headers(client, "admin.a")
    escenario_fiado(client, headers)
    c = caja(client, headers)
    resumen = client.get(f"{API}/resumen-mensual?{RANGO}", headers=headers).json()
    egresos = (
        D(resumen["total_gastos"]) + D(resumen["total_pago_conductores"])
        + D(resumen["total_mantenimientos"]) + D(resumen["total_documentos"])
    )
    assert egresos == D("572345.67") == D(c["egresos_por_pagador"]["total"])
    assert D(resumen["utilidad_neta"]) == D("120000") - D("572345.67")


def test_el_viaje_con_gasto_fiado_cuadra_al_centavo(client, base_datos):
    headers = auth_headers(client, "admin.a")
    datos = escenario_fiado(client, headers)
    v = client.get(f"{API}/viajes/{datos['viaje']['id']}", headers=headers).json()

    assert D(v["total_cobrado"]) == D("120000")
    assert D(v["gastos_pagados_caja"]) == D("30000")
    assert D(v["puesto_por_conductor"]) == D("0")
    assert D(v["puesto_por_quesera"]) == D("0")
    assert D(v["puesto_por_proveedor"]) == D("162345.67")
    assert D(v["total_gastos_viaje"]) == D("392345.67")
    assert D(v["total_gastos_viaje"]) == (
        D(v["pago_conductor"]) + D(v["gastos_pagados_caja"]) + D(v["puesto_por_conductor"])
        + D(v["puesto_por_quesera"]) + D(v["puesto_por_proveedor"])
    )
    assert D(v["utilidad"]) == D("120000") - D("392345.67")
    # Lo fiado no le quita nada a la caja del viaje: 120.000 − 30.000 − 200.000
    assert D(v["caja_del_viaje"]) == D("-110000")
    # El gasto sale marcado con a quién se le debe
    gastos = {g["categoria"]: g for g in v["gastos"]}
    assert gastos["combustible"]["pagado_por"] == "proveedor"
    assert gastos["combustible"]["pagado_por_nombre"] == "Bomba Texaco"
    assert gastos["lavada"]["pagado_por_nombre"] == "bomba TEXACO"  # normalizado, sin espacios de sobra
    # El listado trae lo mismo, sin otra vuelta
    fila = client.get(f"{API}/viajes", headers=headers).json()["items"][0]
    for campo in ("total_gastos_viaje", "gastos_pagados_caja", "puesto_por_proveedor",
                  "caja_del_viaje"):
        assert D(fila[campo]) == D(v[campo]), campo
    # Y el análisis también
    a = client.get(f"{API}/analisis?{RANGO}", headers=headers).json()["viajes"][0]
    for campo in ("total_gastos_viaje", "utilidad", "caja_del_viaje"):
        assert D(a[campo]) == D(v[campo]), campo


def test_un_gasto_fiado_no_mueve_la_caja_del_viaje(client, base_datos):
    """Agregar un gasto fiado cambia la utilidad y el total de gastos, y NADA de la caja."""
    headers = auth_headers(client, "admin.a")
    vehiculo = crear_vehiculo(client, headers)
    viaje = crear_viaje(client, headers, vehiculo["id"], conductor_nombre="Yojan",
                        pago_conductor="50000")
    crear_servicio(client, headers, viaje["id"], cliente_nombre="Don Pedro", kilos="100",
                   pagado_de_contado=True)
    antes = client.get(f"{API}/viajes/{viaje['id']}", headers=headers).json()
    caja_antes = estado(client, headers)["caja"]

    gasto_de_viaje(client, headers, viaje["id"], "combustible", "45678.90", **fiado("Terpel"))
    despues = client.get(f"{API}/viajes/{viaje['id']}", headers=headers).json()
    assert D(despues["caja_del_viaje"]) == D(antes["caja_del_viaje"]) == D("70000")
    assert D(despues["total_cobrado"]) == D(antes["total_cobrado"])
    assert D(despues["puesto_por_proveedor"]) == D("45678.90")
    assert D(despues["total_gastos_viaje"]) == D(antes["total_gastos_viaje"]) + D("45678.90")
    assert D(despues["utilidad"]) == D(antes["utilidad"]) - D("45678.90")
    assert estado(client, headers)["caja"] == caja_antes
    assert deudas(client, headers) == {("proveedor", "Terpel"): D("45678.90")}


# ===================================================== crear: el nombre es obligatorio
def test_un_gasto_fiado_exige_a_quien_se_le_debe(client, base_datos):
    headers = auth_headers(client, "admin.a")
    vehiculo = crear_vehiculo(client, headers)
    # General, sin nombre o con solo espacios
    for nombre in (None, "", "   "):
        extra = {"pagado_por": "proveedor"}
        if nombre is not None:
            extra["pagado_por_nombre"] = nombre
        r = gasto_general(client, headers, vehiculo["id"], 10000, **extra)
        assert r.status_code == 422, r.text
        assert FALTA_PROVEEDOR in detalle_error(r)
        assert "la bomba, el taller" in detalle_error(r)

    # En un viaje CON conductor tampoco se rellena con él: el chofer no es la bomba
    viaje = crear_viaje(client, headers, vehiculo["id"], conductor_nombre="Yojan")
    r = client.post(
        f"{API}/viajes/{viaje['id']}/gastos",
        json={"fecha": "2026-07-10", "categoria": "combustible", "valor": "9000",
              "pagado_por": "proveedor"},
        headers=headers,
    )
    assert r.status_code == 422 and FALTA_PROVEEDOR in detalle_error(r)
    # Nada quedó registrado
    assert deudas(client, headers) == {}
    assert client.get(f"{API}/viajes/{viaje['id']}", headers=headers).json()["gastos"] == []

    # Con el nombre, sí: normalizado y sin tomar el del conductor
    gasto = gasto_de_viaje(client, headers, viaje["id"], "combustible", 9000,
                           **fiado("  Bomba   Texaco "))
    assert gasto["pagado_por"] == "proveedor"
    assert gasto["pagado_por_nombre"] == "Bomba Texaco"
    assert deudas(client, headers) == {("proveedor", "Bomba Texaco"): D("9000")}


def test_mantenimiento_y_documento_fiados(client, base_datos):
    headers = auth_headers(client, "admin.a")
    vehiculo = crear_vehiculo(client, headers)
    r = mantenimiento(client, headers, vehiculo["id"], 70000, pagado_por="proveedor")
    assert r.status_code == 422 and FALTA_PROVEEDOR in detalle_error(r)
    r = documento(client, headers, vehiculo["id"], 100000, pagado_por="proveedor")
    assert r.status_code == 422 and FALTA_PROVEEDOR in detalle_error(r)

    r = mantenimiento(client, headers, vehiculo["id"], 70000, **fiado("Taller Don José"))
    assert r.status_code == 201, r.text
    assert r.json()["pagado_por"] == "proveedor"
    assert r.json()["pagado_por_nombre"] == "Taller Don José"
    r = documento(client, headers, vehiculo["id"], 100000, **fiado("Seguros La Previsora"))
    assert r.status_code == 201, r.text
    assert r.json()["pagado_por"] == "proveedor"

    c = caja(client, headers)
    assert D(c["caja_final"]) == D("0")  # nada salió de la caja
    assert D(c["salidas"]["mantenimientos"]) == D("0") and D(c["salidas"]["documentos"]) == D("0")
    assert D(c["egresos_por_pagador"]["proveedor"]) == D("170000")
    assert deudas(client, headers) == {
        ("proveedor", "Taller Don José"): D("70000"),
        ("proveedor", "Seguros La Previsora"): D("100000"),
    }


def test_un_documento_fiado_exige_fecha_de_expedicion_y_no_dice_que_se_pago(client, base_datos):
    """Sin expedición el documento no tiene día en la cuenta y la deuda desaparecería. El
    mensaje no puede decir "cuándo se pagó": lo fiado no lo ha pagado nadie."""
    headers = auth_headers(client, "admin.a")
    vehiculo = crear_vehiculo(client, headers)
    r = client.post(
        f"{API}/documentos",
        json={"vehiculo_id": vehiculo["id"], "tipo": "soat", "fecha_vencimiento": "2027-07-05",
              "valor": "100000", **fiado("Seguros La Previsora")},
        headers=headers,
    )
    assert r.status_code == 422
    assert "fecha de expedición" in detalle_error(r) and "fiado" in detalle_error(r)
    assert "se pagó" not in detalle_error(r)
    # El mensaje de los demás pagadores no cambió
    r = client.post(
        f"{API}/documentos",
        json={"vehiculo_id": vehiculo["id"], "tipo": "soat", "fecha_vencimiento": "2027-07-05",
              "valor": "100000", "pagado_por": "quesera"},
        headers=headers,
    )
    assert r.status_code == 422 and "cuándo se pagó" in detalle_error(r)


def test_el_proveedor_se_agrupa_sin_mayusculas_espacios_ni_tildes_partidas(client, base_datos):
    headers = auth_headers(client, "admin.a")
    vehiculo = crear_vehiculo(client, headers)
    compuesto, descompuesto = "Taller Don José", "Taller Don José"
    assert compuesto != descompuesto
    for nombre, valor in ((compuesto, 10000), ("  taller   don josé ", 5000),
                          ("TALLER DON JOSÉ", 1000), (descompuesto, 500)):
        r = gasto_general(client, headers, vehiculo["id"], valor, **fiado(nombre))
        assert r.status_code == 201, r.text
    assert deudas(client, headers) == {("proveedor", "Taller Don José"): D("16500")}


def test_un_chofer_y_un_proveedor_con_el_mismo_nombre_son_dos_deudas(client, base_datos):
    headers = auth_headers(client, "admin.a")
    vehiculo = crear_vehiculo(client, headers)
    assert gasto_general(client, headers, vehiculo["id"], 20000, pagado_por="conductor",
                         pagado_por_nombre="Pedro").status_code == 201
    assert gasto_general(client, headers, vehiculo["id"], 30000, **fiado("Pedro")).status_code == 201
    assert deudas(client, headers) == {
        ("conductor", "Pedro"): D("20000"), ("proveedor", "Pedro"): D("30000"),
    }
    # Pagarle al proveedor no le baja nada al chofer, y no se le puede pagar lo del chofer
    r = pagar_al_proveedor(client, headers, vehiculo["id"], 40000, "Pedro")
    assert r.status_code == 422 and "$30.000" in r.json()["error"]["detail"]
    assert pagar_al_proveedor(client, headers, vehiculo["id"], 30000, "pedro").status_code == 201
    assert deudas(client, headers) == {
        ("conductor", "Pedro"): D("20000"), ("proveedor", "Pedro"): D("0"),
    }


# ============================================================= pagarle al proveedor
def test_pagarle_al_proveedor_en_partes_y_nunca_de_mas(client, base_datos):
    headers = auth_headers(client, "admin.a")
    vehiculo = crear_vehiculo(client, headers)
    assert gasto_general(client, headers, vehiculo["id"], "150000", **fiado("Bomba Texaco")).status_code == 201

    # Sin nombre no se sabe qué deuda baja
    r = movimiento(client, headers, vehiculo["id"], "pago", 1000, contraparte="proveedor")
    assert r.status_code == 422 and "a qué proveedor se le paga" in detalle_error(r)
    # A un proveedor que no se le debe nada
    r = pagar_al_proveedor(client, headers, vehiculo["id"], 1000, "Taller Don José")
    assert r.status_code == 422 and "no le debe nada a taller don josé" in detalle_error(r)

    # Una parte: baja la deuda y SÍ sale de la caja
    r = pagar_al_proveedor(client, headers, vehiculo["id"], "100000.50", "bomba texaco")
    assert r.status_code == 201, r.text
    assert r.json()["contraparte"] == "proveedor"
    assert r.json()["contraparte_nombre"] == "bomba texaco"
    assert deudas(client, headers) == {("proveedor", "Bomba Texaco"): D("49999.50")}
    assert D(estado(client, headers)["caja"]) == D("-100000.50")

    # De más, no: el mensaje dice lo que de verdad se le debe
    r = pagar_al_proveedor(client, headers, vehiculo["id"], "49999.51", "Bomba Texaco")
    assert r.status_code == 422
    assert "supera" in detalle_error(r) and "bomba texaco" in detalle_error(r)
    assert "($49.999,50)" in r.json()["error"]["detail"]

    # El resto, exacto: queda en cero y otro peso ya no
    assert pagar_al_proveedor(client, headers, vehiculo["id"], "49999.50", "BOMBA TEXACO").status_code == 201
    assert deudas(client, headers) == {("proveedor", "Bomba Texaco"): D("0")}
    assert D(estado(client, headers)["caja"]) == D("-150000")
    r = pagar_al_proveedor(client, headers, vehiculo["id"], 1, "Bomba Texaco")
    assert r.status_code == 422 and "no le debe nada" in detalle_error(r)
    c = caja(client, headers)
    assert D(c["salidas"]["pagos_deudas"]) == D("150000")
    assert D(c["estado"]["total_deuda"]) == D("0")


def test_la_deuda_con_el_proveedor_es_de_cada_vehiculo(client, base_datos):
    headers = auth_headers(client, "admin.a")
    uno = crear_vehiculo(client, headers, placa="AAA111")
    otro = crear_vehiculo(client, headers, placa="BBB222")
    assert gasto_general(client, headers, uno["id"], 60000, **fiado("Bomba Texaco")).status_code == 201
    r = pagar_al_proveedor(client, headers, otro["id"], 10000, "Bomba Texaco")
    assert r.status_code == 422 and "no le debe nada" in detalle_error(r)
    assert pagar_al_proveedor(client, headers, uno["id"], 60000, "Bomba Texaco").status_code == 201


def test_al_proveedor_no_se_le_presta_ni_aporta_ni_retira(client, base_datos):
    headers = auth_headers(client, "admin.a")
    vehiculo = crear_vehiculo(client, headers)
    assert gasto_general(client, headers, vehiculo["id"], 50000, **fiado("Bomba Texaco")).status_code == 201
    for tipo in ("prestamo", "aporte", "retiro"):
        for nombre in ("Bomba Texaco", None):
            extra = {"contraparte": "proveedor"}
            if nombre:
                extra["contraparte_nombre"] = nombre
            r = movimiento(client, headers, vehiculo["id"], tipo, 1000, **extra)
            assert r.status_code == 422, (tipo, nombre, r.text)
            assert SOLO_PAGO in detalle_error(r), tipo
    # Nada se registró ni se movió
    assert client.get(f"{API}/caja/movimientos", headers=headers).json()["total"] == 0
    assert D(estado(client, headers)["caja"]) == D("0")
    assert deudas(client, headers) == {("proveedor", "Bomba Texaco"): D("50000")}


def test_los_movimientos_se_filtran_por_proveedor(client, base_datos):
    headers = auth_headers(client, "admin.a")
    vehiculo = crear_vehiculo(client, headers)
    gasto_general(client, headers, vehiculo["id"], 50000, **fiado("Bomba Texaco"))
    movimiento(client, headers, vehiculo["id"], "prestamo", 90000)
    pagar_al_proveedor(client, headers, vehiculo["id"], 20000, "Bomba Texaco")
    r = client.get(f"{API}/caja/movimientos?contraparte=proveedor", headers=headers)
    assert r.status_code == 200
    items = r.json()["items"]
    assert [(m["tipo"], D(m["valor"]), m["contraparte_nombre"]) for m in items] == [
        ("pago", D("20000"), "Bomba Texaco"),
    ]
    r = client.get(f"{API}/caja/movimientos?search=texaco", headers=headers)
    assert r.json()["total"] == 1


# ============================================ editar y borrar lo que ya se pagó en parte
def test_un_gasto_fiado_pagado_en_parte_no_se_borra_ni_se_achica_de_mas(client, base_datos):
    headers = auth_headers(client, "admin.a")
    vehiculo = crear_vehiculo(client, headers)
    r = gasto_general(client, headers, vehiculo["id"], 50000, **fiado("Bomba Texaco"))
    assert r.status_code == 201, r.text
    gasto = r.json()
    r = pagar_al_proveedor(client, headers, vehiculo["id"], 30000, "Bomba Texaco")
    assert r.status_code == 201, r.text
    pago = r.json()

    # Borrarlo, bajarlo de lo pagado, pasarlo a la caja o a otro proveedor dejaría a la
    # bomba con −$30.000 o −$10.000: se rechaza
    r = client.delete(f"{API}/gastos/{gasto['id']}", headers=headers)
    assert r.status_code == 422 and "no se puede hacer este cambio" in detalle_error(r)
    assert "a bomba texaco la turbo ya le pagó $30.000" in detalle_error(r)
    for cambio in ({"valor": "20000"}, {"pagado_por": "caja"},
                   {"pagado_por_nombre": "Terpel"},
                   {"pagado_por": "conductor", "pagado_por_nombre": "Yojan"}):
        r = client.put(f"{API}/gastos/{gasto['id']}", json=cambio, headers=headers)
        assert r.status_code == 422, (cambio, r.text)
        assert "no se puede hacer este cambio" in detalle_error(r)
    # Nada quedó a medias
    guardado = client.get(f"{API}/gastos/{gasto['id']}", headers=headers).json()
    assert D(guardado["valor"]) == D("50000")
    assert (guardado["pagado_por"], guardado["pagado_por_nombre"]) == ("proveedor", "Bomba Texaco")
    assert deudas(client, headers) == {("proveedor", "Bomba Texaco"): D("20000")}

    # Bajarlo sin pasar de lo pagado sí se puede (justo hasta lo pagado), y subirlo también
    r = client.put(f"{API}/gastos/{gasto['id']}", json={"valor": "30000"}, headers=headers)
    assert r.status_code == 200, r.text
    assert deudas(client, headers) == {("proveedor", "Bomba Texaco"): D("0")}
    r = client.put(f"{API}/gastos/{gasto['id']}", json={"valor": "45000"}, headers=headers)
    assert r.status_code == 200, r.text
    assert r.json()["pagado_por"] == "proveedor" and r.json()["pagado_por_nombre"] == "Bomba Texaco"
    assert deudas(client, headers) == {("proveedor", "Bomba Texaco"): D("15000")}

    # Borrado el pago, el gasto se puede borrar y la deuda desaparece con él
    assert client.delete(f"{API}/caja/movimientos/{pago['id']}", headers=headers).status_code == 204
    assert client.delete(f"{API}/gastos/{gasto['id']}", headers=headers).status_code == 204
    assert deudas(client, headers) == {}
    assert D(estado(client, headers)["caja"]) == D("0")


def test_un_fiado_sin_pagos_se_borra_y_se_edita_libremente(client, base_datos):
    headers = auth_headers(client, "admin.a")
    vehiculo = crear_vehiculo(client, headers)
    gasto = gasto_general(client, headers, vehiculo["id"], 50000, **fiado("Bomba Texaco")).json()
    r = client.put(f"{API}/gastos/{gasto['id']}", json={"pagado_por_nombre": "Terpel"}, headers=headers)
    assert r.status_code == 200, r.text
    assert deudas(client, headers) == {("proveedor", "Terpel"): D("50000")}
    # Pagarlo con la caja (ya no es fiado): la deuda se va y la plata sale de la caja
    r = client.put(f"{API}/gastos/{gasto['id']}", json={"pagado_por": "caja"}, headers=headers)
    assert r.status_code == 200, r.text
    assert r.json()["pagado_por_nombre"] is None
    assert deudas(client, headers) == {}
    assert D(estado(client, headers)["caja"]) == D("-50000")


def test_mantenimiento_y_documento_fiados_pagados_en_parte_tienen_la_misma_guardia(client, base_datos):
    headers = auth_headers(client, "admin.a")
    vehiculo = crear_vehiculo(client, headers)
    taller = mantenimiento(client, headers, vehiculo["id"], 70000, **fiado("Taller Don José")).json()
    soat = documento(client, headers, vehiculo["id"], 100000, **fiado("Seguros La Previsora")).json()
    assert pagar_al_proveedor(client, headers, vehiculo["id"], 70000, "Taller Don José").status_code == 201
    assert pagar_al_proveedor(client, headers, vehiculo["id"], 1000, "Seguros La Previsora").status_code == 201

    for ruta, objeto in (("mantenimientos", taller), ("documentos", soat)):
        r = client.delete(f"{API}/{ruta}/{objeto['id']}", headers=headers)
        assert r.status_code == 422 and "no se puede hacer este cambio" in detalle_error(r), ruta
        r = client.put(f"{API}/{ruta}/{objeto['id']}", json={"valor": "10"}, headers=headers)
        assert r.status_code == 422, ruta
        r = client.put(f"{API}/{ruta}/{objeto['id']}", json={"pagado_por": "caja"}, headers=headers)
        assert r.status_code == 422, ruta
    assert deudas(client, headers) == {
        ("proveedor", "Taller Don José"): D("0"),
        ("proveedor", "Seguros La Previsora"): D("99000"),
    }


def test_cambiar_de_pagador_no_hereda_el_nombre_equivocado(client, base_datos):
    """Pasar el peaje del chofer a fiado sin decir a quién: el chofer NO es el proveedor.
    Y pasarlo de fiado al chofer sin nombre toma el conductor del viaje, no la bomba."""
    headers = auth_headers(client, "admin.a")
    vehiculo = crear_vehiculo(client, headers)
    viaje = crear_viaje(client, headers, vehiculo["id"], conductor_nombre="Yojan")
    gasto = gasto_de_viaje(client, headers, viaje["id"], "peajes", 30000, pagado_por="conductor")
    assert gasto["pagado_por_nombre"] == "Yojan"

    r = client.put(f"{API}/gastos/{gasto['id']}", json={"pagado_por": "proveedor"}, headers=headers)
    assert r.status_code == 422 and FALTA_PROVEEDOR in detalle_error(r)
    r = client.put(f"{API}/gastos/{gasto['id']}", json=fiado("Peaje Pipiral"), headers=headers)
    assert r.status_code == 200, r.text
    assert deudas(client, headers) == {("proveedor", "Peaje Pipiral"): D("30000")}
    # Un PUT que solo corrige el valor conserva el proveedor y su nombre
    r = client.put(f"{API}/gastos/{gasto['id']}", json={"valor": "32000"}, headers=headers)
    assert r.status_code == 200, r.text
    assert (r.json()["pagado_por"], r.json()["pagado_por_nombre"]) == ("proveedor", "Peaje Pipiral")

    r = client.put(f"{API}/gastos/{gasto['id']}", json={"pagado_por": "conductor"}, headers=headers)
    assert r.status_code == 200, r.text
    assert r.json()["pagado_por_nombre"] == "Yojan"
    assert deudas(client, headers) == {("conductor", "Yojan"): D("32000")}


# ============================================================ anular y borrar el viaje
def test_anular_un_viaje_con_un_fiado_sin_pagar_borra_esa_deuda(client, base_datos):
    headers = auth_headers(client, "admin.a")
    vehiculo = crear_vehiculo(client, headers)
    viaje = crear_viaje(client, headers, vehiculo["id"], conductor_nombre="Yojan",
                        pago_conductor="100000")
    gasto_de_viaje(client, headers, viaje["id"], "combustible", 150000, **fiado("Bomba Texaco"))
    assert deudas(client, headers) == {("proveedor", "Bomba Texaco"): D("150000")}
    assert D(estado(client, headers)["caja"]) == D("-100000")

    assert client.post(f"{API}/viajes/{viaje['id']}/anular", headers=headers).status_code == 200
    assert deudas(client, headers) == {}
    c = caja(client, headers)
    assert D(c["caja_final"]) == D("0")
    assert D(c["egresos_por_pagador"]["proveedor"]) == D("0")


def test_no_se_anula_ni_se_borra_un_viaje_cuyo_fiado_ya_se_pago(client, base_datos):
    headers = auth_headers(client, "admin.a")
    vehiculo = crear_vehiculo(client, headers)
    viaje = crear_viaje(client, headers, vehiculo["id"], conductor_nombre="Yojan")
    gasto_de_viaje(client, headers, viaje["id"], "combustible", 150000, **fiado("Bomba Texaco"))
    r = pagar_al_proveedor(client, headers, vehiculo["id"], 60000, "Bomba Texaco")
    assert r.status_code == 201, r.text
    pago = r.json()

    r = client.post(f"{API}/viajes/{viaje['id']}/anular", headers=headers)
    assert r.status_code == 422 and "no se puede hacer este cambio" in detalle_error(r)
    assert "bomba texaco" in detalle_error(r)
    r = client.delete(f"{API}/viajes/{viaje['id']}", headers=headers)
    assert r.status_code == 422 and "no se puede hacer este cambio" in detalle_error(r)
    assert client.get(f"{API}/viajes/{viaje['id']}", headers=headers).json()["estado"] == "en_curso"
    assert deudas(client, headers) == {("proveedor", "Bomba Texaco"): D("90000")}

    # Borrado el pago, anularlo es limpio
    assert client.delete(f"{API}/caja/movimientos/{pago['id']}", headers=headers).status_code == 204
    assert client.post(f"{API}/viajes/{viaje['id']}/anular", headers=headers).status_code == 200
    assert deudas(client, headers) == {}


def test_un_vehiculo_con_gastos_fiados_no_se_elimina(client, base_datos):
    headers = auth_headers(client, "admin.a")
    vehiculo = crear_vehiculo(client, headers)
    gasto = gasto_general(client, headers, vehiculo["id"], 30000, **fiado("Bomba Texaco")).json()
    r = client.delete(f"{API}/vehiculos/{vehiculo['id']}", headers=headers)
    assert r.status_code == 422 and "fiados" in detalle_error(r)
    assert client.delete(f"{API}/gastos/{gasto['id']}", headers=headers).status_code == 204
    assert client.delete(f"{API}/vehiculos/{vehiculo['id']}", headers=headers).status_code == 204


# ========================================================== lo de antes no cambia
def test_el_escenario_de_siempre_no_cambia_ni_un_peso(client, base_datos):
    """El escenario de `test_transporte_caja` (sin nada fiado) da exactamente lo mismo, con
    el pedazo nuevo en cero."""
    headers = auth_headers(client, "admin.a")
    datos = escenario(client, headers)
    c = caja(client, headers)
    assert D(c["caja_final"]) == D("110000")
    assert D(c["estado"]["total_deuda"]) == D("520000")
    assert D(c["estado"]["posicion_neta"]) == D("-370000")
    p = c["egresos_por_pagador"]
    assert (D(p["caja"]), D(p["conductor"]), D(p["quesera"]), D(p["proveedor"])) == (
        D("400000"), D("30000"), D("120000"), D("0"),
    )
    assert p["proveedor"] == "0.00"  # con sus dos decimales, como el resto
    assert D(p["total"]) == D("550000")
    assert {d["contraparte"] for d in c["estado"]["deudas"]} == {"quesera", "conductor"}

    v = client.get(f"{API}/viajes/{datos['viaje']['id']}", headers=headers).json()
    assert D(v["puesto_por_proveedor"]) == D("0")
    assert D(v["total_gastos_viaje"]) == D("400000")
    assert D(v["total_gastos_viaje"]) == (
        D(v["pago_conductor"]) + D(v["gastos_pagados_caja"]) + D(v["puesto_por_conductor"])
        + D(v["puesto_por_quesera"]) + D(v["puesto_por_proveedor"])
    )
    assert D(v["caja_del_viaje"]) == D("-210000")


# ============================================================== funciones puras
def test_el_egreso_fiado_se_le_debe_al_proveedor_por_su_nombre():
    assert _contraparte_del_egreso("proveedor", "Bomba Texaco") == ("proveedor", "Bomba Texaco")
    assert _contraparte_del_egreso("conductor", "Yojan") == ("conductor", "Yojan")
    assert _contraparte_del_egreso("quesera", "ignorado") == ("quesera", None)
    assert _contraparte_del_egreso("caja", "ignorado") == (None, None)

    import uuid
    from datetime import date

    hecho = Hecho(fecha=date(2026, 7, 10), tipo=HECHO_EGRESO, valor=Decimal("150000"),
                  vehiculo_id=uuid.uuid4(), rubro="combustible", pagador="proveedor",
                  contraparte="proveedor", nombre="Bomba Texaco")
    assert efecto_en_caja(hecho) == Decimal("0")
    assert efecto_en_deuda(hecho) == Decimal("150000")
