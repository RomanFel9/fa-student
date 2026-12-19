"""
tests/test_password_book.py — таблица паролей в обе стороны.

Пароль существует в открытом виде ровно один раз — в момент выпуска.
Поэтому проверяется главное: файл появляется сам, тем же действием,
что и выпуск; а правка в файле возвращается в систему и не ломает
ничего при повторном применении.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from openpyxl import load_workbook

import app.models as M
from app.core.security import hash_password, verify_password
from app.services import password_book as book


@pytest.fixture
def group(db):
    g = M.Group(name="БАиА25-1", is_active=True, subscription_active=True,
                student_password_hash=hash_password("StudPass2026"),
                editor_password_hash=hash_password("EditPass2026"),
                password_set_at=M.utcnow())
    db.add(g); db.commit(); db.refresh(g)
    return g


@pytest.fixture
def teacher(db):
    u = M.User(login="ivanov.ii", display_name="Иванов И.И.",
               role=30, password_hash=hash_password("TeachPass2026"),
               password_is_temporary=True, is_active=True)
    db.add(u); db.commit(); db.refresh(u)
    return u


@pytest.fixture
def folder(tmp_path) -> Path:
    return tmp_path


def write_book(group, folder, *, editor="EditPass2026", teachers=None) -> Path:
    return book.save(book.PasswordBook(
        reason="проверка",
        groups=[book.group_row(group, editor_password=editor)],
        teachers=teachers or [],
    ), directory=folder)


class TestSaving:
    def test_file_appears(self, db, group, folder):
        path = write_book(group, folder)
        assert path is not None and path.exists()
        assert path.suffix == ".xlsx"

    def test_name_says_when_and_why(self, db, group, folder):
        """
        По имени файла должно быть видно, что это за выгрузка:
        в папке их накапливаются десятки.
        """
        path = write_book(group, folder)
        assert "пароли_" in path.name
        assert "проверка" in path.name

    def test_passwords_are_inside(self, db, group, folder):
        path = write_book(group, folder)
        values = {str(c.value) for row in load_workbook(path)["Группы"].iter_rows()
                  for c in row}
        assert "EditPass2026" in values

    def test_empty_book_writes_nothing(self, db, folder):
        """Файл без единого пароля только сбивает с толку."""
        assert book.save(book.PasswordBook(reason="пусто"), directory=folder) is None

    def test_record_marks_exported(self, db, group, folder, monkeypatch):
        """
        Отметка отличает розданный пароль от потерянного. Без неё
        группу с потерянным паролем невозможно найти, а трогать
        розданные нельзя — люди уже вошли.
        """
        monkeypatch.setattr(book, "book_dir", lambda: folder)
        assert group.passwords_exported_at is None

        book.record(db, reason="проверка",
                    groups=[book.group_row(group, editor_password="EditPass2026")])
        db.refresh(group)
        assert group.passwords_exported_at is not None


class TestApplying:
    def _edit(self, path: Path, old: str, new: str) -> None:
        wb = load_workbook(path)
        for sheet in wb.worksheets:
            for row in sheet.iter_rows():
                for cell in row:
                    if cell.value == old:
                        cell.value = new
        wb.save(path)

    def test_edited_password_becomes_current(self, db, group, folder):
        """Главное: поменяли в таблице — поменялось в системе."""
        path = write_book(group, folder)
        self._edit(path, "EditPass2026", "МойНовыйПароль")

        report = book.apply_workbook(db, path)
        db.refresh(group)

        assert report.changed_groups == ["БАиА25-1"]
        assert verify_password("МойНовыйПароль", group.editor_password_hash)
        assert not verify_password("EditPass2026", group.editor_password_hash)

    def test_untouched_password_survives(self, db, group, folder):
        """Правка одного пароля не должна задевать соседний."""
        path = write_book(group, folder)
        self._edit(path, "EditPass2026", "МойНовыйПароль")

        book.apply_workbook(db, path)
        db.refresh(group)
        assert verify_password("StudPass2026", group.student_password_hash)

    def test_second_run_changes_nothing(self, db, group, folder):
        """
        Сверка с отпечатком обязательна: без неё повторный запуск
        переустанавливал бы все пароли подряд, и понять, что именно
        правили, стало бы невозможно.
        """
        path = write_book(group, folder)
        book.apply_workbook(db, path)

        again = book.apply_workbook(db, path)
        assert again.total_changed == 0
        assert again.unchanged == 1

    def test_short_password_refused(self, db, group, folder):
        """Короткое значение — почти всегда описка, а не намерение."""
        path = write_book(group, folder)
        self._edit(path, "EditPass2026", "123")

        report = book.apply_workbook(db, path)
        db.refresh(group)

        assert report.changed_groups == []
        assert report.weak, "короткий пароль принят молча"
        assert verify_password("EditPass2026", group.editor_password_hash)

    def test_unknown_group_is_reported(self, db, group, folder):
        path = write_book(group, folder)
        self._edit(path, "БАиА25-1", "НЕТ25-9")

        report = book.apply_workbook(db, path)
        assert "НЕТ25-9" in report.missing

    def test_empty_cell_is_skipped(self, db, group, folder):
        """
        Пустая ячейка — не приказ стереть пароль. Иначе случайно
        очищенная клетка лишила бы группу доступа.
        """
        path = write_book(group, folder)
        self._edit(path, "EditPass2026", "")

        book.apply_workbook(db, path)
        db.refresh(group)
        assert verify_password("EditPass2026", group.editor_password_hash)

    def test_teacher_password_changes(self, db, teacher, group, folder):
        path = write_book(group, folder,
                          teachers=[book.teacher_row(teacher, "TeachPass2026")])
        self._edit(path, "TeachPass2026", "НовыйПрепод1")

        report = book.apply_workbook(db, path)
        db.refresh(teacher)

        assert "ivanov.ii" in report.changed_teachers
        assert verify_password("НовыйПрепод1", teacher.password_hash)

    def test_manual_password_is_not_temporary(self, db, teacher, group, folder):
        """
        Пароль, вписанный человеком, — уже не выданный системой:
        подсказывать сменить его незачем.
        """
        path = write_book(group, folder,
                          teachers=[book.teacher_row(teacher, "TeachPass2026")])
        self._edit(path, "TeachPass2026", "НовыйПрепод1")

        book.apply_workbook(db, path)
        db.refresh(teacher)
        assert teacher.password_is_temporary is False
