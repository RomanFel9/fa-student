"""
Тесты наполнения системы из расписания.

Пароли выдаются один раз и в базе хранятся только в виде хешей,
поэтому выгрузка в таблицу — единственный способ их получить.
Ошибка здесь означала бы, что доступ к системе выдать невозможно.
"""
import io

import openpyxl
import pytest

import app.models as M
from app.services import sync_service as SS


class TestGroupCreation:
    def test_creates_group_with_editor_password(self, db):
        """
        Пароль у группы один — старосты. Пароль обучающегося отменён:
        он расходился по чатам и защищал то, что и без него открыто.
        """
        result = SS.sync_group_names(db, ["БАиА25-9"])
        assert result.groups_created == 1

        group = db.query(M.Group).filter(M.Group.name == "БАиА25-9").first()
        assert group.editor_password_hash
        assert group.student_password_hash is None

    def test_password_returned_for_export(self, db):
        result = SS.sync_group_names(db, ["ФР24-7"])
        row = result.group_rows[0]
        assert len(row["editor_password"]) == 12
        assert "student_password" not in row

    def test_faculty_detected_from_code(self, db, admin_headers, client):
        """
        Название строится от текущего учебного года: жёстко записанный
        курс ломался бы каждое первое сентября, хотя код при этом
        отрабатывает правильно.
        """
        from datetime import date

        today = date.today()
        academic_year = today.year if today.month >= 9 else today.year - 1
        name = f"ФР{(academic_year - 1) % 100:02d}-3"   # набор прошлого года

        client.post("/api/v2/admin/structure/seed", headers=admin_headers)
        SS.sync_group_names(db, [name])
        group = db.query(M.Group).filter(M.Group.name == name).first()
        assert group.faculty_id is not None
        assert group.education_level == "bachelor"
        assert group.course == 2, f"группа {name} должна быть на втором курсе"

    def test_master_level_detected(self, db):
        SS.sync_group_names(db, ["ЮФ23-5м"])
        group = db.query(M.Group).filter(M.Group.name == "ЮФ23-5м").first()
        assert group.education_level == "master"

    def test_correspondence_form_detected(self, db):
        SS.sync_group_names(db, ["ЭБ22-2з"])
        group = db.query(M.Group).filter(M.Group.name == "ЭБ22-2з").first()
        assert group.education_form == "correspondence"

    def test_existing_group_keeps_passwords(self, db, group):
        """Повторный запуск не должен ломать доступ уже работающим группам."""
        before = group.student_password_hash
        SS.sync_group_names(db, [group.name])
        db.refresh(group)
        assert group.student_password_hash == before

    def test_reissue_replaces_passwords(self, db, group):
        before = group.student_password_hash
        result = SS.sync_group_names(db, [group.name], reissue_passwords=True)
        db.refresh(group)
        assert group.student_password_hash != before
        assert len(result.group_rows) == 1

    def test_empty_names_skipped(self, db):
        result = SS.sync_group_names(db, ["", "  ", "БАиА25-8"])
        assert result.groups_created == 1

    def test_duplicates_not_created_twice(self, db):
        SS.sync_group_names(db, ["ПИ25-5"])
        SS.sync_group_names(db, ["ПИ25-5"])
        assert db.query(M.Group).filter(M.Group.name == "ПИ25-5").count() == 1


class TestIssuedPasswordsWork:
    def test_student_enters_without_password(self, client, db):
        """Обучающемуся достаточно назвать группу."""
        SS.sync_group_names(db, ["НОВАЯ25-1"])
        r = client.post("/api/v2/auth/login/student",
                        json={"group_name": "НОВАЯ25-1"})
        assert r.status_code == 200
        assert r.json()["user"]["role"] == "student"

    def test_editor_password_grants_editor_role(self, client, db):
        result = SS.sync_group_names(db, ["НОВАЯ25-2"])
        row = result.group_rows[0]
        r = client.post("/api/v2/auth/login/group",
                        json={"group_name": "НОВАЯ25-2",
                              "password": row["editor_password"]})
        assert r.status_code == 200
        assert r.json()["user"]["role"] == "editor"

    def test_passwords_are_unique_across_groups(self, db):
        result = SS.sync_group_names(db, [f"ТЕСТ25-{i}" for i in range(1, 21)])
        passwords = [r["editor_password"] for r in result.group_rows]
        assert len(set(passwords)) == len(passwords), "пароли повторились"


