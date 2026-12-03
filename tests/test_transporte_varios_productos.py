"""VARIOS PRODUCTOS EN UN FLETE: «200 cajas de tomate a $5.000 + 30 kg de queso a $1.200».

El flete sigue siendo UN solo servicio (una cartera, unos abonos); lo que cambia es que su
valor sale de la suma de sus líneas (producto, unidad, cantidad, precio por unidad). Es
plata real: se miden los centavos, que el servicio por kilo de siempre quede IDÉNTICO, y
que todo lo que ya existía (el payload viejo, sin `lineas`) siga valiendo.

LAS CIFRAS están escritas a mano:
    200 cajas × $5.000  = $1.000.000
     30 kg    × $1.200  =    $36.000        -> total $1.036.000, 30 kg
"""
from decimal import Decimal
from uuid import UUID

from sqlalchemy import func, select

from app.modules.auditoria.models import Auditoria
from app.modules.transporte.models import ViajeServicio, ViajeServicioLinea
from tests.conftest import auth_headers
from tests.test_transporte import (
    API,
    abonar,
    crear_cliente,
    crear_servicio,
    crear_vehiculo,
    crear_viaje,
    detalle_error,
    intentar_servicio,
)

D = Decimal


def linea(descripcion="Queso", unidad="kg", cantidad="30", precio="1200") -> dict:
    return {
        "descripcion": descripcion, "unidad": unidad,
        "cantidad": cantidad, "precio_unitario": precio,
    }


TOMATE = linea("Tomate", "caja", "200", "5000")  # $1.000.000
QUESO = linea("Queso", "kg", "30", "1200")  # $36.000


def escenario(client, base_datos, usuario="admin.a"):
    headers = auth_headers(client, usuario)
    vehiculo = crear_vehiculo(client, headers)  # tarifa base $1.200
    cliente = crear_cliente(client, headers)
    viaje = crear_viaje(client, headers, vehiculo["id"])
    return headers, vehiculo, cliente, viaje


def ruta_servicio(viaje, servicio) -> str:
    return f"{API}/viajes/{viaje['id']}/servicios/{servicio['id']}"


def lineas_en_la_base(db_session, servicio_id=None) -> int:
    consulta = select(func.count()).select_from(ViajeServicioLinea)
    if servicio_id is not None:
        consulta = consulta.where(ViajeServicioLinea.servicio_id == UUID(str(servicio_id)))
    return db_session.scalar(consulta)


# ===================================================================== el cálculo
def test_una_linea_en_kilos_es_identica_al_servicio_por_kilo_de_siempre(client, base_datos):
    """Una sola línea en 'kg' deja el servicio EXACTAMENTE como se guarda hoy un servicio
    por kilo: tipo_cobro, kilos, tarifa y valor. Se compara contra uno creado con el payload
    viejo y los mismos números."""
    headers, _, cliente, viaje = escenario(client, base_datos)

    viejo = crear_servicio(
        client, headers, viaje["id"], cliente_id=cliente["id"],
        kilos="38.5", tarifa_kilo="1250.75", descripcion="Queso",
    )
    nuevo = crear_servicio(
        client, headers, viaje["id"], cliente_id=cliente["id"],
        lineas=[linea("Queso", "kg", "38.5", "1250.75")],
    )

    for campo in ("tipo_cobro", "descripcion", "estado"):
        assert nuevo[campo] == viejo[campo], campo
    # Los números, valor por valor (el JSON puede escribir 38.5 o 38.50: es el mismo número)
    for campo in ("kilos", "tarifa_kilo", "valor_total", "saldo", "abonado"):
        assert D(nuevo[campo]) == D(viejo[campo]), campo
    assert nuevo["tipo_cobro"] == "por_kilo"
    assert D(nuevo["kilos"]) == D("38.50")
    assert D(nuevo["tarifa_kilo"]) == D("1250.75")
    # 38,5 × 1.250,75 = 48.153,875 -> $48.153,88 (el mismo redondeo del servicio por kilo)
    assert D(nuevo["valor_total"]) == D(viejo["valor_total"]) == D("48153.88")
    assert viejo["lineas"] == []
    assert len(nuevo["lineas"]) == 1 and D(nuevo["lineas"][0]["valor"]) == D("48153.88")


def test_kilos_y_cajas_suman_el_valor_exacto_y_solo_los_kg_son_kilos(client, base_datos):
    headers, _, cliente, viaje = escenario(client, base_datos)

    servicio = crear_servicio(
        client, headers, viaje["id"], cliente_id=cliente["id"], lineas=[TOMATE, QUESO],
    )

    assert D(servicio["valor_total"]) == D("1036000")
    assert D(servicio["saldo"]) == D("1036000")
    assert servicio["estado"] == "pendiente"
    # Solo los 30 kg son kilos: las 200 cajas no suman peso
    assert D(servicio["kilos"]) == D("30")
    # Más de una línea: no hay UNA tarifa por kilo, y el cobro es de valor fijo
    assert servicio["tarifa_kilo"] is None
    assert servicio["tipo_cobro"] == "precio_fijo"
    assert servicio["descripcion"] == "Tomate + Queso"
    assert [(x["orden"], x["descripcion"], x["unidad"]) for x in servicio["lineas"]] == [
        (1, "Tomate", "caja"), (2, "Queso", "kg"),
    ]
    assert [D(x["valor"]) for x in servicio["lineas"]] == [D("1000000"), D("36000")]
    assert [D(x["precio_unitario"]) for x in servicio["lineas"]] == [D("5000"), D("1200")]

    # Y el detalle del viaje suma esa misma plata
    detalle = client.get(f"{API}/viajes/{viaje['id']}", headers=headers).json()
    assert D(detalle["total_ingresos"]) == D("1036000")
    assert D(detalle["saldo_cartera"]) == D("1036000")


def test_solo_cajas_no_tiene_kilos(client, base_datos):
    headers, _, cliente, viaje = escenario(client, base_datos)

    servicio = crear_servicio(
        client, headers, viaje["id"], cliente_id=cliente["id"], lineas=[TOMATE],
    )

    assert servicio["kilos"] is None
    assert servicio["tarifa_kilo"] is None
    assert servicio["tipo_cobro"] == "precio_fijo"
    assert D(servicio["valor_total"]) == D("1000000")


def test_una_linea_en_otra_unidad_no_es_por_kilo(client, base_datos):
    """La excepción es SOLO 'una línea y en kg': un bulto o una unidad sola es precio fijo."""
    headers, _, cliente, viaje = escenario(client, base_datos)

    servicio = crear_servicio(
        client, headers, viaje["id"], cliente_id=cliente["id"],
        lineas=[linea("Bultos de papa", "bulto", "12", "8500")],
    )
    assert servicio["tipo_cobro"] == "precio_fijo"
    assert servicio["kilos"] is None and servicio["tarifa_kilo"] is None
    assert D(servicio["valor_total"]) == D("102000")


