"""LO QUE SOBRA DE LOS VIÁTICOS PASA AL SIGUIENTE VIAJE.

Lo que pidió el dueño: "que estos viáticos que sobren pasarlo al siguiente viaje". Las cifras
son las de su pantalla: a Yeffer se le entregaron $550.000 en el viaje Nº 1, gastó $271.000 y le
quedan $279.000.

LO QUE SE CUIDA:
  · la plata no se cuenta dos veces: la caja queda igual cada día, y ni entró ni salió nada;
  · lo que el conductor tiene en la mano es lo mismo, solo que del otro viaje;
  · las dos mitades viven y mueren juntas (borrar una borra la otra);
  · solo pasa a un viaje posterior, sin anular, de la misma turbo y del mismo conductor;
  · la pantalla recibe a dónde (o de dónde) se puede pasar, y con qué fecha el servidor lo acepta.
"""
import uuid
from datetime import date

from app.modules.transporte import viaticos_service
from app.modules.transporte.viaticos_service import (
    MENSAJE_TRASPASO_DESTINO_NO_ENCONTRADO,
    MENSAJE_TRASPASO_FUTURO,
    MENSAJE_TRASPASO_NO_POSTERIOR,
    MENSAJE_TRASPASO_OTRA_TURBO,
    MENSAJE_TRASPASO_OTRO_CONDUCTOR,
)
from tests.conftest import auth_headers
from tests.test_transporte import API, crear_vehiculo, crear_viaje
from tests.test_transporte_caja import caja
from tests.test_transporte_viaticos import (
    JULIO,
    RANGOS,
    D,
    anotar,
    borrar_gasto,
    borrar_movimiento,
    detalle,
    devolver,
    entregar,
    estado_al,
    la_regla_de_oro_con_viaticos,
    ok,
    viaje_leido,
    viaje_simple,
    viaticos,
)
from tests.test_zzaudit_puertas_por_rol import usuario_con_rol


def pasar(client, h, origen, destino, valor, fecha="2026-07-15", concepto=None):
    return client.post(
        f"{API}/viajes/{origen}/viaticos/traspasos",
        json={"destino_viaje_id": destino, "fecha": fecha, "valor": str(valor), "concepto": concepto},
        headers=h,
    )


def dos_viajes(client, h, segundo=True) -> tuple[str, str | None, str]:
    """(viaje 1, viaje 2, turbo): le quedan $279.000 del primero."""
    datos = viaje_simple(client, h, conductor="Yeffer Garzon")
    uno, turbo = datos["viaje"]["id"], datos["vehiculo"]["id"]
    ok(entregar(client, h, uno, 550000, "2026-07-10"))
    ok(anotar(client, h, uno, "Comida", 271000, "2026-07-12"))
    dos = None
    if segundo:
        # Escrito distinto: es la misma persona
        dos = crear_viaje(client, h, turbo, fecha_salida="2026-07-15",
                          conductor_nombre=" yeffer  garzon ")["id"]
    return uno, dos, turbo


def anular(client, h, viaje_id):
    return client.post(f"{API}/viajes/{viaje_id}/anular", headers=h)


def test_pasa_al_otro_viaje_y_la_caja_no_cambia_ningun_dia(client, base_datos):
    h = auth_headers(client, "admin.a")
    uno, dos, _ = dos_viajes(client, h)
    dias = ("2026-07-12", "2026-07-14", "2026-07-15", "2026-07-31", None)
    antes = {d: estado_al(client, h, d) for d in dias}
    flujo = caja(client, h, JULIO)

    fila = ok(pasar(client, h, uno, dos, 279000))
    assert (fila["tipo"], fila["valor"], fila["viaje_id"]) == ("devolucion", "279000.00", uno)

    for d in dias:
        ahora = estado_al(client, h, d)
        for cifra in ("caja", "viaticos_en_poder", "posicion_neta", "total_deuda"):
            assert ahora[cifra] == antes[d][cifra], (d, cifra)
    # Ni entró ni salió: los $279.000 no salen como devueltos ni como entregados otra vez
    despues = caja(client, h, JULIO)
    assert (despues["entradas"], despues["salidas"]) == (flujo["entradas"], flujo["salidas"])
    assert D(despues["salidas"]["viaticos_entregados"]) == 550000
    assert despues["serie"] == flujo["serie"]
    for rango in RANGOS:
        la_regla_de_oro_con_viaticos(client, h, rango[0])
    # Y quien la tiene la tiene ahora del viaje 2
    assert [(v["viaje_numero"], D(v["por_devolver"])) for v in
            estado_al(client, h)["viaticos_por_viaje"]] == [(2, 279000)]

    p1, p2 = viaticos(client, h, uno), viaticos(client, h, dos)
    assert (p1["entregado"], p1["gastado"], p1["devuelto"], p1["pasado"], p1["saldo"]) == (
        "550000.00", "271000.00", "279000.00", "279000.00", "0.00")
    assert (p2["entregado"], p2["recibido"], p2["por_devolver"], p2["pasado"]) == (
        "279000.00", "279000.00", "279000.00", "0.00")
    sale, llega = p1["movimientos"][-1], p2["movimientos"][0]
    assert sale["traspaso_id"] == llega["traspaso_id"] is not None
    assert (sale["traspaso_viaje_id"], sale["traspaso_viaje_numero"]) == (dos, 2)
    assert (llega["traspaso_viaje_id"], llega["traspaso_viaje_numero"]) == (uno, 1)
    assert p1["movimientos"][0]["traspaso_id"] is None
    v1, v2 = viaje_leido(client, h, uno), viaje_leido(client, h, dos)
    assert (v1["viaticos_pasados"], v1["viaticos_recibidos"]) == ("279000.00", "0.00")
    assert (v2["viaticos_pasados"], v2["viaticos_recibidos"]) == ("0.00", "279000.00")


