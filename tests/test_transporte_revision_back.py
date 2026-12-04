"""Lo que halló la revisión de la turbo en el back, cada cosa con su prueba.

  · borrar un vehículo con gastos, mantenimientos o documentos pagados por la caja
    dejaba esa plata en la caja de todos los vehículos sin un vehículo que la explicara;
  · el mensaje de no poder borrar el vehículo hablaba de "préstamos o pagos" a un
    vehículo que solo tenía un aporte o un retiro;
  · un abono a un flete de un viaje ya borrado decía "guardado" y no salía en ninguna parte;
  · un cliente con fletes por cobrar se podía borrar, y su detalle de cartera quedaba
    respondiendo siempre «Cliente no encontrado»;
  · los kilos con tres decimales y las cifras que no caben en la columna;
  · un flete de los de antes a precio fijo y sin kilos inflaba el "ingreso por kilo";
  · un ocasional escrito con doble espacio salía en la cartera y su detalle salía vacío;
  · los abonos, ediciones y borrados que miran `abonado` se toman el flete (FOR UPDATE);
  · "hoy" es el de Colombia (alertas, finalizar sin fecha, abono con fecha futura);
  · la numeración de los viajes se serializa por empresa.
"""
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import UUID, uuid4

from sqlalchemy import event, update
from sqlalchemy.dialects import postgresql

from app.core.fechas import hoy_colombia
from app.modules.clientes.models import Cliente
from app.modules.transporte import service as servicio_transporte
from app.modules.transporte.models import ViajeServicio
from app.modules.transporte.service import MENSAJE_ABONO_FUTURO, _bloquear_fletes
from tests.conftest import auth_headers, engine
from tests.test_transporte import (
    API,
    abonar,
    crear_cliente,
    crear_servicio,
    crear_vehiculo,
    crear_viaje,
    intentar_servicio,
)
from tests.test_transporte_caja import movimiento
from tests.test_transporte_cuadre import cuadrar_bien


def detalle(r) -> str:
    return r.json()["error"]["detail"]


def borrar_vehiculo(client, headers, vehiculo):
    return client.delete(f"{API}/vehiculos/{vehiculo['id']}", headers=headers)


# ======================================= 0. vehículo con egresos pagados por la caja
def test_un_vehiculo_con_egresos_pagados_por_la_caja_no_se_elimina(client, base_datos):
    h = auth_headers(client, "admin.a")
    vehiculo = crear_vehiculo(client, h)
    r = client.post(
        f"{API}/gastos",
        json={"vehiculo_id": vehiculo["id"], "fecha": "2026-11-08", "categoria": "lavada",
              "valor": "10000"},
        headers=h,
    )
    assert r.status_code == 201, r.text
    gasto = r.json()
    assert gasto["pagado_por"] == "caja"

    r = borrar_vehiculo(client, h, vehiculo)
    assert r.status_code == 422
    # Nombra solo lo que hay, dice por qué y qué hacer
    assert detalle(r) == (
        "No se puede eliminar un vehículo con gastos pagados por la caja: esa plata "
        "seguiría contando en la caja y en el resumen de todos los vehículos sin un "
        "vehículo que la explique. Elimine primero esos registros"
    )

    r = client.post(
        f"{API}/mantenimientos",
        json={"vehiculo_id": vehiculo["id"], "fecha": "2026-11-09",
              "descripcion": "Cambio de aceite", "valor": "5000"},
        headers=h,
    )
    assert r.status_code == 201, r.text
    mantenimiento = r.json()
    r = client.post(
        f"{API}/documentos",
        json={"vehiculo_id": vehiculo["id"], "tipo": "soat", "fecha_expedicion": "2026-11-05",
              "fecha_vencimiento": "2027-11-05", "valor": "300000"},
        headers=h,
    )
    assert r.status_code == 201, r.text
    documento = r.json()
    r = borrar_vehiculo(client, h, vehiculo)
    assert r.status_code == 422
    assert "gastos, mantenimientos y documentos pagados por la caja" in detalle(r)

    # Borrados (o pasados a otro vehículo) los egresos, el vehículo sí se elimina
    for ruta, objeto in (("gastos", gasto), ("mantenimientos", mantenimiento),
                         ("documentos", documento)):
        assert client.delete(f"{API}/{ruta}/{objeto['id']}", headers=h).status_code == 204
    assert borrar_vehiculo(client, h, vehiculo).status_code == 204