def test_dos_lineas_en_kilos_suman_los_kilos_y_no_hay_tarifa(client, base_datos):
    headers, _, cliente, viaje = escenario(client, base_datos)

    servicio = crear_servicio(
        client, headers, viaje["id"], cliente_id=cliente["id"],
        lineas=[linea("Queso", "kg", "30", "1200"), linea("Cuajada", "kg", "12.5", "900")],
    )

    assert D(servicio["kilos"]) == D("42.5")  # 30 + 12,5
    assert servicio["tarifa_kilo"] is None
    assert servicio["tipo_cobro"] == "precio_fijo"
    assert D(servicio["valor_total"]) == D("47250")  # 36.000 + 11.250


def test_linea_de_valor_fijo(client, base_datos):
    """'fijo' es un valor acordado: cantidad 1 y el precio es el valor (un trasteo)."""
    headers, _, cliente, viaje = escenario(client, base_datos)

    servicio = crear_servicio(
        client, headers, viaje["id"], cliente_id=cliente["id"],
        lineas=[linea("Trasteo", "fijo", "1", "250000"), QUESO],
    )

    assert D(servicio["valor_total"]) == D("286000")
    assert D(servicio["kilos"]) == D("30")
    fijo = servicio["lineas"][0]
    assert (fijo["unidad"], D(fijo["cantidad"]), D(fijo["valor"])) == ("fijo", D("1"), D("250000"))

    # Una línea fija sola
    solo = crear_servicio(
        client, headers, viaje["id"], cliente_id=cliente["id"],
        lineas=[linea("Trasteo", "fijo", "1", "250000")],
    )
    assert D(solo["valor_total"]) == D("250000") and solo["kilos"] is None


def test_lo_que_se_omite_de_la_linea_toma_su_valor_por_omision(client, base_datos):
    """Sin unidad es 'kg' y sin cantidad es 1: el servidor no se cae con una línea corta."""
    headers, _, cliente, viaje = escenario(client, base_datos)

    r = intentar_servicio(
        client, headers, viaje["id"], cliente_id=cliente["id"],
        lineas=[{"descripcion": "Queso", "precio_unitario": "1500"}],
    )
    assert r.status_code == 201, r.text
    servicio = r.json()
    assert servicio["lineas"][0]["unidad"] == "kg"
    assert D(servicio["lineas"][0]["cantidad"]) == D("1")
    assert D(servicio["valor_total"]) == D("1500")
    assert D(servicio["kilos"]) == D("1") and D(servicio["tarifa_kilo"]) == D("1500")


def test_decimales_raros_no_dejan_errores_de_redondeo(client, base_datos):
    """33,33 × 3,5 = 116,655 (redondea a 116,66) y 7 × 0,33 = 2,31: el total es la suma de los
    valores YA redondeados, centavo por centavo, sin la deriva que da un float."""
    headers, _, cliente, viaje = escenario(client, base_datos)

    servicio = crear_servicio(
        client, headers, viaje["id"], cliente_id=cliente["id"],
        lineas=[
            linea("Queso fresco", "kg", "33.33", "3.5"),
            linea("Cuajada", "unidad", "7", "0.33"),
        ],
    )

    valores = [D(x["valor"]) for x in servicio["lineas"]]
    assert valores == [D("116.66"), D("2.31")]
    assert D(servicio["valor_total"]) == D("118.97")
    assert sum(valores, D("0")) == D(servicio["valor_total"])

    # Veinte líneas de 0,1 × 1,1: con float serían 2,2000000000000006; aquí son 2,20 exactos
    veinte = crear_servicio(
        client, headers, viaje["id"], cliente_id=cliente["id"],
        lineas=[linea(f"Producto {i}", "unidad", "0.1", "1.1") for i in range(20)],
    )
    assert [D(x["valor"]) for x in veinte["lineas"]] == [D("0.11")] * 20
    assert D(veinte["valor_total"]) == D("2.20")


def test_cantidad_y_precio_entran_con_dos_decimales(client, base_datos):
    """Lo guardado, lo validado y lo multiplicado son el MISMO número: 10,005 kg a $1.000 se
    guarda como 10,01 y se cobra con 10,01 (no con el 10,005 crudo)."""
    headers, _, cliente, viaje = escenario(client, base_datos)

    servicio = crear_servicio(
        client, headers, viaje["id"], cliente_id=cliente["id"],
        lineas=[linea("Queso", "kg", "10.005", "1000")],
    )
    assert D(servicio["lineas"][0]["cantidad"]) == D("10.01")
    assert D(servicio["valor_total"]) == D("10010")
    assert D(servicio["kilos"]) == D("10.01")

    # Una cantidad que se redondea a cero no es una cantidad
    r = intentar_servicio(
        client, headers, viaje["id"], cliente_id=cliente["id"],
        lineas=[linea("Queso", "kg", "0.004", "1000")],
    )
    assert r.status_code == 422


def test_el_payload_viejo_se_ignora_si_vienen_lineas(client, base_datos):
    """Con `lineas` el servidor deriva tipo_cobro, kilos, tarifa, valor y descripción: lo que
    el payload traiga en esos campos no cuenta (ni siquiera si se contradice)."""
    headers, _, cliente, viaje = escenario(client, base_datos)

    servicio = crear_servicio(
        client, headers, viaje["id"], cliente_id=cliente["id"],
        tipo_cobro="precio_fijo", kilos="999", tarifa_kilo="77777", valor_total="5",
        descripcion="Esto no cuenta", lineas=[TOMATE, QUESO],
    )

    assert D(servicio["valor_total"]) == D("1036000")
    assert D(servicio["kilos"]) == D("30")
    assert servicio["tarifa_kilo"] is None
    assert servicio["tipo_cobro"] == "precio_fijo"
    assert servicio["descripcion"] == "Tomate + Queso"

    # Y un `tipo_cobro: por_kilo` con dos productos tampoco lo vuelve por kilo
    otro = crear_servicio(
        client, headers, viaje["id"], cliente_id=cliente["id"],
        tipo_cobro="por_kilo", kilos="10", lineas=[TOMATE, QUESO],
    )
    assert otro["tipo_cobro"] == "precio_fijo" and D(otro["kilos"]) == D("30")


def test_la_descripcion_une_las_distintas_y_se_corta_a_200(client, base_datos):
    headers, _, cliente, viaje = escenario(client, base_datos)

    # Repetidas (sin mirar mayúsculas) no se repiten en la descripción del servicio
    repetidas = crear_servicio(
        client, headers, viaje["id"], cliente_id=cliente["id"],
        lineas=[linea("Tomate", "caja", "10", "5000"), linea("Queso"),
                linea("tomate", "kg", "5", "1000")],
    )
    assert repetidas["descripcion"] == "Tomate + Queso"
    assert len(repetidas["lineas"]) == 3  # las líneas sí quedan las tres

    # Larguísimas: se corta a 200 caracteres EXACTOS y termina en «…»
    largas = [linea(("Producto %02d " % i) + "x" * 100, "unidad", "1", "1000") for i in range(5)]
    servicio = crear_servicio(
        client, headers, viaje["id"], cliente_id=cliente["id"], lineas=largas,
    )
    esperada = " + ".join(x["descripcion"] for x in largas)
    assert len(esperada) > 200
    assert len(servicio["descripcion"]) == 200
    assert servicio["descripcion"] == esperada[:199] + "…"

    # Justo en 200 no se corta
    exacta = "y" * 120
    justo = crear_servicio(
        client, headers, viaje["id"], cliente_id=cliente["id"],
        lineas=[linea(exacta, "unidad", "1", "10"), linea("z" * 77, "unidad", "1", "10")],
    )
    assert justo["descripcion"] == exacta + " + " + "z" * 77 and len(justo["descripcion"]) == 200


