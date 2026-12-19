"""
tests/test_group_quality.py — качество списка групп.

Две беды, обнаруженные на живых данных: у 388 групп из 780 не был
определён факультет, а 179 записей вообще не были группами —
это дисциплины и модули из выдачи расписания.

Обе тихие: система работала, просто список был грязным и неполным.
"""

from __future__ import annotations

import pytest

import app.models as M
from app import fa_structure as FA
from app.services.sync_service import (
    looks_like_group,
    reclassify_groups,
    reissue_teacher_passwords,
    split_group_names,
    teachers_without_known_password,
    upsert_group,
)


@pytest.fixture
def faculties(db):
    """
    Факультеты Финуниверситета в базе.

    Определение факультета — это поиск записи по коду, поэтому
    без справочника проверять нечего.
    """
    for item in FA.FACULTIES:
        db.add(M.Faculty(code=item["code"], name=item["name"],
                         short_name=item["short"]))
    db.commit()
    return db


class TestFacultyFromRuz:
    """
    Факультет по номеру из расписания.

    Прежде он угадывался по коду в названии, а список кодов вёлся
    вручную: сорок кодов из без малого девяноста. Половина групп
    оставалась без факультета — при том что расписание присылало
    его номер и мы его даже сохраняли.
    """

    @pytest.mark.parametrize("number,code", [
        ("1", "vsu"), ("2", "eib"), ("3", "ff"), ("4", "meo"),
        ("5", "ui"), ("6", "itabd"), ("7", "naba"), ("8", "snmk"),
    ])
    def test_known_numbers(self, number, code):
        assert FA.faculty_from_ruz(number) == code

    def test_unmapped_number_returns_nothing(self):
        """
        Номер 11 — группы с кодом на «Д». К какому подразделению они
        относятся, расписание не сообщает, и выдумывать нельзя:
        пустой факультет честнее неверного.
        """
        assert FA.faculty_from_ruz("11") is None

    @pytest.mark.parametrize("junk", [None, "", "  ", "чепуха", "0", "99"])
    def test_junk_returns_nothing(self, junk):
        assert FA.faculty_from_ruz(junk) is None

    def test_spaces_tolerated(self):
        assert FA.faculty_from_ruz(" 6 ") == "itabd"


class TestClassification:
    def test_ruz_number_wins_over_prefix(self, faculties, db):
        """
        Источник знает принадлежность точно, а код в названии —
        догадка по неполному списку.
        """
        group, _ = upsert_group(db, {"name": "МПол25-1", "ruz_id": "1",
                                     "description": "8"})
        db.commit()
        faculty = db.query(M.Faculty).filter(M.Faculty.id == group.faculty_id).first()
        assert faculty is not None
        assert faculty.code == "snmk"

    def test_prefix_used_when_ruz_silent(self, faculties, db):
        group, _ = upsert_group(db, {"name": "БАиА25-1", "ruz_id": "2"})
        db.commit()
        faculty = db.query(M.Faculty).filter(M.Faculty.id == group.faculty_id).first()
        assert faculty is not None
        assert faculty.code == "naba"

    def test_unknown_code_leaves_faculty_empty(self, faculties, db):
        """
        Ни номер, ни код ничего не говорят — поле остаётся пустым.
        Выдуманный факультет хуже пустого: его никто не перепроверит.
        """
        group, _ = upsert_group(db, {"name": "ХЩ25-1", "ruz_id": "3",
                                     "description": "11"})
        db.commit()
        assert group.faculty_id is None

    def test_single_letter_prefix_is_greedy(self, faculties, db):
        """
        Известная слабость запасного способа: ключ «Ю» присваивает
        юрфак любому коду на эту букву. Ради этого номер из расписания
        и стоит первым — он не догадка.
        """
        assert FA.guess_faculty("ЮНИКОД25-1") == "ui"
        group, _ = upsert_group(db, {"name": "ЮНИКОД25-1", "ruz_id": "9",
                                     "description": "6"})
        db.commit()
        faculty = db.query(M.Faculty).filter(M.Faculty.id == group.faculty_id).first()
        assert faculty.code == "itabd", "номер из расписания должен побеждать"


class TestReclassify:
    def test_fills_faculty_offline(self, faculties, db):
        """Сеть не нужна: номер уже лежит в базе."""
        for name, desc in (("МПол25-1", "8"), ("ФФ25-1", "3"), ("ГМУ25-1", "1")):
            db.add(M.Group(name=name, ruz_description=desc, is_active=True))
        db.commit()

        stats = reclassify_groups(db)
        assert stats["total"] == 3
        assert stats["filled"] == 3
        assert db.query(M.Group).filter(M.Group.faculty_id.is_(None)).count() == 0

    def test_manual_assignment_not_overwritten(self, faculties, db):
        """Назначенное вручную решение затирать нельзя."""
        other = db.query(M.Faculty).filter(M.Faculty.code == "ui").first()
        db.add(M.Group(name="ФФ25-1", ruz_description="3", is_active=True,
                       faculty_id=other.id))
        db.commit()

        reclassify_groups(db)
        group = db.query(M.Group).filter(M.Group.name == "ФФ25-1").first()
        assert group.faculty_id == other.id

    def test_reports_progress(self, faculties, db):
        for i in range(4):
            db.add(M.Group(name=f"ГМУ25-{i}", ruz_description="1", is_active=True))
        db.commit()
        steps = []
        reclassify_groups(db, on_progress=steps.append)
        assert len(steps) == 4


