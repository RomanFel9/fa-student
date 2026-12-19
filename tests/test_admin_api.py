"""Тесты администрирования: группы, структура, роли, аудит."""
import pytest

import app.models as M
from app.core.security import Role, hash_password


@pytest.fixture
def dept_admin_headers(client, db):
    u = M.User(login="kafedra", password_hash=hash_password("KafedraPass2026"),
               display_name="Заведующий кафедрой", role=int(Role.DEPT_ADMIN))
    db.add(u); db.commit()
    r = client.post("/api/v2/auth/login",
                    json={"login": "kafedra", "password": "KafedraPass2026"})
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


class TestStructureReference:
    def test_reference_is_public(self, client):
        r = client.get("/api/v2/structure/reference")
        assert r.status_code == 200
        s = r.json()["stats"]
        assert s["faculties"] == 8
        assert s["departments"] == 53
        assert s["branches"] == 17
        assert s["colleges"] == 12

    @pytest.mark.parametrize("code,expected", [
        ("ff", 9), ("itabd", 9), ("vsu", 9), ("meo", 4),
        ("naba", 7), ("eib", 7), ("snmk", 5), ("ui", 3),
    ])
    def test_every_faculty(self, client, code, expected):
        r = client.get(f"/api/v2/structure/faculty/{code}")
        assert r.status_code == 200
        assert len(r.json()["departments"]) == expected

    def test_unknown_faculty(self, client):
        assert client.get("/api/v2/structure/faculty/xxx").status_code == 404

    @pytest.mark.parametrize("name,faculty,level,form", [
        ("БАиА25-1", "naba", "bachelor", "full_time"),
        ("ФР24-3",   "ff",   "bachelor", "full_time"),
        ("ЮФ23-5м",  "ui",   "master",   "full_time"),
        ("ЭБ22-2з",  "eib",  "bachelor", "correspondence"),
        ("ПИ25-4вв", "itabd", "bachelor", "part_time"),
    ])
    def test_group_code_parsing(self, client, name, faculty, level, form):
        r = client.get("/api/v2/structure/parse-group", params={"name": name})
        d = r.json()
        assert d["valid"] is True
        assert d["faculty_code"] == faculty
        assert d["level"] == level
        assert d["form"] == form


class TestSeedAndClassify:
    def test_seed_is_idempotent(self, client, admin_headers, db):
        first = client.post("/api/v2/admin/structure/seed", headers=admin_headers)
        assert first.status_code == 200
        assert first.json()["created"]["faculties"] == 8

        second = client.post("/api/v2/admin/structure/seed", headers=admin_headers)
        assert second.json()["created"]["faculties"] == 0
        assert db.query(M.Faculty).count() == 8
        assert db.query(M.Department).count() == 53

    def test_seed_requires_superadmin(self, client, dept_admin_headers):
        r = client.post("/api/v2/admin/structure/seed", headers=dept_admin_headers)
        assert r.status_code == 403

    def test_classify_assigns_faculty(self, client, admin_headers, db):
        """
        Год набора в названии группы берётся относительно текущего
        учебного года. Раньше здесь стояло жёсткое «курс 2» для группы
        ФР24 — и первого сентября тест сломался сам собой, хотя код
        отработал правильно. Проверять надо соотношение, а не число.
        """
        from datetime import date

        today = date.today()
        academic_year = today.year if today.month >= 9 else today.year - 1
        # Набор прошлого учебного года — значит второй курс
        name = f"ФР{(academic_year - 1) % 100:02d}-3"

        client.post("/api/v2/admin/structure/seed", headers=admin_headers)
        db.add(M.Group(name=name, subscription_active=True))
        db.commit()

        r = client.post("/api/v2/admin/structure/classify-groups", headers=admin_headers)
        assert r.status_code == 200

        g = db.query(M.Group).filter(M.Group.name == name).first()
        assert g.faculty_id is not None
        assert g.education_level == "bachelor"
        assert g.course == 2, f"группа {name} должна быть на втором курсе"


class TestAcademicYearBoundary:
    """
    Учебный год сменяется 1 сентября, и в этот день курс у всех
    групп сдвигается. Проверка на замороженных датах: иначе поведение
    подтверждается только раз в году и случайно.
    """

    @pytest.mark.parametrize("today,expected", [
        ("2026-08-31", 2),   # последний день старого учебного года
        ("2026-09-01", 3),   # первый день нового — курс сдвинулся
        ("2027-01-15", 3),   # середина того же учебного года
        ("2027-08-31", 3),   # он же, но перед следующим сентябрём
    ])
    def test_course_shifts_on_first_september(self, today, expected):
        from datetime import date

        from app import fa_structure as FA

        parsed = FA.parse_group_name("ФР24-3", today=date.fromisoformat(today))
        assert parsed["course"] == expected

    def test_defaults_to_today(self):
        """Без явной даты поведение прежнее — берётся текущая."""
        from app import fa_structure as FA

        assert FA.parse_group_name("ФР24-3")["course"] is not None


