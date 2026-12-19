"""
Тесты очереди исходящих сообщений.

Очередь отвечает за напоминания и рассылки. Потеря сообщения здесь
означает, что студент не узнает о сроке сдачи, а повторная отправка —
что получит одно и то же уведомление дважды.
"""
import asyncio
import json
from datetime import timedelta

import pytest

import app.models as M
from app.workers import outbox


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def queued(db):
    """Три сообщения в очереди."""
    for i in range(3):
        db.add(M.OutboxMessage(
            channel="telegram", recipient_id=1000 + i,
            payload=json.dumps({"text": f"Сообщение {i}"}, ensure_ascii=False),
        ))
    db.commit()
    return db.query(M.OutboxMessage).all()


@pytest.fixture
def sender(monkeypatch):
    """Подменяет отправку в Telegram."""
    sent = []

    async def fake_send(recipient_id, text):
        sent.append({"to": recipient_id, "text": text})

    monkeypatch.setitem(outbox.SENDERS, "telegram", fake_send)
    return sent


@pytest.fixture
def failing_sender(monkeypatch):
    attempts = []

    async def fake_send(recipient_id, text):
        attempts.append(recipient_id)
        raise RuntimeError("получатель заблокировал бота")

    monkeypatch.setitem(outbox.SENDERS, "telegram", fake_send)
    return attempts


class TestDelivery:
    def test_sends_all_queued(self, db, queued, sender):
        assert run(outbox.process_batch()) == 3
        assert len(sender) == 3
        db.expire_all()   # обработчик работает в отдельной сессии
        assert all(m.status == "sent" for m in db.query(M.OutboxMessage).all())

    def test_empty_queue_is_noop(self, db, sender):
        assert run(outbox.process_batch()) == 0

    def test_sent_messages_not_resent(self, db, queued, sender):
        run(outbox.process_batch())
        sender.clear()
        assert run(outbox.process_batch()) == 0
        assert sender == [], "сообщения отправлены повторно"

    def test_payload_text_delivered(self, db, sender):
        db.add(M.OutboxMessage(channel="telegram", recipient_id=42,
                               payload=json.dumps({"text": "Занятия отменены"},
                                                  ensure_ascii=False)))
        db.commit()
        run(outbox.process_batch())
        assert sender[0]["text"] == "Занятия отменены"

    def test_unknown_channel_marked_failed(self, db, sender):
        db.add(M.OutboxMessage(channel="телеграф", recipient_id=1,
                               payload=json.dumps({"text": "x"})))
        db.commit()
        run(outbox.process_batch())
        msg = db.query(M.OutboxMessage).filter(
            M.OutboxMessage.channel == "телеграф").first()
        assert msg.status == "failed"


class TestRetries:
    def test_failure_returns_to_queue(self, db, queued, failing_sender):
        run(outbox.process_batch())
        db.expire_all()
        statuses = {m.status for m in db.query(M.OutboxMessage).all()}
        assert statuses == {"pending"}, "сообщение не вернулось в очередь"

    def test_attempts_counted(self, db, queued, failing_sender):
        run(outbox.process_batch())
        db.expire_all()
        assert all(m.attempts == 1 for m in db.query(M.OutboxMessage).all())

    def test_gives_up_after_limit(self, db, failing_sender):
        db.add(M.OutboxMessage(channel="telegram", recipient_id=1,
                               payload=json.dumps({"text": "x"})))
        db.commit()
        for _ in range(outbox.MAX_ATTEMPTS + 2):
            run(outbox.process_batch())
        db.expire_all()
        msg = db.query(M.OutboxMessage).first()
        assert msg.status == "failed"
        assert msg.attempts <= outbox.MAX_ATTEMPTS
        assert len(failing_sender) <= outbox.MAX_ATTEMPTS, (
            "попыток больше установленного предела"
        )

    def test_error_text_saved(self, db, queued, failing_sender):
        run(outbox.process_batch())
        db.expire_all()
        msg = db.query(M.OutboxMessage).first()
        assert msg.last_error and "заблокировал" in msg.last_error

    def test_one_failure_does_not_block_others(self, db, monkeypatch):
        """Заблокировавший бота пользователь не должен мешать остальным."""
        sent = []

        async def selective(recipient_id, text):
            if recipient_id == 1001:
                raise RuntimeError("заблокирован")
            sent.append(recipient_id)

        monkeypatch.setitem(outbox.SENDERS, "telegram", selective)
        for i in range(3):
            db.add(M.OutboxMessage(channel="telegram", recipient_id=1000 + i,
                                   payload=json.dumps({"text": "x"})))
        db.commit()

        run(outbox.process_batch())
        assert sorted(sent) == [1000, 1002]


