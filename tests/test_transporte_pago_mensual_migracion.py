"""LA MIGRACIÓN DEL PAGO QUE SE LE QUEDA DEBIENDO AL CONDUCTOR: agrega UNA columna a
`vehiculos` y borra la tabla de adelantos, sin tocar nada más (y se detiene si hay un
adelanto vigente: no se borra plata anotada).

Se prueban los MISMOS `upgrade()`/`downgrade()` que correrá alembic: bajar deja la base
como la dejó la migración anterior (la tabla de adelantos tal como ella la creó, y
`vehiculos` sin la columna), subir la deja igual a los modelos de hoy, y se puede subir y
bajar otra vez.
"""
import importlib.util
from pathlib import Path

from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.pool import StaticPool

import app.models_registry  # noqa: F401  (registra todas las tablas en Base)
from app.core.database import Base

BACK = Path(__file__).resolve().parents[1]
REVISION = "d5e2b7c4f1a8"
ANTERIOR = "c3f8a1d6e9b4"
ADELANTOS = "viaje_adelantos_conductor"
COLUMNA = "pago_conductor_se_debe_desde"


def _modulo(nombre):
    ruta = next((BACK / "alembic" / "versions").glob(f"{nombre}_*.py"))
    spec = importlib.util.spec_from_file_location(f"migracion_{nombre}", ruta)
    modulo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modulo)
    return modulo


def _forma(conn, tabla):
    insp = inspect(conn)
    columnas = {c["name"]: (str(c["type"]), c["nullable"]) for c in insp.get_columns(tabla)}
    indices = {i["name"]: tuple(i["column_names"]) for i in insp.get_indexes(tabla)}
    checks = {c["name"] for c in insp.get_check_constraints(tabla)}
    return columnas, indices, checks


def _todas(conn):
    return {t: _forma(conn, t) for t in inspect(conn).get_table_names()}


def _motor():
    motor = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(bind=motor)
    return motor


def _correr(motor, funcion):
    with motor.begin() as conn, Operations.context(MigrationContext.configure(conn)):
        funcion()


def test_cuelga_de_la_anterior_y_es_la_unica_cabeza():
    script = ScriptDirectory.from_config(Config(str(BACK / "alembic.ini")))
    migracion = _modulo(REVISION)
    assert (migracion.revision, migracion.down_revision) == (REVISION, ANTERIOR)
    assert len(script.get_heads()) == 1, f"cabezas: {script.get_heads()}"


def test_baja_a_lo_de_antes_sube_igual_al_modelo_y_se_repite():
    # Lo que dejó la migración anterior: su tabla, con la forma que ELLA le dio
    referencia = _motor()
    _correr(referencia, _modulo(ANTERIOR).upgrade)
    with referencia.connect() as conn:
        adelantos_de_antes = _forma(conn, ADELANTOS)

    motor = _motor()
    with motor.connect() as conn:
        modelo = _todas(conn)
    assert ADELANTOS not in modelo
    assert COLUMNA in modelo["vehiculos"][0]
    migracion = _modulo(REVISION)

    _correr(motor, migracion.downgrade)
    with motor.connect() as conn:
        antes = _todas(conn)
    assert antes[ADELANTOS] == adelantos_de_antes
    assert COLUMNA not in antes["vehiculos"][0]
    sin_tocar = {t for t in modelo if t != "vehiculos"}
    assert {t: antes[t] for t in sin_tocar} == {t: modelo[t] for t in sin_tocar}

    for _ in range(2):
        _correr(motor, migracion.upgrade)
        with motor.connect() as conn:
            assert _todas(conn) == modelo
        _correr(motor, migracion.downgrade)
        with motor.connect() as conn:
            assert _todas(conn) == antes


def _con_un_adelanto(motor, borrado):
    """Base como la dejó la migración anterior, con un adelanto (vigente o borrado)."""
    _correr(motor, _modulo(REVISION).downgrade)
    # SQLite no exige las llaves foráneas: basta con ids inventados
    with motor.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO viaje_adelantos_conductor (id, viaje_id, fecha, valor, empresa_id,"
                " estado, deleted_at) VALUES ('22222222222222222222222222222222',"
                " '33333333333333333333333333333333', '2026-12-10', 100, :e, 'activo', :d)"
            ),
            {"e": "11111111111111111111111111111111", "d": "2026-12-11 10:00:00" if borrado else None},
        )


def test_no_borra_adelantos_vigentes():
    motor = _motor()
    _con_un_adelanto(motor, borrado=False)
    with pytest.raises(RuntimeError, match="1 adelanto"):
        _correr(motor, _modulo(REVISION).upgrade)
    with motor.connect() as conn:
        assert ADELANTOS in inspect(conn).get_table_names()
        assert COLUMNA not in {c["name"] for c in inspect(conn).get_columns("vehiculos")}


def test_un_adelanto_ya_eliminado_no_la_detiene():
    motor = _motor()
    _con_un_adelanto(motor, borrado=True)
    _correr(motor, _modulo(REVISION).upgrade)
    with motor.connect() as conn:
        assert ADELANTOS not in inspect(conn).get_table_names()

