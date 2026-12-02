"""caja y deudas de la turbo: quién puso la plata y los movimientos de su cuenta

LO QUE PIDIÓ EL DUEÑO: a veces la turbo no ha generado caja suficiente y hay que
prestarle, y a veces el chofer pone de su bolsillo y toca regresárselo; quiere llevar
ese control y verlo en gráficas.

DOS COSAS, NINGUNA DESTRUCTIVA:

1. `pagado_por` y `pagado_por_nombre` en los tres egresos del vehículo
   (`vehiculo_gastos`, `vehiculo_mantenimientos`, `vehiculo_documentos`).
   `pagado_por` nace NOT NULL con server_default 'caja': TODO lo que ya está guardado
   queda como "salió de la caja de la turbo", que es lo que siempre se asumió. Ni una
   cifra de gastos, utilidad o resumen cambia; lo único nuevo es poder marcar que otro
   puso la plata. `pagado_por_nombre` nace anulable: solo se llena cuando pagó el chofer.

2. La tabla `transporte_movimientos`: préstamo, pago de deuda, aporte y retiro de la
   cuenta de la turbo. Nace vacía. La caja y las deudas NO se guardan en columnas: salen
   de sumar cobros, egresos y movimientos, así que no hay saldo que migrar ni backfill.

Con la tabla vacía la caja de cada turbo arranca en "lo cobrado menos lo gastado", que es
la pura verdad de lo registrado: si el resultado es negativo, ese faltante es justo lo
que alguien tuvo que poner (un préstamo que el dueño registra con la fecha en que pasó).

Revision ID: b3f7c1e9a5d2
Revises: e4a8c1f7b2d9
Create Date: 2026-12-02 10:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'b3f7c1e9a5d2'
down_revision: Union[str, None] = 'e4a8c1f7b2d9'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLAS_CON_PAGADOR = ('vehiculo_gastos', 'vehiculo_mantenimientos', 'vehiculo_documentos')


def upgrade() -> None:
    for tabla in TABLAS_CON_PAGADOR:
        op.add_column(
            tabla,
            sa.Column('pagado_por', sa.String(length=10), server_default='caja', nullable=False),
        )
        op.add_column(
            tabla,
            sa.Column('pagado_por_nombre', sa.String(length=150), nullable=True),
        )

    op.create_table('transporte_movimientos',
    sa.Column('vehiculo_id', sa.Uuid(), nullable=False),
    sa.Column('fecha', sa.Date(), nullable=False),
    sa.Column('tipo', sa.String(length=15), nullable=False),
    sa.Column('contraparte', sa.String(length=10), server_default='quesera', nullable=False),
    sa.Column('contraparte_nombre', sa.String(length=150), nullable=True),
    sa.Column('valor', sa.Numeric(precision=14, scale=2), nullable=False),
    sa.Column('metodo', sa.String(length=30), nullable=False),
    sa.Column('concepto', sa.String(length=300), nullable=True),
    sa.Column('empresa_id', sa.Uuid(), nullable=False),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('deleted_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('created_by', sa.Uuid(), nullable=True),
    sa.Column('updated_by', sa.Uuid(), nullable=True),
    sa.Column('estado', sa.String(length=30), server_default='activo', nullable=False),
    sa.ForeignKeyConstraint(['empresa_id'], ['empresas.id'], ),
    sa.ForeignKeyConstraint(['vehiculo_id'], ['vehiculos.id'], ),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_transporte_movimientos_empresa_id'), 'transporte_movimientos', ['empresa_id'], unique=False)
    op.create_index(op.f('ix_transporte_movimientos_estado'), 'transporte_movimientos', ['estado'], unique=False)
    op.create_index(op.f('ix_transporte_movimientos_fecha'), 'transporte_movimientos', ['fecha'], unique=False)
    op.create_index(op.f('ix_transporte_movimientos_tipo'), 'transporte_movimientos', ['tipo'], unique=False)
    op.create_index(op.f('ix_transporte_movimientos_vehiculo_id'), 'transporte_movimientos', ['vehiculo_id'], unique=False)


def downgrade() -> None:
    # AL BAJAR SE PIERDE QUIÉN PUSO LA PLATA Y TODOS LOS MOVIMIENTOS: los egresos que el
    # chofer o la quesera pagaron quedan como pagados por la caja, y las deudas y los
    # préstamos registrados desaparecen con la tabla. Las cifras de gastos y utilidad no
    # cambian (nunca dependieron de esto); la caja y lo que se debe, sí.
    op.drop_index(op.f('ix_transporte_movimientos_vehiculo_id'), table_name='transporte_movimientos')
    op.drop_index(op.f('ix_transporte_movimientos_tipo'), table_name='transporte_movimientos')
    op.drop_index(op.f('ix_transporte_movimientos_fecha'), table_name='transporte_movimientos')
    op.drop_index(op.f('ix_transporte_movimientos_estado'), table_name='transporte_movimientos')
    op.drop_index(op.f('ix_transporte_movimientos_empresa_id'), table_name='transporte_movimientos')
    op.drop_table('transporte_movimientos')
    for tabla in reversed(TABLAS_CON_PAGADOR):
        with op.batch_alter_table(tabla, schema=None) as batch_op:
            batch_op.drop_column('pagado_por_nombre')
            batch_op.drop_column('pagado_por')
