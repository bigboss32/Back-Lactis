"""la cuota mensual de la turbo

LO QUE PIDIÓ EL DUEÑO: anotar el pago de la cuota de la turbo, que se paga cada mes, y
que Lactis avise cuando un mes se queda sin pagar.

  · El pago es un gasto general con la categoría nueva `cuota_turbo`: la columna
    `vehiculo_gastos.categoria` es texto libre, así que no cambia de forma.
  · `vehiculos.cuota_desde` (fecha, null): vencimiento de la primera cuota que vigila
    Lactis; su día es el de cada mes. `vehiculos.cuota_valor` (Numeric(14, 2), null): lo
    que se paga cada mes. Nacen null en todos: nada avisa hasta que alguien las ponga.

Revision ID: f2a7c9e1b3d5
Revises: d5e2b7c4f1a8
Create Date: 2026-12-19 12:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'f2a7c9e1b3d5'
down_revision: Union[str, None] = 'd5e2b7c4f1a8'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('vehiculos', sa.Column('cuota_desde', sa.Date(), nullable=True))
    op.add_column('vehiculos', sa.Column('cuota_valor', sa.Numeric(14, 2), nullable=True))


def downgrade() -> None:
    # Los pagos ya anotados se quedan (son gastos con su categoría); solo se deja de vigilar
    op.drop_column('vehiculos', 'cuota_valor')
    op.drop_column('vehiculos', 'cuota_desde')
