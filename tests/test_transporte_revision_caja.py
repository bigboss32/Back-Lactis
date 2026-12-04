"""Lo que encontró la revisión del módulo en la caja de la turbo (antes de subir el cuadre).

1. "HOY" ES EL DE COLOMBIA. El servidor (Render) corre en UTC: de 7 p. m. a medianoche
   de Colombia `date.today()` ya es mañana. El cuadre dejaba pasar una fecha de mañana
   ("no puede ser futura" no se cumplía) y, una vez guardado, ese cuadre "del futuro"
   bloqueaba todos los cuadres de hoy.

2. LA LISTA DE MOVIMIENTOS TIENE UN ORDEN TOTAL. Se ordenaba solo por fecha: varios
   movimientos del mismo día (pagos, un retiro, el ajuste del cuadre) empataban y
   Postgres no garantiza el mismo orden entre una página y la siguiente, así que uno
   podía salir en dos páginas y otro en ninguna. Ahora desempata por la hora en que se
   registró (lo más reciente primero) y por el id.
"""
from datetime import date, datetime, timedelta, timezone

import app.core.fechas as fechas
import app.modules.transporte.caja_service as caja_service
from app.core.fechas import hoy_colombia
from tests.conftest import auth_headers
from tests.test_transporte import API, crear_vehiculo
from tests.test_transporte_caja import movimiento
from tests.test_transporte_cuadre import cuadrar


# ============================================================ 1. hoy en Colombia
def test_hoy_colombia_es_el_dia_de_colombia_aunque_en_utc_ya_sea_manana(monkeypatch):
    class RelojDeLasOchoDeLaNoche(datetime):
        """3 de diciembre, 8:00 p. m. en Colombia = 4 de diciembre, 1:00 a. m. en UTC."""

        @classmethod
        def now(cls, tz=None):
            utc = datetime(2026, 12, 4, 1, 0, tzinfo=timezone.utc)
            return utc.astimezone(tz) if tz else utc.replace(tzinfo=None)

    monkeypatch.setattr(fechas, "datetime", RelojDeLasOchoDeLaNoche)
    assert hoy_colombia() == date(2026, 12, 3)


def test_el_cuadre_rechaza_el_dia_siguiente_de_colombia_aunque_el_servidor_ya_este_en_el(
    client, base_datos, monkeypatch
):
    """3/12 a las 8 p. m. en Colombia: el servidor dice 4/12. Un cuadre del 4/12 es de
    mañana para el dueño y se rechaza; el del 3/12 (hoy en Colombia) sí se anota."""
    monkeypatch.setattr(caja_service, "hoy_colombia", lambda: date(2026, 12, 3))
    h = auth_headers(client, "admin.a")
    vid = crear_vehiculo(client, h)["id"]
    r = movimiento(client, h, vid, "aporte", "1000.00", "2026-12-01")
    assert r.status_code == 201, r.text

    r = cuadrar(client, h, vid, "2026-12-04", "900.00", "1000.00")
    assert r.status_code == 422, r.text
    assert r.json()["error"]["detail"] == "La fecha del cuadre no puede ser futura"

    r = cuadrar(client, h, vid, "2026-12-03", "900.00", "1000.00")
    assert r.status_code == 201, r.text
    assert r.json()["movimiento"]["tipo"] == "ajuste_sale"
    assert r.json()["movimiento"]["valor"] == "100.00"


# ============================================== 2. la lista no repite ni pierde filas
def test_los_movimientos_del_mismo_dia_salen_una_sola_vez_pagina_a_pagina(client, base_datos):
    """Página a página sale exactamente lo mismo, en el mismo orden, que todo de una vez.
    (En Postgres la hora de registro tiene microsegundos: lo más reciente sale primero;
    en las pruebas, sqlite la guarda al segundo y desempata el id.)"""
    h = auth_headers(client, "admin.a")
    vid = crear_vehiculo(client, h)["id"]
    ids_en_orden_de_registro = []
    for valor in ("1000.00", "2000.00", "3000.00", "4000.00", "5000.00"):
        r = movimiento(client, h, vid, "aporte", valor, "2026-11-15")
        assert r.status_code == 201, r.text
        ids_en_orden_de_registro.append(r.json()["id"])
    # Uno de otro día, más viejo: va al final aunque se haya registrado de último
    r = movimiento(client, h, vid, "aporte", "6000.00", "2026-11-14")
    assert r.status_code == 201, r.text
    del_14 = r.json()["id"]

    vistos = []
    for pagina in range(1, 7):
        r = client.get(
            f"{API}/caja/movimientos?vehiculo_id={vid}&page={pagina}&page_size=1", headers=h
        )
        assert r.status_code == 200, r.text
        vistos += [m["id"] for m in r.json()["items"]]

    assert len(vistos) == len(set(vistos)) == 6
    assert set(vistos) == set(ids_en_orden_de_registro) | {del_14}
    assert vistos[-1] == del_14
    r = client.get(f"{API}/caja/movimientos?vehiculo_id={vid}&page_size=10", headers=h)
    assert [m["id"] for m in r.json()["items"]] == vistos


