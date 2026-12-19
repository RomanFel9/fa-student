"""Уведомления в личном кабинете

Revision ID: f2a91c7e34d8
Revises: e8c4f1a20b73
Create Date: 2026-09-08 02:00:00.000000

Рассылка в мессенджер решает не всё: её отключают, сообщение тонет
в общем потоке, а преподаватель, заходящий в систему раз в неделю,
узнаёт о вопросе к своему заданию только внутри неё.
"""
import sqlalchemy as sa
from alembic import op

revision = 'f2a91c7e34d8'
down_revision = 'e8c4f1a20b73'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'notifications',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('user_id', sa.Integer(), nullable=False),
        sa.Column('kind', sa.String(length=20), nullable=False),
        sa.Column('title', sa.String(length=200), nullable=False),
        sa.Column('body', sa.Text(), nullable=True),
        sa.Column('homework_id', sa.Integer(), nullable=True),
        sa.Column('comment_id', sa.Integer(), nullable=True),
        sa.Column('is_read', sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column('read_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['homework_id'], ['homeworks.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['comment_id'], ['homework_comments.id'],
                                ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_notifications_user_id', 'notifications', ['user_id'])
    op.create_index('ix_notifications_kind', 'notifications', ['kind'])
    op.create_index('ix_notifications_is_read', 'notifications', ['is_read'])
    op.create_index('ix_notifications_created_at', 'notifications', ['created_at'])
    op.create_index('ix_notifications_homework_id', 'notifications', ['homework_id'])
    # Главный запрос экрана: непрочитанные этого человека, свежие сверху
    op.create_index('ix_notification_user_unread', 'notifications',
                    ['user_id', 'is_read', 'created_at'])


def downgrade() -> None:
    op.drop_table('notifications')
