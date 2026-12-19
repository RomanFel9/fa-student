"""Избранные расписания и слепки недель

Revision ID: d7e2b45c9a31
Revises: c4a1e88b7d20
Create Date: 2026-09-08 00:00:00.000000

schedule_watches заменяет единственное поле users.group_id как
источник ответа на вопрос «чьё расписание показывать»: у одного
человека таких расписаний несколько — своя группа, поток военной
подготовки, соседняя группа, преподаватель.

Существующая привязка переносится: у каждого, у кого заполнена
группа с известным кодом ruz.fa.ru, появляется первая цель.
Без переноса все пользователи открыли бы приложение с пустым
экраном и решили, что оно сломалось.

schedule_snapshots хранит последнюю известную неделю по цели —
без неё изменение в расписании не с чем сравнить.
"""
import sqlalchemy as sa
from alembic import op

revision = 'd7e2b45c9a31'
down_revision = 'c4a1e88b7d20'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'schedule_watches',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('user_id', sa.Integer(), nullable=False),
        sa.Column('kind', sa.String(length=10), nullable=False),
        sa.Column('ruz_id', sa.String(length=50), nullable=False),
        sa.Column('title', sa.String(length=200), nullable=False),
        sa.Column('subtitle', sa.String(length=300), nullable=True),
        sa.Column('position', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('is_primary', sa.Boolean(), nullable=False,
                  server_default=sa.false()),
        sa.Column('notify', sa.Boolean(), nullable=False,
                  server_default=sa.true()),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('user_id', 'kind', 'ruz_id', name='uq_watch_target'),
    )
    op.create_index('ix_schedule_watches_user_id', 'schedule_watches', ['user_id'])
    op.create_index('ix_watch_user_position', 'schedule_watches',
                    ['user_id', 'position'])

    op.create_table(
        'schedule_snapshots',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('kind', sa.String(length=10), nullable=False),
        sa.Column('ruz_id', sa.String(length=50), nullable=False),
        sa.Column('week_start', sa.Date(), nullable=False),
        sa.Column('fingerprint', sa.String(length=64), nullable=False),
        sa.Column('payload', sa.Text(), nullable=False),
        sa.Column('checked_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('kind', 'ruz_id', 'week_start', name='uq_snapshot_week'),
    )
    op.create_index('ix_snapshot_checked', 'schedule_snapshots', ['checked_at'])

    # ── Перенос существующих привязок ────────────────────────────
    # Выполняется одним запросом на стороне базы: пользователей
    # десятки тысяч, и вытаскивать их в питон незачем.
    op.execute("""
        INSERT INTO schedule_watches
            (user_id, kind, ruz_id, title, subtitle,
             position, is_primary, notify, created_at)
        SELECT u.id, 'group', g.ruz_id, g.name, g.ruz_description,
               0, true, u.morning_digest, CURRENT_TIMESTAMP
          FROM users u
          JOIN groups g ON g.id = u.group_id
         WHERE g.ruz_id IS NOT NULL
           AND g.ruz_id <> ''
           AND u.is_anonymized = false
    """)

    # Преподаватели: собственное расписание идёт первой целью,
    # группа (если она есть) осталась выше со своим position 0 —
    # поэтому у преподавателя своя запись становится основной
    op.execute("""
        INSERT INTO schedule_watches
            (user_id, kind, ruz_id, title, subtitle,
             position, is_primary, notify, created_at)
        SELECT u.id, 'teacher', u.ruz_teacher_id,
               COALESCE(u.display_name, 'Преподаватель'), u.position,
               0, true, u.morning_digest, CURRENT_TIMESTAMP
          FROM users u
         WHERE u.ruz_teacher_id IS NOT NULL
           AND u.ruz_teacher_id <> ''
           AND u.is_anonymized = false
    """)

    # У преподавателя с группой основными оказались бы обе цели
    op.execute("""
        UPDATE schedule_watches SET is_primary = false, position = 1
         WHERE kind = 'group'
           AND user_id IN (SELECT user_id FROM schedule_watches
                            WHERE kind = 'teacher')
    """)


def downgrade() -> None:
    op.drop_index('ix_snapshot_checked', table_name='schedule_snapshots')
    op.drop_table('schedule_snapshots')
    op.drop_index('ix_watch_user_position', table_name='schedule_watches')
    op.drop_index('ix_schedule_watches_user_id', table_name='schedule_watches')
    op.drop_table('schedule_watches')
