"""
tests/test_comment_moderation.py — проверка вопросов к заданиям.

Обсуждение видит вся группа, поэтому комментарий сначала смотрит
тот, кто за задание отвечает. Здесь проверяется главное: чужой
вопрос не появляется в ленте раньше проверки, автор своё сообщение
видит всегда, а проверяющий получает уведомление, которое можно
отключить.
"""

from __future__ import annotations

import json

import pytest

import app.models as M
from app.core.security import Role, hash_password
from app.services import comment_service as CS


@pytest.fixture
def group(db):
    g = M.Group(name="БАиА25-1", is_active=True, subscription_active=True,
                student_password_hash=hash_password("GroupPass2026"),
                editor_password_hash=hash_password("EditorPass2026"),
                password_set_at=M.utcnow())
    db.add(g); db.commit(); db.refresh(g)
    return g


@pytest.fixture
def homework(db, group):
    hw = M.Homework(title="Задачи 3.4–3.12", group_id=group.id,
                    due_date=M.utcnow().date(), author_name="Староста")
    db.add(hw); db.commit(); db.refresh(hw)
    return hw


def make_user(db, name, role, group, telegram_id=None):
    user = M.User(display_name=name, role=int(role), group_id=group.id,
                  telegram_id=telegram_id, is_active=True)
    db.add(user); db.commit(); db.refresh(user)
    return user


def ctx_for(db, user):
    from app.core.deps import AuthContext
    return AuthContext(user, db=db)


@pytest.fixture
def student(db, group):
    return make_user(db, "Вова", Role.STUDENT, group, telegram_id=6001)


@pytest.fixture
def editor(db, group):
    return make_user(db, "Староста", Role.EDITOR, group, telegram_id=6002)


class TestPublishing:
    def test_student_comment_waits(self, db, homework, student):
        comment = CS.add(db, ctx=ctx_for(db, student), homework=homework,
                         text="Какие страницы методички?")
        assert comment.status == CS.STATUS_PENDING

    def test_editor_comment_is_published_at_once(self, db, homework, editor):
        """Требовать от старосты одобрения собственного ответа — бессмыслица."""
        comment = CS.add(db, ctx=ctx_for(db, editor), homework=homework,
                         text="Страницы 40–52.")
        assert comment.status == CS.STATUS_PUBLISHED

    def test_empty_comment_refused(self, db, homework, student):
        with pytest.raises(CS.CommentError):
            CS.add(db, ctx=ctx_for(db, student), homework=homework, text="   ")


class TestVisibility:
    def test_group_does_not_see_pending(self, db, homework, student, group):
        CS.add(db, ctx=ctx_for(db, student), homework=homework, text="Вопрос")
        other = make_user(db, "Другой", Role.STUDENT, group, telegram_id=6003)
        visible = CS.list_for_homework(db, ctx=ctx_for(db, other),
                                       homework=homework)
        assert visible == []

    def test_author_always_sees_own(self, db, homework, student):
        """
        Комментарий, пропавший без объяснения, человек напишет
        второй раз — и третий.
        """
        CS.add(db, ctx=ctx_for(db, student), homework=homework, text="Вопрос")
        visible = CS.list_for_homework(db, ctx=ctx_for(db, student),
                                       homework=homework)
        assert [c.text for c in visible] == ["Вопрос"]

    def test_moderator_sees_queue(self, db, homework, student, editor):
        CS.add(db, ctx=ctx_for(db, student), homework=homework, text="Вопрос")
        visible = CS.list_for_homework(db, ctx=ctx_for(db, editor),
                                       homework=homework)
        assert len(visible) == 1

    def test_published_visible_to_everyone(self, db, homework, student,
                                           editor, group):
        comment = CS.add(db, ctx=ctx_for(db, student), homework=homework,
                         text="Вопрос")
        CS.decide(db, ctx=ctx_for(db, editor), comment=comment, approve=True)

        other = make_user(db, "Третий", Role.STUDENT, group, telegram_id=6004)
        visible = CS.list_for_homework(db, ctx=ctx_for(db, other),
                                       homework=homework)
        assert len(visible) == 1


class TestDecision:
    def test_reject_keeps_reason(self, db, homework, student, editor):
        comment = CS.add(db, ctx=ctx_for(db, student), homework=homework,
                         text="Не по теме")
        CS.decide(db, ctx=ctx_for(db, editor), comment=comment,
                  approve=False, reason="Вопрос не о задании")
        assert comment.status == CS.STATUS_REJECTED
        assert comment.reject_reason == "Вопрос не о задании"
        assert comment.moderated_by == editor.id

    def test_outsider_cannot_decide(self, db, homework, student, group):
        """Проверяет тот, кто отвечает за группу, а не любой желающий."""
        comment = CS.add(db, ctx=ctx_for(db, student), homework=homework,
                         text="Вопрос")
        stranger = make_user(db, "Чужой", Role.STUDENT, group, telegram_id=6005)
        with pytest.raises(CS.CommentError):
            CS.decide(db, ctx=ctx_for(db, stranger), comment=comment,
                      approve=True)

    def test_queue_lists_only_own_groups(self, db, homework, student, editor):
        CS.add(db, ctx=ctx_for(db, student), homework=homework, text="Вопрос")

        other_group = M.Group(name="БАиА25-9", is_active=True)
        db.add(other_group); db.commit(); db.refresh(other_group)
        alien = make_user(db, "Староста другой", Role.EDITOR, other_group,
                          telegram_id=6006)

        assert len(CS.pending_for_user(db, ctx=ctx_for(db, editor))) == 1
        assert CS.pending_for_user(db, ctx=ctx_for(db, alien)) == []