def test_un_egreso_pasado_a_otro_vehiculo_deja_eliminar_el_primero(client, base_datos):
    h = auth_headers(client, "admin.a")
    viejo = crear_vehiculo(client, h, placa="OLD111")
    nuevo = crear_vehiculo(client, h, placa="NEW222")
    r = client.post(
        f"{API}/mantenimientos",
        json={"vehiculo_id": viejo["id"], "fecha": "2026-11-09", "descripcion": "Llanta",
              "valor": "70000"},
        headers=h,
    )
    assert r.status_code == 201, r.text
    assert borrar_vehiculo(client, h, viejo).status_code == 422
    r = client.put(
        f"{API}/mantenimientos/{r.json()['id']}", json={"vehiculo_id": nuevo["id"]}, headers=h
    )
    assert r.status_code == 200, r.text
    assert borrar_vehiculo(client, h, viejo).status_code == 204


def test_un_mantenimiento_sin_valor_no_estorba_para_eliminar_el_vehiculo(client, base_datos):
    """Solo bloquea lo que mueve plata: un mantenimiento en $0 no está en ninguna caja."""
    h = auth_headers(client, "admin.a")
    vehiculo = crear_vehiculo(client, h)
    r = client.post(
        f"{API}/mantenimientos",
        json={"vehiculo_id": vehiculo["id"], "fecha": "2026-11-09", "descripcion": "Revisión"},
        headers=h,
    )
    assert r.status_code == 201, r.text
    assert borrar_vehiculo(client, h, vehiculo).status_code == 204


# ============================== 1. el mensaje nombra solo los movimientos que existen
def test_el_mensaje_de_movimientos_nombra_solo_lo_que_hay(client, base_datos):
    h = auth_headers(client, "admin.a")

    con_aporte = crear_vehiculo(client, h, placa="APO111")
    assert movimiento(client, h, con_aporte["id"], "aporte", 1000, "2026-11-02").status_code == 201
    r = borrar_vehiculo(client, h, con_aporte)
    assert r.status_code == 422
    assert detalle(r) == (
        "No se puede eliminar un vehículo con aportes en su cuenta; "
        "elimine primero esos movimientos"
    )

    con_prestamo = crear_vehiculo(client, h, placa="PRE111")
    r = movimiento(client, h, con_prestamo["id"], "prestamo", 1000, "2026-11-02")
    assert r.status_code == 201, r.text
    r = borrar_vehiculo(client, h, con_prestamo)
    assert r.status_code == 422
    assert "con préstamos en su cuenta" in detalle(r) and "pagos" not in detalle(r)

    # Aporte, retiro y el ajuste del cuadre: los tres, y nada de préstamos
    mixto = crear_vehiculo(client, h, placa="MIX111")
    assert movimiento(client, h, mixto["id"], "aporte", 10000, "2026-11-01").status_code == 201
    assert movimiento(client, h, mixto["id"], "retiro", 1000, "2026-11-05").status_code == 201
    cuadrar_bien(client, h, mixto["id"], "2026-11-10", "5000", "9000")
    r = borrar_vehiculo(client, h, mixto)
    assert r.status_code == 422
    assert detalle(r) == (
        "No se puede eliminar un vehículo con aportes, retiros y ajustes para cuadrar con el "
        "banco en su cuenta; elimine primero esos movimientos"
    )


# ============================================ 4. abonos a un flete de un viaje borrado
def flete_a_credito(client, h, kilos="100", **campos):
    vehiculo = crear_vehiculo(client, h)
    cliente = crear_cliente(client, h)
    viaje = crear_viaje(client, h, vehiculo["id"], **campos)
    servicio = crear_servicio(client, h, viaje["id"], cliente_id=cliente["id"], kilos=kilos)
    return vehiculo, cliente, viaje, servicio


