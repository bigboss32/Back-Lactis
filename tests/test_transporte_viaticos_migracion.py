"""LA MIGRACIÓN DE LOS VIÁTICOS DEL VIAJE: crea UNA tabla y NO mueve un peso.

Se prueba LA MIGRACIÓN DE VERDAD (el mismo `upgrade()` que correrá `alembic upgrade head`
sobre la base del cliente), con el patrón de `test_transporte_varios_productos_migracion.py`:
se arma la base con los modelos de hoy, se guarda un viaje de los de antes (un flete con un
abono, un combustible que pagó la caja y un gasto de categoría «Viáticos» que pagó la
quesera) y se le BOTA la tabla nueva, así que la base queda con la forma exacta que tenía
antes de este cambio.

LO QUE SE MIDE: que después de subir la migración
  · la tabla existe, vacía, con las columnas, los índices y las CHECK del modelo;
  · NINGUNA otra tabla cambió (`vehiculo_gastos` tampoco: 'viaticos' cabe en el
    String(10) de `pagado_por`);
  · el viaje de antes sigue igual de cifras y su gasto viejo de «Viáticos» sigue siendo
    de la quesera (no hay backfill);
  · el ORM guarda y lee entregas sobre la base migrada SIN defaults a mano, y la base
    rechaza un valor en cero o un tipo que no existe;
  · bajar la migración borra la tabla y deja todo como estaba, y se puede volver a subir.

LAS CIFRAS, a mano: flete $1.200.000 con $700.000 abonados; combustible $350.000 (caja);
«Viáticos» $20.000 (quesera); pago del conductor $150.000.
    caja del viaje = 700.000 − 350.000 − 150.000 = 200.000
    gastos del viaje = 150.000 + 350.000 + 20.000 = 520.000; utilidad = 680.000
Con una entrega de $300.000 y una devolución de $40.000 (sin gastos de viáticos):
    caja del viaje = 200.000 − 300.000 + 40.000 = −60.000; utilidad igual, 680.000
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
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.models_registry  # noqa: F401  (registra todas las tablas en Base)
from app.core.database import Base
from app.modules.empresas.models import Empresa
from app.modules.transporte.models import (
    AbonoFlete,
    Vehiculo,
    VehiculoGasto,
    Viaje,
    ViajeServicio,
    ViajeViatico,
)

D = Decimal
BACK = Path(__file__).resolve().parents[1]
TABLA = "viaje_viaticos"
REVISION = "d6b1f4a8c3e7"
ANTERIOR = "a4d9e7c2b8f1"


def _cargar_traspasos():
    """La que después le agregó `traspaso_id` a esta misma tabla: el modelo de hoy la tiene."""
    return _cargar_migracion("b8d3f6a1c9e2_viaticos_que_pasan_a_otro_viaje.py")


def _cargar_migracion(archivo=f"{REVISION}_viaticos_del_viaje.py"):
    ruta = BACK / "alembic" / "versions" / archivo
    spec = importlib.util.spec_from_file_location("migracion_viaticos_del_viaje", ruta)
    modulo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modulo)
    return modulo


def _correr(engine, funcion) -> None:
    """Corre `upgrade`/`downgrade` con un contexto de alembic de verdad."""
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


def _sql_de_la_tabla(engine) -> str:
    with engine.connect() as conn:
        return conn.execute(
            text("SELECT sql FROM sqlite_master WHERE type='table' AND name=:t"), {"t": TABLA}
        ).scalar_one()


def _plata(engine) -> dict:
    """Todas las cifras de plata del viaje de antes, leídas en crudo (sin el ORM)."""
    with engine.connect() as conn:
        servicio = conn.execute(text("SELECT valor_total, abonado FROM viaje_servicios")).one()
        gastos = conn.execute(text(
            "SELECT categoria, valor, pagado_por FROM vehiculo_gastos ORDER BY categoria"
        )).all()
        viaje = conn.execute(text("SELECT pago_conductor, estado FROM viajes")).one()
        abonos = conn.execute(text("SELECT valor FROM abonos_flete")).scalars().all()
    return {
        "servicio": (D(str(servicio[0])), D(str(servicio[1]))),
        "gastos": [(g[0], D(str(g[1])), g[2]) for g in gastos],
        "viaje": (D(str(viaje[0])), viaje[1]),
        "abonos": [D(str(a)) for a in abonos],
    }


PLATA_DE_ANTES = {
    "servicio": (D("1200000"), D("700000")),
    "gastos": [("combustible", D("350000"), "caja"), ("viaticos", D("20000"), "quesera")],
    "viaje": (D("150000"), "en_curso"),
    "abonos": [D("700000")],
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
    viaje = Viaje(
        empresa_id=empresa.id, numero=1, vehiculo_id=vehiculo.id, fecha_salida=date(2026, 7, 10),
        origen="Bogotá", destino="Cali", estado="en_curso", conductor_nombre="Yojan",
        pago_conductor=D("150000"),
    )
    sesion.add(viaje)
    sesion.flush()
    servicio = ViajeServicio(
        empresa_id=empresa.id, viaje_id=viaje.id, tipo_cobro="precio_fijo",
        cliente_nombre="Alba Ricaute", descripcion="Carga", valor_total=D("1200000"),
        abonado=D("700000"), estado="parcial",
    )
    sesion.add(servicio)
    sesion.flush()
    sesion.add(AbonoFlete(servicio_id=servicio.id, fecha=date(2026, 7, 10), valor=D("700000")))
    sesion.add_all([
        VehiculoGasto(empresa_id=empresa.id, vehiculo_id=vehiculo.id, viaje_id=viaje.id,
                      fecha=date(2026, 7, 10), categoria="combustible", valor=D("350000"),
                      pagado_por="caja"),
        VehiculoGasto(empresa_id=empresa.id, vehiculo_id=vehiculo.id, viaje_id=viaje.id,
                      fecha=date(2026, 7, 11), categoria="viaticos", concepto="Almuerzos",
                      valor=D("20000"), pagado_por="quesera"),
    ])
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
    assert len(script.get_heads()) == 1, f"cabezas: {script.get_heads()}"
    # Esta migración sigue en la cadena (después vino la del bot de Telegram, así que la
    # cabeza ya no es ella)
    assert REVISION in {r.revision for r in script.walk_revisions()}
    migracion = _cargar_migracion()
    assert migracion.revision == REVISION
    assert migracion.down_revision == ANTERIOR


def test_el_upgrade_crea_la_tabla_vacia_y_no_toca_ninguna_otra(base_vieja):
    engine = base_vieja
    assert TABLA not in _tablas(engine)
    forma_antes = _forma(engine)
    assert _plata(engine) == PLATA_DE_ANTES

    _correr(engine, _cargar_migracion().upgrade)

    assert TABLA in _tablas(engine)
    assert _forma(engine) == forma_antes, "la migración cambió una tabla que ya existía"
    assert _plata(engine) == PLATA_DE_ANTES, "la migración movió una cifra de plata"
    with engine.connect() as conn:
        assert conn.execute(text(f"SELECT COUNT(*) FROM {TABLA}")).scalar() == 0
    assert {
        "ix_viaje_viaticos_empresa_id", "ix_viaje_viaticos_estado", "ix_viaje_viaticos_fecha",
        "ix_viaje_viaticos_viaje_id",
    } <= _indices(engine, TABLA)


def test_la_tabla_de_la_migracion_es_la_del_modelo(base_vieja):
    """Si el modelo y la migración difieren, producción (alembic) y las pruebas (create_all)
    hablan de tablas distintas: el error aparece recién en Render, con plata real."""
    _correr(base_vieja, _cargar_migracion().upgrade)
    _correr(base_vieja, _cargar_traspasos().upgrade)
    de_la_migracion = {c[0]: c for c in _columnas(base_vieja, TABLA)}
    del_modelo = {c.name: c for c in ViajeViatico.__table__.columns}
    assert set(de_la_migracion) == set(del_modelo), (
        f"faltan en la migración: {set(del_modelo) - set(de_la_migracion)}; "
        f"sobran: {set(de_la_migracion) - set(del_modelo)}"
    )
    for nombre, columna in del_modelo.items():
        _, tipo, no_nula, default, _ = de_la_migracion[nombre]
        assert bool(no_nula) == (not columna.nullable or columna.primary_key), nombre
        assert (default is not None) == (columna.server_default is not None), nombre
    tipos = {nombre: col.type for nombre, col in del_modelo.items()}
    assert (tipos["valor"].precision, tipos["valor"].scale) == (14, 2)
    assert tipos["tipo"].length == 12 and tipos["concepto"].length == 200
    assert de_la_migracion["valor"][1] == "NUMERIC(14, 2)"
    assert de_la_migracion["tipo"][1] == "VARCHAR(12)"
    # Los índices del modelo son los de la migración
    del_modelo_ix = {ix.name for ix in ViajeViatico.__table__.indexes}
    assert del_modelo_ix == {i for i in _indices(base_vieja, TABLA) if i.startswith("ix_")}
    # Las dos CHECK, con su nombre
    sql = _sql_de_la_tabla(base_vieja)
    assert "ck_viaje_viaticos_valor_positivo" in sql and "ck_viaje_viaticos_tipo" in sql


def test_despues_del_upgrade_el_orm_guarda_y_lee_y_la_base_cuida_los_valores(base_vieja):
    _correr(base_vieja, _cargar_migracion().upgrade)
    _correr(base_vieja, _cargar_traspasos().upgrade)
    sesion = sessionmaker(bind=base_vieja, expire_on_commit=False)()
    try:
        viaje = sesion.query(Viaje).one()
        # El viaje de antes, leído con el código de hoy: las mismas cifras, sin viáticos
        assert viaje.viaticos == [] and not viaje.tiene_viaticos
        assert (viaje.caja_del_viaje, viaje.total_gastos_viaje, viaje.utilidad) == (
            D("200000"), D("520000"), D("680000"))
        assert (viaje.viaticos_entregados, viaje.viaticos_gastados, viaje.viaticos_devueltos,
                viaje.viaticos_saldo) == (D("0.00"),) * 4
        assert str(viaje.viaticos_saldo) == "0.00"

        sesion.add_all([
            ViajeViatico(empresa_id=viaje.empresa_id, viaje_id=viaje.id, tipo="entrega",
                         fecha=date(2026, 7, 9), valor=D("300000"), concepto="En efectivo"),
            ViajeViatico(empresa_id=viaje.empresa_id, viaje_id=viaje.id, tipo="devolucion",
                         fecha=date(2026, 7, 13), valor=D("40000")),
        ])
        sesion.commit()
        sesion.expire_all()
        viaje = sesion.query(Viaje).one()
        assert [(x.tipo, x.valor) for x in viaje.viaticos] == [
            ("entrega", D("300000")), ("devolucion", D("40000"))]
        assert all(x.created_at is not None and x.estado == "activo" for x in viaje.viaticos)
        assert (viaje.caja_del_viaje, viaje.utilidad, viaje.viaticos_por_devolver) == (
            D("-60000"), D("680000"), D("260000"))

        for malo in (
            {"tipo": "entrega", "valor": D("0")},
            {"tipo": "entrega", "valor": D("-1")},
            {"tipo": "pago", "valor": D("1")},
        ):
            sesion.add(ViajeViatico(empresa_id=viaje.empresa_id, viaje_id=viaje.id,
                                    fecha=date(2026, 7, 9), **malo))
            with pytest.raises(IntegrityError):
                sesion.commit()
            sesion.rollback()
    finally:
        sesion.close()


def test_el_downgrade_borra_la_tabla_y_deja_todo_como_estaba(base_vieja):
    engine = base_vieja
    migracion = _cargar_migracion()
    forma_vieja = _forma(engine)

    _correr(engine, migracion.upgrade)
    assert TABLA in _tablas(engine)
    _correr(engine, migracion.downgrade)

    assert TABLA not in _tablas(engine)
    assert _forma(engine) == forma_vieja
    assert _plata(engine) == PLATA_DE_ANTES, "bajar la migración movió una cifra de plata"
    _correr(engine, migracion.upgrade)
    assert TABLA in _tablas(engine)
