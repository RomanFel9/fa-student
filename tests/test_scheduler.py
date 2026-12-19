"""
Тесты планировщика.

Напоминания приходят раз в сутки, поэтому ошибка во времени
или в отборе получателей обнаружилась бы только на следующий день.
"""
import asyncio
import json
from datetime import date, datetime, timedelta

import pytest

import app.models as M
from app.core.compat import UTC
from app.core.security import Role
from app.workers import scheduler


def run(coro):
    return asyncio.run(coro)


class TestTimezone:
    def test_uses_university_timezone_not_server(self):
        """
        Контейнеры работают по UTC. Если бы планировщик брал время
        сервера, напоминания уходили бы в 21:00 по Москве вместо 18:00.
        """
        local = scheduler._local_now()
        utc = datetime.now(UTC)
        offset_hours = (local.utcoffset().total_seconds() / 3600)
        assert offset_hours == 3, f"смещение {offset_hours} ч. вместо московского +3"
        assert local.hour == (utc.hour + 3) % 24

    def test_falls_back_when_timezone_missing(self, monkeypatch):
        """Отсутствие данных о поясе не должно останавливать планировщик."""
        monkeypatch.setattr(scheduler.settings, "TIMEZONE", "Нет/Такого")
        assert scheduler._local_now() is not None

    def test_reminder_hour_is_evening(self):
        assert scheduler.REMINDER_HOUR == 18
        assert scheduler.MAINTENANCE_HOUR == 3


class TestReminders:
    @pytest.fixture
    def group_with_student(self, db, group):
        db.add(M.User(display_name="Студент", telegram_id=5001,
                      role=int(Role.STUDENT), group_id=group.id))
        db.commit()
        return group

    def test_reminder_for_tomorrow(self, db, group_with_student):
        db.add(M.Homework(title="Завтрашнее",
                          due_date=date.today() + timedelta(days=1),
                          group_id=group_with_student.id))
        db.commit()
        assert run(scheduler.send_deadline_reminders()) == 1

        msg = db.query(M.OutboxMessage).first()
        assert msg.recipient_id == 5001
        assert "Завтрашнее" in msg.payload

    def test_no_reminder_for_other_days(self, db, group_with_student):
        for offset in (0, 2, 7, -1):
            db.add(M.Homework(title=f"Задание {offset}",
                              due_date=date.today() + timedelta(days=offset),
                              group_id=group_with_student.id))
        db.commit()
        assert run(scheduler.send_deadline_reminders()) == 0

    def test_sent_only_once(self, db, group_with_student):
        db.add(M.Homework(title="Завтрашнее",
                          due_date=date.today() + timedelta(days=1),
                          group_id=group_with_student.id))
        db.commit()
        assert run(scheduler.send_deadline_reminders()) == 1
        assert run(scheduler.send_deadline_reminders()) == 0

    def test_suspended_group_skipped(self, db, group_with_student):
        group_with_student.subscription_active = False
        db.add(M.Homework(title="Завтрашнее",
                          due_date=date.today() + timedelta(days=1),
                          group_id=group_with_student.id))
        db.commit()
        assert run(scheduler.send_deadline_reminders()) == 0

    def test_deleted_homework_skipped(self, db, group_with_student):
        db.add(M.Homework(title="Удалённое",
                          due_date=date.today() + timedelta(days=1),
                          group_id=group_with_student.id, is_deleted=True))
        db.commit()
        assert run(scheduler.send_deadline_reminders()) == 0

    def test_anonymized_user_skipped(self, db, group):
        """Удаливший данные пользователь не должен получать сообщения."""
        db.add(M.User(display_name="Удалённый", telegram_id=5002,
                      role=int(Role.STUDENT), group_id=group.id,
                      is_anonymized=True, is_active=False))
        db.add(M.Homework(title="Завтрашнее",
                          due_date=date.today() + timedelta(days=1),
                          group_id=group.id))
        db.commit()
        assert run(scheduler.send_deadline_reminders()) == 0

    def test_several_homeworks_in_one_message(self, db, group_with_student):
        for i in range(3):
            db.add(M.Homework(title=f"Задание {i}",
                              due_date=date.today() + timedelta(days=1),
                              group_id=group_with_student.id))
        db.commit()
        assert run(scheduler.send_deadline_reminders()) == 1

        payload = json.loads(db.query(M.OutboxMessage).first().payload)
        for i in range(3):
            assert f"Задание {i}" in payload["text"]

    def test_both_channels_when_linked(self, db, group):
        db.add(M.User(display_name="Оба", telegram_id=5003, max_id=6003,
                      role=int(Role.STUDENT), group_id=group.id))
        db.add(M.Homework(title="Завтрашнее",
                          due_date=date.today() + timedelta(days=1),
                          group_id=group.id))
        db.commit()
        assert run(scheduler.send_deadline_reminders()) == 2
        channels = {m.channel for m in db.query(M.OutboxMessage).all()}
        assert channels == {"telegram", "max"}

    def test_student_of_other_group_not_notified(self, db, group):
        other = M.Group(name="ДРУГАЯ25-1", subscription_active=True)
        db.add(other)
        db.flush()
        db.add(M.User(display_name="Свой", telegram_id=5004,
                      role=int(Role.STUDENT), group_id=group.id))
        db.add(M.User(display_name="Чужой", telegram_id=5005,
                      role=int(Role.STUDENT), group_id=other.id))
        db.add(M.Homework(title="Только для своей",
                          due_date=date.today() + timedelta(days=1),
                          group_id=group.id))
        db.commit()

        assert run(scheduler.send_deadline_reminders()) == 1
        assert db.query(M.OutboxMessage).first().recipient_id == 5004

    def test_user_without_messenger_skipped(self, db, group):
        db.add(M.User(display_name="Только сайт", login="web-only",
                      role=int(Role.STUDENT), group_id=group.id))
        db.add(M.Homework(title="Завтрашнее",
                          due_date=date.today() + timedelta(days=1),
                          group_id=group.id))
        db.commit()
        assert run(scheduler.send_deadline_reminders()) == 0


class TestMaintenance:
    def test_removes_old_audit(self, db):
        old = M.AuditLog(action="login", actor_name="Тест")
        recent = M.AuditLog(action="login", actor_name="Тест")
        db.add_all([old, recent])
        db.commit()
        old.created_at = M.utcnow() - timedelta(days=400)
        db.commit()

        run(scheduler.nightly_maintenance())
        db.expire_all()
        assert db.query(M.AuditLog).count() == 1

    def test_deactivates_expired_invites(self, db, group):
        expired = M.GroupInvite(code="старый", group_id=group.id,
                                expires_at=M.utcnow() - timedelta(days=1))
        active = M.GroupInvite(code="действующий", group_id=group.id,
                               expires_at=M.utcnow() + timedelta(days=10))
        db.add_all([expired, active])
        db.commit()

        run(scheduler.nightly_maintenance())
        db.expire_all()
        assert db.query(M.GroupInvite).filter(
            M.GroupInvite.code == "старый").first().is_active is False
        assert db.query(M.GroupInvite).filter(
            M.GroupInvite.code == "действующий").first().is_active is True

    def test_removes_expired_sessions(self, db, group):
        u = M.User(display_name="Тест", telegram_id=7001, role=int(Role.STUDENT))
        db.add(u)
        db.flush()
        db.add(M.UserSession(user_id=u.id, refresh_jti="старая",
                             token_hash="x" * 64,
                             expires_at=M.utcnow() - timedelta(days=30)))
        db.commit()

        run(scheduler.nightly_maintenance())
        db.expire_all()
        assert db.query(M.UserSession).count() == 0
