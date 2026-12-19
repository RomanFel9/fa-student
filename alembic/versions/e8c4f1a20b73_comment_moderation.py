"""Проверка комментариев и уведомления о вопросах

Revision ID: e8c4f1a20b73
Revises: d7e2b45c9a31
Create Date: 2026-09-08 01:00:00.000000

Комментарии к заданиям теперь проходят проверку: обсуждение видит
вся группа, и разбирать чужую перебранку под заданием приходится
старосте. Проверка сдвигает эту работу на минуту вперёд.

Уже написанные комментарии переводятся в «опубликовано»: они
провисели на виду недели, и прятать их задним числом — значит
сломать переписку, которую люди уже прочитали.

server_default обязателен у всех столбцов: они добавляются
в работающую базу, где строки уже есть.
"""
import sqlalchemy as sa
from alembic import op

revision = 'e8c4f1a20b73'
down_revision = 'd7e2b45c9a31'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('homework_comments',
                  sa.Column('status', sa.String(length=12), nullable=False,
                            server_default='published'))
    op.add_column('homework_comments',
                  sa.Column('moderated_by', sa.Integer(), nullable=True))
    op.add_column('homework_comments',
                  sa.Column('moderated_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('homework_comments',
                  sa.Column('reject_reason', sa.String(length=300), nullable=True))
    op.create_index('ix_homework_comments_status', 'homework_comments', ['status'])
    op.create_index('ix_comment_status', 'homework_comments',
                    ['status', 'created_at'])

    # Значение по умолчанию для НОВЫХ комментариев — «на проверке».
    # Существующие уже опубликованы, поэтому умолчание меняется
    # только после переноса.
    op.alter_column('homework_comments', 'status',
                    server_default='pending', existing_type=sa.String(length=12))

    op.add_column('users',
                  sa.Column('comment_notify', sa.Boolean(), nullable=False,
                            server_default=sa.true()))


def downgrade() -> None:
    op.drop_column('users', 'comment_notify')
    op.drop_index('ix_comment_status', table_name='homework_comments')
    op.drop_index('ix_homework_comments_status', table_name='homework_comments')
    op.drop_column('homework_comments', 'reject_reason')
    op.drop_column('homework_comments', 'moderated_at')
    op.drop_column('homework_comments', 'moderated_by')
    op.drop_column('homework_comments', 'status')
