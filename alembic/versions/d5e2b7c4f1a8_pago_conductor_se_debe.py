"""pago del conductor que se le queda debiendo; fuera los adelantos por viaje

LO QUE PIDIÓ EL DUEÑO: al conductor ya no se le paga viaje por viaje sino el mes
completo de una vez. Cada viaje sigue teniendo su pago (es gasto del viaje: la utilidad no
cambia), pero desde una fecha ese pago no sale de la caja el día de salida: se le queda
debiendo a su nombre en «Lo que debe la turbo» hasta que se le paga.

  · `vehiculos.pago_conductor_se_debe_desde` (fecha, null): desde qué fecha de salida
    pasa eso. Nace null en todos: nada cambia hasta que alguien la ponga en el vehículo.
  · Se borra `viaje_adelantos_conductor` (de c3f8a1d6e9b4, un día antes): los adelantos
    por viaje se reemplazan por los préstamos de la turbo, que se descuentan de lo que se
    le debe. Si quedó algún adelanto vigente, la migración se detiene
    sin tocar nada (no se borra plata anotada).

Revision ID: d5e2b7c4f1a8
Revises: c3f8a1d6e9b4
Create Date: 2026-12-14 12:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'd5e2b7c4f1a8'
down_revision: Union[str, None] = 'c3f8a1d6e9b4'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_INDICES = ('empresa_id', 'estado', 'fecha', 'viaje_id')


MENSAJE_CON_ADELANTOS = (
    "viaje_adelantos_conductor tiene {n} adelanto(s) vigente(s): no se borra la tabla. "
    "Elimínelos primero en la versión anterior (o decida qué hacer con ellos) y vuelva a "
    "desplegar"
)


def upgrade() -> None:
    # Nunca se pierde plata anotada: si alguien alcanzó a registrar un adelanto, la
    # migración se detiene (start.sh usa `set -e`: el despliegue falla y sigue la versión
    # anterior) en vez de borrarlo en silencio
    vigentes = op.get_bind().execute(
        sa.text('SELECT count(*) FROM viaje_adelantos_conductor WHERE deleted_at IS NULL')
    ).scalar()
    if vigentes:
        raise RuntimeError(MENSAJE_CON_ADELANTOS.format(n=vigentes))
    op.add_column('vehiculos', sa.Column('pago_conductor_se_debe_desde', sa.Date(), nullable=True))
    for columna in reversed(_INDICES):
        op.drop_index(
            op.f(f'ix_viaje_adelantos_conductor_{columna}'), table_name='viaje_adelantos_conductor'
        )
    op.drop_table('viaje_adelantos_conductor')


def downgrade() -> None:
    # La tabla vuelve VACÍA (como nació) y los vehículos pierden la fecha: el pago de
    # todos los viajes vuelve a salir de la caja el día de salida.
    op.create_table('viaje_adelantos_conductor',
    sa.Column('viaje_id', sa.Uuid(), nullable=False),
    sa.Column('fecha', sa.Date(), nullable=False),
    sa.Column('valor', sa.Numeric(precision=14, scale=2), nullable=False),
    sa.Column('concepto', sa.String(length=200), nullable=True),
    sa.Column('empresa_id', sa.Uuid(), nullable=False),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.Column('deleted_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('created_by', sa.Uuid(), nullable=True),
    sa.Column('updated_by', sa.Uuid(), nullable=True),
    sa.Column('estado', sa.String(length=30), server_default='activo', nullable=False),
    sa.CheckConstraint('valor > 0', name='ck_viaje_adelantos_conductor_valor_positivo'),
    sa.ForeignKeyConstraint(['empresa_id'], ['empresas.id'], ),
    sa.ForeignKeyConstraint(['viaje_id'], ['viajes.id'], ),
    sa.PrimaryKeyConstraint('id')
    )
    for columna in _INDICES:
        op.create_index(
            op.f(f'ix_viaje_adelantos_conductor_{columna}'), 'viaje_adelantos_conductor',
            [columna], unique=False,
        )
    op.drop_column('vehiculos', 'pago_conductor_se_debe_desde')
