"""LA MIGRACIÓN DE LOS ADELANTOS AL CONDUCTOR: crea UNA tabla y no toca nada más.

Se prueba el MISMO `upgrade()` que correrá `alembic upgrade head`: se arma la base con los
modelos de hoy, se le bota la tabla nueva (queda con la forma de antes) y se sube la
migración. Se mide que la tabla quede igual a la del modelo (columnas, índices y la CHECK),
que la base rechace un adelanto en cero, que bajar la borre sin tocar lo demás y que se
pueda volver a subir.
"""
import importlib.util
import uuid
from pathlib import Path

import pytest
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.pool import StaticPool

import app.models_registry  # noqa: F401  (registra todas las tablas en Base)
from app.core.database import Base

BACK = Path(__file__).resolve().parents[1]
TABLA = "viaje_adelantos_conductor"
REVISION = "c3f8a1d6e9b4"
ANTERIOR = "e6b2d9f4a7c1"


def _migracion():
    ruta = BACK / "alembic" / "versions" / f"{REVISION}_adelantos_al_conductor.py"
    spec = importlib.util.spec_from_file_location("migracion_adelantos", ruta)
    modulo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modulo)
    return modulo


def _forma(conn, tabla):
    insp = inspect(conn)
    columnas = {c["name"]: (str(c["type"]), c["nullable"]) for c in insp.get_columns(tabla)}
    indices = {i["name"]: tuple(i["column_names"]) for i in insp.get_indexes(tabla)}
    return columnas, indices


def _motor():
    return create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )


def test_la_migracion_cuelga_de_la_anterior_y_es_la_unica_cabeza():
    script = ScriptDirectory.from_config(Config(str(BACK / "alembic.ini")))
    migracion = _migracion()
    assert (migracion.revision, migracion.down_revision) == (REVISION, ANTERIOR)
    assert len(script.get_heads()) == 1, f"cabezas: {script.get_heads()}"
    assert REVISION in {r.revision for r in script.walk_revisions()}


def test_sube_igual_al_modelo_baja_sin_tocar_lo_demas_y_vuelve_a_subir():
    modelo = _motor()
    Base.metadata.create_all(bind=modelo)
    with modelo.connect() as conn:
        esperada = _forma(conn, TABLA)
        checks = {c["name"] for c in inspect(conn).get_check_constraints(TABLA)}
    assert "ck_viaje_adelantos_conductor_valor_positivo" in checks

    motor = _motor()
    Base.metadata.create_all(bind=motor)
    with motor.begin() as conn:
        conn.execute(text(f"DROP TABLE {TABLA}"))
    with motor.connect() as conn:
        antes = {t: _forma(conn, t) for t in inspect(conn).get_table_names()}
    migracion = _migracion()

    with motor.begin() as conn, Operations.context(MigrationContext.configure(conn)):
        migracion.upgrade()
    with motor.connect() as conn:
        assert _forma(conn, TABLA) == esperada
        assert {c["name"] for c in inspect(conn).get_check_constraints(TABLA)} == checks
        assert conn.execute(text(f"SELECT COUNT(*) FROM {TABLA}")).scalar() == 0
        otras = {t: _forma(conn, t) for t in inspect(conn).get_table_names() if t != TABLA}
    assert otras == antes

    # La base rechaza un adelanto en cero
    with pytest.raises(IntegrityError), motor.begin() as conn:
        conn.execute(text("PRAGMA foreign_keys=OFF"))
        conn.execute(
            text(
                f"INSERT INTO {TABLA} (id, empresa_id, viaje_id, fecha, valor, estado) "
                "VALUES (:id, :e, :v, '2026-07-05', 0, 'activo')"
            ),
            {"id": uuid.uuid4().hex, "e": uuid.uuid4().hex, "v": uuid.uuid4().hex},
        )

    with motor.begin() as conn, Operations.context(MigrationContext.configure(conn)):
        migracion.downgrade()
    with motor.connect() as conn:
        assert TABLA not in inspect(conn).get_table_names()
        assert {t: _forma(conn, t) for t in inspect(conn).get_table_names()} == antes

    with motor.begin() as conn, Operations.context(MigrationContext.configure(conn)):
        migracion.upgrade()
    with motor.connect() as conn:
        assert _forma(conn, TABLA) == esperada
