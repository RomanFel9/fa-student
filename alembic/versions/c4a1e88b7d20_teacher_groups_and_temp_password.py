"""Закрепление преподавателей за группами и пометка временного пароля

Revision ID: c4a1e88b7d20
Revises: b2f7c1a94e10
Create Date: 2026-08-17 01:00:00.000000

Таблица teacher_groups закрывает дыру в правах: прежде проверка
для роли TEACHER возвращала безусловное True, и преподаватель мог
править задания в любой группе университета.

server_default у новых столбцов обязателен — они добавляются
в работающую базу, где строки уже есть.
"""
import sqlalchemy as sa
from alembic import op

revision = 'c4a1e88b7d20'
down_revision = 'b2f7c1a94e10'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'teacher_groups',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('user_id', sa.Integer(), nullable=False),
        sa.Column('group_id', sa.Integer(), nullable=False),
        sa.Column('source', sa.String(length=20), nullable=False,
                  server_default='schedule'),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['group_id'], ['groups.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('user_id', 'group_id', name='uq_teacher_group'),
    )
    op.create_index('ix_teacher_groups_user_id', 'teacher_groups', ['user_id'])
    op.create_index('ix_teacher_groups_group_id', 'teacher_groups', ['group_id'])
    op.create_index('ix_teacher_group_user', 'teacher_groups',
                    ['user_id', 'group_id'])

    op.add_column('users', sa.Column('password_is_temporary', sa.Boolean(),
                                     nullable=False, server_default=sa.false()))
    op.add_column('users', sa.Column('password_changed_at',
                                     sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column('users', 'password_changed_at')
    op.drop_column('users', 'password_is_temporary')
    op.drop_index('ix_teacher_group_user', table_name='teacher_groups')
    op.drop_index('ix_teacher_groups_group_id', table_name='teacher_groups')
    op.drop_index('ix_teacher_groups_user_id', table_name='teacher_groups')
    op.drop_table('teacher_groups')
