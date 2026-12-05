"""respuestas en voz del bot: el cupo diario de caracteres de cada empresa

Cuando el conductor manda una nota de voz, el bot le contesta con el texto (y sus
botones) y además en voz, con ElevenLabs. La voz se cobra por carácter, así que cada
empresa tiene un tope diario: UNA TABLA NUEVA, habla_consumo (empresa, día, caracteres),
con el mismo patrón que ia_consumo. No toca ninguna otra tabla ni mueve un peso.

Revision ID: c7e2b5a9d4f1
Revises: a9c4e2f7b1d8
Create Date: 2026-12-05 10:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'c7e2b5a9d4f1'
down_revision: Union[str, None] = 'a9c4e2f7b1d8'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table('habla_consumo',
    sa.Column('empresa_id', sa.Uuid(), nullable=False),
    sa.Column('dia', sa.Date(), nullable=False),
    sa.Column('caracteres', sa.Integer(), server_default='0', nullable=False),
    sa.ForeignKeyConstraint(['empresa_id'], ['empresas.id'], ),
    sa.PrimaryKeyConstraint('empresa_id', 'dia', name='pk_habla_consumo')
    )


def downgrade() -> None:
    op.drop_table('habla_consumo')