def test_numeros_que_no_caben_en_la_columna_dan_422_y_no_un_500(client, base_datos):
    """La suma de las líneas tiene que caber en Numeric(14, 2): si no, un error claro."""
    headers, _, cliente, viaje = escenario(client, base_datos)

    # 9.999.999.999,99 unidades a $999.999.999.999,99 es una cifra imposible
    r = intentar_servicio(
        client, headers, viaje["id"], cliente_id=cliente["id"],
        lineas=[linea("Oro", "unidad", "9999999999.99", "999999999999.99")],
    )
    assert r.status_code == 422, r.text
    assert "demasiado grande" in detalle_error(r)

    # Cada una cabe, pero la SUMA no: 600.000.000.000 + 600.000.000.000
    r = intentar_servicio(
        client, headers, viaje["id"], cliente_id=cliente["id"],
        lineas=[linea("Aa", "fijo", "1", "600000000000"), linea("Bb", "fijo", "1", "600000000000")],
    )
    assert r.status_code == 422, r.text
    assert "demasiado grande" in detalle_error(r)

    # Un valor que se redondea a $0,00 deja el flete sin plata
    r = intentar_servicio(
        client, headers, viaje["id"], cliente_id=cliente["id"],
        lineas=[linea("Nada", "unidad", "0.01", "0.01")],
    )
    assert r.status_code == 422, r.text
    assert "mayor que cero" in detalle_error(r)


# =============================================================== lo que valida el esquema
def test_el_esquema_rechaza_lineas_mal_formadas(client, base_datos):
    headers, _, cliente, viaje = escenario(client, base_datos)

    def intentar(**campos):
        return intentar_servicio(client, headers, viaje["id"], cliente_id=cliente["id"], **campos)

    assert intentar(lineas=[]).status_code == 422  # de 1 a 20
    assert intentar(
        lineas=[linea(f"Producto {i}", "unidad", "1", "10") for i in range(21)]
    ).status_code == 422
    assert intentar(lineas=[linea("Queso", "litro", "1", "10")]).status_code == 422  # unidad
    assert intentar(lineas=[linea("Queso", "kg", "0", "10")]).status_code == 422  # cantidad
    assert intentar(lineas=[linea("Queso", "kg", "-3", "10")]).status_code == 422
    assert intentar(lineas=[linea("Queso", "kg", "1", "0")]).status_code == 422  # precio
    assert intentar(lineas=[linea("Queso", "kg", "1", "-10")]).status_code == 422
    assert intentar(lineas=[linea("Q", "kg", "1", "10")]).status_code == 422  # 2..120
    assert intentar(lineas=[linea("Q" * 121, "kg", "1", "10")]).status_code == 422
    assert intentar(lineas=[{"descripcion": "Queso", "unidad": "kg"}]).status_code == 422
    # Veinte sí se puede
    assert intentar(
        lineas=[linea(f"Producto {i}", "unidad", "1", "10") for i in range(20)]
    ).status_code == 201


def test_sin_lineas_el_payload_viejo_sigue_valiendo_y_pide_su_descripcion(client, base_datos):
    headers, _, cliente, viaje = escenario(client, base_datos)

    # `lineas: null` es lo mismo que no mandarlas
    servicio = crear_servicio(
        client, headers, viaje["id"], cliente_id=cliente["id"], kilos="38", lineas=None,
    )
    assert D(servicio["valor_total"]) == D("45600") and servicio["lineas"] == []

    # Sin lineas, la descripción SIGUE siendo obligatoria (como siempre)
    r = client.post(
        f"{API}/viajes/{viaje['id']}/servicios",
        json={"cliente_id": cliente["id"], "kilos": "38"}, headers=headers,
    )
    assert r.status_code == 422, r.text
    assert "descripcion" in r.json()["error"]["detail"]

    # Y con lineas NO hace falta
    r = client.post(
        f"{API}/viajes/{viaje['id']}/servicios",
        json={"cliente_id": cliente["id"], "lineas": [QUESO]}, headers=headers,
    )
    assert r.status_code == 201, r.text
    assert r.json()["descripcion"] == "Queso"


# ================================================================ las reglas del flete
def test_pagado_de_contado_con_lineas_crea_el_abono_por_la_suma(client, base_datos):
    headers, _, _, viaje = escenario(client, base_datos)

    servicio = crear_servicio(
        client, headers, viaje["id"], cliente_nombre="Don Pedro",
        lineas=[TOMATE, QUESO], pagado_de_contado=True,
    )

    assert servicio["estado"] == "pagada"
    assert D(servicio["abonado"]) == D("1036000") and D(servicio["saldo"]) == D("0")
    assert len(servicio["abonos"]) == 1
    assert D(servicio["abonos"][0]["valor"]) == D("1036000")
    assert servicio["abonos"][0]["observaciones"] == "Pago de contado"
    # Pagado de contado: no aparece en la cartera
    assert client.get(f"{API}/cartera", headers=headers).json() == []


def test_un_ocasional_a_credito_sigue_rechazado(client, base_datos):
    headers, _, _, viaje = escenario(client, base_datos)

    r = intentar_servicio(
        client, headers, viaje["id"], cliente_nombre="Fulano de Tal", lineas=[TOMATE, QUESO],
    )
    assert r.status_code == 422
    assert "contado" in detalle_error(r)

    # Sin cliente tampoco
    r = intentar_servicio(client, headers, viaje["id"], lineas=[TOMATE, QUESO])
    assert r.status_code == 422
    assert "cliente" in detalle_error(r)


def test_credito_a_cliente_del_directorio_con_abonos_y_cartera(client, base_datos):
    headers, _, cliente, viaje = escenario(client, base_datos)
    servicio = crear_servicio(
        client, headers, viaje["id"], cliente_id=cliente["id"], lineas=[TOMATE, QUESO],
    )

    r = abonar(client, headers, servicio["id"], fecha="2026-07-12", valor="1000000")
    assert r.status_code == 200, r.text
    abonado = r.json()
    assert abonado["estado"] == "parcial" and D(abonado["saldo"]) == D("36000")
    assert len(abonado["lineas"]) == 2  # el abono no toca las líneas

    # La cartera por cliente suma el valor del servicio (no las líneas por su lado)...
    cartera = client.get(f"{API}/cartera", headers=headers).json()
    assert len(cartera) == 1
    assert D(cartera[0]["total_facturado"]) == D("1036000")
    assert D(cartera[0]["saldo"]) == D("36000")
    # ...y su detalle trae los productos de cada servicio
    detalle = client.get(
        f"{API}/cartera/detalle?cliente_id={cliente['id']}", headers=headers
    ).json()
    assert [s["descripcion"] for s in detalle["servicios"]] == ["Tomate + Queso"]
    assert [x["descripcion"] for x in detalle["servicios"][0]["lineas"]] == ["Tomate", "Queso"]
    assert D(detalle["saldo"]) == D("36000")


