"""Los créditos de ElevenLabs de cada día: habla_consumo.creditos.

Cada modelo de voz gasta distinto (Flash 0,5 créditos por carácter, Multilingual v2 1).
Se guardan los créditos al reservar, con el modelo de ese momento, para que la tarjeta
«Gasto en IA» no cuente los días de antes con el modelo de hoy. Las filas que ya hay
quedan en NULL (no se sabe con qué modelo se hablaron) y se estiman como antes.

Revision ID: e6b2d9f4a7c1
Revises: d8f3a6c1e5b2
Create Date: 2026-12-05
"""
import sqlalchemy as sa

from alembic import op

revision = "e6b2d9f4a7c1"
down_revision = "d8f3a6c1e5b2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("habla_consumo", schema=None) as batch_op:
        batch_op.add_column(sa.Column("creditos", sa.Float(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("habla_consumo", schema=None) as batch_op:
        batch_op.drop_column("creditos")
