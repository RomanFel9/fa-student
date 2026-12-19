"""Тесты работы с заданиями, материалами и файлами."""
import io
from datetime import date, timedelta

import pytest

import app.models as M
from app.core.security import hash_password


@pytest.fixture
def other_group(db):
    g = M.Group(name="ФР24-3", password_hash=hash_password("OtherPass2026"),
                subscription_active=True)
    db.add(g); db.commit(); db.refresh(g)
    return g


@pytest.fixture
def editor_headers(client, group):
    r = client.post("/api/v2/auth/login/group",
                    json={"group_name": group.name, "password": "EditorPass2026"})
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def _create_hw(client, headers, group_name="БАиА25-1", title="Задачи 3.4–3.12", files=None):
    data = {
        "group_name": group_name,
        "subject_name": "Математический анализ",
        "title": title,
        "description": "Решить письменно",
        "due_date": str(date.today() + timedelta(days=7)),
    }
    return client.post("/api/v2/homeworks", data=data, files=files or {}, headers=headers)


class TestHomeworkCRUD:
    def test_editor_creates(self, client, editor_headers, group):
        r = _create_hw(client, editor_headers)
        assert r.status_code == 201, r.text
        d = r.json()
        assert d["title"] == "Задачи 3.4–3.12"
        assert d["subject_name"] == "Математический анализ"
        assert d["days_left"] == 7

    def test_student_cannot_create(self, client, auth_headers):
        assert _create_hw(client, auth_headers).status_code == 403

    def test_anonymous_cannot_create(self, client):
        assert _create_hw(client, {}).status_code == 401

    def test_editor_cannot_touch_other_group(self, client, editor_headers, other_group):
        r = _create_hw(client, editor_headers, group_name=other_group.name)
        assert r.status_code == 403

    def test_list_returns_own_group_only(self, client, editor_headers, auth_headers, group):
        _create_hw(client, editor_headers)
        rows = client.get("/api/v2/homeworks", headers=auth_headers).json()
        assert len(rows) == 1
        assert rows[0]["group_name"] == group.name

    def test_update(self, client, editor_headers):
        hw_id = _create_hw(client, editor_headers).json()["id"]
        r = client.patch(f"/api/v2/homeworks/{hw_id}",
                         json={"title": "Обновлённое название"}, headers=editor_headers)
        assert r.status_code == 200
        assert r.json()["title"] == "Обновлённое название"

    def test_soft_delete(self, client, editor_headers, db):
        hw_id = _create_hw(client, editor_headers).json()["id"]
        assert client.delete(f"/api/v2/homeworks/{hw_id}",
                             headers=editor_headers).status_code == 200
        # Запись остаётся в БД, но помечена удалённой
        hw = db.query(M.Homework).filter(M.Homework.id == hw_id).first()
        assert hw is not None and hw.is_deleted is True
        assert client.get(f"/api/v2/homeworks/{hw_id}",
                          headers=editor_headers).status_code == 404


class TestValidation:
    def test_empty_title_rejected(self, client, editor_headers):
        r = _create_hw(client, editor_headers, title="   ")
        assert r.status_code == 422

    def test_absurd_due_date_rejected(self, client, editor_headers):
        r = client.post("/api/v2/homeworks", headers=editor_headers, data={
            "group_name": "БАиА25-1", "subject_name": "X", "title": "Y",
            "description": "", "due_date": str(date.today() + timedelta(days=5000)),
        })
        assert r.status_code == 422

    def test_unknown_group(self, client, editor_headers):
        r = _create_hw(client, editor_headers, group_name="НЕСУЩЕСТВУЮЩАЯ")
        assert r.status_code in (403, 404)


class TestFileUpload:
    def test_pdf_accepted(self, client, editor_headers):
        files = {"files": ("лекция.pdf", io.BytesIO(b"%PDF-1.4 test content"), "application/pdf")}
        r = _create_hw(client, editor_headers, files=files)
        assert r.status_code == 201
        att = r.json()["attachments"]
        assert len(att) == 1 and att[0]["original_name"] == "лекция.pdf"

    def test_executable_extension_rejected(self, client, editor_headers):
        files = {"files": ("virus.exe", io.BytesIO(b"data"), "application/octet-stream")}
        assert _create_hw(client, editor_headers, files=files).status_code == 422

    def test_disguised_executable_rejected(self, client, editor_headers):
        """Исполняемый файл, переименованный в .pdf, отклоняется по сигнатуре."""
        files = {"files": ("safe.pdf", io.BytesIO(b"MZ\x90\x00executable"), "application/pdf")}
        assert _create_hw(client, editor_headers, files=files).status_code == 422

    def test_php_script_rejected(self, client, editor_headers):
        files = {"files": ("shell.txt", io.BytesIO(b"<?php system($_GET[0]); ?>"), "text/plain")}
        assert _create_hw(client, editor_headers, files=files).status_code == 422

    def test_path_traversal_neutralized(self, client, editor_headers, db):
        files = {"files": ("../../../etc/passwd.txt", io.BytesIO(b"safe"), "text/plain")}
        r = _create_hw(client, editor_headers, files=files)
        assert r.status_code == 201
        att = db.query(M.Attachment).first()
        assert ".." not in att.file_path
        assert "/etc/" not in att.file_path

    def test_download_requires_auth(self, client, editor_headers, db):
        files = {"files": ("doc.txt", io.BytesIO(b"content"), "text/plain")}
        _create_hw(client, editor_headers, files=files)
        aid = db.query(M.Attachment).first().id
        assert client.get(f"/api/v2/files/{aid}").status_code == 401
        r = client.get(f"/api/v2/files/{aid}", headers=editor_headers)
        assert r.status_code == 200 and r.content == b"content"

    def test_cyrillic_filename_in_header(self, client, editor_headers, db):
        files = {"files": ("Лекция №5.txt", io.BytesIO(b"x"), "text/plain")}
        _create_hw(client, editor_headers, files=files)
        aid = db.query(M.Attachment).first().id
        r = client.get(f"/api/v2/files/{aid}", headers=editor_headers)
        assert r.status_code == 200
        assert "filename*=UTF-8" in r.headers["content-disposition"]