class TestLooksLikeGroup:
    """
    Отличить группу от дисциплины.

    Ограничения по длине не хватило: расписание обрезает названия,
    и «002637_4 Модуль "Психология бизнеса" - 1» укладывается ровно
    в сорок знаков. Поэтому проверяется строение названия.
    """

    @pytest.mark.parametrize("name", [
        "БАиА25-1", "ПИ23-4в", "PR26-2м", "МПол25-1", "ЭИУВСТР22-1",
        "*ДЮГП20-2в", "!Ф25-2", "Т25-1", "ФР22-10",
    ])
    def test_real_groups_pass(self, name):
        assert looks_like_group(name)

    @pytest.mark.parametrize("name", [
        '002637_4 Модуль "Психология бизнеса" - 1',
        "006073_2 Иностранный язык (КАЯиПК)-10 СОЦ25-6_7",
        '005373_3 Модуль "Маркетинговые коммуникации" - 3',
        "Модуль", "", "   ", "ТД22-1; ТД22-2", "просто текст",
        "1234", "25-1",
    ])
    def test_non_groups_rejected(self, name):
        assert not looks_like_group(name)

    def test_stream_splits_into_valid_groups_only(self):
        label = '002602_4 Модуль "IT Skills" - 1; БАиА25-1'
        assert split_group_names(label) == ["БАиА25-1"]


class TestCleanupSafety:
    """
    Удаление посторонних записей не должно стоить кому-то доступа.
    Ошибка распознавания дороже беспорядка в списке.
    """

    def test_group_with_users_is_not_removable(self, db):
        junk = M.Group(name='002637_4 Модуль "Психология" - 1', is_active=True)
        db.add(junk)
        db.flush()
        db.add(M.User(display_name="Студент", group_id=junk.id, role=10))
        db.commit()

        assert not looks_like_group(junk.name)
        занят = db.query(M.User).filter(M.User.group_id == junk.id).count()
        assert занят, "запись занята — удалять её нельзя"

    def test_free_junk_is_identifiable(self, db):
        db.add(M.Group(name='002637_4 Модуль "Психология" - 2', is_active=True))
        db.commit()
        junk = [g for g in db.query(M.Group).all() if not looks_like_group(g.name)]
        assert len(junk) == 1


class TestTeacherPasswords:
    """
    Пароли преподавателей в той же таблице, что и групповые.

    Разносить их по разным файлам незачем: раздаёт их один человек
    и в один день.
    """

    def _teacher(self, db, name, login, *, temporary=True):
        user = M.User(display_name=name, login=login, role=30,
                      password_hash="hash", ruz_teacher_id=login,
                      password_is_temporary=temporary)
        db.add(user)
        db.commit()
        return user

    def test_only_untouched_passwords_reissued(self, db):
        """Сменивший пароль преподаватель не должен потерять вход."""
        self._teacher(db, "Иванов И.И.", "ivanov.ii", temporary=True)
        self._teacher(db, "Петров П.П.", "petrov.pp", temporary=False)

        found = teachers_without_known_password(db)
        assert [t.login for t in found] == ["ivanov.ii"]

    def test_rows_carry_login_and_password(self, db):
        self._teacher(db, "Иванов И.И.", "ivanov.ii")
        result = reissue_teacher_passwords(
            db, teachers_without_known_password(db))

        assert len(result.teacher_rows) == 1
        row = result.teacher_rows[0]
        assert row["login"] == "ivanov.ii"
        assert row["password"]
        assert row["name"] == "Иванов И.И."

    def test_hash_actually_changes(self, db):
        teacher = self._teacher(db, "Иванов И.И.", "ivanov.ii")
        before = teacher.password_hash
        reissue_teacher_passwords(db, [teacher])
        db.refresh(teacher)
        assert teacher.password_hash != before

    def test_rows_join_the_same_workbook(self, db):
        from app.services.sync_service import SyncResult, build_workbook

        self._teacher(db, "Иванов И.И.", "ivanov.ii")
        result = SyncResult()
        result.group_rows.append({
            "group": "БАиА25-1", "faculty": "ФНАиБА", "course": 1,
            "level": "бак.", "form": "очная",
            "student_password": "aaa", "editor_password": "bbb",
        })
        reissue_teacher_passwords(db, teachers_without_known_password(db),
                                  result=result)

        import io

        from openpyxl import load_workbook

        book = load_workbook(io.BytesIO(build_workbook(result)))
        assert "Группы" in book.sheetnames
        assert "Преподаватели" in book.sheetnames
        assert book["Преподаватели"].max_row >= 3

    def test_anonymized_teacher_skipped(self, db):
        teacher = self._teacher(db, "Удалён", "deleted.dd")
        teacher.is_anonymized = True
        db.commit()
        assert teachers_without_known_password(db) == []

    def test_progress_reported(self, db):
        self._teacher(db, "Иванов И.И.", "ivanov.ii")
        self._teacher(db, "Сидоров С.С.", "sidorov.ss")
        steps = []
        reissue_teacher_passwords(db, teachers_without_known_password(db),
                                  on_progress=steps.append)
        assert len(steps) == 2
