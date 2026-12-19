"""
Сквозные сценарии: путь пользователя целиком.
Проверяют, что слои приложения работают вместе, а не только по отдельности.
"""
import io
from datetime import date, timedelta

import pytest

import app.models as M
from app.bots import service as BS
from app.core.security import Role, hash_password


class TestSemesterScenario:
    """Полный цикл: настройка структуры → группа → задание → выполнение."""

    def test_full_flow(self, client, admin_headers, db):
        # 1. Администратор загружает структуру университета
        r = client.post("/api/v2/admin/structure/seed", headers=admin_headers)
        assert r.status_code == 200
        assert r.json()["created"]["faculties"] == 8

        # 2. Создаёт учебную группу — она классифицируется автоматически
        r = client.post("/api/v2/groups", headers=admin_headers,
                        json={"name": "БАиА25-7"})
        assert r.status_code == 201
        group = r.json()
        assert group["faculty_short"] == "ФНАиБА"
        assert group["education_level"] == "bachelor"
        gid = group["id"]

        # 3. Выдаёт пароль группе (пароль обучающегося отменён — выдаётся только
        # пароль старосты, см. app/api/admin.py:set_group_password)
        r = client.post(f"/api/v2/groups/{gid}/password", headers=admin_headers, json={})
        editor_password = r.json()["editor_password"]

        # 4. Староста входит по своему паролю
        r = client.post("/api/v2/auth/login/group",
                        json={"group_name": "БАиА25-7", "password": editor_password,
                              "display_name": "Смирнова А."})
        assert r.status_code == 200
        editor = {"Authorization": f"Bearer {r.json()['access_token']}"}
        assert r.json()["user"]["role"] == "editor"

        # 5. Староста добавляет задание с файлом
        r = client.post("/api/v2/homeworks", headers=editor, data={
            "group_name": "БАиА25-7", "subject_name": "Бизнес-анализ",
            "title": "Кейс по отчётности", "description": "Разобрать пример из методички",
            "due_date": str(date.today() + timedelta(days=5)),
        }, files={"files": ("методичка.pdf", io.BytesIO(b"%PDF-1.4 content"),
                            "application/pdf")})
        assert r.status_code == 201
        hw = r.json()
        assert len(hw["attachments"]) == 1

        # 6. Студент входит без пароля — по названию группы. Личного
        # аккаунта здесь нет (вход общий на группу, см. docstring
        # login_as_student), поэтому display_name намеренно не влияет
        # на то, что увидит староста дальше — заданий не по имени
        r = client.post("/api/v2/auth/login/student",
                        json={"group_name": "БАиА25-7", "display_name": "Петров И."})
        assert r.status_code == 200, r.text
        assert r.json()["user"]["role"] == "student"
        student = {"Authorization": f"Bearer {r.json()['access_token']}"}

        # 7. Видит задание
        rows = client.get("/api/v2/homeworks", headers=student).json()
        assert len(rows) == 1
        assert rows[0]["title"] == "Кейс по отчётности"
        assert rows[0]["days_left"] == 5

        # 8. Скачивает файл
        aid = hw["attachments"][0]["id"]
        r = client.get(f"/api/v2/files/{aid}", headers=student)
        assert r.status_code == 200 and r.content.startswith(b"%PDF")

        # 9. Задаёт вопрос в комментариях
        r = client.post(f"/api/v2/homeworks/{hw['id']}/comments",
                        json={"text": "Какие страницы методички?"}, headers=student)
        assert r.status_code == 201

        # 10. Отмечает выполнение
        r = client.post(f"/api/v2/homeworks/{hw['id']}/complete", headers=student)
        assert r.json()["completed"] is True

        # 11. Староста видит, кто выполнил — общей подписью группы,
        # не личным именем: аккаунт студента общий на группу
        rows = client.get(f"/api/v2/homeworks/{hw['id']}/completions",
                          headers=editor).json()
        assert len(rows) == 1 and rows[0]["user_name"] == "Обучающийся БАиА25-7"

        # 12. Календарь содержит дедлайн
        from app.core.security import calendar_feed_id
        feed = client.get("/api/v2/calendar/my", headers=editor).json()["url"]
        r = client.get(feed)
        assert "Кейс по отчётности" in r.text
        # По названию группы лента больше не открывается
        assert client.get("/api/v2/calendar/БАиА25-7.ics").status_code == 404
        assert feed.startswith("/api/v2/calendar/")
        assert calendar_feed_id

        # 13. Действия попали в журнал аудита
        actions = {a["action"] for a in
                   client.get("/api/v2/admin/audit", headers=admin_headers).json()}
        assert {"structure_seeded", "group_created",
                "group_password_set", "homework_created"} <= actions


