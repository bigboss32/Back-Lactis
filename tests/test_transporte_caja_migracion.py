"""LA MIGRACIÓN DE LA CAJA DE LA TURBO: agrega quién puso la plata y NO mueve un peso.

Se prueba LA MIGRACIÓN DE VERDAD (el mismo `upgrade()` que correrá `alembic upgrade head`
sobre la base del cliente) y no una copia de su lógica. Pytest corre sobre SQLite con
`create_all`, así que las migraciones no se ejercitan solas; este archivo lo hace con el
patrón de `test_transporte_dia_fijo_migracion.py`.

CÓMO SE ARMA LA BASE VIEJA: se crean las tablas con los modelos de hoy, se guardan un
gasto, un mantenimiento y un documento (lo que el dueño ya tiene registrado) y enseguida
se le BOTAN las seis columnas nuevas y la tabla de movimientos, así que la base queda con la
forma exacta que tenía antes de este cambio.

LO QUE SE MIDE: que después de subir la migración
  · todo lo que ya estaba guardado quedó como "salió de la caja de la turbo" (que es lo que
    siempre se asumió) y sin nombre de chofer;
  · ni una cifra de gastos, mantenimientos o documentos se movió;
  · la tabla de movimientos existe, vacía, con las mismas columnas que el modelo;
  · bajar la migración devuelve la base a la forma vieja sin tocar las cifras.

LAS CIFRAS, escritas a mano:  gasto $150.000 + mantenimiento $50.000 + documento $100.000
= $300.000 de egresos antes y después.
"""
import importlib.util
from datetime import date, datetime, timezone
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
    MovimientoTurbo,
    Vehiculo,
    VehiculoDocumento,
    VehiculoGasto,
    VehiculoMantenimiento,
)

D = Decimal
BACK = Path(__file__).resolve().parents[1]
TABLAS_CON_PAGADOR = ("vehiculo_gastos", "vehiculo_mantenimientos", "vehiculo_documentos")
COLUMNAS_NUEVAS = ("pagado_por", "pagado_por_nombre")


def _cargar_migracion():
    ruta = BACK / "alembic" / "versions" / "b3f7c1e9a5d2_caja_y_deudas_de_la_turbo.py"
    spec = importlib.util.spec_from_file_location("migracion_caja_turbo", ruta)
    modulo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modulo)
    return modulo


def _correr(engine, funcion) -> None:
    """Corre `upgrade`/`downgrade` con un contexto de alembic de verdad (sin tocarle una línea)."""
    with engine.begin() as conn:
        contexto = MigrationContext.configure(conn)
        with Operations.context(contexto):
            funcion()


def _columnas(engine, tabla) -> set[str]:
    with engine.connect() as conn:
        return {fila[1] for fila in conn.execute(text(f"PRAGMA table_info({tabla})"))}


def _existe(engine, tabla) -> bool:
    with engine.connect() as conn:
        return bool(conn.execute(
            text("SELECT name FROM sqlite_master WHERE type='table' AND name=:t"), {"t": tabla}
        ).first())


def _egresos(engine) -> dict[str, Decimal]:
    with engine.connect() as conn:
        return {
            tabla: D(str(conn.execute(text(f"SELECT SUM(valor) FROM {tabla}")).scalar()))
            for tabla in TABLAS_CON_PAGADOR
        }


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
    sesion.add_all([
        VehiculoGasto(
            empresa_id=empresa.id, vehiculo_id=vehiculo.id, fecha=date(2026, 7, 10),
            categoria="combustible", valor=D("150000"),
        ),
        VehiculoMantenimiento(
            empresa_id=empresa.id, vehiculo_id=vehiculo.id, fecha=date(2026, 7, 11),
            descripcion="Aceite", valor=D("50000"),
        ),
        VehiculoDocumento(
            empresa_id=empresa.id, vehiculo_id=vehiculo.id, tipo="soat",
            fecha_expedicion=date(2026, 7, 5), fecha_vencimiento=date(2027, 7, 5),
            valor=D("100000"),
        ),
    ])
    sesion.commit()

    # Y AHORA SE LE DA LA FORMA VIEJA: fuera las columnas y la tabla nuevas.
    with engine.begin() as conn:
        conn.execute(text("DROP TABLE transporte_movimientos"))
        for tabla in TABLAS_CON_PAGADOR:
            for columna in COLUMNAS_NUEVAS:
                conn.execute(text(f"ALTER TABLE {tabla} DROP COLUMN {columna}"))
    try:
        yield engine
    finally:
        sesion.close()
        Base.metadata.drop_all(bind=engine)


def test_la_migracion_es_la_unica_cabeza_y_cuelga_de_la_anterior():
    """Dos cabezas de alembic son un deploy roto en Render (`alembic upgrade head` falla)."""
    script = ScriptDirectory.from_config(Config(str(BACK / "alembic.ini")))
    cabezas = script.get_heads()
    assert len(cabezas) == 1, f"hay más de una cabeza de migraciones: {cabezas}"
    # Esta migración sigue en la cadena (pueden venir otras DESPUÉS; la cabeza ya no es ella)
    assert "b3f7c1e9a5d2" in {r.revision for r in script.walk_revisions()}
    assert _cargar_migracion().down_revision == "e4a8c1f7b2d9"


