"""Invitados a los avisos del bot: personas sin usuario de Lactis que reciben en su
Telegram los avisos de los gastos anotados (tipo de vínculo y de código 'invitado').

Revision ID: d8f3a6c1e5b2
Revises: c7e2b5a9d4f1
Create Date: 2026-12-05
"""
import sqlalchemy as sa

from alembic import op

revision = "d8f3a6c1e5b2"
down_revision = "c7e2b5a9d4f1"
branch_labels = None
depends_on = None

# Copias fijas (una migración no importa el modelo: el modelo cambia, la migración no).
TIPOS_ANTES = "tipo IN ('conductor','usuario')"
TIPOS_AHORA = "tipo IN ('conductor','usuario','invitado')"
FORMA_ANTES = (
    "(tipo='conductor' AND conductor_nombre IS NOT NULL AND conductor_clave IS NOT NULL"
    " AND usuario_id IS NULL) OR "
    "(tipo='usuario' AND usuario_id IS NOT NULL AND conductor_nombre IS NULL"
    " AND conductor_clave IS NULL)"
)
FORMA_AHORA = (
    FORMA_ANTES
    + " OR (tipo='invitado' AND invitado_nombre IS NOT NULL AND usuario_id IS NULL"
    " AND conductor_nombre IS NULL AND conductor_clave IS NULL)"
)
SOLO_INVITADO_ACTIVO = "tipo='invitado' AND deleted_at IS NULL"


def upgrade() -> None:
    # batch: en Postgres son ALTER normales; en SQLite (las pruebas) rehace la tabla.
    with op.batch_alter_table("telegram_vinculos", schema=None) as batch_op:
        batch_op.add_column(sa.Column("invitado_nombre", sa.String(length=150), nullable=True))
        batch_op.drop_constraint("ck_telegram_vinculos_tipo", type_="check")
        batch_op.drop_constraint("ck_telegram_vinculos_forma", type_="check")
        batch_op.create_check_constraint("ck_telegram_vinculos_tipo", TIPOS_AHORA)
        batch_op.create_check_constraint("ck_telegram_vinculos_forma", FORMA_AHORA)
    op.create_index(
        "uq_tg_invitado_chat", "telegram_vinculos", ["empresa_id", "telegram_user_id"],
        unique=True,
        postgresql_where=sa.text(SOLO_INVITADO_ACTIVO), sqlite_where=sa.text(SOLO_INVITADO_ACTIVO),
    )
    with op.batch_alter_table("telegram_codigos", schema=None) as batch_op:
        batch_op.add_column(sa.Column("invitado_nombre", sa.String(length=150), nullable=True))
        batch_op.drop_constraint("ck_telegram_codigos_tipo", type_="check")
        batch_op.create_check_constraint("ck_telegram_codigos_tipo", TIPOS_AHORA)


def downgrade() -> None:
    # Los invitados no caben en la forma de antes: se borran (no tienen plata, solo
    # recibían avisos). Primero los códigos, que apuntan a los vínculos.
    # (Ningún telegram_mensaje apunta a un invitado: los mensajes son de conductores.)
    op.execute("DELETE FROM telegram_codigos WHERE tipo = 'invitado'")
    op.execute("DELETE FROM telegram_vinculos WHERE tipo = 'invitado'")
    with op.batch_alter_table("telegram_codigos", schema=None) as batch_op:
        batch_op.drop_constraint("ck_telegram_codigos_tipo", type_="check")
        batch_op.create_check_constraint("ck_telegram_codigos_tipo", TIPOS_ANTES)
        batch_op.drop_column("invitado_nombre")
    op.drop_index("uq_tg_invitado_chat", table_name="telegram_vinculos")
    with op.batch_alter_table("telegram_vinculos", schema=None) as batch_op:
        batch_op.drop_constraint("ck_telegram_vinculos_forma", type_="check")
        batch_op.drop_constraint("ck_telegram_vinculos_tipo", type_="check")
        batch_op.create_check_constraint("ck_telegram_vinculos_tipo", TIPOS_ANTES)
        batch_op.create_check_constraint("ck_telegram_vinculos_forma", FORMA_ANTES)
        batch_op.drop_column("invitado_nombre")