def test_la_pantalla_sabe_a_donde_y_de_donde_y_esa_fecha_siempre_sirve(client, base_datos):
    h = auth_headers(client, "admin.a")
    uno, _, turbo = dos_viajes(client, h, segundo=False)
    p = viaticos(client, h, uno)
    assert p["siguiente"] is None and p["anterior"] is None  # todavía no hay otro viaje

    otro_chofer = crear_viaje(client, h, turbo, fecha_salida="2026-07-13", conductor_nombre="Pedro")
    assert viaticos(client, h, uno)["siguiente"] is None
    assert viaticos(client, h, otro_chofer["id"])["anterior"] is None
    dos = crear_viaje(client, h, turbo, fecha_salida="2026-07-11", conductor_nombre="Yeffer Garzon")["id"]
    tres = crear_viaje(client, h, turbo, fecha_salida="2026-07-20", conductor_nombre="Yeffer Garzon")["id"]

    siguiente = viaticos(client, h, uno)["siguiente"]
    anterior = viaticos(client, h, dos)["anterior"]
    assert (siguiente["viaje_id"], anterior["viaje_id"]) == (dos, uno)
    assert D(anterior["por_devolver"]) == 279000
    # Salió el 11, pero el 12 todavía estaba gastando de lo del viaje 1
    assert siguiente["fecha_sugerida"] == anterior["fecha_sugerida"] == "2026-07-12"
    # Un viaje más adelante también lo puede traer, aunque no sea el que sigue
    assert viaticos(client, h, tres)["anterior"]["viaje_id"] == uno
    ok(pasar(client, h, uno, dos, 279000, anterior["fecha_sugerida"]))
    assert viaticos(client, h, tres)["anterior"]["viaje_id"] == dos


def test_borrar_una_mitad_borra_la_otra_desde_cualquiera_de_los_dos(client, base_datos):
    h = auth_headers(client, "admin.a")
    uno, dos, _ = dos_viajes(client, h)
    for desde in (uno, dos):
        ok(pasar(client, h, uno, dos, 279000))
        fila = next(m for m in viaticos(client, h, desde)["movimientos"] if m["traspaso_id"])
        assert fila["motivo_para_no_eliminar"] is None
        assert borrar_movimiento(client, h, desde, fila["id"]).status_code == 204
        assert viaticos(client, h, dos)["movimientos"] == []
        assert D(viaticos(client, h, uno)["por_devolver"]) == 279000


def test_no_se_borra_si_el_otro_viaje_ya_devolvio_o_paso_esa_plata(client, base_datos):
    h = auth_headers(client, "admin.a")
    uno, dos, turbo = dos_viajes(client, h)
    tres = crear_viaje(client, h, turbo, fecha_salida="2026-07-20", conductor_nombre="Yeffer Garzon")["id"]
    ok(pasar(client, h, uno, dos, 279000))
    vuelve = ok(devolver(client, h, dos, 100000, "2026-07-18"))
    esperado = (
        "No se puede eliminar: en el viaje Nº 2, sin esta plata, la devolución el 18/07/2026 sería "
        "mayor que lo que yeffer garzon tenía sin gastar. Elimine primero esa devolución en ese viaje"
    )
    for viaje in (uno, dos):  # el mismo motivo en los dos, y es lo que responde el DELETE
        fila = next(m for m in viaticos(client, h, viaje)["movimientos"] if m["traspaso_id"])
        assert fila["motivo_para_no_eliminar"] == esperado
        r = borrar_movimiento(client, h, viaje, fila["id"])
        assert (r.status_code, detalle(r)) == (422, esperado)
    assert borrar_movimiento(client, h, dos, vuelve["id"]).status_code == 204

    ok(pasar(client, h, dos, tres, 279000, "2026-07-20"))  # 1 → 2 → 3
    fila = next(m for m in viaticos(client, h, uno)["movimientos"] if m["traspaso_id"])
    assert "lo que pasó a otro viaje el 20/07/2026" in fila["motivo_para_no_eliminar"]