def test_interno_con_lineas_se_rechaza(client, base_datos):
    headers, _, cliente, viaje = escenario(client, base_datos)

    r = intentar_servicio(
        client, headers, viaje["id"], es_interno=True, lineas=[QUESO],
    )
    assert r.status_code == 422
    assert "queso propio" in detalle_error(r)
    assert "varios productos" in detalle_error(r)

    # Un servicio interno sin líneas sigue exactamente como hoy
    interno = crear_servicio(client, headers, viaje["id"], es_interno=True, kilos="20")
    assert interno["estado"] == "interno" and D(interno["valor_total"]) == D("24000")
    assert interno["lineas"] == []

    # Y no se le pueden poner líneas editándolo, ni volver interno uno que ya las tiene
    r = client.put(ruta_servicio(viaje, interno), json={"lineas": [QUESO]}, headers=headers)
    assert r.status_code == 422 and "varios productos" in detalle_error(r)
    con_lineas = crear_servicio(
        client, headers, viaje["id"], cliente_id=cliente["id"], lineas=[TOMATE, QUESO],
    )
    r = client.put(ruta_servicio(viaje, con_lineas), json={"es_interno": True}, headers=headers)
    assert r.status_code == 422 and "varios productos" in detalle_error(r)
    # El servicio con líneas quedó como estaba
    detalle = client.get(f"{API}/viajes/{viaje['id']}", headers=headers).json()
    guardado = next(s for s in detalle["servicios"] if s["id"] == con_lineas["id"])
    assert guardado["es_interno"] is False and len(guardado["lineas"]) == 2


# ===================================================================== editar
def test_editar_con_lineas_reemplaza_todas_las_lineas(client, base_datos, db_session):
    headers, _, cliente, viaje = escenario(client, base_datos)
    servicio = crear_servicio(
        client, headers, viaje["id"], cliente_id=cliente["id"], lineas=[TOMATE, QUESO],
    )
    ids_viejos = {x["id"] for x in servicio["lineas"]}
    assert lineas_en_la_base(db_session) == 2

    r = client.put(
        ruta_servicio(viaje, servicio), headers=headers,
        json={"lineas": [
            linea("Cuajada", "kg", "10", "2000"),
            linea("Plátano", "bulto", "5", "30000"),
            linea("Trasteo", "fijo", "1", "50000"),
        ]},
    )
    assert r.status_code == 200, r.text
    editado = r.json()

    assert [(x["orden"], x["descripcion"]) for x in editado["lineas"]] == [
        (1, "Cuajada"), (2, "Plátano"), (3, "Trasteo"),
    ]
    assert D(editado["valor_total"]) == D("220000")  # 20.000 + 150.000 + 50.000
    assert D(editado["kilos"]) == D("10")
    assert editado["tarifa_kilo"] is None and editado["tipo_cobro"] == "precio_fijo"
    assert editado["descripcion"] == "Cuajada + Plátano + Trasteo"
    assert {x["id"] for x in editado["lineas"]}.isdisjoint(ids_viejos)
    # En la base quedan SOLO las nuevas: no se acumulan las viejas
    assert lineas_en_la_base(db_session) == 3
    db_session.expire_all()
    assert lineas_en_la_base(db_session, editado["id"]) == 3

    # Mandar menos líneas también reemplaza: una sola en kg lo vuelve "por kilo"
    r = client.put(
        ruta_servicio(viaje, servicio), json={"lineas": [linea("Queso", "kg", "38", "1200")]},
        headers=headers,
    )
    assert r.status_code == 200, r.text
    assert r.json()["tipo_cobro"] == "por_kilo"
    assert D(r.json()["tarifa_kilo"]) == D("1200") and D(r.json()["valor_total"]) == D("45600")
    assert lineas_en_la_base(db_session) == 1


def test_un_servicio_de_antes_se_puede_pasar_a_varios_productos(client, base_datos):
    headers, _, cliente, viaje = escenario(client, base_datos)
    viejo = crear_servicio(client, headers, viaje["id"], cliente_id=cliente["id"], kilos="38")
    assert viejo["lineas"] == []

    r = client.put(
        ruta_servicio(viaje, viejo), json={"lineas": [TOMATE, QUESO]}, headers=headers,
    )
    assert r.status_code == 200, r.text
    assert D(r.json()["valor_total"]) == D("1036000") and len(r.json()["lineas"]) == 2
    assert r.json()["estado"] == "pendiente"


def test_editar_no_deja_bajar_el_total_por_debajo_de_lo_abonado(client, base_datos):
    headers, _, cliente, viaje = escenario(client, base_datos)
    servicio = crear_servicio(
        client, headers, viaje["id"], cliente_id=cliente["id"], lineas=[TOMATE, QUESO],
    )
    r = abonar(client, headers, servicio["id"], fecha="2026-07-12", valor="1000000")
    assert r.status_code == 200, r.text

    # Dejar solo el queso ($36.000) está por debajo de los $1.000.000 ya recibidos
    r = client.put(ruta_servicio(viaje, servicio), json={"lineas": [QUESO]}, headers=headers)
    assert r.status_code == 422
    assert "abonado" in detalle_error(r)
    # Nada cambió: siguen las dos líneas y el mismo total
    detalle = client.get(f"{API}/viajes/{viaje['id']}", headers=headers).json()
    guardado = detalle["servicios"][0]
    assert len(guardado["lineas"]) == 2 and D(guardado["valor_total"]) == D("1036000")

    # Subir el total sí se puede: recalcula el estado con lo ya abonado
    r = client.put(
        ruta_servicio(viaje, servicio), headers=headers,
        json={"lineas": [linea("Tomate", "caja", "250", "5000"), QUESO]},
    )
    assert r.status_code == 200, r.text
    assert D(r.json()["valor_total"]) == D("1286000")
    assert r.json()["estado"] == "parcial" and D(r.json()["saldo"]) == D("286000")

    # Quedar justo en lo abonado lo deja pagado
    r = client.put(
        ruta_servicio(viaje, servicio), headers=headers,
        json={"lineas": [linea("Tomate", "caja", "200", "5000")]},
    )
    assert r.status_code == 200, r.text
    assert r.json()["estado"] == "pagada" and D(r.json()["saldo"]) == D("0")


