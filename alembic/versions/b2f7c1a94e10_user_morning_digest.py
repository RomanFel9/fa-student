"""Утренняя рассылка расписания: признак подписки у пользователя

Revision ID: b2f7c1a94e10
Revises: 105d8f3d6d4e
Create Date: 2026-08-16 23:00:00.000000

server_default обязателен: столбец добавляется в работающую базу,
и без значения по умолчанию существующие строки остались бы с NULL
при nullable=False. Значение true — рассылка включена, отписаться
можно кнопкой в боте.
"""
import sqlalchemy as sa
from alembic import op

revision = 'b2f7c1a94e10'
down_revision = '105d8f3d6d4e'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        'users',
        sa.Column('morning_digest', sa.Boolean(), nullable=False,
                  server_default=sa.true()),
    )


def downgrade() -> None:
    op.drop_column('users', 'morning_digest')