class TestCrossChannelConsistency:
    """Данные, созданные через бота, видны в веб-интерфейсе и наоборот."""

    def test_bot_homework_visible_in_api(self, client, db, group, auth_headers):
        BS.login_by_group_password(db, channel="telegram", external_id=31001,
                                   password="EditorPass2026")
        editor = BS.get_user(db, channel="telegram", external_id=31001)

        result = BS.create_homework(
            db, user=editor, group_names=[group.name], subject_name="Статистика",
            title="Из Telegram", description="", due_date=date.today() + timedelta(days=4),
        )
        assert result.ok

        rows = client.get("/api/v2/homeworks", headers=auth_headers).json()
        assert any(h["title"] == "Из Telegram" for h in rows)

    def test_api_homework_visible_in_bot(self, client, db, group):
        editor_login = client.post("/api/v2/auth/login/group",
                                   json={"group_name": group.name,
                                         "password": "EditorPass2026"})
        headers = {"Authorization": f"Bearer {editor_login.json()['access_token']}"}
        client.post("/api/v2/homeworks", headers=headers, data={
            "group_name": group.name, "subject_name": "Право", "title": "Из веба",
            "description": "", "due_date": str(date.today() + timedelta(days=3)),
        })

        # Пароль обучающегося отменён: в боте студент входит без пароля
        # и сам выбирает группу (register_open + set_group_by_ruz);
        # здесь это эквивалентно напрямую заведённой учётной записи в группе
        student = M.User(display_name="Студент", telegram_id=31002,
                         role=int(Role.STUDENT), group_id=group.id,
                         faculty_id=group.faculty_id, department_id=group.department_id)
        db.add(student)
        db.commit()
        rows = BS.list_homeworks(db, user=student)
        assert any(h.title == "Из веба" for h in rows)

    def test_erasure_in_bot_invalidates_web_session(self, client, db, group):
        """Удаление данных через бота прекращает доступ и в веб-интерфейсе."""
        # Пароль обучающегося отменён — учётная запись заводится без него
        user = M.User(display_name="Студент", telegram_id=31003,
                      role=int(Role.STUDENT), group_id=group.id,
                      faculty_id=group.faculty_id, department_id=group.department_id)
        db.add(user)
        db.commit()
        db.refresh(user)

        from app.services.auth_service import issue_tokens
        tokens = issue_tokens(db, user)
        headers = {"Authorization": f"Bearer {tokens['access_token']}"}
        assert client.get("/api/v2/auth/me", headers=headers).status_code == 200

        BS.erase_user_data(db, user=user)
        assert client.get("/api/v2/auth/me", headers=headers).status_code == 401


class TestMultiGroupHomework:
    """Преподаватель выдаёт одно задание нескольким потокам."""

    def test_teacher_covers_all_streams(self, client, db, admin_headers):
        client.post("/api/v2/admin/structure/seed", headers=admin_headers)
        for name in ("ПИ25-1", "ПИ25-2", "ПИ25-3"):
            db.add(M.Group(name=name, subscription_active=True))
        teacher = M.User(display_name="Иванов И.И.", telegram_id=41001,
                         role=int(Role.TEACHER))
        db.add(teacher)
        db.commit()

        # Закрепление за потоками. Раньше его не требовалось: проверка
        # прав пропускала преподавателя в любую группу университета.
        from app.services import teacher_links as TL
        for name in ("ПИ25-1", "ПИ25-2", "ПИ25-3"):
            group = db.query(M.Group).filter(M.Group.name == name).one()
            TL.link(db, user_id=teacher.id, group_id=group.id)
        db.commit()

        result = BS.create_homework(
            db, user=teacher, group_names=["ПИ25-1", "ПИ25-2", "ПИ25-3"],
            subject_name="Базы данных", title="Лабораторная 4",
            description="Нормализация схемы", due_date=date.today() + timedelta(days=10),
        )
        assert result.ok and len(result.data["created"]) == 3
        assert db.query(M.Homework).filter(
            M.Homework.is_deleted == False).count() == 3  # noqa: E712

        # Каждая группа получила собственный экземпляр предмета
        assert db.query(M.Subject).filter(M.Subject.name == "Базы данных").count() == 3

        # Преподаватель видит все три
        assert len(BS.list_homeworks(db, user=teacher)) == 3

        # Студент одной группы видит только своё (пароль обучающегося отменён —
        # группа выбирается без него)
        stream1 = db.query(M.Group).filter(M.Group.name == "ПИ25-1").one()
        student = M.User(display_name="Студент", telegram_id=41002,
                         role=int(Role.STUDENT), group_id=stream1.id,
                         faculty_id=stream1.faculty_id, department_id=stream1.department_id)
        db.add(student)
        db.commit()
        assert len(BS.list_homeworks(db, user=student)) == 1