class TestNotifications:
    def _outbox(self, db):
        return db.query(M.OutboxMessage).all()

    def test_editor_is_notified(self, db, homework, student, editor):
        CS.add(db, ctx=ctx_for(db, student), homework=homework,
               text="Какие страницы?")
        texts = [json.loads(m.payload)["text"] for m in self._outbox(db)]
        assert any("Новый вопрос" in t for t in texts)
        assert any("Какие страницы?" in t for t in texts)

    def test_notification_can_be_switched_off(self, db, homework, student, editor):
        """
        У старосты активной группы это десяток сообщений в день.
        Без выключателя он отключит бота целиком.
        """
        CS.set_notify(db, user=editor, enabled=False)
        CS.add(db, ctx=ctx_for(db, student), homework=homework, text="Вопрос")
        assert self._outbox(db) == []

    def test_author_learns_the_outcome(self, db, homework, student, editor):
        comment = CS.add(db, ctx=ctx_for(db, student), homework=homework,
                         text="Вопрос")
        db.query(M.OutboxMessage).delete()
        db.commit()

        CS.decide(db, ctx=ctx_for(db, editor), comment=comment, approve=True)
        texts = [json.loads(m.payload)["text"] for m in self._outbox(db)]
        assert any("опубликован" in t for t in texts)

    def test_rejection_explains_itself(self, db, homework, student, editor):
        comment = CS.add(db, ctx=ctx_for(db, student), homework=homework,
                         text="Вопрос")
        db.query(M.OutboxMessage).delete()
        db.commit()

        CS.decide(db, ctx=ctx_for(db, editor), comment=comment,
                  approve=False, reason="Не о задании")
        texts = [json.loads(m.payload)["text"] for m in self._outbox(db)]
        assert any("Не о задании" in t for t in texts)

    def test_own_question_does_not_notify_self(self, db, homework, editor):
        CS.add(db, ctx=ctx_for(db, editor), homework=homework, text="Ответ")
        assert self._outbox(db) == []


class TestApi:
    @pytest.fixture
    def editor_headers(self, client, db, editor):
        from app.services.auth_service import issue_tokens
        return {"Authorization":
                f"Bearer {issue_tokens(db, editor)['access_token']}"}

    @pytest.fixture
    def student_headers(self, client, db, student):
        from app.services.auth_service import issue_tokens
        return {"Authorization":
                f"Bearer {issue_tokens(db, student)['access_token']}"}

    def test_post_returns_pending_status(self, client, db, homework,
                                         student_headers):
        response = client.post(f"/api/v2/homeworks/{homework.id}/comments",
                               json={"text": "Какие страницы?"},
                               headers=student_headers)
        assert response.status_code == 201
        assert response.json()["status"] == "pending"

    def test_queue_and_decision(self, client, db, homework,
                                student_headers, editor_headers):
        client.post(f"/api/v2/homeworks/{homework.id}/comments",
                    json={"text": "Какие страницы?"}, headers=student_headers)

        queue = client.get("/api/v2/comments/pending", headers=editor_headers)
        assert queue.status_code == 200
        items = queue.json()
        assert len(items) == 1
        assert items[0]["homework_title"] == homework.title

        decided = client.post(f"/api/v2/comments/{items[0]['id']}/decide",
                              json={"approve": True}, headers=editor_headers)
        assert decided.status_code == 200
        assert decided.json()["status"] == "published"

    def test_student_queue_is_empty(self, client, db, homework, student_headers):
        assert client.get("/api/v2/comments/pending",
                          headers=student_headers).json() == []

    def test_student_cannot_decide(self, client, db, homework,
                                   student_headers, editor_headers):
        created = client.post(f"/api/v2/homeworks/{homework.id}/comments",
                              json={"text": "Вопрос"},
                              headers=student_headers).json()
        response = client.post(f"/api/v2/comments/{created['id']}/decide",
                               json={"approve": True}, headers=student_headers)
        assert response.status_code == 403

    def test_notify_switch(self, client, db, editor_headers):
        off = client.post("/api/v2/auth/comment-notify",
                          json={"enabled": False}, headers=editor_headers)
        assert off.json()["comment_notify"] is False

        me = client.get("/api/v2/auth/me", headers=editor_headers).json()
        assert me["comment_notify"] is False
