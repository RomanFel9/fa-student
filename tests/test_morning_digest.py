"""
Тесты утренней рассылки расписания.

Рассылка уходит всем студентам сразу, поэтому ошибка здесь заметна
не одному человеку, а целому потоку. Проверяется и то, что сообщение
доходит, и то, что оно НЕ уходит там, где не должно: в выходной,
отписавшимся и при недоступном расписании.
"""
from datetime import date, datetime, timezone

import pytest

import app.models as M
from app.services import ruz_client as ruz
from app.workers import scheduler


def run(coro):
    import asyncio
    return asyncio.run(coro)


MONDAY = date(2026, 8, 17)


def lesson(day=MONDAY, start="09:00"):
    return {
        "date": day.strftime("%Y.%m.%d"), "start": start, "end": "10:30",
        "subject": "Математический анализ", "kind": "Лекция",
        "teacher": "Иванов И. И.", "auditorium": "305", "building": None,
        "group": None, "stream": None, "note": None,
    }


@pytest.fixture
def digest_on(monkeypatch):
    monkeypatch.setattr(scheduler.settings, "MORNING_DIGEST_ENABLED", True)
    monkeypatch.setattr(scheduler.settings, "MORNING_DIGEST_HOUR", 7)
    monkeypatch.setattr(scheduler.clock, "local_today", lambda: MONDAY)


@pytest.fixture
def fake_lessons(monkeypatch):
    def _install(lessons=None, fail=False):
        async def group_lessons(ruz_id, first, last):
            if fail:
                raise ruz.RuzUnavailableError("сервис не отвечает")
            return list(lessons or [])
        monkeypatch.setattr(ruz, "group_lessons", group_lessons)
    return _install


@pytest.fixture
def student(db):
    group = M.Group(name="БАиА25-1", ruz_id="111", subscription_active=True,
                    is_active=True)
    db.add(group)
    db.flush()
    user = M.User(display_name="Студент", group_id=group.id, role=10,
                  telegram_id=1001, max_id=2001, is_active=True)
    db.add(user)
    db.commit()
    return user


def queued(db) -> list[M.OutboxMessage]:
    return db.query(M.OutboxMessage).all()


class TestSchedule:
    def test_disabled_by_default(self):
        from app.core.config import Settings
        assert Settings.model_fields["MORNING_DIGEST_ENABLED"].default is False

    def test_not_due_when_disabled(self, monkeypatch):
        monkeypatch.setattr(scheduler.settings, "MORNING_DIGEST_ENABLED", False)
        monkeypatch.setattr(scheduler.settings, "MORNING_DIGEST_HOUR", 7)
        moment = datetime(2026, 8, 17, 7, tzinfo=timezone.utc)
        assert scheduler._digest_due(moment, None) is False

    def test_due_at_configured_hour(self, digest_on):
        moment = datetime(2026, 8, 17, 7, tzinfo=timezone.utc)
        assert scheduler._digest_due(moment, None) is True

    def test_not_due_at_other_hour(self, digest_on):
        moment = datetime(2026, 8, 17, 8, tzinfo=timezone.utc)
        assert scheduler._digest_due(moment, None) is False

    def test_once_per_day(self, digest_on):
        moment = datetime(2026, 8, 17, 7, tzinfo=timezone.utc)
        assert scheduler._digest_due(moment, MONDAY) is False