class TestPermissionBoundaries:
    """Проверка, что роли не могут выйти за свои границы."""

    @pytest.fixture
    def two_groups_with_editors(self, client, db, admin_headers):
        groups, headers = {}, {}
        for name in ("АА25-1", "ББ25-1"):
            g = M.Group(name=name, editor_password_hash=hash_password(f"Pass-{name}"),
                        subscription_active=True)
            db.add(g)
            groups[name] = g
        db.commit()
        for name in groups:
            r = client.post("/api/v2/auth/login/group",
                            json={"group_name": name, "password": f"Pass-{name}",
                                  })
            headers[name] = {"Authorization": f"Bearer {r.json()['access_token']}"}
        return groups, headers

    def test_editor_isolated_from_other_group(self, client, two_groups_with_editors):
        groups, headers = two_groups_with_editors
        r = client.post("/api/v2/homeworks", headers=headers["АА25-1"], data={
            "group_name": "ББ25-1", "subject_name": "X", "title": "Чужое",
            "description": "", "due_date": str(date.today() + timedelta(days=3)),
        })
        assert r.status_code == 403

    def test_editor_cannot_read_other_group(self, client, two_groups_with_editors):
        groups, headers = two_groups_with_editors
        client.post("/api/v2/homeworks", headers=headers["ББ25-1"], data={
            "group_name": "ББ25-1", "subject_name": "X", "title": "Своё",
            "description": "", "due_date": str(date.today() + timedelta(days=3)),
        })
        r = client.get("/api/v2/homeworks", params={"group_name": "ББ25-1"},
                       headers=headers["АА25-1"])
        assert r.status_code == 403

    def test_editor_cannot_seed_structure(self, client, two_groups_with_editors):
        _, headers = two_groups_with_editors
        assert client.post("/api/v2/admin/structure/seed",
                           headers=headers["АА25-1"]).status_code == 403

    def test_editor_cannot_change_roles(self, client, two_groups_with_editors, admin):
        _, headers = two_groups_with_editors
        r = client.post(f"/api/v2/admin/users/{admin.id}/role",
                        headers=headers["АА25-1"], json={"role": "student"})
        assert r.status_code == 403

    def test_editor_cannot_set_password_for_other(self, client, two_groups_with_editors):
        groups, headers = two_groups_with_editors
        r = client.post(f"/api/v2/groups/{groups['ББ25-1'].id}/password",
                        headers=headers["АА25-1"], json={})
        assert r.status_code == 403


class TestOutboxQueue:
    def test_broadcast_creates_messages(self, client, admin_headers, db, group):
        u = M.User(display_name="Получатель", telegram_id=51001,
                   role=int(Role.STUDENT), group_id=group.id)
        db.add(u); db.commit()

        r = client.post("/api/v2/admin/broadcast", headers=admin_headers,
                        json={"text": "Занятия 3 сентября отменены",
                              "channel": "telegram"})
        assert r.status_code == 200 and r.json()["queued"] >= 1

        msg = db.query(M.OutboxMessage).first()
        assert msg.status == "pending"
        assert msg.recipient_id == 51001
        assert "3 сентября" in msg.payload

    def test_reminders_queue_messages(self, db, group):
        import asyncio

        from app.workers.scheduler import send_deadline_reminders

        db.add(M.User(display_name="Студент", telegram_id=52001,
                      role=int(Role.STUDENT), group_id=group.id))
        db.add(M.Homework(title="Завтрашнее", due_date=date.today() + timedelta(days=1),
                          group_id=group.id))
        db.commit()

        queued = asyncio.run(send_deadline_reminders())
        assert queued >= 1
        assert db.query(M.OutboxMessage).count() >= 1

    def test_reminder_sent_only_once(self, db, group):
        import asyncio

        from app.workers.scheduler import send_deadline_reminders

        db.add(M.User(display_name="Студент", telegram_id=52002,
                      role=int(Role.STUDENT), group_id=group.id))
        db.add(M.Homework(title="Завтрашнее", due_date=date.today() + timedelta(days=1),
                          group_id=group.id))
        db.commit()

        first = asyncio.run(send_deadline_reminders())
        second = asyncio.run(send_deadline_reminders())
        assert first >= 1 and second == 0
