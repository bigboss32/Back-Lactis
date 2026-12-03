"""varios productos en un flete: la tabla de líneas del servicio

LO QUE PIDIÓ EL DUEÑO: un flete que lleve varios productos, cada uno con su unidad
(kilos, cajas, bultos, unidades o valor fijo), su cantidad y su precio por unidad:
"200 cajas de tomate a $5.000 + 30 kg de queso a $1.200". Sigue siendo UN solo servicio
(una cartera, unos abonos); su valor total es la suma de las líneas.

UNA TABLA NUEVA, NADA MÁS. No toca ni una columna de `viaje_servicios` ni de ninguna
otra tabla, no mueve una cifra y no tiene backfill: todos los fletes que ya existen
quedan SIN líneas y se siguen calculando como siempre (por kilo o a precio fijo). Solo
los fletes que se registren desde ahora con varios productos tendrán líneas.

`viaje_servicio_lineas` no lleva empresa_id (como `abonos_flete`): el tenant viene del
servicio padre, y la llave foránea es ON DELETE CASCADE, así que borrar un servicio se
lleva sus líneas. Nace vacía.

Revision ID: a4d9e7c2b8f1
Revises: b3f7c1e9a5d2
Create Date: 2026-12-02 15:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'a4d9e7c2b8f1'
down_revision: Union[str, None] = 'b3f7c1e9a5d2'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table('viaje_servicio_lineas',
    sa.Column('servicio_id', sa.Uuid(), nullable=False),
    sa.Column('orden', sa.Integer(), nullable=False),
    sa.Column('descripcion', sa.String(length=120), nullable=False),
    sa.Column('unidad', sa.String(length=10), nullable=False),
    sa.Column('cantidad', sa.Numeric(precision=12, scale=2), nullable=False),
    sa.Column('precio_unitario', sa.Numeric(precision=14, scale=2), nullable=False),
    sa.Column('valor', sa.Numeric(precision=14, scale=2), nullable=False),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.Column('deleted_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('created_by', sa.Uuid(), nullable=True),
    sa.Column('updated_by', sa.Uuid(), nullable=True),
    sa.Column('estado', sa.String(length=30), server_default='activo', nullable=False),
    sa.ForeignKeyConstraint(['servicio_id'], ['viaje_servicios.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_viaje_servicio_lineas_estado'), 'viaje_servicio_lineas', ['estado'], unique=False)
    op.create_index(op.f('ix_viaje_servicio_lineas_servicio_id'), 'viaje_servicio_lineas', ['servicio_id'], unique=False)


def downgrade() -> None:
    # AL BAJAR SE PIERDE EL DETALLE DE PRODUCTOS de los fletes que se registraron con
    # varias líneas: el servicio conserva su valor total, sus abonos y su cartera (esas
    # cifras viven en `viaje_servicios` y nunca dependieron de esta tabla), pero ya no
    # se sabe cuántas cajas ni a qué precio. Los fletes de antes no se ven afectados.
    op.drop_index(op.f('ix_viaje_servicio_lineas_servicio_id'), table_name='viaje_servicio_lineas')
    op.drop_index(op.f('ix_viaje_servicio_lineas_estado'), table_name='viaje_servicio_lineas')
    op.drop_table('viaje_servicio_lineas')
