"""bot de telegram: los conductores mandan los gastos del viaje y Lactis los anota

LO QUE PIDIÓ EL DUEÑO: que el conductor, desde la carretera, mande por Telegram el
gasto (escrito, la foto del recibo o una nota de voz) y que Lactis lo anote solo en los
viáticos de su viaje en curso, con un botón para deshacer y preguntas cuando algo no
está claro. Hoy el conductor guarda los recibos y el dueño los transcribe al final.

SEIS TABLAS NUEVAS, y ninguna guarda plata:
  · telegram_updates: cada update de Telegram, confirmado antes de procesarlo (llave
    bot_id + update_id) para que un reenvío no se procese dos veces;
  · telegram_vinculos: qué Telegram es de qué conductor (por nombre) o de qué usuario.
    Con índices únicos parciales: un Telegram es conductor de una sola empresa, y un
    conductor tiene un solo Telegram activo por empresa;
  · telegram_codigos: los códigos de vinculación, solo su SHA-256;
  · telegram_mensajes: cada mensaje del conductor, lo que leyó la IA y en qué terminó;
  · ia_consumo: lecturas de la IA y segundos de voz por empresa y día (los topes);
  · telegram_avisos_viaje: qué aviso de un viaje ya se mandó, para no repetirlo.

Y CINCO COLUMNAS EN vehiculo_gastos: origen, telegram_mensaje_id, reportado_por,
mensaje_original y categoria_leida. NO MUEVE UN PESO: ningún valor, fecha, categoría ni
pagador cambia. Los gastos que ya existen quedan con origen='lactis' por el
server_default (que es la verdad: todos se anotaron a mano) y con las otras cuatro en
NULL. En SQLite las columnas con FK y CHECK obligan a rehacer la tabla, por eso va con
batch_alter_table; en Postgres son ALTER TABLE normales.

Revision ID: a9c4e2f7b1d8
Revises: d6b1f4a8c3e7
Create Date: 2026-12-04 10:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'a9c4e2f7b1d8'
down_revision: Union[str, None] = 'd6b1f4a8c3e7'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# Nombre explícito para poder quitarlo al bajar (es el que Postgres le pondría solo).
FK_GASTO_MENSAJE = 'vehiculo_gastos_telegram_mensaje_id_fkey'
SOLO_CONDUCTOR_ACTIVO = "tipo='conductor' AND deleted_at IS NULL"
SOLO_USUARIO_ACTIVO = "tipo='usuario' AND deleted_at IS NULL AND estado='activo'"
SOLO_USUARIO_PENDIENTE = "tipo='usuario' AND deleted_at IS NULL AND estado='pendiente'"


def _columnas_de_auditoria() -> list[sa.Column]:
    """Las del TenantMixin + AuditMixin, en el orden en que las pone el modelo."""
    return [
        sa.Column('empresa_id', sa.Uuid(), nullable=False),
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('deleted_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_by', sa.Uuid(), nullable=True),
        sa.Column('updated_by', sa.Uuid(), nullable=True),
        sa.Column('estado', sa.String(length=30), server_default='activo', nullable=False),
    ]


def _indices_de_auditoria(tabla: str) -> None:
    op.create_index(op.f(f'ix_{tabla}_empresa_id'), tabla, ['empresa_id'], unique=False)
    op.create_index(op.f(f'ix_{tabla}_estado'), tabla, ['estado'], unique=False)


def upgrade() -> None:
    # 1. telegram_updates (global: llega antes de saber de qué empresa es)
    op.create_table('telegram_updates',
    sa.Column('bot_id', sa.BigInteger(), autoincrement=False, nullable=False),
    sa.Column('update_id', sa.BigInteger(), autoincrement=False, nullable=False),
    sa.Column('recibido_en', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.Column('telegram_user_id', sa.BigInteger(), nullable=True),
    sa.Column('chat_id', sa.BigInteger(), nullable=True),
    sa.Column('tipo', sa.String(length=12), nullable=False),
    sa.Column('payload', sa.JSON(), nullable=True),
    sa.Column('estado', sa.String(length=12), server_default='pendiente', nullable=False),
    sa.Column('intentos', sa.Integer(), server_default='0', nullable=False),
    sa.Column('tomado_en', sa.DateTime(timezone=True), nullable=True),
    sa.Column('respondido', sa.Boolean(), server_default=sa.false(), nullable=False),
    sa.Column('error', sa.String(length=300), nullable=True),
    sa.CheckConstraint(
        "estado IN ('pendiente','procesando','procesado','error','ignorado')",
        name='ck_telegram_updates_estado',
    ),
    sa.PrimaryKeyConstraint('bot_id', 'update_id', name='pk_telegram_updates')
    )
    op.create_index(op.f('ix_telegram_updates_estado'), 'telegram_updates', ['estado'], unique=False)
    op.create_index(op.f('ix_telegram_updates_recibido_en'), 'telegram_updates', ['recibido_en'], unique=False)
    op.create_index('ix_tg_updates_usuario_fecha', 'telegram_updates', ['telegram_user_id', 'recibido_en'], unique=False)

    # 2. telegram_vinculos, con sus índices únicos parciales (solo los vínculos vigentes)
    op.create_table('telegram_vinculos',
    sa.Column('tipo', sa.String(length=10), nullable=False),
    sa.Column('conductor_nombre', sa.String(length=150), nullable=True),
    sa.Column('conductor_clave', sa.String(length=150), nullable=True),
    sa.Column('usuario_id', sa.Uuid(), nullable=True),
    sa.Column('telegram_user_id', sa.BigInteger(), nullable=False),
    sa.Column('chat_id', sa.BigInteger(), nullable=False),
    sa.Column('telegram_usuario', sa.String(length=64), nullable=True),
    sa.Column('telegram_nombre', sa.String(length=150), nullable=True),
    sa.Column('vinculado_en', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.Column('ultimo_mensaje_en', sa.DateTime(timezone=True), nullable=True),
    sa.Column('motivo_baja', sa.String(length=30), nullable=True),
    sa.Column('pregunta_pendiente_id', sa.Uuid(), nullable=True),
    sa.Column('avisos_modo', sa.String(length=12), server_default='cada_gasto', nullable=False),
    sa.Column('ultimo_resumen_dia', sa.Date(), nullable=True),
    *_columnas_de_auditoria(),
    sa.CheckConstraint("tipo IN ('conductor','usuario')", name='ck_telegram_vinculos_tipo'),
    sa.CheckConstraint(
        "(tipo='conductor' AND conductor_nombre IS NOT NULL AND conductor_clave IS NOT NULL"
        " AND usuario_id IS NULL) OR "
        "(tipo='usuario' AND usuario_id IS NOT NULL AND conductor_nombre IS NULL"
        " AND conductor_clave IS NULL)",
        name='ck_telegram_vinculos_forma',
    ),
    sa.CheckConstraint("estado IN ('pendiente','activo','inactivo')", name='ck_telegram_vinculos_estado'),
    sa.CheckConstraint(
        "avisos_modo IN ('cada_gasto','resumen','ninguno')", name='ck_telegram_vinculos_avisos_modo'
    ),
    sa.ForeignKeyConstraint(['empresa_id'], ['empresas.id'], ),
    sa.ForeignKeyConstraint(['usuario_id'], ['usuarios.id'], ),
    sa.PrimaryKeyConstraint('id')
    )
    _indices_de_auditoria('telegram_vinculos')
    op.create_index(op.f('ix_telegram_vinculos_telegram_user_id'), 'telegram_vinculos', ['telegram_user_id'], unique=False)
    op.create_index(op.f('ix_telegram_vinculos_usuario_id'), 'telegram_vinculos', ['usuario_id'], unique=False)
    op.create_index(
        'uq_tg_conductor_activo', 'telegram_vinculos', ['telegram_user_id'], unique=True,
        postgresql_where=sa.text(SOLO_CONDUCTOR_ACTIVO), sqlite_where=sa.text(SOLO_CONDUCTOR_ACTIVO),
    )
    op.create_index(
        'uq_tg_conductor_clave', 'telegram_vinculos', ['empresa_id', 'conductor_clave'], unique=True,
        postgresql_where=sa.text(SOLO_CONDUCTOR_ACTIVO), sqlite_where=sa.text(SOLO_CONDUCTOR_ACTIVO),
    )
    op.create_index(
        'uq_tg_usuario_activo', 'telegram_vinculos', ['empresa_id', 'usuario_id'], unique=True,
        postgresql_where=sa.text(SOLO_USUARIO_ACTIVO), sqlite_where=sa.text(SOLO_USUARIO_ACTIVO),
    )
    op.create_index(
        'uq_tg_usuario_chat', 'telegram_vinculos', ['empresa_id', 'telegram_user_id'], unique=True,
        postgresql_where=sa.text(SOLO_USUARIO_ACTIVO), sqlite_where=sa.text(SOLO_USUARIO_ACTIVO),
    )
    op.create_index(
        'uq_tg_usuario_pendiente', 'telegram_vinculos', ['empresa_id', 'usuario_id'], unique=True,
        postgresql_where=sa.text(SOLO_USUARIO_PENDIENTE), sqlite_where=sa.text(SOLO_USUARIO_PENDIENTE),
    )
    op.create_index(
        'uq_tg_usuario_chat_pendiente', 'telegram_vinculos', ['empresa_id', 'telegram_user_id'],
        unique=True,
        postgresql_where=sa.text(SOLO_USUARIO_PENDIENTE), sqlite_where=sa.text(SOLO_USUARIO_PENDIENTE),
    )

    # 3. telegram_codigos (solo el hash: el código no se guarda)
    op.create_table('telegram_codigos',
    sa.Column('codigo_hash', sa.String(length=64), nullable=False),
    sa.Column('tipo', sa.String(length=10), nullable=False),
    sa.Column('conductor_nombre', sa.String(length=150), nullable=True),
    sa.Column('usuario_id', sa.Uuid(), nullable=True),
    sa.Column('vence_en', sa.DateTime(timezone=True), nullable=False),
    sa.Column('usado_en', sa.DateTime(timezone=True), nullable=True),
    sa.Column('vinculo_id', sa.Uuid(), nullable=True),
    *_columnas_de_auditoria(),
    sa.CheckConstraint("tipo IN ('conductor','usuario')", name='ck_telegram_codigos_tipo'),
    sa.ForeignKeyConstraint(['empresa_id'], ['empresas.id'], ),
    sa.ForeignKeyConstraint(['usuario_id'], ['usuarios.id'], ),
    sa.ForeignKeyConstraint(['vinculo_id'], ['telegram_vinculos.id'], ),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('codigo_hash')
    )
    _indices_de_auditoria('telegram_codigos')

    # 4. telegram_mensajes
    op.create_table('telegram_mensajes',
    sa.Column('vinculo_id', sa.Uuid(), nullable=False),
    sa.Column('bot_id', sa.BigInteger(), nullable=False),
    sa.Column('update_id', sa.BigInteger(), nullable=False),
    sa.Column('chat_id', sa.BigInteger(), nullable=False),
    sa.Column('telegram_message_id', sa.BigInteger(), nullable=False),
    sa.Column('fecha_mensaje', sa.DateTime(timezone=True), nullable=False),
    sa.Column('clase', sa.String(length=12), nullable=False),
    sa.Column('texto', sa.String(length=2000), nullable=True),
    sa.Column('transcripcion', sa.String(length=2000), nullable=True),
    sa.Column('archivo_file_id', sa.String(length=200), nullable=True),
    sa.Column('archivo_unique_id', sa.String(length=64), nullable=True),
    sa.Column('media_group_id', sa.String(length=64), nullable=True),
    sa.Column('lectura', sa.JSON(), nullable=True),
    sa.Column('ia_modelo', sa.String(length=40), nullable=True),
    sa.Column('ia_request_id', sa.String(length=80), nullable=True),
    sa.Column('ia_uso', sa.JSON(), nullable=True),
    sa.Column('resultado', sa.String(length=14), nullable=False),
    sa.Column('motivo', sa.String(length=30), nullable=True),
    sa.Column('viaje_id', sa.Uuid(), nullable=True),
    sa.Column('pregunta', sa.JSON(), nullable=True),
    sa.Column('n_pregunta', sa.Integer(), server_default='0', nullable=False),
    sa.Column('respuestas', sa.JSON(), nullable=True),
    sa.Column('respuesta_message_id', sa.BigInteger(), nullable=True),
    sa.Column('avisos', sa.JSON(), nullable=True),
    sa.Column('avisos_pendientes', sa.Boolean(), server_default=sa.false(), nullable=False),
    sa.Column('continua_de_id', sa.Uuid(), nullable=True),
    sa.Column('deshecho_en', sa.DateTime(timezone=True), nullable=True),
    sa.Column('deshecho_por', sa.String(length=150), nullable=True),
    *_columnas_de_auditoria(),
    sa.CheckConstraint("clase IN ('texto','foto','documento','voz')", name='ck_telegram_mensajes_clase'),
    sa.CheckConstraint(
        "resultado IN ('anotado','pregunta','reenviado','respondido','no_anotado',"
        "'deshecho','reemplazado','error')",
        name='ck_telegram_mensajes_resultado',
    ),
    sa.ForeignKeyConstraint(['continua_de_id'], ['telegram_mensajes.id'], ),
    sa.ForeignKeyConstraint(['empresa_id'], ['empresas.id'], ),
    sa.ForeignKeyConstraint(['viaje_id'], ['viajes.id'], ),
    sa.ForeignKeyConstraint(['vinculo_id'], ['telegram_vinculos.id'], ),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('bot_id', 'update_id', name='uq_tg_mensaje_update')
    )
    _indices_de_auditoria('telegram_mensajes')
    op.create_index(op.f('ix_telegram_mensajes_archivo_unique_id'), 'telegram_mensajes', ['archivo_unique_id'], unique=False)
    op.create_index(op.f('ix_telegram_mensajes_resultado'), 'telegram_mensajes', ['resultado'], unique=False)
    op.create_index(op.f('ix_telegram_mensajes_vinculo_id'), 'telegram_mensajes', ['vinculo_id'], unique=False)

    # 5. ia_consumo (los topes de la factura de la IA)
    op.create_table('ia_consumo',
    sa.Column('empresa_id', sa.Uuid(), nullable=False),
    sa.Column('dia', sa.Date(), nullable=False),
    sa.Column('lecturas', sa.Integer(), server_default='0', nullable=False),
    sa.Column('segundos_voz', sa.Integer(), server_default='0', nullable=False),
    sa.ForeignKeyConstraint(['empresa_id'], ['empresas.id'], ),
    sa.PrimaryKeyConstraint('empresa_id', 'dia', name='pk_ia_consumo')
    )

    # 6. telegram_avisos_viaje (un aviso de cada tipo por viaje, nunca dos)
    op.create_table('telegram_avisos_viaje',
    sa.Column('viaje_id', sa.Uuid(), nullable=False),
    sa.Column('tipo', sa.String(length=30), nullable=False),
    sa.Column('empresa_id', sa.Uuid(), nullable=False),
    sa.Column('enviado_en', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.Column('message_id', sa.BigInteger(), nullable=True),
    sa.ForeignKeyConstraint(['empresa_id'], ['empresas.id'], ),
    sa.ForeignKeyConstraint(['viaje_id'], ['viajes.id'], ),
    sa.PrimaryKeyConstraint('viaje_id', 'tipo', name='pk_telegram_avisos_viaje')
    )
    op.create_index(op.f('ix_telegram_avisos_viaje_empresa_id'), 'telegram_avisos_viaje', ['empresa_id'], unique=False)

    # 7. El origen de cada gasto. Lo de antes queda 'lactis' por el server_default.
    with op.batch_alter_table('vehiculo_gastos', schema=None) as batch_op:
        batch_op.add_column(sa.Column('origen', sa.String(length=10), server_default='lactis', nullable=False))
        batch_op.add_column(sa.Column('telegram_mensaje_id', sa.Uuid(), nullable=True))
        batch_op.add_column(sa.Column('reportado_por', sa.String(length=150), nullable=True))
        batch_op.add_column(sa.Column('mensaje_original', sa.String(length=1000), nullable=True))
        batch_op.add_column(sa.Column('categoria_leida', sa.String(length=30), nullable=True))
        batch_op.create_index(batch_op.f('ix_vehiculo_gastos_telegram_mensaje_id'), ['telegram_mensaje_id'], unique=False)
        batch_op.create_foreign_key(FK_GASTO_MENSAJE, 'telegram_mensajes', ['telegram_mensaje_id'], ['id'])
        batch_op.create_check_constraint('ck_vehiculo_gastos_origen', "origen IN ('lactis','telegram')")


def downgrade() -> None:
    # AL BAJAR SE PIERDE EL RASTRO DEL BOT: qué gasto llegó por Telegram, quién lo mandó
    # y con qué palabras, los vínculos (los conductores tendrían que volver a vincularse)
    # y lo que leyó la IA. Los GASTOS se quedan con sus cifras, fechas y pagadores: los
    # que anotó el bot siguen en los viáticos de su viaje como si se hubieran anotado a
    # mano, y ninguna cuenta de la caja cambia.
    with op.batch_alter_table('vehiculo_gastos', schema=None) as batch_op:
        batch_op.drop_constraint('ck_vehiculo_gastos_origen', type_='check')
        batch_op.drop_constraint(FK_GASTO_MENSAJE, type_='foreignkey')
        batch_op.drop_index(batch_op.f('ix_vehiculo_gastos_telegram_mensaje_id'))
        batch_op.drop_column('categoria_leida')
        batch_op.drop_column('mensaje_original')
        batch_op.drop_column('reportado_por')
        batch_op.drop_column('telegram_mensaje_id')
        batch_op.drop_column('origen')

    op.drop_index(op.f('ix_telegram_avisos_viaje_empresa_id'), table_name='telegram_avisos_viaje')
    op.drop_table('telegram_avisos_viaje')
    op.drop_table('ia_consumo')

    op.drop_index(op.f('ix_telegram_mensajes_vinculo_id'), table_name='telegram_mensajes')
    op.drop_index(op.f('ix_telegram_mensajes_resultado'), table_name='telegram_mensajes')
    op.drop_index(op.f('ix_telegram_mensajes_archivo_unique_id'), table_name='telegram_mensajes')
    op.drop_index(op.f('ix_telegram_mensajes_estado'), table_name='telegram_mensajes')
    op.drop_index(op.f('ix_telegram_mensajes_empresa_id'), table_name='telegram_mensajes')
    op.drop_table('telegram_mensajes')

    op.drop_index(op.f('ix_telegram_codigos_estado'), table_name='telegram_codigos')
    op.drop_index(op.f('ix_telegram_codigos_empresa_id'), table_name='telegram_codigos')
    op.drop_table('telegram_codigos')

    op.drop_index('uq_tg_usuario_chat_pendiente', table_name='telegram_vinculos')
    op.drop_index('uq_tg_usuario_pendiente', table_name='telegram_vinculos')
    op.drop_index('uq_tg_usuario_chat', table_name='telegram_vinculos')
    op.drop_index('uq_tg_usuario_activo', table_name='telegram_vinculos')
    op.drop_index('uq_tg_conductor_clave', table_name='telegram_vinculos')
    op.drop_index('uq_tg_conductor_activo', table_name='telegram_vinculos')
    op.drop_index(op.f('ix_telegram_vinculos_usuario_id'), table_name='telegram_vinculos')
    op.drop_index(op.f('ix_telegram_vinculos_telegram_user_id'), table_name='telegram_vinculos')
    op.drop_index(op.f('ix_telegram_vinculos_estado'), table_name='telegram_vinculos')
    op.drop_index(op.f('ix_telegram_vinculos_empresa_id'), table_name='telegram_vinculos')
    op.drop_table('telegram_vinculos')

    op.drop_index('ix_tg_updates_usuario_fecha', table_name='telegram_updates')
    op.drop_index(op.f('ix_telegram_updates_recibido_en'), table_name='telegram_updates')
    op.drop_index(op.f('ix_telegram_updates_estado'), table_name='telegram_updates')
    op.drop_table('telegram_updates')
