"""
tests/test_notifications.py — очередь вопросов и уведомления кабинета.

Проверяется путь вопроса целиком: студент задал → староста получил
уведомление → одобрил → вопрос ушёл преподавателю. И ограничение:
один человек не может завалить очередь.
"""

from __future__ import annotations

import pytest

import app.models as M
from app.core.security import Role, hash_password
from app.services import comment_service as CS
from app.services import notify_service as NS


@pytest.fixture
def group(db):
    g = M.Group(name="БАиА25-1", is_active=True, subscription_active=True,
                editor_password_hash=hash_password("EditorPass2026"))
    db.add(g); db.commit(); db.refresh(g)
    return g


@pytest.fixture
def homework(db, group):
    hw = M.Homework(title="Задачи 3.4–3.12", group_id=group.id,
                    due_date=M.utcnow().date(), author_name="Староста")
    db.add(hw); db.commit(); db.refresh(hw)
    return hw


def make_user(db, name, role, group=None, telegram_id=None):
    user = M.User(display_name=name, role=int(role),
                  group_id=group.id if group else None,
                  telegram_id=telegram_id, is_active=True)
    db.add(user); db.commit(); db.refresh(user)
    return user


def ctx_for(db, user):
    from app.core.deps import AuthContext
    return AuthContext(user, db=db)


@pytest.fixture
def student(db, group):
    return make_user(db, "Вова", Role.STUDENT, group, telegram_id=8001)


@pytest.fixture
def editor(db, group):
    return make_user(db, "Староста", Role.EDITOR, group, telegram_id=8002)


@pytest.fixture
def teacher(db, group):
    user = make_user(db, "Иванов И.И.", Role.TEACHER, telegram_id=8003)
    db.add(M.TeacherGroup(user_id=user.id, group_id=group.id, source="manual"))
    db.commit()
    return user


class TestPendingLimit:
    def test_three_questions_allowed(self, db, homework, student):
        for i in range(CS.MAX_PENDING_PER_USER):
            CS.add(db, ctx=ctx_for(db, student), homework=homework,
                   text=f"Вопрос {i + 1}")
        assert CS.pending_count(db, student.id) == CS.MAX_PENDING_PER_USER

    def test_fourth_is_refused(self, db, homework, student):
        """
        Ограничена очередь, а не общее число вопросов: три
        неотвеченных — верный признак, что человека не читают,
        и четвёртый ничего не изменит.
        """
        for i in range(CS.MAX_PENDING_PER_USER):
            CS.add(db, ctx=ctx_for(db, student), homework=homework, text=f"В{i}")

        with pytest.raises(CS.CommentError) as exc:
            CS.add(db, ctx=ctx_for(db, student), homework=homework, text="Лишний")
        assert "на проверке" in exc.value.message

    def test_answered_question_frees_the_slot(self, db, homework, student, editor):
        """Разобрали прежние — можно спрашивать снова."""
        first = None
        for i in range(CS.MAX_PENDING_PER_USER):
            comment = CS.add(db, ctx=ctx_for(db, student), homework=homework,
                             text=f"В{i}")
            first = first or comment

        CS.decide(db, ctx=ctx_for(db, editor), comment=first, approve=True)
        # Место освободилось — четвёртый принимается
        CS.add(db, ctx=ctx_for(db, student), homework=homework, text="Ещё вопрос")

    def test_limit_does_not_touch_moderator(self, db, homework, editor):
        """Ответы старосты публикуются сразу и очередь не занимают."""
        for i in range(CS.MAX_PENDING_PER_USER + 2):
            CS.add(db, ctx=ctx_for(db, editor), homework=homework, text=f"Ответ {i}")
        assert CS.pending_count(db, editor.id) == 0