class TestGroupManagement:
    def test_create_group_autoclassifies(self, client, admin_headers):
        client.post("/api/v2/admin/structure/seed", headers=admin_headers)
        r = client.post("/api/v2/groups", headers=admin_headers,
                        json={"name": "ЮФ23-5м"})
        assert r.status_code == 201
        d = r.json()
        assert d["education_level"] == "master"
        assert d["faculty_short"] == "ЮФ"

    def test_duplicate_rejected(self, client, admin_headers, group):
        r = client.post("/api/v2/groups", headers=admin_headers,
                        json={"name": group.name})
        assert r.status_code == 409

    def test_student_cannot_create(self, client, auth_headers):
        r = client.post("/api/v2/groups", headers=auth_headers, json={"name": "X25-1"})
        assert r.status_code == 403

    def test_set_password_returns_once(self, client, admin_headers, group):
        r = client.post(f"/api/v2/groups/{group.id}/password",
                        headers=admin_headers, json={})
        assert r.status_code == 200
        password = r.json()["editor_password"]
        assert len(password) >= 12
        assert "student_password" not in r.json()

        # Новый пароль сразу работает
        login = client.post("/api/v2/auth/login/group",
                            json={"group_name": group.name, "password": password})
        assert login.status_code == 200

    def test_has_password_reflects_editor_password(self, client, admin_headers, group):
        """
        has_password раньше смотрел на устаревшее поле password_hash,
        которое upsert_group всегда обнуляет — группа с реальным
        паролем старосты (editor_password_hash) показывалась как
        «без пароля» везде, где отображается этот список.
        """
        rows = client.get("/api/v2/groups", headers=admin_headers).json()
        row = next(r for r in rows if r["id"] == group.id)
        assert group.editor_password_hash  # фикстура и правда с паролем
        assert row["has_password"] is True

    def test_filters(self, client, admin_headers, db):
        client.post("/api/v2/admin/structure/seed", headers=admin_headers)
        for name in ["ФР24-1", "ЮФ23-5м", "ЭБ22-2з"]:
            db.add(M.Group(name=name, subscription_active=True))
        db.commit()
        client.post("/api/v2/admin/structure/classify-groups", headers=admin_headers)

        assert len(client.get("/api/v2/groups", params={"level": "master"},
                              headers=admin_headers).json()) == 1
        assert len(client.get("/api/v2/groups", params={"form": "correspondence"},
                              headers=admin_headers).json()) == 1


class TestInvites:
    def test_create_and_join(self, client, admin_headers, group, auth_headers):
        r = client.post(f"/api/v2/groups/{group.id}/invite",
                        headers=admin_headers, json={"expires_in_days": 7})
        assert r.status_code == 200
        code = r.json()["code"]

        assert client.get(f"/api/v2/invite/{code}").json()["group_name"] == group.name
        assert client.post(f"/api/v2/invite/{code}/join",
                           headers=auth_headers).status_code == 200

    def test_invalid_code(self, client):
        assert client.get("/api/v2/invite/несуществующий").status_code == 404

    def test_new_invite_disables_previous(self, client, admin_headers, group):
        first = client.post(f"/api/v2/groups/{group.id}/invite",
                            headers=admin_headers, json={}).json()["code"]
        client.post(f"/api/v2/groups/{group.id}/invite", headers=admin_headers, json={})
        assert client.get(f"/api/v2/invite/{first}").status_code == 404


class TestRoles:
    def test_change_role_revokes_sessions(self, client, admin_headers, db, group):
        login = client.post("/api/v2/auth/login/student",
                            json={"group_name": group.name}).json()
        user_id = login["user"]["id"]

        r = client.post(f"/api/v2/admin/users/{user_id}/role",
                        headers=admin_headers, json={"role": "teacher"})
        assert r.status_code == 200
        assert r.json()["revoked_sessions"] >= 1

        # Прежний refresh больше не действует
        assert client.post("/api/v2/auth/refresh",
                           json={"refresh_token": login["refresh_token"]}).status_code == 401

    def test_cannot_change_own_role(self, client, admin_headers, admin):
        r = client.post(f"/api/v2/admin/users/{admin.id}/role",
                        headers=admin_headers, json={"role": "student"})
        assert r.status_code == 400

    def test_invalid_role_rejected(self, client, admin_headers, admin, db):
        u = M.User(login="x", display_name="X", role=int(Role.STUDENT))
        db.add(u); db.commit()
        r = client.post(f"/api/v2/admin/users/{u.id}/role",
                        headers=admin_headers, json={"role": "богоподобный"})
        assert r.status_code == 422


class TestAudit:
    def test_actions_are_recorded(self, client, admin_headers, group):
        client.post(f"/api/v2/groups/{group.id}/password", headers=admin_headers, json={})
        rows = client.get("/api/v2/admin/audit", headers=admin_headers).json()
        actions = {r["action"] for r in rows}
        assert "group_password_set" in actions
        assert "login" in actions

    def test_failed_login_recorded(self, client, admin_headers, group):
        client.post("/api/v2/auth/login/group",
                    json={"group_name": group.name, "password": "неверный"})
        rows = client.get("/api/v2/admin/audit", params={"action": "login_failed"},
                          headers=admin_headers).json()
        assert len(rows) >= 1
        assert rows[0]["status"] == "failure"

    def test_requires_elevated_role(self, client, auth_headers):
        assert client.get("/api/v2/admin/audit", headers=auth_headers).status_code == 403


class TestStats:
    def test_stats(self, client, admin_headers, group):
        r = client.get("/api/v2/admin/stats", headers=admin_headers)
        assert r.status_code == 200
        d = r.json()
        assert d["groups"]["total"] >= 1
        assert "homeworks" in d and "structure" in d