def test_un_flete_de_un_viaje_borrado_no_recibe_abonos(client, base_datos):
    h = auth_headers(client, "admin.a")
    _, _, viaje, servicio = flete_a_credito(client, h)  # 100 kg × $1.200 = $120.000
    assert client.delete(f"{API}/viajes/{viaje['id']}", headers=h).status_code == 204

    r = abonar(client, h, servicio["id"], fecha="2026-07-12", valor="50000")
    assert r.status_code == 422
    assert detalle(r) == "El viaje de este flete fue eliminado: ya no recibe abonos"
    # Nada quedó a medias
    estado = client.get(f"{API}/caja/estado", headers=h).json()
    assert float(estado["caja"]) == 0 and float(estado["por_cobrar"]) == 0
    assert client.get(f"{API}/cartera", headers=h).json() == []


def test_los_abonos_de_un_viaje_borrado_no_se_tocan(client, base_datos):
    h = auth_headers(client, "admin.a")
    _, _, viaje, servicio = flete_a_credito(client, h)
    r = abonar(client, h, servicio["id"], fecha="2026-07-12", valor="20000")
    assert r.status_code == 200, r.text
    abono = r.json()["abonos"][0]
    r = client.delete(f"{API}/viajes/{viaje['id']}?con_abonos=true", headers=h)
    assert r.status_code == 204, r.text

    r = client.delete(f"{API}/servicios/{servicio['id']}/abonos/{abono['id']}", headers=h)
    assert r.status_code == 422
    assert detalle(r) == "El viaje de este flete fue eliminado: sus abonos ya no se pueden eliminar"


# ====================================== 5. el cliente con fletes por cobrar no se borra
def test_un_cliente_con_fletes_por_cobrar_no_se_elimina(client, base_datos):
    h = auth_headers(client, "admin.a")
    _, cliente, _, servicio = flete_a_credito(client, h, kilos="50")  # $60.000

    r = client.delete(f"/api/v1/clientes/{cliente['id']}", headers=h)
    assert r.status_code == 422
    assert detalle(r) == (
        "No se puede eliminar a Alba Ricaute: debe $60.000 de un flete de la turbo "
        "(cartera de fletes). Cóbrelo o páselo a otro cliente primero"
    )
    # Con un abono parcial sigue debiendo: sigue sin poderse
    assert abonar(client, h, servicio["id"], fecha="2026-07-12", valor="20000").status_code == 200
    r = client.delete(f"/api/v1/clientes/{cliente['id']}", headers=h)
    assert r.status_code == 422 and "debe $40.000" in detalle(r)

    # Pagado todo, ya no debe nada: se puede eliminar
    assert abonar(client, h, servicio["id"], fecha="2026-07-13", valor="40000").status_code == 200
    assert client.delete(f"/api/v1/clientes/{cliente['id']}", headers=h).status_code == 204


def test_un_cliente_sin_fletes_se_elimina_como_siempre(client, base_datos):
    h = auth_headers(client, "admin.a")
    cliente = crear_cliente(client, h, nombre="Sin Deudas")
    assert client.delete(f"/api/v1/clientes/{cliente['id']}", headers=h).status_code == 204


