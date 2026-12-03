"""LA MIGRACIÓN DE LOS VARIOS PRODUCTOS DEL FLETE: crea UNA tabla y NO mueve un peso.

Se prueba LA MIGRACIÓN DE VERDAD (el mismo `upgrade()` que correrá `alembic upgrade head`
sobre la base del cliente) y no una copia de su lógica, con el patrón de
`test_transporte_caja_migracion.py`: se arma la base con los modelos de hoy, se guarda un
flete de los de antes (por kilo, con un abono) y se le BOTA la tabla nueva, así que la base
queda con la forma exacta que tenía antes de este cambio.

LO QUE SE MIDE: que después de subir la migración
  · la tabla existe, vacía, con las mismas columnas del modelo y sus índices;
  · NINGUNA otra tabla cambió (la migración es solo `create_table` + índices);
  · el flete de antes sigue igual de cifras y sin líneas;
  · el ORM guarda y lee líneas sobre la base migrada SIN darle a mano ningún default
    (el `created_at` sale del `server_default`, que tiene que valer en SQLite y Postgres);
  · borrar el servicio se lleva sus líneas (ON DELETE CASCADE de la llave foránea);
  · bajar la migración borra la tabla y deja el flete como estaba.

LAS CIFRAS, a mano: 38 kg × $1.200 = $45.600, con $10.000 abonados.
"""
import importlib.util
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.models_registry  # noqa: F401  (registra todas las tablas en Base)
from app.core.database import Base
from app.modules.empresas.models import Empresa
from app.modules.transporte.models import (
    AbonoFlete,
    Vehiculo,
    Viaje,
    ViajeServicio,
    ViajeServicioLinea,
)

D = Decimal
BACK = Path(__file__).resolve().parents[1]
TABLA = "viaje_servicio_lineas"
REVISION = "a4d9e7c2b8f1"
ANTERIOR = "b3f7c1e9a5d2"


def _cargar_migracion():
    ruta = BACK / "alembic" / "versions" / f"{REVISION}_varios_productos_en_el_flete.py"
    spec = importlib.util.spec_from_file_location("migracion_varios_productos", ruta)
    modulo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modulo)
    return modulo


def _correr(engine, funcion) -> None:
    """Corre `upgrade`/`downgrade` con un contexto de alembic de verdad (sin tocarle una línea)."""
    with engine.begin() as conn:
        contexto = MigrationContext.configure(conn)
        with Operations.context(contexto):
            funcion()


def _tablas(engine) -> set[str]:
    with engine.connect() as conn:
        return {
            fila[0] for fila in conn.execute(
                text("SELECT name FROM sqlite_master WHERE type='table'")
            )
        }


def _columnas(engine, tabla) -> list[tuple]:
    with engine.connect() as conn:
        return [tuple(fila[1:]) for fila in conn.execute(text(f"PRAGMA table_info({tabla})"))]


def _forma(engine) -> dict[str, list[tuple]]:
    """Las columnas de TODAS las tablas menos la nueva: si la migración toca otra, cambia."""
    return {t: _columnas(engine, t) for t in sorted(_tablas(engine)) if t != TABLA}


def _indices(engine, tabla) -> set[str]:
    with engine.connect() as conn:
        return {fila[1] for fila in conn.execute(text(f"PRAGMA index_list({tabla})"))}


def _plata_del_servicio(engine) -> tuple:
    with engine.connect() as conn:
        fila = conn.execute(text(
            "SELECT valor_total, abonado, kilos, tarifa_kilo, tipo_cobro, estado FROM viaje_servicios"
        )).one()
    return (D(str(fila[0])), D(str(fila[1])), D(str(fila[2])), D(str(fila[3])), fila[4], fila[5])


@pytest.fixture()
def base_vieja():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(bind=engine)
    sesion = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)()
    empresa = Empresa(nombre="Quesera Vieja", nit="900V")
    sesion.add(empresa)
    sesion.flush()
    vehiculo = Vehiculo(empresa_id=empresa.id, placa="OLD123", nombre="Turbo vieja")
    sesion.add(vehiculo)
    sesion.flush()
    viaje = Viaje(
        empresa_id=empresa.id, numero=1, vehiculo_id=vehiculo.id, fecha_salida=date(2026, 7, 10),
        origen="Guaviare", destino="Villavicencio", estado="en_curso",
    )
    sesion.add(viaje)
    sesion.flush()
    servicio = ViajeServicio(
        empresa_id=empresa.id, viaje_id=viaje.id, tipo_cobro="por_kilo", cliente_nombre="Don Pedro",
        descripcion="Carga de queso", kilos=D("38"), tarifa_kilo=D("1200"),
        valor_total=D("45600"), abonado=D("10000"), estado="parcial",
    )
    sesion.add(servicio)
    sesion.flush()
    sesion.add(AbonoFlete(servicio_id=servicio.id, fecha=date(2026, 7, 12), valor=D("10000")))
    sesion.commit()

    # Y AHORA SE LE DA LA FORMA VIEJA: fuera la tabla nueva.
    with engine.begin() as conn:
        conn.execute(text(f"DROP TABLE {TABLA}"))
    try:
        yield engine
    finally:
        sesion.close()
        Base.metadata.drop_all(bind=engine)


def test_la_migracion_cuelga_de_la_anterior_y_la_cadena_sigue_con_una_sola_cabeza():
    """Dos cabezas de alembic son un deploy roto en Render (`alembic upgrade head` falla)."""
    script = ScriptDirectory.from_config(Config(str(BACK / "alembic.ini")))
    assert len(script.get_heads()) == 1, f"hay más de una cabeza: {script.get_heads()}"
    migracion = _cargar_migracion()
    assert migracion.revision == REVISION
    assert migracion.down_revision == ANTERIOR
    assert REVISION in {r.revision for r in script.walk_revisions()}


