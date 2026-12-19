"""
tests/test_password_safety.py — пароли не должны теряться.

Пароль группы существует в открытом виде ровно один раз: в базе
лежит только хеш. Раньше таблица записывалась в самом конце работы,
уже после перебора преподавателей — а это сотни запросов к расписанию
и несколько минут. Обрыв на этом отрезке означал: группы заведены,
войти в них нельзя, и восстановить нечем.

Здесь проверяется, что пароли попадают на диск сразу, что потерянные
можно найти и перевыпустить, а розданные при этом не трогаются.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta

import pytest

import app.models as M
from app.models import utcnow
from app.services import sync_service


@pytest.fixture
def ruz_groups(monkeypatch):
    """Расписание отвечает тремя группами."""
    async def fetch(terms=None, report=None, on_progress=None):
        return [{"name": f"ТЕСТ25-{i}", "ruz_id": str(100 + i), "description": ""}
                for i in range(1, 4)]

    monkeypatch.setattr(sync_service, "fetch_all_groups", fetch)
    return fetch


class TestEarlyExport:
    def test_passwords_saved_before_teachers(self, db, ruz_groups, monkeypatch):
        """
        Пароли обязаны лечь на диск до фазы преподавателей,
        а не после неё.
        """
        order: list[str] = []

        async def slow_teachers(ruz_group_id):
            order.append("teachers")
            return []

        monkeypatch.setattr(sync_service, "fetch_teachers_of_group", slow_teachers)

        def on_ready(partial):
            order.append("export")
            assert len(partial.group_rows) == 3

        asyncio.run(sync_service.sync_from_ruz(
            db, with_teachers=True, on_groups_ready=on_ready))

        assert order, "выгрузка не вызвана вовсе"
        assert order[0] == "export", \
            "пароли выгружены после опроса преподавателей — при обрыве они пропадут"

    def test_interrupted_teachers_keep_group_passwords(self, db, ruz_groups,
                                                       monkeypatch):
        """Обрыв на преподавателях не должен уносить пароли групп."""
        saved: list[dict] = []

        async def boom(ruz_group_id):
            raise KeyboardInterrupt("пользователь прервал")

        monkeypatch.setattr(sync_service, "fetch_teachers_of_group", boom)

        with pytest.raises(KeyboardInterrupt):
            asyncio.run(sync_service.sync_from_ruz(
                db, with_teachers=True,
                on_groups_ready=lambda r: saved.extend(r.group_rows)))

        assert len(saved) == 3
        assert all(row["editor_password"] for row in saved)

    def test_export_failure_is_reported_not_swallowed(self, db, ruz_groups,
                                                      monkeypatch):
        """
        Если ранняя запись не удалась, работа продолжается, но об этом
        сказано: дальше пароли живут только в памяти.
        """
        async def no_teachers(ruz_group_id):
            return []

        monkeypatch.setattr(sync_service, "fetch_teachers_of_group", no_teachers)

        def failing(partial):
            raise OSError("диск переполнен")

        result = asyncio.run(sync_service.sync_from_ruz(
            db, with_teachers=True, on_groups_ready=failing))

        assert any("выгрузка" in e.lower() for e in result.errors)
        assert result.groups_created == 3      # работа не остановлена

    def test_callback_skipped_when_nothing_new(self, db, monkeypatch):
        """Без новых паролей выгружать нечего — вызова быть не должно."""
        calls = []

        async def fetch(terms=None, report=None, on_progress=None):
            return [{"name": "ТЕСТ25-1", "ruz_id": "1", "description": ""}]

        monkeypatch.setattr(sync_service, "fetch_all_groups", fetch)
        asyncio.run(sync_service.sync_from_ruz(db, with_teachers=False))
        # Второй проход: группа уже есть, пароль не перевыпускается
        asyncio.run(sync_service.sync_from_ruz(
            db, with_teachers=False, on_groups_ready=lambda r: calls.append(r)))
        assert calls == []


class TestLostPasswordRecovery:
    def _group(self, db, name, *, exported: bool):
        group = M.Group(name=name, is_active=True,
                        editor_password_hash="hash", student_password_hash="hash",
                        password_set_at=utcnow())
        if exported:
            group.passwords_exported_at = utcnow() + timedelta(seconds=1)
        db.add(group)
        db.commit()
        return group

    def test_finds_only_unexported(self, db):
        self._group(db, "РАЗДАН25-1", exported=True)
        self._group(db, "ПОТЕРЯН25-1", exported=False)
        lost = sync_service.groups_with_lost_passwords(db)
        assert [g.name for g in lost] == ["ПОТЕРЯН25-1"]

    def test_password_reissued_after_export_counts_as_lost(self, db):
        """
        Пароль перевыпустили, а выгрузить не успели — отметка выгрузки
        осталась от прошлого раза и врёт. Сравнение по времени это ловит.
        """
        group = self._group(db, "ПЕРЕВЫПУЩЕН25-1", exported=True)
        group.password_set_at = utcnow() + timedelta(minutes=5)
        db.commit()
        assert [g.name for g in sync_service.groups_with_lost_passwords(db)] \
            == ["ПЕРЕВЫПУЩЕН25-1"]

    def test_group_without_password_is_not_lost(self, db):
        db.add(M.Group(name="БЕЗПАРОЛЯ25-1", is_active=True))
        db.commit()
        assert sync_service.groups_with_lost_passwords(db) == []

    def test_reissue_produces_rows_and_changes_hash(self, db):
        group = self._group(db, "ПОТЕРЯН25-1", exported=False)
        before = group.editor_password_hash

        result = sync_service.reissue_lost_passwords(
            db, sync_service.groups_with_lost_passwords(db))

        assert len(result.group_rows) == 1
        assert result.group_rows[0]["group"] == "ПОТЕРЯН25-1"
        assert result.group_rows[0]["editor_password"]
        db.refresh(group)
        assert group.editor_password_hash != before

    def test_marking_removes_from_lost_list(self, db):
        self._group(db, "ПОТЕРЯН25-1", exported=False)
        result = sync_service.reissue_lost_passwords(
            db, sync_service.groups_with_lost_passwords(db))
        assert sync_service.mark_passwords_exported(db, result) == 1
        assert sync_service.groups_with_lost_passwords(db) == []

    def test_distributed_group_untouched(self, db):
        """
        Групп, чьи пароли уже раздали, восстановление не касается:
        иначе вход слетел бы у всех разом.
        """
        given = self._group(db, "РАЗДАН25-1", exported=True)
        self._group(db, "ПОТЕРЯН25-1", exported=False)
        before = given.editor_password_hash

        sync_service.reissue_lost_passwords(
            db, sync_service.groups_with_lost_passwords(db))
        db.refresh(given)
        assert given.editor_password_hash == before

    def test_marking_handles_large_batches(self, db):
        """Отметка идёт порциями: у SQLite предел на число параметров."""
        for i in range(1200):
            db.add(M.Group(name=f"МНОГО25-{i}", is_active=True,
                           editor_password_hash="h", password_set_at=utcnow()))
        db.commit()
        result = sync_service.SyncResult()
        result.group_rows = [{"group": f"МНОГО25-{i}"} for i in range(1200)]
        assert sync_service.mark_passwords_exported(db, result) == 1200


class TestProgressReporting:
    """
    Долгая операция обязана подавать признаки жизни.

    Перевыпуск паролей считает по два хеша Argon2 на группу, около
    девяноста миллисекунд каждый: на четырёх сотнях групп это больше
    минуты полного молчания. Человек решает, что программа зависла,
    и жмёт Ctrl+C — теряя ровно те пароли, ради спасения которых
    команду и запустил. Молчание здесь не косметика, а причина потери.
    """

    def test_reissue_reports_every_group(self, db):
        for i in range(5):
            db.add(M.Group(name=f"ТИХО25-{i}", is_active=True,
                           editor_password_hash="h", password_set_at=utcnow()))
        db.commit()

        steps: list[int] = []
        sync_service.reissue_lost_passwords(
            db, sync_service.groups_with_lost_passwords(db),
            on_progress=steps.append)
        assert len(steps) == 5

    def test_reissue_works_without_progress(self, db):
        """Обратный вызов необязателен: сервисный слой не зависит от вывода."""
        db.add(M.Group(name="ТИХО25-1", is_active=True,
                       editor_password_hash="h", password_set_at=utcnow()))
        db.commit()
        result = sync_service.reissue_lost_passwords(
            db, sync_service.groups_with_lost_passwords(db))
        assert len(result.group_rows) == 1

    def test_teacher_phase_reports_progress(self, db, ruz_groups, monkeypatch):
        """
        Опрос преподавателей делает запрос на каждую группу — минуты.
        Об этом тоже нужно сообщать.
        """
        async def no_teachers(ruz_group_id):
            return []

        monkeypatch.setattr(sync_service, "fetch_teachers_of_group", no_teachers)

        seen: list[tuple[int, int]] = []
        asyncio.run(sync_service.sync_from_ruz(
            db, with_teachers=True,
            on_teacher_progress=lambda done, total: seen.append((done, total))))

        assert seen[0] == (0, 3), "начало фазы не объявлено"
        assert seen[-1] == (3, 3), "конец фазы не объявлен"

    def test_no_progress_calls_without_teachers(self, db, ruz_groups):
        seen = []
        asyncio.run(sync_service.sync_from_ruz(
            db, with_teachers=False,
            on_teacher_progress=lambda d, t: seen.append(d)))
        assert seen == []


class TestProgressWidget:
    """Сам показатель хода: он не должен ни падать, ни мешать."""

    def test_counts_up_to_total(self):
        from app.core.console import Progress

        bar = Progress(10, "Проверка", every=1)
        for _ in range(10):
            bar.step()
        assert bar.done == 10
        bar.finish()

    def test_zero_total_does_not_divide_by_zero(self):
        from app.core.console import Progress

        bar = Progress(0, "Пусто")
        bar.step()
        bar.finish()

    def test_survives_broken_stdout(self, monkeypatch):
        """
        Вывод может быть перенаправлен куда угодно. Показ хода —
        удобство, и ронять из-за него работу недопустимо.
        """
        import sys

        from app.core.console import Progress

        class Broken:
            encoding = "ascii"

            def isatty(self):
                return True

            def write(self, *a, **k):
                raise OSError("канал закрыт")

            def flush(self):
                raise OSError("канал закрыт")

        monkeypatch.setattr(sys, "stdout", Broken())
        bar = Progress(5, "Проверка", every=1)
        for _ in range(5):
            bar.step()
        bar.finish()


class TestConcurrentAccess:
    """
    Одновременная работа двух команд.

    SQLite пускает к записи одного. Перевыпуск паролей считает
    четыре сотни хешей Argon2 больше минуты и только потом пишет —
    и падал на коммите с «database is locked», если рядом шла
    синхронизация. Минута работы пропадала, а сообщение не говорило
    ни о причине, ни о том, что делать.
    """

    def test_writable_now_reports_free_database(self, db):
        from app.core.database import writable_now

        can_write, reason = writable_now()
        assert can_write, reason

    def test_lock_message_explains_what_to_do(self):
        from app.core.database import explain_db_error

        text = explain_db_error(Exception(
            "(sqlite3.OperationalError) database is locked"))
        assert "занята другим процессом" in text
        assert "не пострадали" in text
        # Сырой текст ошибки в лицо человеку не выбрасывается
        assert "sqlite3.OperationalError" not in text

    def test_missing_column_message_names_the_fix(self):
        from app.core.database import explain_db_error

        text = explain_db_error(Exception(
            "no such column: groups.passwords_exported_at"))
        assert "manage.py init" in text

    def test_unknown_error_passes_through(self):
        from app.core.database import explain_db_error

        assert "нечто необычное" in explain_db_error(Exception("нечто необычное"))

    def test_teacher_phase_commits_in_batches(self, db, monkeypatch):
        """
        Фаза преподавателей не должна держать запись всю дорогу:
        пока она идёт, соседняя команда не может записать ничего.
        """
        async def fetch(terms=None, report=None, on_progress=None):
            return [{"name": f"ПАЧКА25-{i}", "ruz_id": str(i), "description": ""}
                    for i in range(60)]

        async def no_teachers(ruz_group_id):
            return []

        monkeypatch.setattr(sync_service, "fetch_all_groups", fetch)
        monkeypatch.setattr(sync_service, "fetch_teachers_of_group", no_teachers)

        commits: list[int] = []
        original = db.commit

        def counting_commit():
            commits.append(1)
            return original()

        monkeypatch.setattr(db, "commit", counting_commit)
        asyncio.run(sync_service.sync_from_ruz(db, with_teachers=True))

        # Один коммит за группы, ещё несколько по ходу преподавателей
        assert len(commits) >= 3, \
            "фаза преподавателей держит запись до самого конца"