class TestDelivery:
    def test_sends_to_both_messengers(self, db, digest_on, fake_lessons, student):
        fake_lessons([lesson()])
        count = run(scheduler.send_morning_digest())

        assert count == 2
        channels = {m.channel for m in queued(db)}
        assert channels == {"telegram", "max"}

    def test_message_contains_the_schedule(self, db, digest_on, fake_lessons, student):
        fake_lessons([lesson()])
        run(scheduler.send_morning_digest())

        payloads = [m.payload for m in queued(db)]
        assert any("Математический анализ" in p for p in payloads)
        assert all("09:00" in p for p in payloads)

    def test_tells_how_to_unsubscribe(self, db, digest_on, fake_lessons, student):
        """Обещание в тексте должно быть выполнимым — команда существует."""
        from app.bots import commands as CMD

        fake_lessons([lesson()])
        run(scheduler.send_morning_digest())

        assert all("/digest_off" in m.payload for m in queued(db))
        assert "digest_off" in [name for name, _ in CMD.all_commands()]

    def test_telegram_gets_markup_max_does_not(self, db, digest_on,
                                               fake_lessons, student):
        """MAX не разбирает html — теги пришли бы как текст."""
        fake_lessons([lesson()])
        run(scheduler.send_morning_digest())

        by_channel = {m.channel: m.payload for m in queued(db)}
        assert "<b>" in by_channel["telegram"]
        assert "<b>" not in by_channel["max"]


class TestSilence:
    def test_silent_when_no_lessons(self, db, digest_on, fake_lessons, student):
        """Выходной: «сегодня пар нет» каждую субботу — навязчивость."""
        fake_lessons([])
        assert run(scheduler.send_morning_digest()) == 0
        assert queued(db) == []

    def test_silent_for_unsubscribed(self, db, digest_on, fake_lessons, student):
        student.morning_digest = False
        db.commit()

        fake_lessons([lesson()])
        assert run(scheduler.send_morning_digest()) == 0

    def test_silent_when_ruz_unavailable(self, db, digest_on, fake_lessons, student):
        """Сбой чужого сервиса не должен ронять задачу и слать пустое."""
        fake_lessons(fail=True)
        assert run(scheduler.send_morning_digest()) == 0
        assert queued(db) == []

    def test_skips_group_without_ruz_id(self, db, digest_on, fake_lessons, student):
        student.group.ruz_id = None
        db.commit()

        fake_lessons([lesson()])
        assert run(scheduler.send_morning_digest()) == 0

    def test_skips_inactive_subscription(self, db, digest_on, fake_lessons, student):
        student.group.subscription_active = False
        db.commit()

        fake_lessons([lesson()])
        assert run(scheduler.send_morning_digest()) == 0

    def test_skips_user_without_messengers(self, db, digest_on, fake_lessons, student):
        student.telegram_id = None
        student.max_id = None
        db.commit()

        fake_lessons([lesson()])
        assert run(scheduler.send_morning_digest()) == 0

    def test_skips_anonymized(self, db, digest_on, fake_lessons, student):
        student.is_anonymized = True
        db.commit()

        fake_lessons([lesson()])
        assert run(scheduler.send_morning_digest()) == 0


class TestOneRequestPerGroup:
    def test_group_schedule_requested_once_for_many_students(
            self, db, digest_on, monkeypatch, student):
        """
        В группе десятки студентов. Запрос на каждого положил бы
        и наш кэш, и чужой сервис.
        """
        for i in range(2, 12):
            db.add(M.User(display_name=f"Студент {i}", group_id=student.group_id,
                          role=10, telegram_id=1000 + i, is_active=True))
        db.commit()

        calls = []

        async def group_lessons(ruz_id, first, last):
            calls.append(ruz_id)
            return [lesson()]

        monkeypatch.setattr(ruz, "group_lessons", group_lessons)
        count = run(scheduler.send_morning_digest())

        assert len(calls) == 1, f"запросов к расписанию: {len(calls)}"
        assert count == 12   # 11 telegram + 1 max


class TestSubscriptionSwitch:
    def test_enabled_by_default_for_new_user(self, db, student):
        assert student.morning_digest is True

    def test_can_be_turned_off_and_on(self, db, student):
        from app.bots import service as S

        S.set_morning_digest(db, user=student, enabled=False)
        db.refresh(student)
        assert student.morning_digest is False

        S.set_morning_digest(db, user=student, enabled=True)
        db.refresh(student)
        assert student.morning_digest is True

    def test_message_explains_how_to_return(self, db, student):
        from app.bots import service as S

        result = S.set_morning_digest(db, user=student, enabled=False)
        assert "/digest_on" in result.message
