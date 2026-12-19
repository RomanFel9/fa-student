"""
Тесты кабинета преподавателя.

Учётные записи заводятся автоматически из расписания, пароль выдаётся
системой и уходит преподавателю через кафедру. Проверяется, что
преподаватель видит границы своих прав и знает, что пароль стоит
сменить, — иначе выданный пароль живёт вечно.
"""
from datetime import date, timedelta
from pathlib import Path

import pytest

import app.models as M
from app.core.security import Role, hash_password
from app.services import teacher_links as TL

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def teacher(db):
    groups = []
    for name in ("ПИ25-1", "ПИ25-2", "ЮФ25-9"):
        group = M.Group(name=name, subscription_active=True, is_active=True)
        db.add(group)
        groups.append(group)
    db.commit()

    user = M.User(display_name="Иванов И. И.", login="ivanov.ii",
                  password_hash=hash_password("ВыданныйПароль123"),
                  role=int(Role.TEACHER), password_is_temporary=True)
    db.add(user)
    db.commit()
    TL.link(db, user_id=user.id, group_id=groups[0].id)
    TL.link(db, user_id=user.id, group_id=groups[1].id)
    db.commit()
    return user, groups


def token_for(client, login, password):
    response = client.post("/api/v2/auth/login",
                           json={"login": login, "password": password})
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


class TestProfile:
    def test_shows_assigned_groups(self, client, db, teacher):
        """Без этого списка преподаватель не знает границ своих прав."""
        user, groups = teacher
        headers = token_for(client, "ivanov.ii", "ВыданныйПароль123")

        me = client.get("/api/v2/auth/me", headers=headers).json()
        names = {g["name"] for g in me["teacher_groups"]}

        assert names == {groups[0].name, groups[1].name}
        assert groups[2].name not in names

    def test_temporary_password_flagged(self, client, db, teacher):
        headers = token_for(client, "ivanov.ii", "ВыданныйПароль123")
        me = client.get("/api/v2/auth/me", headers=headers).json()
        assert me["password_is_temporary"] is True
        assert me["password_changed_at"] is None

    def test_students_have_no_teacher_groups(self, client, db, group,
                                             auth_headers):
        me = client.get("/api/v2/auth/me", headers=auth_headers).json()
        assert me["teacher_groups"] == []


class TestPasswordChange:
    def test_flag_cleared_after_change(self, client, db, teacher):
        headers = token_for(client, "ivanov.ii", "ВыданныйПароль123")

        response = client.post(
            "/api/v2/auth/change-password",
            headers=headers,
            json={"current_password": "ВыданныйПароль123",
                  "new_password": "МойСобственныйПароль456"},
        )
        assert response.status_code == 200, response.text

        db.expire_all()
        fresh = db.query(M.User).filter(M.User.login == "ivanov.ii").one()
        assert fresh.password_is_temporary is False
        assert fresh.password_changed_at is not None

    def test_wrong_current_password_keeps_flag(self, client, db, teacher):
        headers = token_for(client, "ivanov.ii", "ВыданныйПароль123")
        response = client.post(
            "/api/v2/auth/change-password",
            headers=headers,
            json={"current_password": "неверный", "new_password": "ДругойПароль789"},
        )
        assert response.status_code == 400

        db.expire_all()
        fresh = db.query(M.User).filter(M.User.login == "ivanov.ii").one()
        assert fresh.password_is_temporary is True