def test_un_viaje_anulado_deja_quieto_el_traspaso_en_los_dos(client, base_datos):
    h = auth_headers(client, "admin.a")
    uno, dos, _ = dos_viajes(client, h)
    ok(pasar(client, h, uno, dos, 279000))
    assert anular(client, h, dos).status_code == 422  # todavía tiene la plata
    ok(devolver(client, h, dos, 279000, "2026-07-16"))
    ok(anular(client, h, dos), 200)
    fila = next(m for m in viaticos(client, h, uno)["movimientos"] if m["traspaso_id"])
    assert fila["motivo_para_no_eliminar"] == "El viaje Nº 2 está anulado: sus viáticos ya no se modifican"
    assert borrar_movimiento(client, h, uno, fila["id"]).status_code == 422
    r = pasar(client, h, uno, dos, 1)
    assert r.status_code == 422 and "Nº 2 está anulado" in detalle(r)
    assert viaticos(client, h, uno)["siguiente"] is None


def test_un_viaje_anulado_que_paso_su_plata_no_dice_que_la_devolvio(client, base_datos):
    h = auth_headers(client, "admin.a")
    uno, dos, _ = dos_viajes(client, h)
    ok(borrar_gasto(client, h, uno, viaticos(client, h, uno)["gastos"][0]["id"]), 204)
    ok(pasar(client, h, uno, dos, 550000))
    ok(anular(client, h, uno), 200)
    r = client.delete(f"{API}/viajes/{uno}", headers=h)
    assert r.status_code == 422
    assert "$550.000 pasaron a otro viaje" in detalle(r) and "devolvió" not in detalle(r)


def test_lo_que_no_se_puede_pasar(client, base_datos, monkeypatch):
    h = auth_headers(client, "admin.a")
    uno, dos, turbo = dos_viajes(client, h)

    def rechaza(r, mensaje, codigo=422):
        assert (r.status_code, detalle(r)) == (codigo, mensaje)

    rechaza(pasar(client, h, uno, dos, 279001),
            "No se puede pasar $279.001: según lo anotado, al 15/07/2026 Yeffer Garzon tenía "
            "$279.000 de viáticos sin gastar")
    rechaza(pasar(client, h, uno, uno, 1000), MENSAJE_TRASPASO_NO_POSTERIOR)
    ok(entregar(client, h, dos, 50000, "2026-07-15"))
    rechaza(pasar(client, h, dos, uno, 1000), MENSAJE_TRASPASO_NO_POSTERIOR)
    pedro = crear_viaje(client, h, turbo, fecha_salida="2026-07-20", conductor_nombre="Pedro")
    rechaza(pasar(client, h, uno, pedro["id"], 1000), MENSAJE_TRASPASO_OTRO_CONDUCTOR)
    otra = crear_vehiculo(client, h, placa="OTR123")
    ajeno = crear_viaje(client, h, otra["id"], fecha_salida="2026-07-20", conductor_nombre="Yeffer Garzon")
    rechaza(pasar(client, h, uno, ajeno["id"], 1000), MENSAJE_TRASPASO_OTRA_TURBO)
    rechaza(pasar(client, h, uno, str(uuid.uuid4()), 1000), MENSAJE_TRASPASO_DESTINO_NO_ENCONTRADO, 404)
    monkeypatch.setattr(viaticos_service, "hoy_colombia", lambda: date(2026, 7, 14))
    rechaza(pasar(client, h, uno, dos, 1000), MENSAJE_TRASPASO_FUTURO)
    # Nada quedó a medias
    assert len(viaticos(client, h, uno)["movimientos"]) == 1
    assert D(viaticos(client, h, dos)["entregado"]) == 50000


def test_otra_empresa_y_sin_permiso(client, base_datos, db_session):
    h = auth_headers(client, "admin.a")
    uno, dos, _ = dos_viajes(client, h)
    assert pasar(client, auth_headers(client, "admin.b"), uno, dos, 1000).status_code == 404
    usuario_con_rol(db_session, base_datos["empresa_a"].id, "con.paso", "Consulta")
    assert pasar(client, auth_headers(client, "con.paso"), uno, dos, 1000).status_code == 403