def test_un_cliente_ya_borrado_con_deuda_sigue_abriendo_su_detalle(client, base_datos, db_session):
    """Los clientes que YA se borraron antes de la regla (datos de producción): la cartera
    los lista, así que su detalle tiene que abrir y sus fletes se tienen que poder corregir.
    Uno borrado NO se puede escoger para un flete nuevo."""
    h = auth_headers(client, "admin.a")
    _, cliente, viaje, servicio = flete_a_credito(client, h, kilos="50")
    db_session.execute(
        update(Cliente)
        .where(Cliente.id == UUID(cliente["id"]))
        .values(deleted_at=datetime.now(timezone.utc), estado="inactivo")
    )
    db_session.commit()

    cartera = client.get(f"{API}/cartera", headers=h).json()
    assert [(f["cliente_id"], float(f["saldo"])) for f in cartera] == [(cliente["id"], 60_000)]
    r = client.get(f"{API}/cartera/detalle", params={"cliente_id": cliente["id"]}, headers=h)
    assert r.status_code == 200, r.text
    assert float(r.json()["saldo"]) == 60_000 and r.json()["cliente_nombre"] == "Alba Ricaute"

    r = client.put(
        f"{API}/viajes/{viaje['id']}/servicios/{servicio['id']}",
        json={"observaciones": "Corregido", "cliente_id": cliente["id"]},
        headers=h,
    )
    assert r.status_code == 200, r.text
    assert r.json()["cliente_nombre"] == "Alba Ricaute"

    r = intentar_servicio(client, h, viaje["id"], cliente_id=cliente["id"], kilos="10")
    assert r.status_code == 404

    # Y otra empresa no lo ve ni borrado
    hb = auth_headers(client, "admin.b")
    r = client.get(f"{API}/cartera/detalle", params={"cliente_id": cliente["id"]}, headers=hb)
    assert r.status_code == 404


# ================================== 6 + 12. dos decimales y el techo de cada columna
def test_los_kilos_entran_con_dos_decimales_y_el_renglon_da(client, base_datos):
    h = auth_headers(client, "admin.a")
    vehiculo = crear_vehiculo(client, h, tarifa_kilo="1000")
    viaje = crear_viaje(client, h, vehiculo["id"])
    servicio = crear_servicio(client, h, viaje["id"], es_interno=True, kilos="10.005")
    # 10,005 se redondea a 10,01 ANTES de multiplicar: 10,01 × $1.000 = $10.010
    assert servicio["kilos"] == "10.01"
    assert servicio["valor_total"] == "10010.00"

    r = client.put(
        f"{API}/viajes/{viaje['id']}/servicios/{servicio['id']}",
        json={"kilos": "20.555"},
        headers=h,
    )
    assert r.status_code == 200, r.text
    assert r.json()["kilos"] == "20.56" and r.json()["valor_total"] == "20560.00"


def test_un_flete_que_no_cabe_en_la_columna_de_la_plata_es_un_mensaje(client, base_datos):
    h = auth_headers(client, "admin.a")
    vehiculo = crear_vehiculo(client, h)
    viaje = crear_viaje(client, h, vehiculo["id"])
    # Cada uno cabe en su columna, el producto (1,2 billones) no cabe en la de la plata
    r = intentar_servicio(
        client, h, viaje["id"], es_interno=True, kilos="1000000", tarifa_kilo="1200000"
    )
    assert r.status_code == 422
    assert detalle(r) == "El valor del flete es demasiado grande: revise los kilos y la tarifa"
    # Los que no caben solos los para el schema (422, no un 500 de Postgres)
    for campos in ({"kilos": "10000000000"}, {"tarifa_kilo": "1E+20", "kilos": "1"}):
        r = intentar_servicio(client, h, viaje["id"], es_interno=True, **campos)
        assert r.status_code == 422, campos
    r = intentar_servicio(
        client, h, viaje["id"], cliente_nombre="Don Pedro", tipo_cobro="precio_fijo",
        valor_total="1000000000000", pagado_de_contado=True,
    )
    assert r.status_code == 422


def test_la_plata_de_viajes_gastos_y_documentos_tiene_techo(client, base_datos):
    h = auth_headers(client, "admin.a")
    vehiculo = crear_vehiculo(client, h)
    r = client.post(
        f"{API}/viajes",
        json={"vehiculo_id": vehiculo["id"], "fecha_salida": "2026-07-10", "origen": "Aquí",
              "destino": "Allá", "pago_conductor": "10000000000000"},
        headers=h,
    )
    assert r.status_code == 422
    viaje = crear_viaje(client, h, vehiculo["id"], pago_conductor="150000.005")
    assert viaje["pago_conductor"] == "150000.01"
    r = client.post(
        f"{API}/viajes/{viaje['id']}/gastos",
        json={"fecha": "2026-07-10", "categoria": "peajes", "valor": "1000000000000.005"},
        headers=h,
    )
    assert r.status_code == 422
    r = client.post(
        f"{API}/documentos",
        json={"vehiculo_id": vehiculo["id"], "tipo": "soat", "fecha_vencimiento": "2027-01-01",
              "valor": "10000000000000"},
        headers=h,
    )
    assert r.status_code == 422