class TestCompletions:
    def test_toggle(self, client, editor_headers, auth_headers):
        hw_id = _create_hw(client, editor_headers).json()["id"]

        r = client.post(f"/api/v2/homeworks/{hw_id}/complete", headers=auth_headers)
        assert r.json()["completed"] is True

        r = client.post(f"/api/v2/homeworks/{hw_id}/complete", headers=auth_headers)
        assert r.json()["completed"] is False

    def test_editor_sees_who_completed(self, client, editor_headers, auth_headers):
        hw_id = _create_hw(client, editor_headers).json()["id"]
        client.post(f"/api/v2/homeworks/{hw_id}/complete", headers=auth_headers)
        rows = client.get(f"/api/v2/homeworks/{hw_id}/completions",
                          headers=editor_headers).json()
        assert len(rows) == 1

    def test_student_cannot_see_completions(self, client, editor_headers, auth_headers):
        hw_id = _create_hw(client, editor_headers).json()["id"]
        r = client.get(f"/api/v2/homeworks/{hw_id}/completions", headers=auth_headers)
        assert r.status_code == 403


class TestComments:
    def test_add_and_list(self, client, editor_headers, auth_headers):
        hw_id = _create_hw(client, editor_headers).json()["id"]
        r = client.post(f"/api/v2/homeworks/{hw_id}/comments",
                        json={"text": "А какая страница?"}, headers=auth_headers)
        assert r.status_code == 201

        rows = client.get(f"/api/v2/homeworks/{hw_id}/comments", headers=auth_headers).json()
        assert len(rows) == 1 and rows[0]["is_mine"] is True

    def test_empty_comment_rejected(self, client, editor_headers, auth_headers):
        hw_id = _create_hw(client, editor_headers).json()["id"]
        r = client.post(f"/api/v2/homeworks/{hw_id}/comments",
                        json={"text": "   "}, headers=auth_headers)
        assert r.status_code == 422

    def test_cannot_delete_foreign_comment(self, client, editor_headers, auth_headers):
        hw_id = _create_hw(client, editor_headers).json()["id"]
        cid = client.post(f"/api/v2/homeworks/{hw_id}/comments",
                          json={"text": "мой"}, headers=editor_headers).json()["id"]
        r = client.delete(f"/api/v2/homeworks/{hw_id}/comments/{cid}", headers=auth_headers)
        assert r.status_code == 403


class TestMaterials:
    def test_create_and_list(self, client, editor_headers, auth_headers):
        r = client.post("/api/v2/materials", headers=editor_headers, data={
            "group_name": "БАиА25-1", "title": "Конспект к зачёту",
            "description": "Темы 1–8", "material_type": "Зачёт",
        })
        assert r.status_code == 201
        rows = client.get("/api/v2/materials", headers=auth_headers).json()
        assert len(rows) == 1 and rows[0]["material_type"] == "Зачёт"

    def test_student_cannot_create(self, client, auth_headers):
        r = client.post("/api/v2/materials", headers=auth_headers,
                        data={"group_name": "БАиА25-1", "title": "X"})
        assert r.status_code == 403


class TestCalendar:
    def test_ics_feed(self, client, editor_headers, group):
        from app.core.security import calendar_feed_id

        _create_hw(client, editor_headers)
        # Адрес больше не складывается из названия группы: названия
        # перебираются, и лента была открыта всему интернету
        r = client.get(f"/api/v2/calendar/{calendar_feed_id(group.id)}.ics")
        assert r.status_code == 200
        assert "BEGIN:VCALENDAR" in r.text
        assert "BEGIN:VEVENT" in r.text
        assert "filename*=UTF-8" in r.headers["content-disposition"]

    def test_unknown_group(self, client):
        assert client.get("/api/v2/calendar/НЕТ.ics").status_code == 404

    def test_group_name_alone_gives_nothing(self, client, editor_headers, group):
        """Прежний адрес по названию группы должен перестать работать."""
        _create_hw(client, editor_headers)
        assert client.get(f"/api/v2/calendar/{group.name}.ics").status_code == 404
