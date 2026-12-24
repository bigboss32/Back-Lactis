"""LA MIGRACIÓN DE LOS VIÁTICOS QUE PASAN A OTRO VIAJE: agrega UNA columna (con su índice) a
`viaje_viaticos` y nada más. Se corren los MISMOS `upgrade()`/`downgrade()` de alembic.
"""
import importlib.util
from pathlib import Path

from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect
from sqlalchemy.pool import StaticPool

import app.models_registry  # noqa: F401  (registra todas las tablas en Base)
from app.core.database import Base

BACK = Path(__file__).resolve().parents[1]
REVISION = "b8d3f6a1c9e2"
ANTERIOR = "f2a7c9e1b3d5"
COLUMNAS = {"traspaso_id"}


def _modulo(nombre):
    ruta = next((BACK / "alembic" / "versions").glob(f"{nombre}_*.py"))
    spec = importlib.util.spec_from_file_location(f"migracion_{nombre}", ruta)
    modulo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modulo)
    return modulo


def _todas(conn):
    insp = inspect(conn)
    return {
        t: (
            {c["name"]: (str(c["type"]), c["nullable"]) for c in insp.get_columns(t)},
            {i["name"]: tuple(i["column_names"]) for i in insp.get_indexes(t)},
        )
        for t in insp.get_table_names()
    }


def _correr(motor, funcion):
    with motor.begin() as conn, Operations.context(MigrationContext.configure(conn)):
        funcion()


def test_cuelga_de_la_anterior_y_hay_una_sola_cabeza():
    script = ScriptDirectory.from_config(Config(str(BACK / "alembic.ini")))
    migracion = _modulo(REVISION)
    assert (migracion.revision, migracion.down_revision) == (REVISION, ANTERIOR)
    assert len(script.get_heads()) == 1
    assert REVISION in {r.revision for r in script.walk_revisions()}


def test_baja_a_lo_de_antes_sube_igual_al_modelo_y_se_repite():
    motor = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(bind=motor)
    with motor.connect() as conn:
        modelo = _todas(conn)
    assert COLUMNAS <= set(modelo["viaje_viaticos"][0])
    migracion = _modulo(REVISION)

    _correr(motor, migracion.downgrade)
    with motor.connect() as conn:
        antes = _todas(conn)
    assert not COLUMNAS & set(antes["viaje_viaticos"][0])
    assert {t: antes[t] for t in modelo if t != "viaje_viaticos"} == {
        t: modelo[t] for t in modelo if t != "viaje_viaticos"
    }
    assert set(modelo["viaje_viaticos"][1]) - set(antes["viaje_viaticos"][1]) == {
        "ix_viaje_viaticos_traspaso_id"
    }

    for _ in range(2):
        _correr(motor, migracion.upgrade)
        with motor.connect() as conn:
            assert _todas(conn) == modelo
        _correr(motor, migracion.downgrade)
        with motor.connect() as conn:
            assert _todas(conn) == antes
