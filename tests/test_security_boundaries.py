"""
Тесты границ доступа, найденных при разборе безопасности.

Общая черта всех находок — проверка прав была условной: выполнялась,
только если удалось найти группу. Формулировка «if hw.group:» читается
как осторожность, а работает наоборот: когда группы нет, доступ
разрешается. У заданий и материалов внешний ключ объявлен
с ON DELETE SET NULL, поэтому пустая группа — штатное состояние
после удаления группы, а не экзотика.

Правильное поведение — отказ по умолчанию: не смогли подтвердить
право, значит не пускаем.
"""
from datetime import date, timedelta

import pytest

import app.models as M
from app.core.security import (
    Role,
    calendar_feed_id,
    hash_password,
    resolve_calendar_feed_id,
)


@pytest.fixture
def two_groups(db):
    made = []
    for name in ("ПИ25-1", "ЮФ25-9"):
        group = M.Group(name=name, subscription_active=True, is_active=True,
                        student_password_hash=hash_password("ПарольГруппы123"))
        db.add(group)
        made.append(group)
    db.commit()
    return made


@pytest.fixture
def outsider(db, client, two_groups):
    """Студент первой группы — для него вторая группа чужая."""
    user = M.User(display_name="Студент", login="student1",
                  password_hash=hash_password("МойПароль12345"),
                  role=int(Role.STUDENT), group_id=two_groups[0].id)
    db.add(user)
    db.commit()
    response = client.post("/api/v2/auth/login",
                           json={"login": "student1", "password": "МойПароль12345"})
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


@pytest.fixture
def foreign_homework(db, two_groups):
    """Задание чужой группы с комментарием и вложением."""
    hw = M.Homework(title="Чужое задание", description="Секретное описание",
                    due_date=date.today() + timedelta(days=5),
                    group_id=two_groups[1].id, author_name="Преподаватель")
    db.add(hw)
    db.flush()
    db.add(M.HomeworkComment(homework_id=hw.id, author_name="Староста",
                             text="Обсуждение чужой группы"))
    db.commit()
    return hw


class TestComments:
    def test_foreign_comments_are_closed(self, client, db, outsider,
                                         foreign_homework):
        """
        Проверки не было вовсе: читать чужие обсуждения было свободнее,
        чем писать в них — запись как раз проверялась.
        """
        response = client.get(
            f"/api/v2/homeworks/{foreign_homework.id}/comments", headers=outsider)
        assert response.status_code == 403, response.text

    def test_cannot_write_to_foreign_homework(self, client, db, outsider,
                                              foreign_homework):
        response = client.post(
            f"/api/v2/homeworks/{foreign_homework.id}/comments",
            headers=outsider, json={"text": "Привет"})
        assert response.status_code == 403


class TestCompletion:
    def test_cannot_mark_foreign_homework(self, client, db, outsider,
                                          foreign_homework):
        response = client.post(f"/api/v2/homeworks/{foreign_homework.id}/complete",
                               headers=outsider, data={"note": ""})
        assert response.status_code == 403


class TestOrphanedRecords:
    def test_homework_without_group_is_closed(self, client, db, outsider):
        """
        Группу удалили — задание осталось с пустой ссылкой. Прежде
        проверка в этом случае пропускалась, и запись открывалась всем.
        """
        orphan = M.Homework(title="Осиротевшее", description="",
                            due_date=date.today() + timedelta(days=3),
                            group_id=None, author_name="Кто-то")
        db.add(orphan)
        db.commit()

        response = client.get(f"/api/v2/homeworks/{orphan.id}", headers=outsider)
        assert response.status_code == 403

    def test_orphaned_attachment_is_closed(self, client, db, outsider):
        """Вложение без родителя раньше отдавалось по числовому номеру."""
        attachment = M.Attachment(parent_type="homework", parent_id=999999,
                                  file_path="/tmp/нет.pdf", original_name="нет.pdf",
                                  size_bytes=10, content_type="application/pdf")
        db.add(attachment)
        db.commit()

        response = client.get(f"/api/v2/files/{attachment.id}", headers=outsider)
        assert response.status_code in (403, 404)

    def test_superadmin_still_reaches_orphans(self, client, db, admin_headers):
        """Администратор должен разбирать осиротевшие записи."""
        orphan = M.Homework(title="Осиротевшее", description="",
                            due_date=date.today() + timedelta(days=3),
                            group_id=None, author_name="Кто-то")
        db.add(orphan)
        db.commit()

        response = client.get(f"/api/v2/homeworks/{orphan.id}", headers=admin_headers)
        assert response.status_code == 200


