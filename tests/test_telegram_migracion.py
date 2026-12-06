"""LA MIGRACIÓN DEL BOT DE TELEGRAM: seis tablas nuevas, cinco columnas de origen en los
gastos, y NO mueve un peso.

Se prueba LA MIGRACIÓN DE VERDAD (el mismo `upgrade()` que correrá `alembic upgrade head`
sobre la base del cliente) con el patrón de `test_transporte_viaticos_migracion.py`: se
arma la base con los modelos de hoy, se guardan los gastos de un viaje de los de antes y
se le quitan las tablas y las columnas nuevas, así que la base queda con la forma exacta
que tenía en d6b1f4a8c3e7.

LO QUE SE MIDE: que después de subir la migración
  · las seis tablas existen, vacías, con las columnas, índices (también los únicos
    parciales) y CHECK del modelo;
  · los gastos de antes quedaron con origen='lactis' y las otras cuatro columnas en NULL,
    y ninguna cifra, fecha, categoría ni pagador se movió;
  · ninguna otra tabla cambió;
  · el ORM guarda y lee sobre la base migrada SIN defaults a mano, y la base rechaza lo
    que no debe (dos Telegram activos para el mismo conductor, un origen inventado…);
  · bajar la migración deja todo como estaba y se puede volver a subir.

LAS CIFRAS, a mano: entrega de viáticos $300.000; almuerzo $15.000 y hotel $60.000
pagados con viáticos; combustible $350.000 pagado por la caja.
    gastado con viáticos = 15.000 + 60.000 = 75.000; le quedan 300.000 − 75.000 = 225.000
    gastos del viaje = 75.000 + 350.000 = 425.000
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
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.models_registry  # noqa: F401  (registra todas las tablas en Base)
from app.core.database import Base
from app.modules.empresas.models import Empresa
from app.modules.telegram.models import (
    AVISO_VIAJE_FINALIZADO,
    AVISOS_CADA_GASTO,
    IaConsumo,
    TelegramAvisoViaje,
    TelegramCodigo,
    TelegramMensaje,
    TelegramUpdate,
    TelegramVinculo,
)
from app.modules.transporte.models import Vehiculo, VehiculoGasto, Viaje, ViajeViatico

D = Decimal
BACK = Path(__file__).resolve().parents[1]
REVISION = "a9c4e2f7b1d8"
ANTERIOR = "d6b1f4a8c3e7"
MODELOS_NUEVOS = (
    TelegramUpdate, TelegramVinculo, TelegramCodigo, TelegramMensaje, IaConsumo,
    TelegramAvisoViaje,
)
TABLAS_NUEVAS = tuple(m.__tablename__ for m in MODELOS_NUEVOS)
COLUMNAS_NUEVAS = (
    "origen", "telegram_mensaje_id", "reportado_por", "mensaje_original", "categoria_leida",
)


def _cargar_migracion():
    ruta = BACK / "alembic" / "versions" / f"{REVISION}_bot_de_telegram.py"
    spec = importlib.util.spec_from_file_location("migracion_bot_de_telegram", ruta)
    modulo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modulo)
    return modulo


def _cargar_invitados():
    """La migración que después le agregó los invitados a los avisos a las tablas del bot
    (d8f3a6c1e5b2): el modelo de hoy es el de las dos."""
    ruta = BACK / "alembic" / "versions" / "d8f3a6c1e5b2_invitados_a_los_avisos.py"
    spec = importlib.util.spec_from_file_location("migracion_invitados_a_los_avisos", ruta)
    modulo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modulo)
    return modulo


def _subir_al_modelo(engine) -> None:
    """Esta migración y las que después cambiaron sus tablas: así queda lo que dice el
    modelo de hoy."""
    _correr(engine, _cargar_migracion().upgrade)
    _correr(engine, _cargar_invitados().upgrade)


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


def _forma(engine, *, sin: tuple[str, ...] = ()) -> dict[str, list[tuple]]:
    return {t: _columnas(engine, t) for t in sorted(_tablas(engine)) if t not in sin}


def _indices(engine, tabla) -> set[str]:
    with engine.connect() as conn:
        return {fila[1] for fila in conn.execute(text(f"PRAGMA index_list({tabla})"))}


def _sql(engine, tipo, nombre) -> str:
    with engine.connect() as conn:
        return conn.execute(
            text("SELECT sql FROM sqlite_master WHERE type=:tipo AND name=:n"),
            {"tipo": tipo, "n": nombre},
        ).scalar_one()


def _plata(engine) -> list[tuple]:
    """Los gastos de antes, leídos en crudo (sin el ORM)."""
    with engine.connect() as conn:
        filas = conn.execute(text(
            "SELECT fecha, categoria, concepto, valor, pagado_por FROM vehiculo_gastos "
            "ORDER BY valor"
        )).all()
    return [(f[0], f[1], f[2], D(str(f[3])), f[4]) for f in filas]


PLATA_DE_ANTES = [
    ("2026-12-01", "viaticos", "almuerzo", D("15000"), "viaticos"),
    ("2026-12-01", "viaticos", "hotel", D("60000"), "viaticos"),
    ("2026-12-01", "combustible", None, D("350000"), "caja"),
]


def _quitar_lo_nuevo(engine) -> None:
    """Le da a la base la forma de d6b1f4a8c3e7: fuera las tablas y las columnas nuevas.
    En SQLite una columna con FK, índice o CHECK no se puede soltar con ALTER TABLE, así
    que se rehace la tabla con el modo batch de alembic (igual que haría a mano un DBA)."""
    with engine.begin() as conn:
        contexto = MigrationContext.configure(conn)
        with Operations.context(contexto) as op:
            with op.batch_alter_table("vehiculo_gastos", recreate="always") as batch:
                batch.drop_constraint("ck_vehiculo_gastos_origen", type_="check")
                batch.drop_index("ix_vehiculo_gastos_telegram_mensaje_id")
                for columna in COLUMNAS_NUEVAS:
                    batch.drop_column(columna)
        for tabla in reversed(TABLAS_NUEVAS):
            conn.execute(text(f"DROP TABLE {tabla}"))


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
        empresa_id=empresa.id, numero=1, vehiculo_id=vehiculo.id, fecha_salida=date(2026, 12, 1),
        origen="Bogotá", destino="Puerto Boyacá", estado="en_curso", conductor_nombre="Pedro",
        pago_conductor=D("0"),
    )
    sesion.add(viaje)
    sesion.flush()
    sesion.add_all([
        ViajeViatico(empresa_id=empresa.id, viaje_id=viaje.id, tipo="entrega",
                     fecha=date(2026, 12, 1), valor=D("300000")),
        VehiculoGasto(empresa_id=empresa.id, vehiculo_id=vehiculo.id, viaje_id=viaje.id,
                      fecha=date(2026, 12, 1), categoria="viaticos", concepto="almuerzo",
                      valor=D("15000"), pagado_por="viaticos"),
        VehiculoGasto(empresa_id=empresa.id, vehiculo_id=vehiculo.id, viaje_id=viaje.id,
                      fecha=date(2026, 12, 1), categoria="viaticos", concepto="hotel",
                      valor=D("60000"), pagado_por="viaticos"),
        VehiculoGasto(empresa_id=empresa.id, vehiculo_id=vehiculo.id, viaje_id=viaje.id,
                      fecha=date(2026, 12, 1), categoria="combustible", valor=D("350000"),
                      pagado_por="caja"),
    ])
    sesion.commit()
    sesion.close()

    _quitar_lo_nuevo(engine)
    try:
        yield engine
    finally:
        Base.metadata.drop_all(bind=engine)


def test_la_migracion_cuelga_de_la_anterior_y_la_cadena_sigue_con_una_sola_cabeza():
    """Dos cabezas de alembic son un deploy roto en Render (`alembic upgrade head` falla)."""
    script = ScriptDirectory.from_config(Config(str(BACK / "alembic.ini")))
    assert len(script.get_heads()) == 1, f"cabezas: {script.get_heads()}"
    assert REVISION in {r.revision for r in script.walk_revisions()}
    migracion = _cargar_migracion()
    assert migracion.revision == REVISION
    assert migracion.down_revision == ANTERIOR


def test_la_base_vieja_tiene_la_forma_de_antes(base_vieja):
    """Si el arreglo de la base vieja fallara, el resto de pruebas mediría otra cosa."""
    assert not set(TABLAS_NUEVAS) & _tablas(base_vieja)
    nombres = {c[0] for c in _columnas(base_vieja, "vehiculo_gastos")}
    assert not set(COLUMNAS_NUEVAS) & nombres
    with base_vieja.connect() as conn:
        fks = conn.execute(text("PRAGMA foreign_key_list(vehiculo_gastos)")).all()
    assert "telegram_mensajes" not in {f[2] for f in fks}
    assert "ck_vehiculo_gastos_origen" not in _sql(base_vieja, "table", "vehiculo_gastos")
    assert _plata(base_vieja) == PLATA_DE_ANTES


def test_el_upgrade_crea_las_tablas_vacias_y_los_gastos_de_antes_quedan_de_lactis(base_vieja):
    engine = base_vieja
    forma_antes = _forma(engine, sin=("vehiculo_gastos",))
    gastos_antes = _columnas(engine, "vehiculo_gastos")

    _correr(engine, _cargar_migracion().upgrade)

    assert set(TABLAS_NUEVAS) <= _tablas(engine)
    with engine.connect() as conn:
        for tabla in TABLAS_NUEVAS:
            assert conn.execute(text(f"SELECT COUNT(*) FROM {tabla}")).scalar() == 0, tabla
        origen = conn.execute(text(
            "SELECT origen, telegram_mensaje_id, reportado_por, mensaje_original, "
            "categoria_leida FROM vehiculo_gastos"
        )).all()
    assert origen == [("lactis", None, None, None, None)] * 3
    assert _plata(engine) == PLATA_DE_ANTES, "la migración movió una cifra de plata"
    # Ninguna otra tabla cambió de forma, y en vehiculo_gastos solo se AGREGARON columnas
    assert _forma(engine, sin=("vehiculo_gastos", *TABLAS_NUEVAS)) == forma_antes
    gastos_despues = _columnas(engine, "vehiculo_gastos")
    assert gastos_despues[: len(gastos_antes)] == gastos_antes
    assert [c[0] for c in gastos_despues[len(gastos_antes):]] == list(COLUMNAS_NUEVAS)


@pytest.mark.parametrize("modelo", MODELOS_NUEVOS, ids=lambda m: m.__tablename__)
def test_cada_tabla_de_la_migracion_es_la_del_modelo(base_vieja, modelo):
    """Si el modelo y la migración difieren, producción (alembic) y las pruebas (create_all)
    hablan de tablas distintas: el error aparece recién en Render."""
    _subir_al_modelo(base_vieja)
    tabla = modelo.__tablename__
    de_la_migracion = {c[0]: c for c in _columnas(base_vieja, tabla)}
    del_modelo = {c.name: c for c in modelo.__table__.columns}
    assert set(de_la_migracion) == set(del_modelo), (
        f"faltan en la migración: {set(del_modelo) - set(de_la_migracion)}; "
        f"sobran: {set(de_la_migracion) - set(del_modelo)}"
    )
    for nombre, columna in del_modelo.items():
        tipo, no_nula, default, pk = de_la_migracion[nombre][1:]
        assert bool(no_nula) == (not columna.nullable), nombre
        assert (default is not None) == (columna.server_default is not None), nombre
        assert bool(pk) == columna.primary_key, nombre
        largo = getattr(columna.type, "length", None)
        if largo:
            assert tipo == f"VARCHAR({largo})", nombre
    # Los índices del modelo (también los únicos parciales) son los de la migración
    del_modelo_ix = {ix.name for ix in modelo.__table__.indexes}
    assert del_modelo_ix == {
        i for i in _indices(base_vieja, tabla) if not i.startswith("sqlite_autoindex")
    }
    # Las CHECK, con su nombre
    sql = _sql(base_vieja, "table", tabla)
    for ck in modelo.__table__.constraints:
        if ck.__class__.__name__ == "CheckConstraint":
            assert ck.name in sql, ck.name


def test_los_indices_unicos_del_vinculo_son_parciales(base_vieja):
    """Sin el WHERE, un conductor desvinculado no podría volver a vincularse nunca."""
    _correr(base_vieja, _cargar_migracion().upgrade)
    for nombre, condicion in (
        ("uq_tg_conductor_activo", "tipo='conductor' AND deleted_at IS NULL"),
        ("uq_tg_conductor_clave", "tipo='conductor' AND deleted_at IS NULL"),
        ("uq_tg_usuario_activo", "tipo='usuario' AND deleted_at IS NULL AND estado='activo'"),
        ("uq_tg_usuario_chat", "tipo='usuario' AND deleted_at IS NULL AND estado='activo'"),
        ("uq_tg_usuario_pendiente", "tipo='usuario' AND deleted_at IS NULL AND estado='pendiente'"),
        ("uq_tg_usuario_chat_pendiente", "tipo='usuario' AND deleted_at IS NULL AND estado='pendiente'"),
    ):
        sql = _sql(base_vieja, "index", nombre)
        assert sql.startswith("CREATE UNIQUE INDEX") and sql.endswith(f"WHERE {condicion}"), sql


def test_las_columnas_nuevas_del_gasto_son_las_del_modelo(base_vieja):
    _correr(base_vieja, _cargar_migracion().upgrade)
    de_la_migracion = {c[0]: c for c in _columnas(base_vieja, "vehiculo_gastos")}
    del_modelo = {c.name: c for c in VehiculoGasto.__table__.columns}
    assert set(de_la_migracion) == set(del_modelo)
    for nombre in COLUMNAS_NUEVAS:
        columna = del_modelo[nombre]
        tipo, no_nula, default, _ = de_la_migracion[nombre][1:]
        assert tipo == f"VARCHAR({columna.type.length})" or tipo == "CHAR(32)", nombre
        assert bool(no_nula) == (not columna.nullable), nombre
        assert (default is not None) == (columna.server_default is not None), nombre
    assert "ix_vehiculo_gastos_telegram_mensaje_id" in _indices(base_vieja, "vehiculo_gastos")
    assert "ck_vehiculo_gastos_origen" in _sql(base_vieja, "table", "vehiculo_gastos")
    with base_vieja.connect() as conn:
        fks = conn.execute(text("PRAGMA foreign_key_list(vehiculo_gastos)")).all()
    assert ("telegram_mensajes", "telegram_mensaje_id", "id") in {(f[2], f[3], f[4]) for f in fks}


def test_despues_del_upgrade_el_orm_guarda_y_lee_y_la_base_cuida_los_valores(base_vieja):
    _subir_al_modelo(base_vieja)
    fabrica = sessionmaker(bind=base_vieja, autoflush=False, expire_on_commit=False)
    sesion = fabrica()

    def rechaza(objeto) -> None:
        """La BASE lo rechaza (no el ORM): por eso va en una sesión aparte, que no conoce
        la fila que ya existe con la misma llave."""
        otra = fabrica()
        try:
            otra.add(objeto)
            with pytest.raises(IntegrityError):
                otra.commit()
            otra.rollback()
        finally:
            otra.close()

    try:
        viaje = sesion.query(Viaje).one()
        empresa_id = viaje.empresa_id
        # El viaje de antes, leído con el código de hoy: las mismas cifras
        assert (viaje.viaticos_gastados, viaje.viaticos_por_devolver, viaje.total_gastos_viaje) == (
            D("75000"), D("225000"), D("425000"))
        assert {g.origen for g in viaje.gastos_vigentes} == {"lactis"}

        # Un update sin defaults a mano
        sesion.add(TelegramUpdate(bot_id=123, update_id=1, tipo="mensaje", payload={"a": 1}))
        sesion.commit()
        sesion.expire_all()
        update = sesion.get(TelegramUpdate, (123, 1))
        assert (update.estado, update.intentos, update.respondido, update.recibido_en is not None) == (
            "pendiente", 0, False, True)
        rechaza(TelegramUpdate(bot_id=123, update_id=1, tipo="mensaje"))  # reenvío de Telegram
        rechaza(TelegramUpdate(bot_id=123, update_id=2, tipo="mensaje", estado="raro"))

        # Vínculos: uno activo por Telegram y uno activo por conductor (clave) en la empresa
        pedro = TelegramVinculo(
            empresa_id=empresa_id, tipo="conductor", conductor_nombre="Pedro",
            conductor_clave="pedro", telegram_user_id=111, chat_id=111,
        )
        sesion.add(pedro)
        sesion.commit()
        sesion.expire_all()
        assert (pedro.estado, pedro.avisos_modo, pedro.vinculado_en is not None) == (
            "activo", AVISOS_CADA_GASTO, True)
        rechaza(TelegramVinculo(empresa_id=empresa_id, tipo="conductor", conductor_nombre="Pedro",
                                conductor_clave="pedro", telegram_user_id=222, chat_id=222))
        rechaza(TelegramVinculo(empresa_id=empresa_id, tipo="conductor", conductor_nombre="Juan",
                                conductor_clave="juan", telegram_user_id=111, chat_id=111))
        rechaza(TelegramVinculo(empresa_id=empresa_id, tipo="conductor", conductor_nombre="Juan",
                                telegram_user_id=333, chat_id=333))  # sin clave
        rechaza(TelegramVinculo(empresa_id=empresa_id, tipo="conductor", conductor_nombre="Juan",
                                conductor_clave="juan", telegram_user_id=333, chat_id=333,
                                estado="raro"))
        rechaza(TelegramVinculo(empresa_id=empresa_id, tipo="conductor", conductor_nombre="Juan",
                                conductor_clave="juan", telegram_user_id=333, chat_id=333,
                                avisos_modo="a_veces"))
        # Desvinculado (soft delete), el conductor puede volver a vincularse con otro Telegram
        pedro.deleted_at = datetime.now(timezone.utc)
        pedro.estado = "inactivo"
        pedro.motivo_baja = "reemplazado"
        sesion.commit()
        nuevo = TelegramVinculo(
            empresa_id=empresa_id, tipo="conductor", conductor_nombre="Pedro",
            conductor_clave="pedro", telegram_user_id=222, chat_id=222,
        )
        sesion.add(nuevo)
        sesion.commit()

        # Un mensaje y un gasto que lo apunta
        mensaje = TelegramMensaje(
            empresa_id=empresa_id, vinculo_id=nuevo.id, bot_id=123, update_id=5, chat_id=222,
            telegram_message_id=9, fecha_mensaje=datetime(2026, 12, 2, 15, tzinfo=timezone.utc),
            clase="texto", texto="peaje 12500", resultado="anotado", viaje_id=viaje.id,
        )
        sesion.add(mensaje)
        sesion.commit()
        sesion.expire_all()
        assert (mensaje.n_pregunta, mensaje.avisos_pendientes) == (0, False)
        rechaza(TelegramMensaje(
            empresa_id=empresa_id, vinculo_id=nuevo.id, bot_id=123, update_id=5, chat_id=222,
            telegram_message_id=10, fecha_mensaje=datetime(2026, 12, 2, tzinfo=timezone.utc),
            clase="texto", resultado="anotado",
        ))  # el mismo update dos veces: la plata no se anota dos veces
        rechaza(TelegramMensaje(
            empresa_id=empresa_id, vinculo_id=nuevo.id, bot_id=123, update_id=6, chat_id=222,
            telegram_message_id=11, fecha_mensaje=datetime(2026, 12, 2, tzinfo=timezone.utc),
            clase="video", resultado="anotado",
        ))
        rechaza(TelegramMensaje(
            empresa_id=empresa_id, vinculo_id=nuevo.id, bot_id=123, update_id=7, chat_id=222,
            telegram_message_id=12, fecha_mensaje=datetime(2026, 12, 2, tzinfo=timezone.utc),
            clase="texto", resultado="quien_sabe",
        ))

        gasto = VehiculoGasto(
            empresa_id=empresa_id, vehiculo_id=viaje.vehiculo_id, viaje_id=viaje.id,
            fecha=date(2026, 12, 2), categoria="viaticos", concepto="Peaje: peaje",
            valor=D("12500"), pagado_por="viaticos", origen="telegram",
            telegram_mensaje_id=mensaje.id, reportado_por="Pedro",
            mensaje_original="peaje 12500", categoria_leida="peaje",
        )
        sesion.add(gasto)
        sesion.commit()
        sesion.expire_all()
        assert (gasto.origen, gasto.telegram_mensaje_id, gasto.categoria_leida) == (
            "telegram", mensaje.id, "peaje")
        viaje = sesion.query(Viaje).one()
        assert viaje.viaticos_gastados == D("87500")  # 75.000 + 12.500
        rechaza(VehiculoGasto(
            empresa_id=empresa_id, vehiculo_id=viaje.vehiculo_id, fecha=date(2026, 12, 2),
            categoria="otros", valor=D("1"), origen="whatsapp",
        ))

        # Topes y avisos: uno por (empresa, día) y uno por (viaje, tipo)
        sesion.add(IaConsumo(empresa_id=empresa_id, dia=date(2026, 12, 2)))
        sesion.commit()
        consumo = sesion.get(IaConsumo, (empresa_id, date(2026, 12, 2)))
        assert (consumo.lecturas, consumo.segundos_voz) == (0, 0)
        rechaza(IaConsumo(empresa_id=empresa_id, dia=date(2026, 12, 2)))
        sesion.add(TelegramAvisoViaje(viaje_id=viaje.id, tipo=AVISO_VIAJE_FINALIZADO,
                                      empresa_id=empresa_id))
        sesion.commit()
        rechaza(TelegramAvisoViaje(viaje_id=viaje.id, tipo=AVISO_VIAJE_FINALIZADO,
                                   empresa_id=empresa_id))

        # Códigos: el hash es único
        vence = datetime(2026, 12, 4, tzinfo=timezone.utc)
        sesion.add(TelegramCodigo(empresa_id=empresa_id, codigo_hash="a" * 64, tipo="conductor",
                                  conductor_nombre="Pedro", vence_en=vence))
        sesion.commit()
        rechaza(TelegramCodigo(empresa_id=empresa_id, codigo_hash="a" * 64, tipo="conductor",
                               conductor_nombre="Pedro", vence_en=vence))
    finally:
        sesion.close()


def test_el_downgrade_deja_todo_como_estaba_y_se_puede_volver_a_subir(base_vieja):
    engine = base_vieja
    migracion = _cargar_migracion()
    forma_vieja = _forma(engine)

    _correr(engine, migracion.upgrade)
    assert set(TABLAS_NUEVAS) <= _tablas(engine)
    _correr(engine, migracion.downgrade)

    assert not set(TABLAS_NUEVAS) & _tablas(engine)
    assert _forma(engine) == forma_vieja
    assert _plata(engine) == PLATA_DE_ANTES, "bajar la migración movió una cifra de plata"
    assert "ix_vehiculo_gastos_telegram_mensaje_id" not in _indices(engine, "vehiculo_gastos")

    _correr(engine, migracion.upgrade)
    assert set(TABLAS_NUEVAS) <= _tablas(engine)
    with engine.connect() as conn:
        assert conn.execute(text("SELECT DISTINCT origen FROM vehiculo_gastos")).all() == [
            ("lactis",)]