class TestTeacherAccounts:
    def test_creates_teacher_with_login(self, db):
        user, row = SS.upsert_teacher(db, {"name": "Иванов Иван Иванович",
                                           "ruz_id": "12345"})
        db.commit()
        assert user is not None
        assert user.role >= 30
        assert row["login"] == "ivanov.ii"
        assert len(row["password"]) == 12

    def test_login_transliterated(self, db):
        _, row = SS.upsert_teacher(db, {"name": "Щербакова Ольга Петровна"})
        db.commit()
        assert row["login"] == "scherbakova.op"

    def test_duplicate_login_gets_suffix(self, db):
        SS.upsert_teacher(db, {"name": "Иванов Иван Иванович", "ruz_id": "1"})
        db.commit()
        _, row = SS.upsert_teacher(db, {"name": "Иванов Игорь Ильич", "ruz_id": "2"})
        db.commit()
        assert row["login"] == "ivanov.ii2"

    def test_existing_teacher_not_duplicated(self, db):
        SS.upsert_teacher(db, {"name": "Петров Пётр Петрович", "ruz_id": "77"})
        db.commit()
        user, row = SS.upsert_teacher(db, {"name": "Петров Пётр Петрович",
                                           "ruz_id": "77"})
        db.commit()
        assert row == {}, "для существующего преподавателя выдан новый пароль"
        assert db.query(M.User).filter(M.User.ruz_teacher_id == "77").count() == 1

    def test_teacher_can_log_in(self, client, db):
        _, row = SS.upsert_teacher(db, {"name": "Сидоров Сергей Сергеевич"})
        db.commit()
        r = client.post("/api/v2/auth/login",
                        json={"login": row["login"], "password": row["password"]})
        assert r.status_code == 200
        assert r.json()["user"]["role"] == "teacher"

    def test_short_name_rejected(self, db):
        user, row = SS.upsert_teacher(db, {"name": "ИИ"})
        assert user is None and row == {}


class TestTeacherImportByName:
    """
    Ручной список ФИО от деканата — /import_teachers в боте.

    В отличие от автосинхронизации, тут пароль должен выдаваться
    заново каждому из списка, включая тех, кто уже есть в системе:
    деканат должен получить рабочий пароль на каждого, а не только
    на новых.
    """

    def test_creates_new_teachers(self, db):
        result = SS.import_teachers_by_name(
            db, ["Иванов Иван Иванович", "Петров Пётр Петрович"])
        assert result.teachers_created == 2
        assert result.teachers_updated == 0
        assert len(result.teacher_rows) == 2

    def test_reissues_password_for_existing_teacher(self, db):
        SS.upsert_teacher(db, {"name": "Сидоров Сергей Сергеевич"})
        db.commit()
        user = db.query(M.User).filter(
            M.User.display_name == "Сидоров Сергей Сергеевич").first()
        old_hash = user.password_hash

        result = SS.import_teachers_by_name(db, ["Сидоров Сергей Сергеевич"])
        db.refresh(user)

        assert result.teachers_created == 0
        assert result.teachers_updated == 1
        assert user.password_hash != old_hash
        assert db.query(M.User).filter(
            M.User.display_name == "Сидоров Сергей Сергеевич").count() == 1, \
            "повторный импорт не должен заводить дубликат"

    def test_matching_is_case_insensitive(self, db):
        SS.upsert_teacher(db, {"name": "Кузнецова Анна Ивановна"})
        db.commit()
        result = SS.import_teachers_by_name(db, ["кузнецова анна ивановна"])
        assert result.teachers_created == 0
        assert result.teachers_updated == 1

    def test_duplicate_names_in_list_are_deduplicated_by_caller(self, db):
        # import_teachers_by_name сама список не чистит — этим занимается
        # разбор текста в боте (_parse_teacher_names); здесь проверяем,
        # что повтор в списке не ломает импорт, а просто перевыпускает
        # пароль второй раз
        result = SS.import_teachers_by_name(
            db, ["Смирнов Олег Викторович", "Смирнов Олег Викторович"])
        assert result.teachers_created == 1
        assert result.teachers_updated == 1
        assert db.query(M.User).filter(
            M.User.display_name == "Смирнов Олег Викторович").count() == 1

    def test_blank_and_short_names_are_skipped(self, db):
        result = SS.import_teachers_by_name(db, ["", "  ", "ИИ", "Волков Пётр Петрович"])
        assert result.teachers_created == 1
        assert result.skipped == 1

    def test_new_teacher_can_log_in_with_issued_password(self, client, db):
        result = SS.import_teachers_by_name(db, ["Орлова Мария Сергеевна"])
        row = result.teacher_rows[0]
        r = client.post("/api/v2/auth/login",
                        json={"login": row["login"], "password": row["password"]})
        assert r.status_code == 200
        assert r.json()["user"]["role"] == "teacher"