# ============================ 7. el flete a precio fijo sin kilos no tiene kilos
def test_un_flete_a_precio_fijo_sin_kilos_cuenta_como_ingreso_sin_kilos(client, base_datos):
    h = auth_headers(client, "admin.a")
    _, cliente, viaje, _ = flete_a_credito(client, h)  # 100 kg × $1.200 = $120.000
    crear_servicio(
        client, h, viaje["id"], cliente_id=cliente["id"], tipo_cobro="precio_fijo",
        valor_total="500000", descripcion="Trasteo",
    )
    # A precio fijo pero CON kilos: esos kilos sí lo explican, no cuenta
    crear_servicio(
        client, h, viaje["id"], cliente_id=cliente["id"], tipo_cobro="precio_fijo",
        valor_total="30000", kilos="25", descripcion="Queso",
    )
    r = client.get(f"{API}/resumen-mensual?desde=2026-07-01&hasta=2026-07-31", headers=h)
    assert r.status_code == 200, r.text
    resumen = r.json()
    assert float(resumen["ingresos_sin_kilos"]) == 500_000
    assert float(resumen["ingresos_terceros"]) == 650_000
    assert float(resumen["kilos_transportados"]) == 125


# ============================================ 8. el ocasional con doble espacio
def test_el_ocasional_con_doble_espacio_tiene_su_detalle(client, base_datos, db_session):
    h = auth_headers(client, "admin.a")
    vehiculo = crear_vehiculo(client, h)
    viaje = crear_viaje(client, h, vehiculo["id"])
    servicio = crear_servicio(
        client, h, viaje["id"], tipo_cobro="precio_fijo", cliente_nombre="Don  Pedro",
        valor_total="120000", descripcion="Trasteo", pagado_de_contado=True,
    )
    # Lo nuevo se guarda sin espacios de sobra
    assert servicio["cliente_nombre"] == "Don Pedro"
    r = client.delete(
        f"{API}/servicios/{servicio['id']}/abonos/{servicio['abonos'][0]['id']}", headers=h
    )
    assert r.status_code == 200, r.text

    # Lo que ya estaba guardado con doble espacio (de antes): la cartera y su detalle
    # usan la MISMA clave
    db_session.execute(
        update(ViajeServicio)
        .where(ViajeServicio.id == UUID(servicio["id"]))
        .values(cliente_nombre="Don  Pedro")
    )
    db_session.commit()
    cartera = client.get(f"{API}/cartera", headers=h).json()
    assert [(f["cliente_nombre"], float(f["saldo"])) for f in cartera] == [("Don  Pedro", 120_000)]
    r = client.get(
        f"{API}/cartera/detalle", params={"cliente_nombre": cartera[0]["cliente_nombre"]},
        headers=h,
    )
    assert r.status_code == 200, r.text
    assert len(r.json()["servicios"]) == 1 and float(r.json()["saldo"]) == 120_000


# ========================================================= 9. el flete se toma
def test_el_flete_se_relee_con_for_update_y_sin_joins():
    """SQLite ignora el FOR UPDATE, así que se mira la sentencia: FOR UPDATE, sin JOIN
    (Postgres rechaza el FOR UPDATE del lado nulo de un LEFT JOIN), releyendo lo que ya
    estaba en memoria (`populate_existing`), de la empresa y en orden."""

    class EspiaDB:
        def __init__(self):
            self.sentencias = []

        def scalars(self, sentencia):
            self.sentencias.append(sentencia)
            return SimpleNamespace(all=lambda: [])

    db = EspiaDB()
    empresa = uuid4()
    _bloquear_fletes(db, empresa, ViajeServicio.id == uuid4())
    (sentencia,) = db.sentencias
    sql = str(sentencia.compile(dialect=postgresql.dialect()))
    assert "FOR UPDATE" in sql and "JOIN" not in sql
    assert "ORDER BY viaje_servicios.id" in sql
    assert sentencia.get_execution_options()["populate_existing"] is True
    assert empresa in sentencia.compile(dialect=postgresql.dialect()).params.values()


