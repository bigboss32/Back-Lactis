"""adelantos al conductor: la tabla de lo que se le adelantó de su pago de un viaje

LO QUE PIDIÓ EL DUEÑO: «la turbo le adelantó al chofer algo»: una parte del pago del
conductor de un viaje se le da antes. Esa parte sale de la caja el día del adelanto y
solo el resto sale el día de salida (como siempre). La utilidad del viaje no cambia: el
pago es el mismo.

UNA TABLA NUEVA, NADA MÁS. `viaje_adelantos_conductor` nace vacía: los viajes de antes
siguen con todo su pago saliendo de la caja el día de salida.

Revision ID: c3f8a1d6e9b4
Revises: e6b2d9f4a7c1
Create Date: 2026-12-14 00:30:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'c3f8a1d6e9b4'
down_revision: Union[str, None] = 'e6b2d9f4a7c1'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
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
    op.create_index(op.f('ix_viaje_adelantos_conductor_empresa_id'), 'viaje_adelantos_conductor', ['empresa_id'], unique=False)
    op.create_index(op.f('ix_viaje_adelantos_conductor_estado'), 'viaje_adelantos_conductor', ['estado'], unique=False)
    op.create_index(op.f('ix_viaje_adelantos_conductor_fecha'), 'viaje_adelantos_conductor', ['fecha'], unique=False)
    op.create_index(op.f('ix_viaje_adelantos_conductor_viaje_id'), 'viaje_adelantos_conductor', ['viaje_id'], unique=False)


def downgrade() -> None:
    # AL BAJAR SE PIERDEN LOS ADELANTOS: el pago de esos viajes vuelve a salir entero de la
    # caja el día de salida (el total de la caja hoy no cambia; sí la caja de días pasados).
    op.drop_index(op.f('ix_viaje_adelantos_conductor_viaje_id'), table_name='viaje_adelantos_conductor')
    op.drop_index(op.f('ix_viaje_adelantos_conductor_fecha'), table_name='viaje_adelantos_conductor')
    op.drop_index(op.f('ix_viaje_adelantos_conductor_estado'), table_name='viaje_adelantos_conductor')
    op.drop_index(op.f('ix_viaje_adelantos_conductor_empresa_id'), table_name='viaje_adelantos_conductor')
    op.drop_table('viaje_adelantos_conductor')
