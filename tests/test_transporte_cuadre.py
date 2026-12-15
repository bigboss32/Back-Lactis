"""CUADRAR LA CAJA DE LA TURBO CON EL BANCO: lo que pidió el dueño.

"Acabo de tomar la turbo, me pasaron datos y en mi cuenta de banco no está la misma
cantidad de dinero que dice lo que llevo anotado: hay que poner algo para cuadrar la caja
con la realidad". Decidió: la diferencia SOLO cuadra la caja. No cambia la utilidad de los
viajes ni las deudas; queda anotada aparte como "Ajuste para cuadrar con el banco", con su
explicación, y se ve en el movimiento de la caja.

Se mide, con cifras escritas a mano y con centavos (el dueño las verifica con calculadora):

  · el cuadre deja la caja de ESE vehículo, al cierre de la fecha, en lo que hay en el banco
    (al centavo), y todo lo de después se corre en la misma diferencia;
  · si la caja ya cuadra, si cambió mientras el usuario miraba, si la fecha es futura, si
    el vehículo no es de la empresa o si ya hay un cuadre de un día posterior (lo dejaría
    descuadrado), no se anota nada;
  · las deudas, la utilidad, el análisis y el resumen no se mueven ni un peso: la posición
    neta solo cambia por la caja;
  · el flujo del período y la serie de las gráficas llevan el ajuste en su renglón y todo
    desglose suma EXACTO la cifra grande;
  · el POST de movimientos de siempre no crea ajustes, y borrar uno deja la caja como antes.

EL ESCENARIO (noviembre de 2026, una turbo recibida con los datos de otra persona):

    préstamo de la quesera   04/11   $500.000,00
    viaje 05/11  conductor Yojan, pago $200.000,00 (sale de la caja ese día)
        flete de contado (Don Pedro)    100 kg × $1.200   $120.000,00 → cobrado 05/11
        flete a crédito (Alba Ricaute)   50 kg × $1.200    $60.000,00 → abono $20.000 el 12/11
        combustible   $150.000,00   paga la caja
        peajes         $30.000,00   paga el chofer (la turbo le queda debiendo a Yojan)
    aporte de la quesera     06/11    $12.345,67
    retiro                   20/11    $50.000,00

LO QUE DICE LACTIS ANTES DE CUADRAR:

    caja al 10/11   120.000 + 500.000 + 12.345,67 − 150.000 − 200.000      = 282.345,67
    caja al 30/11   282.345,67 + 20.000 (abono) − 50.000 (retiro)          = 252.345,67
    deuda           quesera 500.000 + Yojan 30.000                         = 530.000,00
    por cobrar      al 10/11: 60.000         al 30/11: 60.000 − 20.000     =  40.000,00
    posición 30/11  252.345,67 + 40.000 − 530.000                          = −237.654,33
    utilidad viaje  (120.000 + 60.000) − (150.000 + 30.000 + 200.000)      = −200.000,00

CUADRE CON FALTANTE: el 10/11 en el banco había $250.000,00

    diferencia      250.000,00 − 282.345,67 = −32.345,67  → ajuste que SALE $32.345,67
    caja al 10/11   250.000,00 (= lo del banco, al centavo)
    caja al 30/11   250.000,00 + 20.000 − 50.000                           = 220.000,00
    posición 30/11  220.000 + 40.000 − 530.000 = −270.000,00 (baja 32.345,67: solo la caja)
    flujo 1–30/11   entradas 140.000 + 500.000 + 12.345,67 + 0 de ajustes   = 652.345,67
                    salidas  150.000 + 200.000 + 50.000 + 32.345,67 ajuste = 432.345,67
                    caja_final 0 + 652.345,67 − 432.345,67                 = 220.000,00

CUADRE CON SOBRANTE: el 10/11 en el banco había $300.000,50

    diferencia      300.000,50 − 282.345,67 = +17.654,83  → ajuste que ENTRA $17.654,83
    caja al 10/11   300.000,50;   al 30/11: 300.000,50 + 20.000 − 50.000   = 270.000,50
    y si el 30/11 el banco dice $269.999,99: otro ajuste que SALE $0,51
    flujo 1–30/11   entradas 652.345,67 + 17.654,83                        = 670.000,50
                    salidas  400.000,00 + 0,51                             = 400.000,51
                    caja_final 670.000,50 − 400.000,51                     = 269.999,99
"""
import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.core.context import RequestContext
from app.core.exceptions import BusinessError
from app.core.fechas import hoy_colombia
from app.modules.auditoria.models import Auditoria
from app.modules.transporte.caja_repository import Hecho
from app.modules.transporte.caja_service import (
    CajaTurboService,
    MovimientoTurboService,
    efecto_en_caja,
    efecto_en_deuda,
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
from tests.test_transporte_caja import escenario as escenario_de_julio
from tests.test_transporte_caja import gasto_de_viaje, movimiento
from tests.test_zzaudit_puertas_por_rol import usuario_con_rol

D = Decimal
CUADRE = f"{API}/caja/cuadre"
NOVIEMBRE = "desde=2026-11-01&hasta=2026-11-30"
EL_10 = "2026-11-10"
EL_30 = "2026-11-30"

CAJA_AL_10 = D("282345.67")
CAJA_AL_30 = D("252345.67")


# ================================================================== ayudas
def escenario(client, headers) -> dict:
    """El escenario del encabezado, armado por la API como lo haría el dueño."""
    vehiculo = crear_vehiculo(client, headers)
    cliente = crear_cliente(client, headers)
    r = movimiento(client, headers, vehiculo["id"], "prestamo", "500000.00", "2026-11-04")
    assert r.status_code == 201, r.text
    viaje = crear_viaje(
        client, headers, vehiculo["id"], fecha_salida="2026-11-05",
        conductor_nombre="Yojan", pago_conductor="200000",
    )
    crear_servicio(
        client, headers, viaje["id"], cliente_nombre="Don Pedro", kilos="100",
        pagado_de_contado=True,
    )
    credito = crear_servicio(client, headers, viaje["id"], cliente_id=cliente["id"], kilos="50")
    r = abonar(client, headers, credito["id"], fecha="2026-11-12", valor="20000")
    assert r.status_code == 200, r.text
    gasto_de_viaje(client, headers, viaje["id"], "combustible", 150000, fecha="2026-11-05")
    gasto_de_viaje(
        client, headers, viaje["id"], "peajes", 30000, fecha="2026-11-05", pagado_por="conductor"
    )
    for tipo, valor, fecha in (("aporte", "12345.67", "2026-11-06"), ("retiro", "50000.00", "2026-11-20")):
        r = movimiento(client, headers, vehiculo["id"], tipo, valor, fecha)
        assert r.status_code == 201, r.text
    return {"vehiculo": vehiculo, "viaje": viaje, "cliente": cliente}


def cuadrar(client, headers, vehiculo_id, fecha, saldo_real, caja_vista, **campos):
    payload = {
        "vehiculo_id": vehiculo_id, "fecha": fecha, "saldo_real": str(saldo_real),
        "caja_vista": str(caja_vista), **campos,
    }
    return client.post(CUADRE, json=payload, headers=headers)


def cuadrar_bien(client, headers, vehiculo_id, fecha, saldo_real, caja_vista, **campos) -> dict:
    r = cuadrar(client, headers, vehiculo_id, fecha, saldo_real, caja_vista, **campos)
    assert r.status_code == 201, r.text
    return r.json()


def estado(client, headers, hasta=None, vehiculo_id=None) -> dict:
    params = {}
    if hasta:
        params["hasta"] = hasta
    if vehiculo_id:
        params["vehiculo_id"] = vehiculo_id
    r = client.get(f"{API}/caja/estado", params=params, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


def caja_al(client, headers, hasta=None, vehiculo_id=None) -> Decimal:
    return D(estado(client, headers, hasta, vehiculo_id)["caja"])


def flujo(client, headers, rango=NOVIEMBRE, extra="") -> dict:
    r = client.get(f"{API}/caja?{rango}{extra}", headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


def movimientos(client, headers, consulta="") -> dict:
    r = client.get(f"{API}/caja/movimientos?page_size=100{consulta}", headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


def cuantos_movimientos(client, headers) -> int:
    return movimientos(client, headers)["total"]


def suma(*valores) -> Decimal:
    return sum((D(v) for v in valores), D("0"))


def la_regla_de_oro(c: dict) -> None:
    """Todo desglose del flujo suma EXACTO su total, y la caja final es la inicial más lo
    que entró menos lo que salió, al centavo."""
    e, s = c["entradas"], c["salidas"]
    assert D(e["total"]) == suma(
        e["cobros_fletes"], e["prestamos"], e["aportes"], e["ajustes"],
        e.get("viaticos_devueltos", "0"),
    )
    assert D(s["total"]) == suma(
        s["gastos"], s["pago_conductores"], s["mantenimientos"], s["documentos"],
        s["pagos_deudas"], s["retiros"], s["ajustes"], s.get("viaticos_entregados", "0"),
    )
    assert D(c["variacion"]) == D(e["total"]) - D(s["total"])
    assert D(c["caja_final"]) == D(c["caja_inicial"]) + D(e["total"]) - D(s["total"])
    assert D(c["caja_final"]) == D(c["estado"]["caja"])
    estado_ = c["estado"]
    assert D(estado_["posicion_neta"]) == (
        D(estado_["caja"]) + D(estado_["por_cobrar"])
        + D(estado_.get("viaticos_en_poder", "0")) - D(estado_["total_deuda"])
    )
    serie = c["serie"]
    assert sum((D(p["entradas"]) for p in serie), D("0")) == D(e["total"])
    assert sum((D(p["salidas"]) for p in serie), D("0")) == D(s["total"])
    saldo = D(c["caja_inicial"])
    for punto in serie:
        saldo += D(punto["entradas"]) - D(punto["salidas"])
        assert D(punto["saldo"]) == saldo, punto["periodo"]
    assert D(serie[-1]["saldo"]) == D(c["caja_final"])


# ================================================================== las cifras
def test_el_escenario_antes_de_cuadrar(client, base_datos):
    """La base contra la que se mide todo lo demás."""
    h = auth_headers(client, "admin.a")
    escenario(client, h)
    assert caja_al(client, h, EL_10) == CAJA_AL_10
    assert caja_al(client, h, EL_30) == CAJA_AL_30
    e = estado(client, h, EL_30)
    assert D(e["total_deuda"]) == D("530000.00")
    assert D(e["por_cobrar"]) == D("40000.00")
    assert D(e["posicion_neta"]) == D("-237654.33")
    assert D(estado(client, h, EL_10)["por_cobrar"]) == D("60000.00")


def test_cuadre_con_faltante_deja_la_caja_en_lo_del_banco(client, base_datos):
    h = auth_headers(client, "admin.a")
    datos = escenario(client, h)
    vid = datos["vehiculo"]["id"]

    r = cuadrar_bien(client, h, vid, EL_10, "250000.00", "282345.67")

    # La respuesta, con las cifras escritas con sus dos decimales
    assert r["caja_antes"] == "282345.67"
    assert r["saldo_real"] == "250000.00"
    assert r["diferencia"] == "-32345.67"
    assert r["caja_despues"] == "250000.00"
    m = r["movimiento"]
    assert m["tipo"] == "ajuste_sale"
    assert m["valor"] == "32345.67"
    assert m["fecha"] == EL_10
    assert m["vehiculo_id"] == vid and m["vehiculo_placa"] == "ABC123"
    assert m["contraparte"] == "ninguna" and m["contraparte_nombre"] is None
    assert m["metodo"] == "ajuste"
    assert m["concepto"] == (
        "Ajuste para cuadrar con el banco: en el banco había $250.000 y Lactis decía $282.345,67"
    )

    # La caja al 10/11 es lo del banco al centavo, y lo de después se corre igual
    assert caja_al(client, h, EL_10, vid) == D("250000.00")
    assert caja_al(client, h, EL_10) == D("250000.00")  # sin filtro: hay una sola turbo
    assert caja_al(client, h, "2026-11-09") == CAJA_AL_10  # el día antes, intacta
    assert caja_al(client, h, EL_30) == D("220000.00")
    assert caja_al(client, h) == D("220000.00")  # sin corte: todo lo registrado


def test_cuadre_con_sobrante_mete_la_diferencia_a_la_caja(client, base_datos):
    h = auth_headers(client, "admin.a")
    vid = escenario(client, h)["vehiculo"]["id"]

    r = cuadrar_bien(client, h, vid, EL_10, "300000.50", "282345.67")
    assert r["diferencia"] == "17654.83"
    assert r["caja_despues"] == "300000.50"
    assert r["movimiento"]["tipo"] == "ajuste_entra"
    assert r["movimiento"]["valor"] == "17654.83"
    assert r["movimiento"]["concepto"] == (
        "Ajuste para cuadrar con el banco: en el banco había $300.000,50 y Lactis decía "
        "$282.345,67"
    )
    assert caja_al(client, h, EL_10) == D("300000.50")
    assert caja_al(client, h, EL_30) == D("270000.50")


def test_si_en_el_banco_no_hay_nada_o_la_caja_estaba_en_negativo(client, base_datos):
    h = auth_headers(client, "admin.a")
    vid = escenario(client, h)["vehiculo"]["id"]
    # $0 en el banco: sale toda la caja
    r = cuadrar_bien(client, h, vid, EL_10, "0", "282345.67")
    assert r["movimiento"]["tipo"] == "ajuste_sale" and r["movimiento"]["valor"] == "282345.67"
    assert r["saldo_real"] == "0.00" and r["caja_despues"] == "0.00"
    assert caja_al(client, h, EL_10) == D("0.00")

    # Una turbo que Lactis tiene en negativo y el banco en $0: entra lo que faltaba
    otra = crear_vehiculo(client, h, placa="XYZ789")
    assert movimiento(client, h, otra["id"], "retiro", "100000.00", "2026-11-01").status_code == 201
    r = cuadrar_bien(client, h, otra["id"], EL_10, "0.00", "-100000.00")
    assert r["diferencia"] == "100000.00" and r["movimiento"]["tipo"] == "ajuste_entra"
    assert r["movimiento"]["concepto"].endswith("en el banco había $0 y Lactis decía -$100.000")
    assert caja_al(client, h, EL_10, otra["id"]) == D("0.00")


def test_la_nota_escrita_se_guarda_tal_cual(client, base_datos):
    h = auth_headers(client, "admin.a")
    vid = escenario(client, h)["vehiculo"]["id"]
    nota = "Extracto de Bancolombia del 10 de noviembre"
    r = cuadrar_bien(client, h, vid, EL_10, "250000", "282345.67", concepto=f"  {nota} ")
    assert r["movimiento"]["concepto"] == nota
    # Una nota en blanco es como no escribir nada: va la explicación de siempre
    sin_historia = crear_vehiculo(client, h, placa="VAC100")
    r = cuadrar_bien(client, h, sin_historia["id"], EL_10, "1", "0", concepto="   ")
    assert r["movimiento"]["concepto"] == (
        "Ajuste para cuadrar con el banco: en el banco había $1 y Lactis decía $0"
    )


# ============================================================= lo que no se anota
def test_si_ya_cuadra_no_hay_nada_que_ajustar(client, base_datos):
    h = auth_headers(client, "admin.a")
    vid = escenario(client, h)["vehiculo"]["id"]
    antes = cuantos_movimientos(client, h)
    # Escrita como texto o como número, la cifra es la misma
    for real in ("282345.67", 282345.67):
        r = client.post(
            CUADRE,
            json={"vehiculo_id": vid, "fecha": EL_10, "saldo_real": real,
                  "caja_vista": "282345.67"},
            headers=h,
        )
        assert r.status_code == 422, r.text
        assert r.json()["error"]["detail"] == (
            "La caja ya cuadra con el banco al 10/11/2026: no hay nada que ajustar"
        )
    assert cuantos_movimientos(client, h) == antes
    assert caja_al(client, h, EL_10) == CAJA_AL_10


def test_si_la_caja_cambio_mientras_cuadraba_no_se_guarda(client, base_datos):
    """El usuario vio $282.345,67 y escribió lo del banco. Mientras tanto alguien registró
    un gasto del 08/11: la diferencia que aprobó ya no es la que se anotaría."""
    h = auth_headers(client, "admin.a")
    datos = escenario(client, h)
    vid = datos["vehiculo"]["id"]
    antes = cuantos_movimientos(client, h)

    r = client.post(
        f"{API}/gastos",
        json={"vehiculo_id": vid, "fecha": "2026-11-08", "categoria": "lavada", "valor": "10000"},
        headers=h,
    )
    assert r.status_code == 201, r.text
    r = cuadrar(client, h, vid, EL_10, "250000.00", "282345.67")
    assert r.status_code == 422, r.text
    assert r.json()["error"]["detail"] == (
        "La caja cambió mientras cuadraba: ahora Lactis dice $272.345,67 al 10/11/2026. "
        "Revise la diferencia y vuelva a guardar"
    )
    assert cuantos_movimientos(client, h) == antes
    assert caja_al(client, h, EL_10) == D("272345.67")

    # Un centavo de diferencia también cuenta: la caja vista tiene que ser la de verdad
    r = cuadrar(client, h, vid, EL_10, "250000.00", "272345.66")
    assert r.status_code == 422 and "cambió" in detalle_error(r)
    # Con la cifra nueva, sí
    assert cuadrar(client, h, vid, EL_10, "250000.00", "272345.67").status_code == 201


def test_un_doble_clic_no_anota_dos_veces_la_misma_diferencia(client, base_datos):
    h = auth_headers(client, "admin.a")
    vid = escenario(client, h)["vehiculo"]["id"]
    assert cuadrar(client, h, vid, EL_10, "250000.00", "282345.67").status_code == 201
    r = cuadrar(client, h, vid, EL_10, "250000.00", "282345.67")
    assert r.status_code == 422, r.text
    assert "ahora Lactis dice $250.000 al 10/11/2026" in r.json()["error"]["detail"]
    assert movimientos(client, h, "&tipo=ajuste")["total"] == 1
    assert caja_al(client, h, EL_10) == D("250000.00")


MENSAJE_HAY_CUADRE_EL_30 = (
    "Ya hay un cuadre con el banco del 30/11/2026. Si anota este, la caja de ese día "
    "dejará de cuadrar. Elimine primero ese ajuste o cuadre con una fecha igual o posterior"
)


def test_no_se_cuadra_un_dia_anterior_a_otro_cuadre(client, base_datos):
    """El caso del dueño: cuadra HOY (30/11) y después se acuerda del día en que recibió la
    turbo (10/11). Antes se anotaba otro ajuste de $32.345,67: el mismo faltante restado
    dos veces, y la caja del 30/11 quedaba en $187.654,33 aunque ese día el banco tenía
    $220.000 (lo dijo el primer cuadre). Ahora se rechaza y no se anota nada.

        cuadre 30/11   252.345,67 → 220.000,00   ajuste que SALE 32.345,67
        cuadre 10/11   Lactis 282.345,67 (el del 30/11 aún no cuenta), banco 250.000,00
                       → rechazado: la caja del 30/11 sigue en 220.000,00
    """
    h = auth_headers(client, "admin.a")
    vid = escenario(client, h)["vehiculo"]["id"]
    primero = cuadrar_bien(client, h, vid, EL_30, "220000.00", str(CAJA_AL_30))["movimiento"]
    assert primero["tipo"] == "ajuste_sale" and primero["valor"] == "32345.67"
    assert caja_al(client, h, EL_30) == D("220000.00")
    assert caja_al(client, h, EL_10) == CAJA_AL_10  # el ajuste del 30/11 no cuenta el 10/11
    antes = cuantos_movimientos(client, h)

    r = cuadrar(client, h, vid, EL_10, "250000.00", str(CAJA_AL_10))
    assert r.status_code == 422, r.text
    assert r.json()["error"]["detail"] == MENSAJE_HAY_CUADRE_EL_30
    # Ni con otra cifra del banco ni el día antes: el del 30/11 quedaría descuadrado igual
    for fecha, banco in ((EL_10, "300000.50"), ("2026-11-29", "1"), ("2026-11-01", "0")):
        r = cuadrar(client, h, vid, fecha, banco, str(caja_al(client, h, fecha, vid)))
        assert r.status_code == 422, (fecha, r.text)
        assert r.json()["error"]["detail"] == MENSAJE_HAY_CUADRE_EL_30, fecha
    assert cuantos_movimientos(client, h) == antes
    assert movimientos(client, h, "&tipo=ajuste")["total"] == 1
    assert caja_al(client, h, EL_10) == CAJA_AL_10
    assert caja_al(client, h, EL_30) == D("220000.00")
    assert caja_al(client, h) == D("220000.00")
    la_regla_de_oro(flujo(client, h))

    # El mismo día sí: la caja que se lee ya incluye el ajuste de ese día
    mismo_dia = cuadrar_bien(client, h, vid, EL_30, "220100.00", "220000.00")["movimiento"]
    assert mismo_dia["tipo"] == "ajuste_entra" and mismo_dia["valor"] == "100.00"
    assert caja_al(client, h, EL_30) == D("220100.00")
    # Y la otra turbo no tiene por qué esperar: el cuadre del 30/11 es de esta
    otra = crear_vehiculo(client, h, placa="OTR333")
    assert movimiento(client, h, otra["id"], "aporte", "5000.00", "2026-11-02").status_code == 201
    r = cuadrar_bien(client, h, otra["id"], EL_10, "4000.00", "5000.00")
    assert r["movimiento"]["tipo"] == "ajuste_sale" and r["movimiento"]["valor"] == "1000.00"
    assert caja_al(client, h, EL_30, vid) == D("220100.00")


def test_borrado_el_cuadre_de_despues_el_de_antes_pasa(client, base_datos):
    """Lo que dice el mensaje: se elimina el ajuste del 30/11, se cuadra el 10/11 y la caja
    del 30/11 vuelve a dar lo del banco de ese día sin otro ajuste.

        cuadre 10/11   282.345,67 → 250.000,00   ajuste que SALE 32.345,67
        caja al 30/11  250.000 + 20.000 (abono) − 50.000 (retiro)        = 220.000,00
    """
    h = auth_headers(client, "admin.a")
    vid = escenario(client, h)["vehiculo"]["id"]
    ajuste_30 = cuadrar_bien(client, h, vid, EL_30, "220000.00", str(CAJA_AL_30))["movimiento"]
    assert cuadrar(client, h, vid, EL_10, "250000.00", str(CAJA_AL_10)).status_code == 422

    r = client.delete(f"{API}/caja/movimientos/{ajuste_30['id']}", headers=h)
    assert r.status_code == 204, r.text
    assert caja_al(client, h, EL_30) == CAJA_AL_30

    r = cuadrar_bien(client, h, vid, EL_10, "250000.00", str(CAJA_AL_10))
    assert r["movimiento"]["tipo"] == "ajuste_sale" and r["movimiento"]["valor"] == "32345.67"
    assert caja_al(client, h, EL_10) == D("250000.00")
    assert caja_al(client, h, EL_30) == D("220000.00")
    # El faltante quedó una sola vez
    assert movimientos(client, h, "&tipo=ajuste")["total"] == 1
    assert flujo(client, h)["salidas"]["ajustes"] == "32345.67"
    # Y el 30/11 ya cuadra con el banco: no hay nada más que ajustar
    r = cuadrar(client, h, vid, EL_30, "220000.00", "220000.00")
    assert r.status_code == 422 and "ya cuadra" in detalle_error(r)
    la_regla_de_oro(flujo(client, h))


def test_la_fecha_del_cuadre_no_puede_ser_futura(client, base_datos):
    h = auth_headers(client, "admin.a")
    vid = escenario(client, h)["vehiculo"]["id"]
    # "Hoy" es el de Colombia (el servidor corre en UTC): ver app/core/fechas.py
    manana = (hoy_colombia() + timedelta(days=1)).isoformat()
    r = cuadrar(client, h, vid, manana, "250000.00", str(CAJA_AL_30))
    assert r.status_code == 422, r.text
    assert r.json()["error"]["detail"] == "La fecha del cuadre no puede ser futura"
    assert movimientos(client, h, "&tipo=ajuste")["total"] == 0
    # Hoy sí (todo el escenario es de noviembre: hoy Lactis dice $252.345,67)
    r = cuadrar_bien(client, h, vid, hoy_colombia().isoformat(), "252345.00", str(CAJA_AL_30))
    assert r["movimiento"]["tipo"] == "ajuste_sale" and r["movimiento"]["valor"] == "0.67"


def test_el_vehiculo_de_otra_empresa_o_que_no_existe(client, base_datos):
    h_a = auth_headers(client, "admin.a")
    h_b = auth_headers(client, "admin.b")
    escenario(client, h_a)
    ajeno = crear_vehiculo(client, h_b, placa="BBB222")

    assert cuadrar(client, h_a, ajeno["id"], EL_10, "100", "0").status_code == 404
    assert cuadrar(client, h_a, str(uuid.uuid4()), EL_10, "100", "0").status_code == 404
    assert cuadrar(client, h_a, "no-es-un-id", EL_10, "100", "0").status_code == 422
    # No se anotó nada en ninguna de las dos empresas
    assert movimientos(client, h_a, "&tipo=ajuste")["total"] == 0
    assert movimientos(client, h_b)["total"] == 0
    assert caja_al(client, h_b, EL_10, ajeno["id"]) == D("0")


@pytest.mark.parametrize("campos", [
    {"saldo_real": "-1"},                    # en el banco no puede haber menos de cero
    {"saldo_real": "100.001"},               # los centavos son dos
    {"saldo_real": "1000000000000.00"},      # no cabe en la columna
    {"saldo_real": None},
    {"caja_vista": None},
    {"caja_vista": "282345.671"},
    {"fecha": None},
    {"concepto": "x" * 301},
])
def test_un_cuerpo_mal_formado_se_rechaza(client, base_datos, campos):
    h = auth_headers(client, "admin.a")
    vid = escenario(client, h)["vehiculo"]["id"]
    payload = {"vehiculo_id": vid, "fecha": EL_10, "saldo_real": "250000",
               "caja_vista": "282345.67"}
    for campo, valor in campos.items():
        if valor is None:
            payload.pop(campo)
        else:
            payload[campo] = valor
    r = client.post(CUADRE, json=payload, headers=h)
    assert r.status_code == 422, r.text
    assert movimientos(client, h, "&tipo=ajuste")["total"] == 0


def test_la_cuenta_se_toma_antes_de_leer_la_caja(client, base_datos, monkeypatch):
    """En Postgres dos "Guardar" a la vez leían la misma caja y anotaban la diferencia dos
    veces. Aquí (SQLite) no hay concurrencia real: se comprueba lo que sí se puede, que la
    fila del vehículo se toma ANTES de leer la caja, como en los pagos."""
    from app.modules.transporte import caja_service

    h = auth_headers(client, "admin.a")
    vid = escenario(client, h)["vehiculo"]["id"]
    orden: list[tuple] = []
    bloquear_de_verdad = caja_service.bloquear_cuenta
    estado_de_verdad = caja_service.CajaTurboService.estado

    def bloquear(db, ctx, vehiculo_ids):
        orden.append(("bloquear", [str(v) for v in vehiculo_ids]))
        return bloquear_de_verdad(db, ctx, vehiculo_ids)

    def leer_estado(self, hasta=None, vehiculo_id=None):
        orden.append(("estado", str(hasta), str(vehiculo_id)))
        return estado_de_verdad(self, hasta, vehiculo_id)

    buscar_de_verdad = caja_service.MovimientoTurboService._exigir_que_no_haya_cuadre_despues

    def buscar_cuadre_despues(self, vehiculo_id, fecha):
        orden.append(("cuadre despues", str(vehiculo_id), str(fecha)))
        return buscar_de_verdad(self, vehiculo_id, fecha)

    monkeypatch.setattr(caja_service, "bloquear_cuenta", bloquear)
    monkeypatch.setattr(caja_service.CajaTurboService, "estado", leer_estado)
    monkeypatch.setattr(
        caja_service.MovimientoTurboService, "_exigir_que_no_haya_cuadre_despues",
        buscar_cuadre_despues,
    )
    cuadrar_bien(client, h, vid, EL_10, "250000.00", "282345.67")
    # También el cuadre de otro día se busca con la cuenta ya tomada: si otro "Guardar"
    # cuadraba el 30/11 a la vez, este lo espera y lo encuentra
    assert orden == [
        ("bloquear", [vid]), ("cuadre despues", vid, EL_10), ("estado", EL_10, vid),
    ]


def test_una_diferencia_que_no_cabe_en_un_ajuste_se_explica(client, base_datos):
    """Una caja absurda (−$999.999.999.999,99) contra $1 en el banco daría un ajuste que
    no cabe en la columna: Postgres respondería con un error sin explicación."""
    h = auth_headers(client, "admin.a")
    vehiculo = crear_vehiculo(client, h)
    r = movimiento(client, h, vehiculo["id"], "retiro", "999999999999.99", "2026-11-01")
    assert r.status_code == 201, r.text
    r = cuadrar(client, h, vehiculo["id"], EL_10, "1", "-999999999999.99")
    assert r.status_code == 422, r.text
    assert "demasiado grande" in detalle_error(r)
    assert movimientos(client, h, "&tipo=ajuste")["total"] == 0


# =========================================================== el resto no se mueve
@pytest.mark.parametrize("en_el_banco, diferencia, posicion_al_30", [
    ("250000.00", "-32345.67", "-270000.00"),   # faltaba: 220.000 + 40.000 − 530.000
    ("300000.50", "17654.83", "-219999.50"),    # sobraba: 270.000,50 + 40.000 − 530.000
])
def test_las_deudas_no_cambian_y_la_posicion_solo_por_la_caja(
    client, base_datos, en_el_banco, diferencia, posicion_al_30
):
    h = auth_headers(client, "admin.a")
    vid = escenario(client, h)["vehiculo"]["id"]
    antes = {corte: estado(client, h, corte) for corte in (EL_10, EL_30, None)}
    serie_antes = flujo(client, h)["serie"]

    cuadrar_bien(client, h, vid, EL_10, en_el_banco, "282345.67")

    for corte, previo in antes.items():
        ahora = estado(client, h, corte)
        assert ahora["deudas"] == previo["deudas"], corte
        assert ahora["total_deuda"] == previo["total_deuda"], corte
        assert ahora["por_cobrar"] == previo["por_cobrar"], corte
        cambio_caja = D(ahora["caja"]) - D(previo["caja"])
        assert cambio_caja == D(diferencia), corte
        assert D(ahora["posicion_neta"]) - D(previo["posicion_neta"]) == cambio_caja, corte
    assert D(estado(client, h, EL_30)["posicion_neta"]) == D(posicion_al_30)
    # Y la deuda de la serie (la de las gráficas) tampoco se mueve, ningún día
    c = flujo(client, h)
    assert [p["deuda"] for p in c["serie"]] == [p["deuda"] for p in serie_antes]
    assert D(c["serie"][-1]["deuda"]) == D(c["estado"]["total_deuda"]) == D("530000.00")


def test_la_utilidad_el_analisis_y_el_resumen_no_cambian(client, base_datos):
    h = auth_headers(client, "admin.a")
    datos = escenario(client, h)
    vid, viaje_id = datos["vehiculo"]["id"], datos["viaje"]["id"]
    rutas = (
        f"viajes/{viaje_id}",
        "viajes?page_size=50",
        f"analisis?{NOVIEMBRE}",
        f"analisis?{NOVIEMBRE}&vehiculo_id={vid}",
        f"resumen-mensual?{NOVIEMBRE}",
        f"resumen-mensual?{NOVIEMBRE}&vehiculo_id={vid}",
        "cartera",
    )

    def leer() -> dict:
        salida = {}
        for ruta in rutas:
            r = client.get(f"{API}/{ruta}", headers=h)
            assert r.status_code == 200, f"{ruta}: {r.text[:200]}"
            salida[ruta] = r.json()
        return salida

    antes = leer()
    assert D(antes[f"viajes/{viaje_id}"]["utilidad"]) == D("-200000.00")
    assert D(antes[f"resumen-mensual?{NOVIEMBRE}"]["utilidad_neta"]) == D("-200000.00")
    egresos_antes = flujo(client, h)["egresos_por_pagador"]

    cuadrar_bien(client, h, vid, EL_10, "250000.00", "282345.67")
    cuadrar_bien(client, h, vid, EL_30, "220100.00", "220000.00")  # y uno que entra

    assert leer() == antes
    assert flujo(client, h)["egresos_por_pagador"] == egresos_antes


# ================================================================ el flujo y la serie
def test_el_flujo_lleva_el_ajuste_en_su_renglon(client, base_datos):
    h = auth_headers(client, "admin.a")
    vid = escenario(client, h)["vehiculo"]["id"]
    cuadrar_bien(client, h, vid, EL_10, "250000.00", "282345.67")
    c = flujo(client, h)

    e, s = c["entradas"], c["salidas"]
    assert e["ajustes"] == "0.00"
    assert D(e["cobros_fletes"]) == D("140000") and D(e["prestamos"]) == D("500000")
    assert D(e["aportes"]) == D("12345.67")
    assert e["total"] == "652345.67"
    assert s["ajustes"] == "32345.67"
    assert D(s["gastos"]) == D("150000") and D(s["pago_conductores"]) == D("200000")
    assert D(s["retiros"]) == D("50000") and D(s["pagos_deudas"]) == D("0")
    assert s["total"] == "432345.67"
    assert c["caja_inicial"] == "0.00"
    assert c["caja_final"] == "220000.00" == c["estado"]["caja"]
    la_regla_de_oro(c)

    # La serie (por día) muestra el ajuste el 10/11 como una salida
    por_dia = {p["periodo"]: p for p in c["serie"]}
    assert D(por_dia["2026-11-09"]["saldo"]) == CAJA_AL_10
    assert D(por_dia[EL_10]["salidas"]) == D("32345.67")
    assert D(por_dia[EL_10]["entradas"]) == D("0")
    assert D(por_dia[EL_10]["saldo"]) == D("250000.00")
    assert por_dia[EL_10]["egresos_por_rubro"] == {}  # no es un gasto

    # Consultado desde el 11/11, el ajuste ya está en la caja inicial
    c = flujo(client, h, "desde=2026-11-11&hasta=2026-11-30")
    assert c["caja_inicial"] == "250000.00"
    assert c["salidas"]["ajustes"] == "0.00"
    assert c["caja_final"] == "220000.00"
    la_regla_de_oro(c)


def test_con_ajustes_que_entran_y_que_salen_todo_suma_exacto(client, base_datos):
    h = auth_headers(client, "admin.a")
    vid = escenario(client, h)["vehiculo"]["id"]
    cuadrar_bien(client, h, vid, EL_10, "300000.50", "282345.67")
    r = cuadrar_bien(client, h, vid, EL_30, "269999.99", "270000.50")
    assert r["movimiento"]["tipo"] == "ajuste_sale" and r["movimiento"]["valor"] == "0.51"

    c = flujo(client, h)
    assert c["entradas"]["ajustes"] == "17654.83"
    assert c["entradas"]["total"] == "670000.50"
    assert c["salidas"]["ajustes"] == "0.51"
    assert c["salidas"]["total"] == "400000.51"
    assert c["caja_final"] == "269999.99"
    la_regla_de_oro(c)
    assert caja_al(client, h, EL_10) == D("300000.50")  # el segundo no movió el primero
    assert caja_al(client, h, EL_30) == D("269999.99")


@pytest.mark.parametrize("rango, granularidad", [
    ("desde=2026-09-01&hasta=2026-11-30", "semana"),
    ("desde=2026-01-01&hasta=2026-11-30", "mes"),
    ("desde=2026-11-10&hasta=2026-11-10", "dia"),
])
def test_la_serie_cuadra_en_cada_granularidad(client, base_datos, rango, granularidad):
    h = auth_headers(client, "admin.a")
    vid = escenario(client, h)["vehiculo"]["id"]
    cuadrar_bien(client, h, vid, EL_10, "300000.50", "282345.67")
    cuadrar_bien(client, h, vid, EL_30, "269999.99", "270000.50")
    c = flujo(client, h, rango)
    assert c["granularidad"] == granularidad
    la_regla_de_oro(c)
    assert D(c["caja_final"]) == caja_al(client, h, rango.rsplit("=", 1)[1])


def test_el_cuadre_es_de_un_vehiculo_y_no_toca_la_caja_del_otro(client, base_datos):
    h = auth_headers(client, "admin.a")
    vid = escenario(client, h)["vehiculo"]["id"]
    otro = crear_vehiculo(client, h, placa="OTR222")
    assert movimiento(client, h, otro["id"], "aporte", "1000000.00", "2026-11-02").status_code == 201

    # Sin filtro Lactis dice 1.282.345,67, pero el cuadre mira solo la turbo escogida
    assert caja_al(client, h, EL_10) == D("1282345.67")
    r = cuadrar(client, h, vid, EL_10, "250000.00", "1282345.67")
    assert r.status_code == 422 and "$282.345,67" in r.json()["error"]["detail"]
    cuadrar_bien(client, h, vid, EL_10, "250000.00", "282345.67")
    assert caja_al(client, h, EL_10, vid) == D("250000.00")
    assert caja_al(client, h, EL_10, otro["id"]) == D("1000000.00")
    assert caja_al(client, h, EL_10) == D("1250000.00")
    la_regla_de_oro(flujo(client, h))
    la_regla_de_oro(flujo(client, h, extra=f"&vehiculo_id={otro['id']}"))
    assert flujo(client, h, extra=f"&vehiculo_id={otro['id']}")["salidas"]["ajustes"] == "0.00"


# ===================================================================== el listado
def test_el_listado_trae_los_ajustes_y_los_filtra(client, base_datos):
    h = auth_headers(client, "admin.a")
    vid = escenario(client, h)["vehiculo"]["id"]
    sale = cuadrar_bien(client, h, vid, EL_10, "250000.00", "282345.67")["movimiento"]
    entra = cuadrar_bien(client, h, vid, EL_30, "220100.00", "220000.00")["movimiento"]
    assert entra["tipo"] == "ajuste_entra" and entra["valor"] == "100.00"

    todos = movimientos(client, h)
    assert todos["total"] == 5  # préstamo, aporte, retiro y los dos ajustes
    assert [m["fecha"] for m in todos["items"]] == [
        EL_30, "2026-11-20", EL_10, "2026-11-06", "2026-11-04",
    ]

    def ids(consulta: str) -> list[str]:
        return [m["id"] for m in movimientos(client, h, consulta)["items"]]

    assert ids("&tipo=ajuste_sale") == [sale["id"]]
    assert ids("&tipo=ajuste_entra") == [entra["id"]]
    assert ids("&tipo=ajuste") == [entra["id"], sale["id"]]  # "Ajustes con el banco"
    assert len(ids("&tipo=retiro")) == 1 and len(ids("&tipo=prestamo")) == 1
    # Con quién: los ajustes no son de la quesera ni de nadie más
    assert len(ids("&contraparte=quesera")) == 3
    assert sale["id"] not in ids("&contraparte=quesera")
    for contraparte in ("conductor", "admin", "proveedor"):
        assert ids(f"&contraparte={contraparte}") == [], contraparte
    # Por fecha, por vehículo, y buscando en la explicación
    assert ids(f"&tipo=ajuste&desde={EL_10}&hasta={EL_10}") == [sale["id"]]
    assert ids(f"&tipo=ajuste&vehiculo_id={vid}") == [entra["id"], sale["id"]]
    assert set(ids("&search=cuadrar con el banco")) == {entra["id"], sale["id"]}


# ================================================= el POST de siempre no crea ajustes
@pytest.mark.parametrize("tipo, contraparte", [
    ("ajuste_entra", None), ("ajuste_sale", None),
    ("ajuste_entra", "ninguna"), ("ajuste_sale", "quesera"), ("prestamo", "ninguna"),
])
def test_el_post_de_movimientos_no_acepta_ajustes(client, base_datos, tipo, contraparte):
    h = auth_headers(client, "admin.a")
    vehiculo = crear_vehiculo(client, h)
    extra = {"contraparte": contraparte} if contraparte else {}
    r = movimiento(client, h, vehiculo["id"], tipo, "1000.00", EL_10, **extra)
    assert r.status_code == 422, r.text
    assert cuantos_movimientos(client, h) == 0
    assert caja_al(client, h) == D("0")


def test_el_servicio_de_movimientos_a_mano_tampoco_los_crea(db_session, base_datos):
    """El esquema de entrada ya los rechaza; esto cuida a quien llame al servicio con un
    dict (otro módulo, un script)."""
    ctx = RequestContext(empresa_id=base_datos["empresa_a"].id, is_superadmin=True)
    for tipo in ("ajuste_entra", "ajuste_sale"):
        with pytest.raises(BusinessError, match="Cuadrar con el banco"):
            MovimientoTurboService(db_session, ctx).crear({
                "vehiculo_id": uuid.uuid4(), "fecha": date(2026, 11, 10), "tipo": tipo,
                "valor": D("1000"), "contraparte": "ninguna",
            })


# ================================================================== borrar un ajuste
def test_borrar_un_ajuste_deja_la_caja_como_antes(client, base_datos, db_session):
    h = auth_headers(client, "admin.a")
    vid = escenario(client, h)["vehiculo"]["id"]
    deudas_antes = estado(client, h, EL_30)["deudas"]
    ajuste = cuadrar_bien(client, h, vid, EL_10, "250000.00", "282345.67")["movimiento"]
    assert caja_al(client, h, EL_30) == D("220000.00")

    r = client.delete(f"{API}/caja/movimientos/{ajuste['id']}", headers=h)
    assert r.status_code == 204, r.text
    assert caja_al(client, h, EL_10) == CAJA_AL_10
    assert caja_al(client, h, EL_30) == CAJA_AL_30
    assert estado(client, h, EL_30)["deudas"] == deudas_antes
    assert movimientos(client, h, "&tipo=ajuste")["total"] == 0
    c = flujo(client, h)
    assert c["salidas"]["ajustes"] == "0.00" and c["entradas"]["ajustes"] == "0.00"
    la_regla_de_oro(c)
    # Y se puede volver a cuadrar con la cifra de antes
    cuadrar_bien(client, h, vid, EL_10, "250000.00", "282345.67")

    # La bitácora tiene el ajuste creado y el borrado, como cualquier movimiento
    db_session.expire_all()
    bitacora = list(db_session.scalars(
        select(Auditoria)
        .where(Auditoria.entidad == "MovimientoTurbo", Auditoria.entidad_id == uuid.UUID(ajuste["id"]))
        .order_by(Auditoria.created_at)
    ).all())
    assert [b.accion for b in bitacora] == ["crear", "eliminar"]
    assert all(b.modulo == "transporte" for b in bitacora)
    creado = bitacora[0].despues
    assert creado["tipo"] == "ajuste_sale" and creado["contraparte"] == "ninguna"
    assert D(str(creado["valor"])) == D("32345.67")
    assert creado["metodo"] == "ajuste"


def test_un_vehiculo_con_ajustes_no_se_elimina_y_el_mensaje_lo_dice(client, base_datos):
    h = auth_headers(client, "admin.a")
    vehiculo = crear_vehiculo(client, h)
    ajuste = cuadrar_bien(client, h, vehiculo["id"], EL_10, "5000", "0")["movimiento"]
    r = client.delete(f"{API}/vehiculos/{vehiculo['id']}", headers=h)
    assert r.status_code == 422
    assert r.json()["error"]["detail"] == (
        "No se puede eliminar un vehículo con ajustes para cuadrar con el banco en su "
        "cuenta; elimine primero esos ajustes"
    )
    # Con un préstamo además, el mensaje nombra los dos (y solo lo que hay)
    prestamo = movimiento(client, h, vehiculo["id"], "prestamo", "1000", EL_10).json()
    r = client.delete(f"{API}/vehiculos/{vehiculo['id']}", headers=h)
    assert r.status_code == 422 and (
        "préstamos y ajustes para cuadrar con el banco" in r.json()["error"]["detail"]
    )
    for mov in (prestamo, ajuste):
        assert client.delete(f"{API}/caja/movimientos/{mov['id']}", headers=h).status_code == 204
    assert client.delete(f"{API}/vehiculos/{vehiculo['id']}", headers=h).status_code == 204


# ======================================================================= permisos
def test_los_permisos_del_cuadre(client, base_datos, db_session):
    empresa = base_datos["empresa_a"].id
    admin = auth_headers(client, "admin.a")
    vid = escenario(client, admin)["vehiculo"]["id"]

    # Quien solo consulta, consulta: no cuadra
    usuario_con_rol(db_session, empresa, "con.cuadre", "Consulta")
    consulta = auth_headers(client, "con.cuadre")
    assert cuadrar(client, consulta, vid, EL_10, "250000", "282345.67").status_code == 403
    # El rol de reventa no entra al transporte
    usuario_con_rol(db_session, empresa, "rev.cuadre", "Reventa")
    rev = auth_headers(client, "rev.cuadre")
    assert cuadrar(client, rev, vid, EL_10, "250000", "282345.67").status_code == 403
    assert movimientos(client, admin, "&tipo=ajuste")["total"] == 0

    # El Auxiliar registra movimientos (transporte:crear): también cuadra, pero no borra
    usuario_con_rol(db_session, empresa, "aux.cuadre", "Auxiliar")
    aux = auth_headers(client, "aux.cuadre")
    ajuste = cuadrar_bien(client, aux, vid, EL_10, "250000", "282345.67")["movimiento"]
    assert client.delete(f"{API}/caja/movimientos/{ajuste['id']}", headers=aux).status_code == 403
    assert client.delete(f"{API}/caja/movimientos/{ajuste['id']}", headers=consulta).status_code == 403
    assert client.delete(f"{API}/caja/movimientos/{ajuste['id']}", headers=admin).status_code == 204
    # Sin sesión, nada
    assert client.post(CUADRE, json={}).status_code in (401, 403)


# ============================================================= lo de antes, igual
def test_lo_de_antes_sigue_dando_lo_mismo_con_los_ajustes_en_cero(client, base_datos):
    """El escenario de julio de la caja (sin ningún ajuste): las mismas cifras de siempre,
    y los renglones nuevos en $0,00."""
    h = auth_headers(client, "admin.a")
    escenario_de_julio(client, h)
    c = flujo(client, h, "desde=2026-07-01&hasta=2026-07-31")
    assert set(c["entradas"]) == {
        "cobros_fletes", "prestamos", "aportes", "ajustes", "viaticos_devueltos",
        "prestamos_devueltos", "total",
    }
    assert c["entradas"]["ajustes"] == "0.00" and c["salidas"]["ajustes"] == "0.00"
    # Los renglones de los viáticos del viaje (que llegaron después) también en $0,00
    assert c["entradas"]["viaticos_devueltos"] == "0.00"
    assert c["salidas"]["viaticos_entregados"] == "0.00"
    assert c["estado"]["viaticos_en_poder"] == "0.00"
    assert D(c["entradas"]["total"]) == D("640000")
    assert D(c["salidas"]["total"]) == D("530000")
    assert D(c["caja_final"]) == D("110000")
    assert D(c["estado"]["total_deuda"]) == D("520000")
    assert D(c["estado"]["posicion_neta"]) == D("-370000")
    la_regla_de_oro(c)
    # Los movimientos de siempre siguen con su contraparte y su método de siempre
    for m in movimientos(client, h)["items"]:
        assert m["tipo"] in ("prestamo", "pago") and m["metodo"] == "efectivo"
        assert m["contraparte"] in ("quesera", "conductor")


# ============================================================ funciones puras
def test_el_ajuste_solo_mueve_la_caja():
    vid = uuid.uuid4()
    entra = Hecho(fecha=date(2026, 11, 10), tipo="ajuste_entra", valor=D("17654.83"),
                  vehiculo_id=vid, contraparte="ninguna")
    sale = Hecho(fecha=date(2026, 11, 10), tipo="ajuste_sale", valor=D("32345.67"),
                 vehiculo_id=vid, contraparte="ninguna")
    assert efecto_en_caja(entra) == D("17654.83")
    assert efecto_en_caja(sale) == D("-32345.67")
    assert efecto_en_deuda(entra) == D("0") and efecto_en_deuda(sale) == D("0")
    entradas, salidas, egresos = CajaTurboService._flujo([entra, sale])
    assert entradas.ajustes == D("17654.83") and entradas.total == D("17654.83")
    assert salidas.ajustes == D("32345.67") and salidas.total == D("32345.67")
    assert egresos.total == D("0")


def test_un_tipo_desconocido_no_se_cuela_en_el_flujo():
    """Un tipo que ningún renglón reparte descuadraría el flujo contra la caja."""
    raro = Hecho(fecha=date(2026, 11, 10), tipo="otra_cosa", valor=D("1"),
                 vehiculo_id=uuid.uuid4())
    with pytest.raises(ValueError):
        CajaTurboService._flujo([raro])
    with pytest.raises(ValueError):
        efecto_en_caja(raro)