def test_dos_movimientos_registrados_en_el_mismo_instante_no_se_pierden_entre_paginas(
    client, base_datos
):
    """Aunque la hora de registro empate, el id desempata: el orden es TOTAL y la
    página 1 y la 2 nunca se cruzan."""
    h = auth_headers(client, "admin.a")
    vid = crear_vehiculo(client, h)["id"]
    for valor in ("1000.00", "2000.00", "3000.00"):
        r = movimiento(client, h, vid, "aporte", valor, "2026-11-15")
        assert r.status_code == 201, r.text
    # La hora de registro se iguala a la fuerza en la base (como dos filas de un lote)
    from sqlalchemy import update

    from app.modules.transporte.models import MovimientoTurbo
    from tests.conftest import TestingSessionLocal

    db = TestingSessionLocal()
    try:
        db.execute(update(MovimientoTurbo).values(created_at=datetime(2026, 11, 15, 12, 0)))
        db.commit()
    finally:
        db.close()

    paginas = []
    for pagina in (1, 2, 3):
        r = client.get(
            f"{API}/caja/movimientos?vehiculo_id={vid}&page={pagina}&page_size=1", headers=h
        )
        paginas += [m["id"] for m in r.json()["items"]]
    assert len(set(paginas)) == 3
    # Y el orden es el mismo si se pide todo de una vez
    r = client.get(f"{API}/caja/movimientos?vehiculo_id={vid}&page_size=10", headers=h)
    assert [m["id"] for m in r.json()["items"]] == paginas


def test_el_dia_de_hoy_de_colombia_no_va_mas_alla_de_un_dia_del_servidor():
    """Sanidad: la fecha de Colombia nunca está adelante de la de UTC."""
    utc = datetime.now(timezone.utc).date()
    assert utc - timedelta(days=1) <= hoy_colombia() <= utc


# ========================================= 3. un «próximo» ya reemplazado no es vigente
def test_la_lista_marca_los_mantenimientos_cuyo_proximo_ya_reemplazo_otro(client, base_datos):
    """Cambio de aceite de enero (próximo 135.000 km) y otro de marzo (próximo 140.000 km):
    el de enero ya no es «vigente» ni «vencido» — su próximo ya se hizo. La lista lo marca
    `reemplazado`, para todos los registros (aunque el más reciente quede en otra página)."""
    h = auth_headers(client, "admin.a")
    vehiculo = crear_vehiculo(client, h, odometro_actual="130000")

    def mantenimiento(fecha, **campos):
        r = client.post(
            f"{API}/mantenimientos",
            json={"vehiculo_id": vehiculo["id"], "fecha": fecha, "descripcion": "Aceite", **campos},
            headers=h,
        )
        assert r.status_code == 201, r.text
        return r.json()["id"]

    enero = mantenimiento("2026-01-10", proximo_odometro="135000")
    marzo = mantenimiento("2026-03-10", proximo_odometro="140000")
    sin_proximo = mantenimiento("2026-04-01", tipo="correctivo")

    r = client.get(f"{API}/mantenimientos/filtrar/avanzado?page_size=50", headers=h)
    assert r.status_code == 200, r.text
    marcas = {m["id"]: m["reemplazado"] for m in r.json()["items"]}
    assert marcas == {enero: True, marzo: False, sin_proximo: False}

    # Con la página de un solo registro (el de enero), igual se sabe que lo reemplazaron
    r = client.get(
        f"{API}/mantenimientos/filtrar/avanzado?page_size=1&hasta=2026-01-31", headers=h
    )
    assert [(m["id"], m["reemplazado"]) for m in r.json()["items"]] == [(enero, True)]

    # Y las alertas siguen mirando solo el de marzo
    alertas = client.get(f"{API}/alertas?umbral_km=20000", headers=h).json()
    assert [m["mantenimiento_id"] for m in alertas["mantenimientos"]] == [marzo]