class TestEditorPasswordChange:
    """
    У старосты личного пароля нет: он общий на группу
    (Group.editor_password_hash), а не поле учётной записи. Смена
    пароля поэтому устроена иначе, чем у преподавателя — тот же
    эндпоинт /change-password проверяет пароль группы, а не
    User.password_hash (см. app/api/auth.py).
    """

    def _editor_headers(self, client, group):
        r = client.post("/api/v2/auth/login/group",
                        json={"group_name": group.name, "password": "EditorPass2026"})
        assert r.status_code == 200, r.text
        return {"Authorization": f"Bearer {r.json()['access_token']}"}

    def test_editor_can_change_group_password(self, client, db, group):
        headers = self._editor_headers(client, group)
        response = client.post(
            "/api/v2/auth/change-password", headers=headers,
            json={"current_password": "EditorPass2026",
                 "new_password": "НовыйПарольСтаросты1"})
        assert response.status_code == 200, response.text

        # Старый пароль больше не подходит, новый работает
        old = client.post("/api/v2/auth/login/group",
                          json={"group_name": group.name, "password": "EditorPass2026"})
        assert old.status_code == 401

        new = client.post("/api/v2/auth/login/group",
                          json={"group_name": group.name,
                                "password": "НовыйПарольСтаросты1"})
        assert new.status_code == 200
        assert new.json()["user"]["role"] == "editor"

    def test_wrong_current_password_refused(self, client, db, group):
        headers = self._editor_headers(client, group)
        response = client.post(
            "/api/v2/auth/change-password", headers=headers,
            json={"current_password": "неверный",
                 "new_password": "НовыйПарольСтаросты1"})
        assert response.status_code == 400

        still_works = client.post(
            "/api/v2/auth/login/group",
            json={"group_name": group.name, "password": "EditorPass2026"})
        assert still_works.status_code == 200

    def test_issued_password_lands_in_a_table(self, client, db, group,
                                              tmp_path, monkeypatch):
        """
        Пароль существует в открытом виде один раз — если новый не
        попал в таблицу, узнать его больше неоткуда (та же гарантия,
        что у любого другого выпуска пароля).
        """
        from app.services import password_book as book
        monkeypatch.setattr(book, "book_dir", lambda: tmp_path)

        headers = self._editor_headers(client, group)
        client.post("/api/v2/auth/change-password", headers=headers,
                   json={"current_password": "EditorPass2026",
                        "new_password": "НовыйПарольСтаросты1"})
        assert list(tmp_path.glob("*.xlsx")), "таблица с новым паролем не записана"

    def test_student_has_no_password_to_change(self, client, db, group, auth_headers):
        """Обучающийся входит без пароля — менять нечего."""
        response = client.post(
            "/api/v2/auth/change-password", headers=auth_headers,
            json={"current_password": "что угодно",
                 "new_password": "НовыйПарольСтаросты1"})
        assert response.status_code == 400


class TestContentBoundaryOverApi:
    def test_cannot_post_homework_to_foreign_group(self, client, db, teacher):
        """Главная граница: чужая группа недоступна и через веб-API."""
        user, groups = teacher
        headers = token_for(client, "ivanov.ii", "ВыданныйПароль123")

        response = client.post("/api/v2/homeworks", headers=headers, data={
            "group_name": groups[2].name,
            "subject_name": "Базы данных",
            "title": "Лабораторная",
            "description": "",
            "due_date": str(date.today() + timedelta(days=7)),
        })
        assert response.status_code == 403, response.text

    def test_can_post_to_own_group(self, client, db, teacher):
        user, groups = teacher
        headers = token_for(client, "ivanov.ii", "ВыданныйПароль123")

        response = client.post("/api/v2/homeworks", headers=headers, data={
            "group_name": groups[0].name,
            "subject_name": "Базы данных",
            "title": "Лабораторная",
            "description": "",
            "due_date": str(date.today() + timedelta(days=7)),
        })
        assert response.status_code == 201, response.text

    def test_cannot_read_foreign_group_homeworks(self, client, db, teacher):
        user, groups = teacher
        headers = token_for(client, "ivanov.ii", "ВыданныйПароль123")

        response = client.get(f"/api/v2/homeworks?group_name={groups[2].name}",
                              headers=headers)
        assert response.status_code == 403


class TestInterfaceIsBuilt:
    def test_sources_are_the_place_to_edit(self):
        """web/index.html собирается из ui/ — правки в нём затрутся."""
        assert (ROOT / "ui" / "build.py").exists()

    def test_built_file_contains_the_changes(self):
        """
        Забыть пересборку легко, а проявится это только в браузере:
        код в ui/ есть, а пользователь видит старый интерфейс.
        """
        built = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        for fragment in ("passwordNotice", "showChangePassword", "teacher_groups"):
            assert fragment in built, f"{fragment} нет в собранном index.html"

    def test_built_file_matches_sources(self):
        app_js = (ROOT / "ui" / "app.js").read_text(encoding="utf-8")
        built = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        # Берём заметный кусок логики и убеждаемся, что он доехал
        marker = "Пароль выдан системой"
        assert marker in app_js and marker in built