class TestNotificationFlow:
    def test_moderator_is_notified_at_once(self, db, homework, student, editor):
        CS.add(db, ctx=ctx_for(db, student), homework=homework,
               text="Какие страницы?")

        items = NS.listing(db, editor.id)
        assert len(items) == 1
        assert items[0].kind == M.Notification.KIND_COMMENT_PENDING
        assert "Какие страницы?" in items[0].body

    def test_teacher_waits_for_approval(self, db, homework, student,
                                        editor, teacher):
        """
        До проверки вопрос преподавателю не показывают: там может
        быть что угодно, и разбирать это должен староста.
        """
        comment = CS.add(db, ctx=ctx_for(db, student), homework=homework,
                         text="Вопрос по существу")
        assert NS.listing(db, teacher.id) == []

        CS.decide(db, ctx=ctx_for(db, editor), comment=comment, approve=True)
        items = NS.listing(db, teacher.id)
        assert len(items) == 1
        assert items[0].kind == M.Notification.KIND_COMMENT
        assert items[0].homework_id == homework.id

    def test_rejected_question_does_not_reach_teacher(self, db, homework,
                                                      student, editor, teacher):
        comment = CS.add(db, ctx=ctx_for(db, student), homework=homework,
                         text="Не по теме")
        CS.decide(db, ctx=ctx_for(db, editor), comment=comment,
                  approve=False, reason="Вопрос не о задании")
        assert NS.listing(db, teacher.id) == []

    def test_author_learns_the_outcome(self, db, homework, student, editor):
        comment = CS.add(db, ctx=ctx_for(db, student), homework=homework,
                         text="Вопрос")
        CS.decide(db, ctx=ctx_for(db, editor), comment=comment, approve=True)

        titles = [x.title for x in NS.listing(db, student.id)]
        assert any("опубликован" in t for t in titles)

    def test_author_is_not_notified_about_own_question(self, db, homework, editor):
        CS.add(db, ctx=ctx_for(db, editor), homework=homework, text="Своё")
        assert NS.listing(db, editor.id) == []


class TestCounterAndReading:
    def test_unread_counter(self, db, homework, student, editor):
        CS.add(db, ctx=ctx_for(db, student), homework=homework, text="Раз")
        assert NS.unread_count(db, editor.id) == 1

    def test_marking_read_clears_counter(self, db, homework, student, editor):
        CS.add(db, ctx=ctx_for(db, student), homework=homework, text="Раз")
        NS.mark_read(db, editor.id)
        assert NS.unread_count(db, editor.id) == 0

    def test_foreign_notifications_untouched(self, db, homework, student,
                                             editor, teacher):
        """
        Номера приходят из браузера, и подставить туда чужой ничего
        не стоит. Чужое не должно отмечаться прочитанным.
        """
        comment = CS.add(db, ctx=ctx_for(db, student), homework=homework, text="Раз")
        CS.decide(db, ctx=ctx_for(db, editor), comment=comment, approve=True)

        alien = NS.listing(db, teacher.id)[0]
        NS.mark_read(db, student.id, [alien.id])

        db.refresh(alien)
        assert alien.is_read is False


class TestApi:
    @pytest.fixture
    def editor_headers(self, client, db, editor):
        from app.services.auth_service import issue_tokens
        return {"Authorization":
                f"Bearer {issue_tokens(db, editor)['access_token']}"}

    def test_listing_returns_counter(self, client, db, homework,
                                     student, editor_headers):
        CS.add(db, ctx=ctx_for(db, student), homework=homework, text="Вопрос")

        response = client.get("/api/v2/notifications", headers=editor_headers)
        assert response.status_code == 200
        body = response.json()
        assert body["unread"] == 1
        assert body["items"][0]["homework_title"] == homework.title

    def test_read_endpoint(self, client, db, homework, student, editor_headers):
        CS.add(db, ctx=ctx_for(db, student), homework=homework, text="Вопрос")

        response = client.post("/api/v2/notifications/read",
                               json={"ids": []}, headers=editor_headers)
        assert response.status_code == 200
        assert response.json()["unread"] == 0

    def test_fourth_question_refused_over_api(self, client, db, homework,
                                              student, group):
        from app.services.auth_service import issue_tokens

        headers = {"Authorization":
                   f"Bearer {issue_tokens(db, student)['access_token']}"}
        for i in range(CS.MAX_PENDING_PER_USER):
            client.post(f"/api/v2/homeworks/{homework.id}/comments",
                        json={"text": f"Вопрос {i}"}, headers=headers)

        response = client.post(f"/api/v2/homeworks/{homework.id}/comments",
                               json={"text": "Лишний"}, headers=headers)
        assert response.status_code == 429