def test_dos_abonos_seguidos_no_pasan_del_saldo(client, base_datos):
    """Lo que la toma garantiza con concurrencia de verdad, visto en serie: el segundo
    abono decide con el `abonado` que dejó el primero."""
    h = auth_headers(client, "admin.a")
    _, _, _, servicio = flete_a_credito(client, h, kilos="50")  # $60.000
    assert abonar(client, h, servicio["id"], fecha="2026-07-12", valor="60000").status_code == 200
    r = abonar(client, h, servicio["id"], fecha="2026-07-12", valor="60000")
    assert r.status_code == 422 and "supera el saldo" in detalle(r)


# ================================================= 10, 11 y 32. "hoy" es Colombia
def test_las_alertas_y_finalizar_usan_el_hoy_de_colombia(client, base_datos, monkeypatch):
    hoy = date(2030, 1, 10)
    monkeypatch.setattr(servicio_transporte, "hoy_colombia", lambda: hoy)
    h = auth_headers(client, "admin.a")
    vehiculo = crear_vehiculo(client, h)
    r = client.post(
        f"{API}/documentos",
        json={"vehiculo_id": vehiculo["id"], "tipo": "soat",
              "fecha_vencimiento": hoy.isoformat()},
        headers=h,
    )
    assert r.status_code == 201, r.text
    (soat,) = client.get(f"{API}/alertas", headers=h).json()["documentos"]
    # Vence HOY en Colombia: todavía vale (no "venció hace un día")
    assert soat["dias_restantes"] == 0 and soat["estado"] == "por_vencer"

    ayer = (hoy - timedelta(days=1)).isoformat()
    viaje = crear_viaje(client, h, vehiculo["id"], fecha_salida=ayer)
    r = client.post(f"{API}/viajes/{viaje['id']}/finalizar", json={}, headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["fecha_regreso"] == hoy.isoformat()


def test_un_abono_con_fecha_futura_se_rechaza(client, base_datos):
    h = auth_headers(client, "admin.a")
    _, _, _, servicio = flete_a_credito(client, h, kilos="50")
    manana = hoy_colombia() + timedelta(days=1)
    r = abonar(client, h, servicio["id"], fecha=manana.isoformat(), valor="10000")
    assert r.status_code == 422
    assert detalle(r) == MENSAJE_ABONO_FUTURO
    r = abonar(client, h, servicio["id"], fecha=hoy_colombia().isoformat(), valor="10000")
    assert r.status_code == 200, r.text


# ================================================ 13. la numeración de los viajes
def test_crear_un_viaje_toma_la_empresa_antes_de_numerar(client, base_datos):
    """Igual que ventas: se toma la fila de la empresa ANTES de leer max(numero). En SQLite
    el FOR UPDATE no se emite, pero el SELECT de la empresa sí, y en ese orden."""
    h = auth_headers(client, "admin.a")
    vehiculo = crear_vehiculo(client, h)
    sentencias: list[str] = []

    def espiar(conn, cursor, sql, parametros, contexto, varios):
        sentencias.append(" ".join(sql.split()).lower())

    event.listen(engine, "before_cursor_execute", espiar)
    try:
        crear_viaje(client, h, vehiculo["id"])
    finally:
        event.remove(engine, "before_cursor_execute", espiar)
    tomas = [i for i, s in enumerate(sentencias) if s.startswith("select empresas.id from empresas")]
    numero = next(i for i, s in enumerate(sentencias) if "max(viajes.numero)" in s)
    assert len(tomas) == 1 and tomas[0] < numero
    # Y el consecutivo sigue igual
    assert crear_viaje(client, h, vehiculo["id"])["numero"] == 2