def test_editar_por_los_campos_viejos_un_servicio_con_lineas_se_rechaza(client, base_datos):
    headers, _, cliente, viaje = escenario(client, base_datos)
    servicio = crear_servicio(
        client, headers, viaje["id"], cliente_id=cliente["id"], lineas=[TOMATE, QUESO],
    )

    for campos in (
        {"tipo_cobro": "por_kilo"}, {"tipo_cobro": "precio_fijo"}, {"kilos": "50"},
        {"tarifa_kilo": "1300"}, {"valor_total": "500000"}, {"descripcion": "Otra cosa"},
        {"observaciones": "ok", "kilos": "50"},  # mezclado con algo permitido: igual se rechaza
    ):
        r = client.put(ruta_servicio(viaje, servicio), json=campos, headers=headers)
        assert r.status_code == 422, (campos, r.text)
        assert "varios productos" in detalle_error(r)
        assert "lista de productos" in detalle_error(r)

    # Nada se movió
    detalle = client.get(f"{API}/viajes/{viaje['id']}", headers=headers).json()
    guardado = detalle["servicios"][0]
    assert D(guardado["valor_total"]) == D("1036000") and D(guardado["kilos"]) == D("30")
    assert guardado["observaciones"] is None and len(guardado["lineas"]) == 2


def test_editar_solo_observaciones_cliente_o_sentido_conserva_las_lineas(
    client, base_datos, db_session
):
    headers, _, cliente, viaje = escenario(client, base_datos)
    otro = crear_cliente(client, headers, nombre="Otro Cliente")
    servicio = crear_servicio(
        client, headers, viaje["id"], cliente_id=cliente["id"], lineas=[TOMATE, QUESO],
    )

    r = client.put(
        ruta_servicio(viaje, servicio), headers=headers,
        json={"observaciones": "Entregar antes de las 8", "sentido": "regreso",
              "cliente_id": otro["id"]},
    )
    assert r.status_code == 200, r.text
    editado = r.json()
    assert editado["observaciones"] == "Entregar antes de las 8"
    assert editado["sentido"] == "regreso" and editado["cliente_id"] == otro["id"]
    # Las líneas y el cobro son los mismos (los MISMOS renglones, no unos recreados)
    assert [x["id"] for x in editado["lineas"]] == [x["id"] for x in servicio["lineas"]]
    assert D(editado["valor_total"]) == D("1036000") and D(editado["kilos"]) == D("30")
    assert editado["tipo_cobro"] == "precio_fijo" and editado["descripcion"] == "Tomate + Queso"
    assert lineas_en_la_base(db_session) == 2

    # Mandar null en los campos de cobro (un formulario que los envía vacíos) no cambia nada
    r = client.put(
        ruta_servicio(viaje, servicio), headers=headers,
        json={"observaciones": "Otra nota", "kilos": None, "valor_total": None},
    )
    assert r.status_code == 200, r.text
    assert D(r.json()["valor_total"]) == D("1036000") and len(r.json()["lineas"]) == 2

    # Con una línea en kg la edición de observaciones tampoco recalcula nada
    una = crear_servicio(
        client, headers, viaje["id"], cliente_id=cliente["id"],
        lineas=[linea("Queso", "kg", "33.33", "3.5")],
    )
    r = client.put(ruta_servicio(viaje, una), json={"observaciones": "x"}, headers=headers)
    assert r.status_code == 200, r.text
    assert D(r.json()["valor_total"]) == D(una["valor_total"]) == D("116.66")
    assert r.json()["tipo_cobro"] == "por_kilo"


def test_un_servicio_sin_lineas_se_edita_igual_que_siempre(client, base_datos):
    """Nada cambió para los fletes de hoy: los campos viejos siguen recalculando."""
    headers, _, cliente, viaje = escenario(client, base_datos)
    servicio = crear_servicio(client, headers, viaje["id"], cliente_id=cliente["id"], kilos="38")

    r = client.put(ruta_servicio(viaje, servicio), json={"kilos": "40"}, headers=headers)
    assert r.status_code == 200, r.text
    assert D(r.json()["valor_total"]) == D("48000") and r.json()["lineas"] == []
    r = client.put(
        ruta_servicio(viaje, servicio), headers=headers,
        json={"tipo_cobro": "precio_fijo", "valor_total": "90000", "descripcion": "Trasteo"},
    )
    assert r.status_code == 200, r.text
    assert D(r.json()["valor_total"]) == D("90000") and r.json()["descripcion"] == "Trasteo"


# ======================================================= eliminar, anular y los totales
def test_eliminar_el_servicio_borra_sus_lineas_y_los_totales_cuadran(
    client, base_datos, db_session
):
    headers, _, cliente, viaje = escenario(client, base_datos)
    con_lineas = crear_servicio(
        client, headers, viaje["id"], cliente_id=cliente["id"], lineas=[TOMATE, QUESO],
    )
    otro = crear_servicio(
        client, headers, viaje["id"], cliente_id=cliente["id"], lineas=[linea("Papa", "bulto", "4", "10000")],
    )
    sin_lineas = crear_servicio(client, headers, viaje["id"], cliente_id=cliente["id"], kilos="38")
    assert lineas_en_la_base(db_session) == 3

    r = client.delete(ruta_servicio(viaje, con_lineas), headers=headers)
    assert r.status_code == 204, r.text

    db_session.expire_all()
    assert lineas_en_la_base(db_session, con_lineas["id"]) == 0
    assert lineas_en_la_base(db_session, otro["id"]) == 1  # las de otro servicio no se tocan
    assert lineas_en_la_base(db_session) == 1
    assert db_session.get(ViajeServicio, UUID(con_lineas["id"])) is None
    detalle = client.get(f"{API}/viajes/{viaje['id']}", headers=headers).json()
    assert {s["id"] for s in detalle["servicios"]} == {otro["id"], sin_lineas["id"]}
    # 40.000 de los bultos + 45.600 del servicio por kilo
    assert D(detalle["total_ingresos"]) == D("85600")
    assert D(detalle["saldo_cartera"]) == D("85600")
    resumen = client.get(
        f"{API}/resumen-mensual?desde=2026-07-01&hasta=2026-07-31", headers=headers
    ).json()
    assert D(resumen["total_ingresos"]) == D("85600") and D(resumen["por_cobrar"]) == D("85600")
    assert D(resumen["kilos_transportados"]) == D("38")

    # Con abonos no se elimina, con líneas o sin ellas
    r = abonar(client, headers, otro["id"], fecha="2026-07-12", valor="1000")
    assert r.status_code == 200, r.text
    r = client.delete(ruta_servicio(viaje, otro), headers=headers)
    assert r.status_code == 422 and "abonos" in detalle_error(r)
    assert lineas_en_la_base(db_session, otro["id"]) == 1


