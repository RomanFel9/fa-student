"""
Тесты пароля группы.

У группы остался один пароль — старосты. Пароль обучающегося
отменён: он расходился по общим чатам и защищал список домашних
заданий, который и без того висит на доске в аудитории. Платили
за него все — человек не мог открыть приложение, пока не найдёт
старосту.

Что за паролем осталось: право *записывать*. Заводить задания всей
группе может только тот, кто ввёл пароль старосты.

Файл назван по прежнему замыслу (два пароля) и оставлен под тем же
именем намеренно: по нему ищут историю изменений.
"""

import app.models as M
from app.bots import service as BS
from app.core.security import Role, hash_password


class TestRoleFromPassword:
    def test_editor_password_gives_editor(self, client, group):
        r = client.post("/api/v2/auth/login/group",
                        json={"group_name": group.name, "password": "EditorPass2026"})
        assert r.status_code == 200
        assert r.json()["user"]["role"] == "editor"

    def test_student_password_no_longer_works(self, client, group):
        """
        Прежний пароль обучающегося больше ничего не открывает.

        Оставить его рабочим означало бы, что у группы два входа,
        один из которых считается несуществующим — и потому никем
        не отзывается и не меняется.
        """
        r = client.post("/api/v2/auth/login/group",
                        json={"group_name": group.name, "password": "GroupPass2026"})
        assert r.status_code == 401

    def test_student_enters_without_password(self, client, group):
        """Обучающемуся достаточно назвать группу."""
        r = client.post("/api/v2/auth/login/student",
                        json={"group_name": group.name})
        assert r.status_code == 200
        assert r.json()["user"]["role"] == "student"
        assert r.json()["user"]["group_name"] == group.name

    def test_wrong_password_rejected(self, client, group):
        r = client.post("/api/v2/auth/login/group",
                        json={"group_name": group.name, "password": "неверный"})
        assert r.status_code == 401

    def test_checkbox_cannot_grant_editor(self, client, group):
        """
        Отметка «войти как староста» ничего не даёт: права определяет
        введённый пароль, а не поле в форме.
        """
        r = client.post("/api/v2/auth/login/group",
                        json={"group_name": group.name,
                              "password": "неверный", "as_editor": True})
        assert r.status_code == 401


class TestPermissionBoundary:
    def _headers(self, client, group, password="EditorPass2026"):
        r = client.post("/api/v2/auth/login/group",
                        json={"group_name": group.name, "password": password})
        return {"Authorization": f"Bearer {r.json()['access_token']}"}

    def _student_headers(self, client, group):
        r = client.post("/api/v2/auth/login/student",
                        json={"group_name": group.name})
        return {"Authorization": f"Bearer {r.json()['access_token']}"}

    def test_student_cannot_create_homework(self, client, db, group):
        """
        Вход без пароля даёт чтение, но не запись: иначе задание
        всей группе мог бы завести кто угодно.
        """
        r = client.post("/api/v2/homeworks",
                        data={"title": "Задача", "group_name": group.name,
                              "subject_name": "Математика",
                              "due_date": "2026-12-01"},
                        headers=self._student_headers(client, group))
        assert r.status_code == 403

    def test_editor_can_create_homework(self, client, db, group):
        r = client.post("/api/v2/homeworks",
                        data={"title": "Задача", "group_name": group.name,
                              "subject_name": "Математика",
                              "due_date": "2026-12-01"},
                        headers=self._headers(client, group))
        assert r.status_code in (200, 201)


class TestBotLogin:
    def test_editor_password_in_bot(self, db, group):
        result = BS.login_by_group_password(
            db, channel="telegram", external_id=7001,
            password="EditorPass2026", display_name="Староста",
        )
        assert result.ok
        user = BS.get_user(db, channel="telegram", external_id=7001)
        assert Role(user.role) == Role.EDITOR

    def test_student_password_in_bot_no_longer_works(self, db, group):
        result = BS.login_by_group_password(
            db, channel="telegram", external_id=7002,
            password="GroupPass2026", display_name="Обучающийся",
        )
        assert not result.ok
        assert BS.get_user(db, channel="telegram", external_id=7002) is None

    def test_password_from_other_group(self, db, group):
        """Пароль одной группы не пускает в другую."""
        other = M.Group(name="ЮФ25-1", is_active=True, subscription_active=True,
                        editor_password_hash=hash_password("OtherEditor2026"))
        db.add(other); db.commit()

        result = BS.login_by_group_password(
            db, channel="telegram", external_id=7003,
            password="OtherEditor2026", display_name="Чужой",
        )
        assert result.ok
        user = BS.get_user(db, channel="telegram", external_id=7003)
        assert user.group_id == other.id


class TestPasswordIssuing:
    def _admin(self, client, admin_headers):
        return admin_headers

    def test_endpoint_returns_one_password(self, client, db, group, admin_headers):
        """
        Выдаётся один пароль — старосты. Второй незачем: обучающийся
        входит без пароля.
        """
        r = client.post(f"/api/v2/groups/{group.id}/password",
                        json={}, headers=admin_headers)
        assert r.status_code == 200
        body = r.json()
        assert body["editor_password"]
        assert "student_password" not in body

    def test_new_password_works_immediately(self, client, db, group, admin_headers):
        issued = client.post(f"/api/v2/groups/{group.id}/password",
                             json={}, headers=admin_headers).json()

        r = client.post("/api/v2/auth/login/group",
                        json={"group_name": group.name,
                              "password": issued["editor_password"]})
        assert r.status_code == 200
        assert r.json()["user"]["role"] == "editor"

    def test_old_password_stops_working(self, client, db, group, admin_headers):
        client.post(f"/api/v2/groups/{group.id}/password",
                    json={}, headers=admin_headers)
        r = client.post("/api/v2/auth/login/group",
                        json={"group_name": group.name, "password": "EditorPass2026"})
        assert r.status_code == 401

    def test_issued_password_lands_in_a_table(self, client, db, group,
                                              admin_headers, tmp_path, monkeypatch):
        """
        Пароль существует в открытом виде один раз. Если он не попал
        в файл, узнать его больше неоткуда.
        """
        from app.services import password_book as book

        monkeypatch.setattr(book, "book_dir", lambda: tmp_path)
        r = client.post(f"/api/v2/groups/{group.id}/password",
                        json={}, headers=admin_headers)
        assert r.status_code == 200

        files = list(tmp_path.glob("*.xlsx"))
        assert files, "таблица с паролем не записана"


class TestLegacyMigration:
    def test_old_single_password_no_longer_works(self, client, db):
        """
        Пароль прежнего формата (один на группу) отменён вместе
        со студенческим: он давал ровно те же права.
        """
        legacy = M.Group(name="СТАР20-1", is_active=True, subscription_active=True,
                         password_hash=hash_password("LegacyPass2020"))
        db.add(legacy); db.commit()

        r = client.post("/api/v2/auth/login/group",
                        json={"group_name": "СТАР20-1", "password": "LegacyPass2020"})
        assert r.status_code == 401