class TestCalendarFeed:
    def test_group_name_no_longer_opens_the_feed(self, client, db, two_groups):
        """
        Раньше адрес состоял из названия группы. Названия строятся
        по системе и перебираются за минуты, а лента отдавала задания
        вместе с описаниями — без всякого входа.
        """
        response = client.get(f"/api/v2/calendar/{two_groups[1].name}.ics")
        assert response.status_code == 404
        assert "Секретное" not in response.text

    def test_signed_link_works(self, client, db, two_groups):
        feed = calendar_feed_id(two_groups[1].id)
        response = client.get(f"/api/v2/calendar/{feed}.ics")
        assert response.status_code == 200
        assert "BEGIN:VCALENDAR" in response.text

    def test_wrong_signature_refused(self, client, db, two_groups):
        broken = f"{two_groups[1].id}-{'0' * 32}"
        assert client.get(f"/api/v2/calendar/{broken}.ics").status_code == 404

    def test_signature_not_guessable_from_group_id(self, db, two_groups):
        first = calendar_feed_id(two_groups[0].id).partition("-")[2]
        second = calendar_feed_id(two_groups[1].id).partition("-")[2]
        assert first != second
        assert len(first) >= 32

    def test_resolve_rejects_garbage(self):
        for bad in ("", "abc", "1", "1-", "-abc", "../1", "1-короткая"):
            assert resolve_calendar_feed_id(bad) is None

    def test_resolve_accepts_own_signature(self, db, two_groups):
        feed = calendar_feed_id(two_groups[0].id)
        assert resolve_calendar_feed_id(feed) == two_groups[0].id

    def test_link_requires_login(self, client):
        assert client.get("/api/v2/calendar/my").status_code in (401, 403)

    def test_link_given_to_member(self, client, db, outsider, two_groups):
        response = client.get("/api/v2/calendar/my", headers=outsider)
        assert response.status_code == 200
        assert response.json()["url"].startswith(
            f"/api/v2/calendar/{two_groups[0].id}-")


class TestRuzIdValidation:
    @pytest.mark.parametrize("bad", ["../../admin", "1/../../x", "abc", "", "1;2"])
    def test_non_numeric_identifier_refused(self, bad):
        """
        Значение попадает в путь чужого URL и в ключ кэша: «../»
        увело бы запрос на другой раздел ruz.fa.ru.
        """
        import asyncio

        from app.services.ruz_client import RuzUnavailableError, group_lessons

        with pytest.raises(RuzUnavailableError):
            asyncio.run(group_lessons(bad, "2026.08.17", "2026.08.23"))

    def test_numeric_identifier_accepted(self, monkeypatch):
        import asyncio

        from app.services import ruz_client

        async def fake_fetch(path, params, cache_key, ttl=None):
            assert ".." not in path
            return []

        monkeypatch.setattr(ruz_client, "fetch", fake_fetch)
        assert asyncio.run(
            ruz_client.group_lessons("12345", "2026.08.17", "2026.08.23")) == []


class TestFailClosedByDefault:
    def test_no_conditional_permission_checks_left(self):
        """
        Условная проверка вида «if hw.group: _ensure_can_view(...)»
        не должна вернуться: это и была форма всех находок.
        """
        import re
        from pathlib import Path

        source = (Path(__file__).resolve().parent.parent
                  / "app/api/content.py").read_text(encoding="utf-8")
        # Ищем только исполняемый код, не текст пояснений
        code = "\n".join(line for line in source.splitlines()
                         if not line.strip().startswith("#"))
        found = re.findall(r"if [\w.]*group:\s*\n\s+_ensure_can", code)
        assert not found, f"вернулась условная проверка прав: {found}"