def test_anular_el_servicio_lo_saca_de_los_totales(client, base_datos):
    headers, _, cliente, viaje = escenario(client, base_datos)
    con_lineas = crear_servicio(
        client, headers, viaje["id"], cliente_id=cliente["id"], lineas=[TOMATE, QUESO],
    )
    crear_servicio(client, headers, viaje["id"], cliente_id=cliente["id"], kilos="38")

    r = client.post(f"{ruta_servicio(viaje, con_lineas)}/anular", headers=headers)
    assert r.status_code == 200, r.text
    assert r.json()["estado"] == "anulada" and D(r.json()["saldo"]) == D("0")

    detalle = client.get(f"{API}/viajes/{viaje['id']}", headers=headers).json()
    assert D(detalle["total_ingresos"]) == D("45600")
    assert D(detalle["saldo_cartera"]) == D("45600")
    resumen = client.get(
        f"{API}/resumen-mensual?desde=2026-07-01&hasta=2026-07-31", headers=headers
    ).json()
    assert D(resumen["total_ingresos"]) == D("45600")
    assert D(resumen["kilos_transportados"]) == D("38")  # los 30 kg anulados no cuentan
    assert D(resumen["por_cobrar"]) == D("45600")
    # No se edita un servicio anulado
    r = client.put(ruta_servicio(viaje, con_lineas), json={"lineas": [QUESO]}, headers=headers)
    assert r.status_code == 422 and "anulado" in detalle_error(r)


def test_anular_o_eliminar_el_viaje_con_servicios_de_varias_lineas(client, base_datos, db_session):
    headers, _, cliente, viaje = escenario(client, base_datos)
    crear_servicio(
        client, headers, viaje["id"], cliente_id=cliente["id"], lineas=[TOMATE, QUESO],
    )
    r = client.post(f"{API}/viajes/{viaje['id']}/anular", headers=headers)
    assert r.status_code == 200, r.text
    assert r.json()["servicios"][0]["estado"] == "anulada"
    resumen = client.get(
        f"{API}/resumen-mensual?desde=2026-07-01&hasta=2026-07-31", headers=headers
    ).json()
    assert D(resumen["total_ingresos"]) == D("0") and D(resumen["por_cobrar"]) == D("0")
    assert client.get(f"{API}/cartera", headers=headers).json() == []


# ============================================================== lo que lee el tablero
def test_el_detalle_del_viaje_trae_las_lineas_en_el_orden_dado(client, base_datos):
    headers, _, cliente, viaje = escenario(client, base_datos)
    en_orden = [
        linea("Zanahoria", "bulto", "3", "20000"),
        linea("Aguacate", "caja", "40", "35000"),
        linea("Queso", "kg", "30", "1200"),
        linea("Trasteo", "fijo", "1", "100000"),
    ]
    crear_servicio(client, headers, viaje["id"], cliente_id=cliente["id"], lineas=en_orden)
    # Y uno de los de antes, sin líneas
    crear_servicio(client, headers, viaje["id"], cliente_id=cliente["id"], kilos="38")

    detalle = client.get(f"{API}/viajes/{viaje['id']}", headers=headers).json()
    con_lineas, sin_lineas = detalle["servicios"]
    # El orden es el recibido, NO el alfabético ni el del valor
    assert [x["descripcion"] for x in con_lineas["lineas"]] == [
        "Zanahoria", "Aguacate", "Queso", "Trasteo",
    ]
    assert [x["orden"] for x in con_lineas["lineas"]] == [1, 2, 3, 4]
    assert [x["unidad"] for x in con_lineas["lineas"]] == ["bulto", "caja", "kg", "fijo"]
    assert set(con_lineas["lineas"][0]) == {
        "id", "orden", "descripcion", "unidad", "cantidad", "precio_unitario", "valor",
    }
    # Los servicios sin líneas devuelven una lista vacía, no la llave ausente ni null
    assert sin_lineas["lineas"] == []
    # El valor total del flete es la suma de sus líneas
    assert D(con_lineas["valor_total"]) == sum(D(x["valor"]) for x in con_lineas["lineas"])
    # Y vuelve a salir igual en las respuestas de editar y de abonar
    r = abonar(client, headers, con_lineas["id"], fecha="2026-07-12", valor="1000")
    assert [x["descripcion"] for x in r.json()["lineas"]] == [
        "Zanahoria", "Aguacate", "Queso", "Trasteo",
    ]


def test_el_tablero_cuenta_los_kilos_solo_de_las_lineas_en_kg(client, base_datos):
    """`kilos_transportados` (resumen) y `kilos` (análisis) suman solo lo que es kg: las
    cajas valen plata pero no pesan. La plata sí suma TODO el flete."""
    headers, _, cliente, viaje = escenario(client, base_datos)
    crear_servicio(client, headers, viaje["id"], cliente_id=cliente["id"], lineas=[TOMATE, QUESO])
    crear_servicio(client, headers, viaje["id"], cliente_id=cliente["id"], kilos="38")
    crear_servicio(client, headers, viaje["id"], es_interno=True, kilos="20")

    rango = "desde=2026-07-01&hasta=2026-07-31"
    resumen = client.get(f"{API}/resumen-mensual?{rango}", headers=headers).json()
    assert D(resumen["kilos_transportados"]) == D("88")  # 30 + 38 + 20 (interno)
    assert D(resumen["ingresos_terceros"]) == D("1081600")  # 1.036.000 + 45.600
    assert D(resumen["ingresos_internos"]) == D("24000")
    assert D(resumen["total_ingresos"]) == D("1105600")

    analisis = client.get(f"{API}/analisis?{rango}", headers=headers).json()
    assert D(analisis["viajes"][0]["kilos"]) == D("88")
    assert D(analisis["viajes"][0]["total_ingresos"]) == D("1105600")
    clientes = {c["cliente_nombre"]: c for c in analisis["clientes"]}
    assert D(clientes["Alba Ricaute"]["kilos"]) == D("68")  # 30 + 38
    assert D(clientes["Alba Ricaute"]["facturado"]) == D("1081600")
    assert clientes["Alba Ricaute"]["servicios"] == 2
    # La suma de lo facturado a los clientes es el total de ingresos del resumen
    assert sum(D(c["facturado"]) for c in analisis["clientes"]) == D(resumen["total_ingresos"])


# =================================================================== aislamiento
def test_otra_empresa_no_puede_tocar_el_servicio_ni_sus_lineas(client, base_datos, db_session):
    headers_a, _, cliente_a, viaje = escenario(client, base_datos, "admin.a")
    headers_b = auth_headers(client, "admin.b")
    servicio = crear_servicio(
        client, headers_a, viaje["id"], cliente_id=cliente_a["id"], lineas=[TOMATE, QUESO],
    )
    ruta = ruta_servicio(viaje, servicio)

    # B no ve el viaje ni el servicio: todo es 404
    assert client.get(f"{API}/viajes/{viaje['id']}", headers=headers_b).status_code == 404
    r = client.put(ruta, json={"lineas": [linea("Robado", "kg", "1", "1")]}, headers=headers_b)
    assert r.status_code == 404
    r = client.put(ruta, json={"observaciones": "x"}, headers=headers_b)
    assert r.status_code == 404
    assert client.delete(ruta, headers=headers_b).status_code == 404
    assert client.post(f"{ruta}/anular", headers=headers_b).status_code == 404
    assert abonar(client, headers_b, servicio["id"], fecha="2026-07-12", valor="1000").status_code == 404
    r = client.post(
        f"{API}/viajes/{viaje['id']}/servicios", headers=headers_b,
        json={"cliente_nombre": "Don Pedro", "lineas": [QUESO], "pagado_de_contado": True},
    )
    assert r.status_code == 404

    # Y B tampoco puede cobrarle a un cliente de A con líneas propias en un viaje suyo
    vehiculo_b = crear_vehiculo(client, headers_b, placa="XYZ789")
    viaje_b = crear_viaje(client, headers_b, vehiculo_b["id"])
    r = intentar_servicio(
        client, headers_b, viaje_b["id"], cliente_id=cliente_a["id"], lineas=[QUESO],
    )
    assert r.status_code == 404
    assert client.get(f"{API}/cartera", headers=headers_b).json() == []

    # Lo de A quedó intacto, con sus dos líneas
    db_session.expire_all()
    assert lineas_en_la_base(db_session, servicio["id"]) == 2
    detalle = client.get(f"{API}/viajes/{viaje['id']}", headers=headers_a).json()
    assert D(detalle["servicios"][0]["valor_total"]) == D("1036000")
    assert [x["descripcion"] for x in detalle["servicios"][0]["lineas"]] == ["Tomate", "Queso"]


