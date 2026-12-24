"""los viáticos que sobran pasan al siguiente viaje

LO QUE PIDIÓ EL DUEÑO: que lo que al conductor le sobre de los viáticos de un viaje se
pueda pasar al siguiente, en vez de devolverlo a la caja y volvérselo a entregar.

`viaje_viaticos.traspaso_id` (uuid, null, con índice): las dos filas de un mismo traspaso
(la que sale de un viaje y la que llega al otro) llevan el mismo. Nace null en todas: lo ya
anotado sigue siendo entregas y devoluciones de verdad, y ninguna cifra cambia.

Revision ID: b8d3f6a1c9e2
Revises: f2a7c9e1b3d5
Create Date: 2026-12-23 12:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'b8d3f6a1c9e2'
down_revision: Union[str, None] = 'f2a7c9e1b3d5'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('viaje_viaticos', sa.Column('traspaso_id', sa.Uuid(), nullable=True))
    op.create_index(
        op.f('ix_viaje_viaticos_traspaso_id'), 'viaje_viaticos', ['traspaso_id'], unique=False
    )


def downgrade() -> None:
    # Las dos mitades se quedan como una devolución y una entrega: las cuentas no cambian
    op.drop_index(op.f('ix_viaje_viaticos_traspaso_id'), table_name='viaje_viaticos')
    op.drop_column('viaje_viaticos', 'traspaso_id')