def test_el_upgrade_marca_lo_viejo_como_pagado_por_la_caja_y_no_mueve_un_peso(base_vieja):
    migracion = _cargar_migracion()
    engine = base_vieja
    for tabla in TABLAS_CON_PAGADOR:
        assert not set(COLUMNAS_NUEVAS) & _columnas(engine, tabla)
    assert not _existe(engine, "transporte_movimientos")
    antes = _egresos(engine)
    assert antes == {
        "vehiculo_gastos": D("150000"), "vehiculo_mantenimientos": D("50000"),
        "vehiculo_documentos": D("100000"),
    }

    _correr(engine, migracion.upgrade)

    assert _egresos(engine) == antes, "la migración movió una cifra de plata"
    with engine.connect() as conn:
        for tabla in TABLAS_CON_PAGADOR:
            assert set(COLUMNAS_NUEVAS) <= _columnas(engine, tabla)
            filas = conn.execute(text(f"SELECT pagado_por, pagado_por_nombre FROM {tabla}")).all()
            assert filas == [("caja", None)], f"{tabla}: lo viejo tiene que quedar pagado por la caja"
        assert conn.execute(text("SELECT COUNT(*) FROM transporte_movimientos")).scalar() == 0


def test_la_tabla_de_movimientos_de_la_migracion_es_la_del_modelo(base_vieja):
    """Si el modelo y la migración difieren, producción (alembic) y las pruebas (create_all)
    hablan de tablas distintas: el error aparece recién en Render, con plata real."""
    _correr(base_vieja, _cargar_migracion().upgrade)
    de_la_migracion = _columnas(base_vieja, "transporte_movimientos")
    del_modelo = {c.name for c in MovimientoTurbo.__table__.columns}
    assert de_la_migracion == del_modelo, (
        f"faltan en la migración: {del_modelo - de_la_migracion}; "
        f"sobran: {de_la_migracion - del_modelo}"
    )
    for tabla in TABLAS_CON_PAGADOR:
        modelo = {c.name for c in Base.metadata.tables[tabla].columns}
        assert set(COLUMNAS_NUEVAS) <= modelo
        assert _columnas(base_vieja, tabla) == modelo


def test_despues_del_upgrade_el_sistema_guarda_y_lee_con_el_orm(base_vieja):
    """Que las columnas existan no basta: el ORM tiene que poder escribir un gasto del chofer
    y un préstamo sobre la base migrada (NOT NULL, defaults y nombres bien puestos)."""
    _correr(base_vieja, _cargar_migracion().upgrade)
    sesion = sessionmaker(bind=base_vieja, expire_on_commit=False)()
    try:
        gasto = sesion.query(VehiculoGasto).one()
        assert gasto.pagado_por == "caja" and gasto.pagado_por_nombre is None
        sesion.add(VehiculoGasto(
            empresa_id=gasto.empresa_id, vehiculo_id=gasto.vehiculo_id, fecha=date(2026, 7, 12),
            categoria="peajes", valor=D("30000"), pagado_por="conductor",
            pagado_por_nombre="Yojan",
        ))
        # created_at/updated_at a mano: la migración (como todas las del proyecto, generadas
        # para Postgres) deja `DEFAULT now()`, función que SQLite no tiene. Es un límite del
        # motor de las pruebas, no de la tabla: en Postgres el default sí existe.
        ahora = datetime.now(timezone.utc)
        sesion.add(MovimientoTurbo(
            empresa_id=gasto.empresa_id, vehiculo_id=gasto.vehiculo_id, fecha=date(2026, 7, 9),
            tipo="prestamo", contraparte="quesera", valor=D("500000"), metodo="efectivo",
            created_at=ahora, updated_at=ahora,
        ))
        sesion.commit()
        assert sesion.query(MovimientoTurbo).one().valor == D("500000")
        assert sesion.query(VehiculoGasto).count() == 2
    finally:
        sesion.close()


def test_el_downgrade_devuelve_la_base_a_la_forma_vieja_sin_tocar_las_cifras(base_vieja):
    migracion = _cargar_migracion()
    engine = base_vieja
    antes = _egresos(engine)
    _correr(engine, migracion.upgrade)
    # El dueño ya usó la función: un gasto que puso el chofer y un préstamo
    with engine.begin() as conn:
        conn.execute(text(
            "UPDATE vehiculo_gastos SET pagado_por='conductor', pagado_por_nombre='Yojan'"
        ))
    _correr(engine, migracion.downgrade)

    assert not _existe(engine, "transporte_movimientos")
    for tabla in TABLAS_CON_PAGADOR:
        assert not set(COLUMNAS_NUEVAS) & _columnas(engine, tabla)
    # Bajar pierde QUIÉN puso la plata, nunca el valor de un gasto
    assert _egresos(engine) == antes


def test_subir_bajar_y_volver_a_subir_no_deja_basura(base_vieja):
    """Un rollback que impide volver a subir es una base trabada."""
    migracion = _cargar_migracion()
    engine = base_vieja
    antes = _egresos(engine)
    _correr(engine, migracion.upgrade)
    _correr(engine, migracion.downgrade)
    _correr(engine, migracion.upgrade)
    assert _egresos(engine) == antes
    assert _existe(engine, "transporte_movimientos")
    with engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM vehiculo_gastos WHERE pagado_por='caja'")).scalar() == 1
