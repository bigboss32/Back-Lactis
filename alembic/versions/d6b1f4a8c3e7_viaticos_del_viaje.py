"""viáticos del viaje: la tabla de entregas y devoluciones de viáticos

LO QUE PIDIÓ EL DUEÑO: al salir de viaje se le entrega plata al conductor para los
viáticos (sale de la caja de la turbo ese día), se anota en qué se gastó, uno a uno
(almuerzo, hotel, parqueadero…), y al final se ve si sobró (el conductor la devuelve y
vuelve a entrar a la caja) o si el conductor puso de su bolsillo (la turbo se lo debe).

UNA TABLA NUEVA, NADA MÁS. `viaje_viaticos` guarda solo las ENTREGAS y las
DEVOLUCIONES de cada viaje. Los gastos van en `vehiculo_gastos` con
pagado_por='viaticos' (y categoría 'viaticos'): 'viaticos' cabe en el String(10) de
`pagado_por`, así que esa tabla NO cambia de forma, y los gastos entran solos en la
utilidad, el resumen y la caja como cualquier otro gasto del viaje. Lo que el conductor
puso de más no se guarda: se calcula.

No hay backfill: los gastos de antes con categoría 'viaticos' (pagados por la caja, el
chofer, la quesera o fiados) no cambian ni de pagador ni de cifra. La tabla nace vacía.

Revision ID: d6b1f4a8c3e7
Revises: a4d9e7c2b8f1
Create Date: 2026-12-03 22:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'd6b1f4a8c3e7'
down_revision: Union[str, None] = 'a4d9e7c2b8f1'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table('viaje_viaticos',
    sa.Column('viaje_id', sa.Uuid(), nullable=False),
    sa.Column('tipo', sa.String(length=12), nullable=False),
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
    sa.CheckConstraint('valor > 0', name='ck_viaje_viaticos_valor_positivo'),
    sa.CheckConstraint("tipo IN ('entrega', 'devolucion')", name='ck_viaje_viaticos_tipo'),
    sa.ForeignKeyConstraint(['empresa_id'], ['empresas.id'], ),
    sa.ForeignKeyConstraint(['viaje_id'], ['viajes.id'], ),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_viaje_viaticos_empresa_id'), 'viaje_viaticos', ['empresa_id'], unique=False)
    op.create_index(op.f('ix_viaje_viaticos_estado'), 'viaje_viaticos', ['estado'], unique=False)
    op.create_index(op.f('ix_viaje_viaticos_fecha'), 'viaje_viaticos', ['fecha'], unique=False)
    op.create_index(op.f('ix_viaje_viaticos_viaje_id'), 'viaje_viaticos', ['viaje_id'], unique=False)


def downgrade() -> None:
    # AL BAJAR SE PIERDEN LAS ENTREGAS Y DEVOLUCIONES DE VIÁTICOS: la caja vuelve a tener
    # esa plata como si nunca hubiera salido. Los gastos de viáticos (vehiculo_gastos con
    # pagado_por='viaticos') se quedan; con el código de antes se leerían como de la
    # quesera (pagador desconocido) y el flujo de la caja reventaría: bajar exige antes
    # pasarlos a 'caja' a mano si hay alguno.
    op.drop_index(op.f('ix_viaje_viaticos_viaje_id'), table_name='viaje_viaticos')
    op.drop_index(op.f('ix_viaje_viaticos_fecha'), table_name='viaje_viaticos')
    op.drop_index(op.f('ix_viaje_viaticos_estado'), table_name='viaje_viaticos')
    op.drop_index(op.f('ix_viaje_viaticos_empresa_id'), table_name='viaje_viaticos')
    op.drop_table('viaje_viaticos')