# ===================================================================== la bitácora
def _bitacora(db_session, servicio_id) -> list[Auditoria]:
    db_session.expire_all()
    return list(db_session.scalars(
        select(Auditoria)
        .where(Auditoria.entidad == "ViajeServicio", Auditoria.entidad_id == UUID(servicio_id))
        .order_by(Auditoria.created_at)
    ).all())


def test_el_cambio_de_lineas_queda_en_la_bitacora_del_servicio(client, base_datos, db_session):
    headers, _, cliente, viaje = escenario(client, base_datos)
    servicio = crear_servicio(
        client, headers, viaje["id"], cliente_id=cliente["id"], lineas=[TOMATE, QUESO],
    )
    r = client.put(
        ruta_servicio(viaje, servicio), json={"lineas": [linea("Cuajada", "kg", "10", "2000")]},
        headers=headers,
    )
    assert r.status_code == 200, r.text
    r = client.delete(ruta_servicio(viaje, servicio), headers=headers)
    assert r.status_code == 204, r.text

    crear, editar, eliminar = _bitacora(db_session, servicio["id"])
    assert (crear.accion, editar.accion, eliminar.accion) == ("crear", "editar", "eliminar")
    # Al crear: las dos líneas, con su valor
    assert [(x["descripcion"], x["unidad"], x["valor"]) for x in crear.despues["lineas"]] == [
        ("Tomate", "caja", 1000000.0), ("Queso", "kg", 36000.0),
    ]
    assert crear.despues["valor_total"] == 1036000.0
    # Al editar: lo de antes y lo de después, en el MISMO renglón
    assert [x["descripcion"] for x in editar.antes["lineas"]] == ["Tomate", "Queso"]
    assert [x["descripcion"] for x in editar.despues["lineas"]] == ["Cuajada"]
    assert editar.antes["valor_total"] == 1036000.0 and editar.despues["valor_total"] == 20000.0
    # Al eliminar: lo que se borró
    assert [x["descripcion"] for x in eliminar.antes["lineas"]] == ["Cuajada"]


def test_la_bitacora_de_un_servicio_sin_lineas_no_cambia(client, base_datos, db_session):
    headers, _, cliente, viaje = escenario(client, base_datos)
    servicio = crear_servicio(client, headers, viaje["id"], cliente_id=cliente["id"], kilos="38")
    r = client.put(ruta_servicio(viaje, servicio), json={"kilos": "40"}, headers=headers)
    assert r.status_code == 200, r.text

    crear, editar = _bitacora(db_session, servicio["id"])
    for renglon in (crear.despues, editar.antes, editar.despues):
        assert "lineas" not in renglon  # ni una llave de más en lo que ya se guardaba
    assert editar.antes["kilos"] == 38.0 and editar.despues["kilos"] == 40.0


# ============================================ ingresos_sin_kilos (indicadores por kilo)
RANGO_JULIO = "desde=2026-07-01&hasta=2026-07-31"