class TestStuckRecovery:
    def test_stuck_message_returned_to_queue(self, db):
        """
        Сообщение зависло в состоянии «отправляется» — так бывает,
        если сервис остановили в момент рассылки.
        """
        msg = M.OutboxMessage(channel="telegram", recipient_id=1,
                              payload=json.dumps({"text": "x"}),
                              status="sending", attempts=1)
        db.add(msg)
        db.commit()
        msg.created_at = M.utcnow() - timedelta(minutes=30)
        db.commit()

        assert outbox.recover_stuck_messages(minutes=10) == 1
        db.expire_all()
        assert db.query(M.OutboxMessage).first().status == "pending"

    def test_recovered_message_is_delivered(self, db, sender):
        msg = M.OutboxMessage(channel="telegram", recipient_id=7,
                              payload=json.dumps({"text": "важное"}),
                              status="sending", attempts=1)
        db.add(msg)
        db.commit()
        msg.created_at = M.utcnow() - timedelta(minutes=30)
        db.commit()

        outbox.recover_stuck_messages(minutes=10)
        run(outbox.process_batch())
        assert len(sender) == 1 and sender[0]["to"] == 7

    def test_fresh_sending_not_touched(self, db):
        """Сообщение, отправляемое прямо сейчас, трогать нельзя."""
        db.add(M.OutboxMessage(channel="telegram", recipient_id=1,
                               payload=json.dumps({"text": "x"}),
                               status="sending", attempts=1))
        db.commit()
        assert outbox.recover_stuck_messages(minutes=10) == 0

    def test_exhausted_not_recovered(self, db):
        msg = M.OutboxMessage(channel="telegram", recipient_id=1,
                              payload=json.dumps({"text": "x"}),
                              status="sending", attempts=outbox.MAX_ATTEMPTS)
        db.add(msg)
        db.commit()
        msg.created_at = M.utcnow() - timedelta(hours=1)
        db.commit()
        assert outbox.recover_stuck_messages(minutes=10) == 0

    def test_sent_not_recovered(self, db):
        msg = M.OutboxMessage(channel="telegram", recipient_id=1,
                              payload=json.dumps({"text": "x"}), status="sent")
        db.add(msg)
        db.commit()
        msg.created_at = M.utcnow() - timedelta(hours=1)
        db.commit()
        assert outbox.recover_stuck_messages(minutes=10) == 0


class TestCleanup:
    def test_old_sent_removed(self, db):
        msg = M.OutboxMessage(channel="telegram", recipient_id=1,
                              payload=json.dumps({"text": "x"}), status="sent")
        db.add(msg)
        db.commit()
        msg.processed_at = M.utcnow() - timedelta(days=30)
        db.commit()

        run(outbox.cleanup_old())
        assert db.query(M.OutboxMessage).count() == 0

    def test_recent_sent_kept(self, db):
        msg = M.OutboxMessage(channel="telegram", recipient_id=1,
                              payload=json.dumps({"text": "x"}),
                              status="sent", processed_at=M.utcnow())
        db.add(msg)
        db.commit()
        run(outbox.cleanup_old())
        assert db.query(M.OutboxMessage).count() == 1

    def test_pending_never_removed(self, db):
        msg = M.OutboxMessage(channel="telegram", recipient_id=1,
                              payload=json.dumps({"text": "x"}))
        db.add(msg)
        db.commit()
        msg.created_at = M.utcnow() - timedelta(days=60)
        db.commit()
        run(outbox.cleanup_old())
        assert db.query(M.OutboxMessage).count() == 1


class TestBatching:
    def test_batch_size_respected(self, db, sender):
        for i in range(outbox.BATCH_SIZE + 10):
            db.add(M.OutboxMessage(channel="telegram", recipient_id=i,
                                   payload=json.dumps({"text": "x"})))
        db.commit()
        assert run(outbox.process_batch()) == outbox.BATCH_SIZE
        assert run(outbox.process_batch()) == 10