def test_el_upgrade_crea_la_tabla_vacia_y_no_toca_ninguna_otra(base_vieja):
    engine = base_vieja
    assert TABLA not in _tablas(engine)
    forma_antes = _forma(engine)
    plata_antes = _plata_del_servicio(engine)
    assert plata_antes == (D("45600"), D("10000"), D("38"), D("1200"), "por_kilo", "parcial")

    _correr(engine, _cargar_migracion().upgrade)

    assert TABLA in _tablas(engine)
    assert _forma(engine) == forma_antes, "la migración cambió una tabla que ya existía"
    assert _plata_del_servicio(engine) == plata_antes, "la migración movió una cifra de plata"
    with engine.connect() as conn:
        assert conn.execute(text(f"SELECT COUNT(*) FROM {TABLA}")).scalar() == 0
        # El flete de antes sigue ahí, con su abono, y sin un solo producto
        assert conn.execute(text("SELECT COUNT(*) FROM abonos_flete")).scalar() == 1
    assert {"ix_viaje_servicio_lineas_servicio_id", "ix_viaje_servicio_lineas_estado"} <= _indices(
        engine, TABLA
    )


def test_la_tabla_de_la_migracion_es_la_del_modelo(base_vieja):
    """Si el modelo y la migración difieren, producción (alembic) y las pruebas (create_all)
    hablan de tablas distintas: el error aparece recién en Render, con plata real."""
    _correr(base_vieja, _cargar_migracion().upgrade)
    de_la_migracion = {c[0]: c for c in _columnas(base_vieja, TABLA)}
    del_modelo = {c.name: c for c in ViajeServicioLinea.__table__.columns}
    assert set(de_la_migracion) == set(del_modelo), (
        f"faltan en la migración: {set(del_modelo) - set(de_la_migracion)}; "
        f"sobran: {set(de_la_migracion) - set(del_modelo)}"
    )
    for nombre, columna in del_modelo.items():
        # PRAGMA table_info sin el cid: (nombre, tipo, notnull, default, pk)
        _, _, no_nula, _, _ = de_la_migracion[nombre]
        assert bool(no_nula) == (not columna.nullable or columna.primary_key), nombre
    # Lo que el contrato dice de las columnas de plata y de texto
    tipos = {nombre: col.type for nombre, col in del_modelo.items()}
    assert (tipos["cantidad"].precision, tipos["cantidad"].scale) == (12, 2)
    assert (tipos["precio_unitario"].precision, tipos["precio_unitario"].scale) == (14, 2)
    assert (tipos["valor"].precision, tipos["valor"].scale) == (14, 2)
    assert tipos["descripcion"].length == 120 and tipos["unidad"].length == 10


def test_despues_del_upgrade_el_orm_guarda_lee_y_el_borrado_se_lleva_las_lineas(base_vieja):
    """Que la tabla exista no basta: el ORM tiene que escribir líneas sobre la base migrada
    SIN defaults a mano (created_at/updated_at salen del server_default, que en la migración
    tiene que ser válido para SQLite y para Postgres), y el ON DELETE CASCADE tiene que
    funcionar como en producción."""
    _correr(base_vieja, _cargar_migracion().upgrade)
    sesion = sessionmaker(bind=base_vieja, expire_on_commit=False)()
    try:
        servicio = sesion.query(ViajeServicio).one()
        assert servicio.lineas == []  # el flete de antes: sin productos
        servicio.lineas = [
            ViajeServicioLinea(
                orden=1, descripcion="Tomate", unidad="caja", cantidad=D("200"),
                precio_unitario=D("5000"), valor=D("1000000"),
            ),
            ViajeServicioLinea(
                orden=2, descripcion="Queso", unidad="kg", cantidad=D("30"),
                precio_unitario=D("1200"), valor=D("36000"),
            ),
        ]
        sesion.commit()

        sesion.expire_all()
        leidas = sesion.query(ViajeServicio).one().lineas
        assert [(x.orden, x.descripcion, x.valor) for x in leidas] == [
            (1, "Tomate", D("1000000")), (2, "Queso", D("36000")),
        ]
        assert all(x.created_at is not None and x.estado == "activo" for x in leidas)

        # ON DELETE CASCADE: SQLite solo lo aplica con las llaves foráneas encendidas
        sesion.execute(text("PRAGMA foreign_keys=ON"))
        sesion.execute(text("DELETE FROM viaje_servicios"))
        sesion.commit()
        assert sesion.execute(text(f"SELECT COUNT(*) FROM {TABLA}")).scalar() == 0
    finally:
        sesion.close()


def test_el_downgrade_borra_la_tabla_y_deja_el_flete_como_estaba(base_vieja):
    engine = base_vieja
    migracion = _cargar_migracion()
    forma_vieja = _forma(engine)
    plata = _plata_del_servicio(engine)

    _correr(engine, migracion.upgrade)
    assert TABLA in _tablas(engine)
    _correr(engine, migracion.downgrade)

    assert TABLA not in _tablas(engine)
    assert _forma(engine) == forma_vieja
    assert _plata_del_servicio(engine) == plata, "bajar la migración movió una cifra de plata"
    # y se puede volver a subir (es reversible de ida y vuelta)
    _correr(engine, migracion.upgrade)
    assert TABLA in _tablas(engine)