class TestExcelExport:
    def test_workbook_has_all_sheets(self, db):
        result = SS.sync_group_names(db, ["БАиА25-1", "ФР24-3"])
        SS.upsert_teacher(db, {"name": "Иванов Иван Иванович"}, result=result)
        db.commit()

        wb = openpyxl.load_workbook(io.BytesIO(SS.build_workbook(result)))
        assert "Группы" in wb.sheetnames
        assert "Преподаватели" in wb.sheetnames
        assert "Как раздавать" in wb.sheetnames

    def test_group_rows_contain_passwords(self, db):
        result = SS.sync_group_names(db, ["БАиА25-1"])
        wb = openpyxl.load_workbook(io.BytesIO(SS.build_workbook(result)))
        ws = wb["Группы"]

        headers = [ws.cell(row=2, column=c).value for c in range(1, 9)]
        assert "Пароль старосты" in headers
        assert "Пароль обучающихся" not in headers

        assert ws.cell(row=3, column=7).value

    def test_export_without_teachers(self, db):
        result = SS.sync_group_names(db, ["БАиА25-1"])
        wb = openpyxl.load_workbook(io.BytesIO(SS.build_workbook(result)))
        assert "Преподаватели" not in wb.sheetnames

    def test_instructions_sheet_explains_difference(self, db):
        result = SS.sync_group_names(db, ["БАиА25-1"])
        wb = openpyxl.load_workbook(io.BytesIO(SS.build_workbook(result)))
        ws = wb["Как раздавать"]
        text = " ".join(str(c.value or "") for row in ws.iter_rows() for c in row)
        assert "старост" in text.lower()
        assert "обучающихся" in text.lower()

    def test_empty_result_does_not_crash(self, db):
        data = SS.build_workbook(SS.SyncResult())
        assert openpyxl.load_workbook(io.BytesIO(data))


class TestSyncApi:
    def test_group_list_endpoint(self, client, admin_headers):
        r = client.post("/api/v2/admin/sync/groups", headers=admin_headers,
                        json={"names": ["АПИ25-1", "АПИ25-2"]})
        assert r.status_code == 200
        assert r.json()["groups_created"] == 2
        assert r.json()["export_ready"] is True

    def test_export_available_after_sync(self, client, admin_headers):
        client.post("/api/v2/admin/sync/groups", headers=admin_headers,
                    json={"names": ["АПИ25-3"]})
        r = client.get("/api/v2/admin/sync/export", headers=admin_headers)
        assert r.status_code == 200
        assert "spreadsheet" in r.headers["content-type"]
        assert openpyxl.load_workbook(io.BytesIO(r.content))

    def test_requires_superadmin(self, client, auth_headers):
        r = client.post("/api/v2/admin/sync/groups", headers=auth_headers,
                        json={"names": ["Х25-1"]})
        assert r.status_code == 403

    def test_empty_list_rejected(self, client, admin_headers):
        r = client.post("/api/v2/admin/sync/groups", headers=admin_headers,
                        json={"names": []})
        assert r.status_code == 422


@pytest.mark.parametrize("name,expected_faculty", [
    ("БАиА25-1", "naba"), ("ФР24-3", "ff"), ("ЮФ23-5м", "ui"),
    ("ЭБ22-2з", "eib"), ("ПИ25-4вв", "itabd"), ("ГМУ24-1", "vsu"),
])
def test_faculty_detection(db, client, admin_headers, name, expected_faculty):
    client.post("/api/v2/admin/structure/seed", headers=admin_headers)
    SS.sync_group_names(db, [name])
    group = db.query(M.Group).filter(M.Group.name == name).first()
    faculty = db.query(M.Faculty).filter(M.Faculty.id == group.faculty_id).first()
    assert faculty and faculty.code == expected_faculty