def _resumen(client, headers, rango=RANGO_JULIO, vehiculo_id=None) -> dict:
    extra = f"&vehiculo_id={vehiculo_id}" if vehiculo_id else ""
    r = client.get(f"{API}/resumen-mensual?{rango}{extra}", headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


def test_ingresos_sin_kilos_vale_cero_si_todo_es_kg_o_no_hay_lineas(client, base_datos):
    headers, _, cliente, viaje = escenario(client, base_datos)

    # Sin servicios
    assert D(_resumen(client, headers)["ingresos_sin_kilos"]) == D("0")

    # Un servicio de los de antes, uno de una línea en kg y uno con dos líneas en kg
    crear_servicio(client, headers, viaje["id"], cliente_id=cliente["id"], kilos="38")
    crear_servicio(
        client, headers, viaje["id"], cliente_id=cliente["id"],
        lineas=[linea("Queso", "kg", "20", "1500")],
    )
    crear_servicio(
        client, headers, viaje["id"], cliente_id=cliente["id"],
        lineas=[linea("Queso", "kg", "30", "1200"), linea("Cuajada", "kg", "12.5", "900")],
    )

    resumen = _resumen(client, headers)
    assert D(resumen["ingresos_sin_kilos"]) == D("0")
    # Y la plata sí está: 45.600 + 30.000 + 47.250
    assert D(resumen["ingresos_terceros"]) == D("122850")
    assert D(resumen["kilos_transportados"]) == D("100.5")  # 38 + 20 + 42,5


def test_ingresos_sin_kilos_suma_el_servicio_mixto_y_el_de_solo_cajas(client, base_datos):
    headers, _, cliente, viaje = escenario(client, base_datos)

    # Mixto kg + caja: cuenta el valor ENTERO del servicio ($1.036.000)
    crear_servicio(client, headers, viaje["id"], cliente_id=cliente["id"], lineas=[TOMATE, QUESO])
    # Solo cajas, solo un bulto y solo un valor fijo: $1.000.000, $40.000 y $250.000
    crear_servicio(client, headers, viaje["id"], cliente_id=cliente["id"], lineas=[TOMATE])
    crear_servicio(
        client, headers, viaje["id"], cliente_id=cliente["id"],
        lineas=[linea("Papa", "bulto", "4", "10000")],
    )
    crear_servicio(
        client, headers, viaje["id"], cliente_id=cliente["id"],
        lineas=[linea("Trasteo", "fijo", "1", "250000")],
    )
    # Y los que NO cuentan: uno por kilo de los de antes y uno de una línea en kg
    crear_servicio(client, headers, viaje["id"], cliente_id=cliente["id"], kilos="38")
    crear_servicio(
        client, headers, viaje["id"], cliente_id=cliente["id"],
        lineas=[linea("Queso", "kg", "10", "1000")],
    )

    resumen = _resumen(client, headers)
    # 1.036.000 + 1.000.000 + 40.000 + 250.000
    assert D(resumen["ingresos_sin_kilos"]) == D("2326000")
    # Es un pedazo de los ingresos de terceros, que suman además 45.600 + 10.000
    assert D(resumen["ingresos_terceros"]) == D("2381600")
    assert D(resumen["ingresos_sin_kilos"]) <= D(resumen["ingresos_terceros"])
    # Los kilos son solo los de las líneas en kg: 30 + 38 + 10
    assert D(resumen["kilos_transportados"]) == D("78")


def test_ingresos_sin_kilos_se_suma_en_decimal_exacto(client, base_datos):
    """Centavo por centavo: tres servicios con cajas a 33,33 × 3,5 y 7 × 0,33 no dejan la
    deriva que dejaría sumar floats."""
    headers, _, cliente, viaje = escenario(client, base_datos)
    for _ in range(3):
        crear_servicio(
            client, headers, viaje["id"], cliente_id=cliente["id"],
            lineas=[
                linea("Cajas", "caja", "33.33", "3.5"), linea("Unidades", "unidad", "7", "0.33"),
            ],
        )
    # 3 × (116,66 + 2,31) = 356,91
    assert D(_resumen(client, headers)["ingresos_sin_kilos"]) == D("356.91")


def test_ingresos_sin_kilos_no_cuenta_anulados_eliminados_ni_internos(client, base_datos):
    headers, vehiculo, cliente, viaje = escenario(client, base_datos)
    crear_servicio(
        client, headers, viaje["id"], cliente_id=cliente["id"],
        lineas=[linea("Papa", "bulto", "4", "10000")],
    )
    anulado = crear_servicio(
        client, headers, viaje["id"], cliente_id=cliente["id"], lineas=[TOMATE, QUESO],
    )
    eliminado = crear_servicio(
        client, headers, viaje["id"], cliente_id=cliente["id"], lineas=[TOMATE],
    )
    crear_servicio(client, headers, viaje["id"], es_interno=True, kilos="20")  # queso propio
    assert D(_resumen(client, headers)["ingresos_sin_kilos"]) == D("2076000")

    r = client.post(f"{ruta_servicio(viaje, anulado)}/anular", headers=headers)
    assert r.status_code == 200, r.text
    r = client.delete(ruta_servicio(viaje, eliminado), headers=headers)
    assert r.status_code == 204, r.text

    resumen = _resumen(client, headers)
    assert D(resumen["ingresos_sin_kilos"]) == D("40000")  # solo queda el bulto de papa
    assert D(resumen["ingresos_terceros"]) == D("40000")
    assert D(resumen["ingresos_internos"]) == D("24000")  # el interno no entra en el campo nuevo

    # Un viaje anulado entero tampoco cuenta
    otro = crear_viaje(client, headers, vehiculo["id"], fecha_salida="2026-07-20")
    crear_servicio(client, headers, otro["id"], cliente_id=cliente["id"], lineas=[TOMATE])
    assert D(_resumen(client, headers)["ingresos_sin_kilos"]) == D("1040000")
    r = client.post(f"{API}/viajes/{otro['id']}/anular", headers=headers)
    assert r.status_code == 200, r.text
    assert D(_resumen(client, headers)["ingresos_sin_kilos"]) == D("40000")


def test_ingresos_sin_kilos_respeta_las_fechas_y_el_vehiculo(client, base_datos):
    headers, vehiculo, cliente, viaje_julio = escenario(client, base_datos)  # sale el 2026-07-10
    segundo = crear_vehiculo(client, headers, placa="XYZ789")
    viaje_agosto = crear_viaje(client, headers, vehiculo["id"], fecha_salida="2026-08-15")
    viaje_otro_vehiculo = crear_viaje(client, headers, segundo["id"], fecha_salida="2026-07-12")

    crear_servicio(  # 1.000.000
        client, headers, viaje_julio["id"], cliente_id=cliente["id"], lineas=[TOMATE],
    )
    crear_servicio(  # 40.000
        client, headers, viaje_agosto["id"], cliente_id=cliente["id"],
        lineas=[linea("Papa", "bulto", "4", "10000")],
    )
    crear_servicio(  # 250.000
        client, headers, viaje_otro_vehiculo["id"], cliente_id=cliente["id"],
        lineas=[linea("Trasteo", "fijo", "1", "250000")],
    )

    # Por fechas: julio trae el tomate y el trasteo; agosto, solo la papa
    assert D(_resumen(client, headers)["ingresos_sin_kilos"]) == D("1250000")
    agosto = "desde=2026-08-01&hasta=2026-08-31"
    assert D(_resumen(client, headers, agosto)["ingresos_sin_kilos"]) == D("40000")
    todo = "desde=2026-07-01&hasta=2026-08-31"
    assert D(_resumen(client, headers, todo)["ingresos_sin_kilos"]) == D("1290000")
    septiembre = "desde=2026-09-01&hasta=2026-09-30"
    assert D(_resumen(client, headers, septiembre)["ingresos_sin_kilos"]) == D("0")
    # Los límites del rango incluyen el día de salida
    dia = "desde=2026-07-10&hasta=2026-07-10"
    assert D(_resumen(client, headers, dia)["ingresos_sin_kilos"]) == D("1000000")

    # Por vehículo
    primero = _resumen(client, headers, todo, vehiculo["id"])
    assert D(primero["ingresos_sin_kilos"]) == D("1040000")
    assert D(_resumen(client, headers, todo, segundo["id"])["ingresos_sin_kilos"]) == D("250000")
    # Y con vehículo + fechas a la vez
    assert D(_resumen(client, headers, agosto, vehiculo["id"])["ingresos_sin_kilos"]) == D("40000")
    assert D(_resumen(client, headers, agosto, segundo["id"])["ingresos_sin_kilos"]) == D("0")


def test_ingresos_sin_kilos_no_mezcla_empresas(client, base_datos):
    headers_a, vehiculo_a, cliente_a, viaje_a = escenario(client, base_datos, "admin.a")
    headers_b = auth_headers(client, "admin.b")
    vehiculo_b = crear_vehiculo(client, headers_b, placa="XYZ789")
    cliente_b = crear_cliente(client, headers_b, nombre="Cliente de B")
    viaje_b = crear_viaje(client, headers_b, vehiculo_b["id"])

    crear_servicio(
        client, headers_a, viaje_a["id"], cliente_id=cliente_a["id"], lineas=[TOMATE, QUESO],
    )
    crear_servicio(
        client, headers_b, viaje_b["id"], cliente_id=cliente_b["id"],
        lineas=[linea("Papa", "bulto", "4", "10000")],
    )

    assert D(_resumen(client, headers_a)["ingresos_sin_kilos"]) == D("1036000")
    assert D(_resumen(client, headers_b)["ingresos_sin_kilos"]) == D("40000")
    # B no puede pedir el resumen con el vehículo de A: es 404, no una suma ajena
    r = client.get(
        f"{API}/resumen-mensual?{RANGO_JULIO}&vehiculo_id={vehiculo_a['id']}", headers=headers_b
    )
    assert r.status_code == 404
