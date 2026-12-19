"""
Тесты границ доступа преподавателя.

До этого проверка прав возвращала для роли TEACHER безусловное True
с пометкой «уточняется в сервисном слое», а в сервисном слое стояла
такая же заглушка. Уточнение не происходило нигде: любой преподаватель
мог добавить или удалить задание в любой группе университета.

Пока учётных записей преподавателей были единицы, это не проявлялось.
Автозаведение из расписания создаёт их сотнями, и каждая раздаётся
по кафедрам — поэтому граница проверяется отдельно и подробно.
"""
from datetime import date, timedelta

import pytest

import app.models as M
from app.bots import service as BS
from app.core.deps import AuthContext
from app.core.security import Role
from app.services import teacher_links as TL


@pytest.fixture
def groups(db):
    made = []
    for name in ("ПИ25-1", "ПИ25-2", "ЮФ25-9"):
        group = M.Group(name=name, subscription_active=True, is_active=True)
        db.add(group)
        made.append(group)
    db.commit()
    return made


@pytest.fixture
def teacher(db, groups):
    """Преподаватель, закреплённый только за первой группой."""
    user = M.User(display_name="Иванов И. И.", role=int(Role.TEACHER),
                  telegram_id=9001, login="ivanov.ii")
    db.add(user)
    db.commit()
    TL.link(db, user_id=user.id, group_id=groups[0].id)
    db.commit()
    return user


class TestManageBoundary:
    def test_can_manage_assigned_group(self, db, teacher, groups):
        assert BS._can_manage(teacher, groups[0], db) is True

    def test_cannot_manage_foreign_group(self, db, teacher, groups):
        """Ровно то, что было открыто: чужая группа."""
        assert BS._can_manage(teacher, groups[1], db) is False
        assert BS._can_manage(teacher, groups[2], db) is False

    def test_without_session_access_denied(self, db, teacher, groups):
        """
        Без сессии проверить закрепление нечем. Отказ безопаснее
        разрешения: иначе забытый аргумент молча вернул бы дыру.
        """
        assert BS._can_manage(teacher, groups[0], None) is False

    def test_homework_for_foreign_group_refused(self, db, teacher, groups):
        result = BS.create_homework(
            db, user=teacher, group_names=[groups[1].name],
            subject_name="Базы данных", title="Лабораторная",
            description="", due_date=date.today() + timedelta(days=5),
        )
        assert not result.ok
        assert db.query(M.Homework).count() == 0

    def test_homework_for_own_group_allowed(self, db, teacher, groups):
        result = BS.create_homework(
            db, user=teacher, group_names=[groups[0].name],
            subject_name="Базы данных", title="Лабораторная",
            description="", due_date=date.today() + timedelta(days=5),
        )
        assert result.ok
        assert db.query(M.Homework).count() == 1

    def test_cannot_delete_foreign_homework(self, db, teacher, groups):
        other = M.User(display_name="Другой", role=int(Role.TEACHER))
        db.add(other)
        db.commit()
        TL.link(db, user_id=other.id, group_id=groups[1].id)
        db.commit()

        created = BS.create_homework(
            db, user=other, group_names=[groups[1].name],
            subject_name="X", title="Чужое", description="",
            due_date=date.today() + timedelta(days=5),
        )
        assert created.ok
        hw_id = db.query(M.Homework).one().id

        result = BS.delete_homework(db, user=teacher, homework_id=hw_id)
        assert not result.ok
        assert db.query(M.Homework).filter(
            M.Homework.is_deleted == False).count() == 1  # noqa: E712


class TestWebContext:
    def test_context_limits_teacher(self, db, teacher, groups):
        ctx = AuthContext(teacher, db=db)
        assert ctx.can_manage_group(groups[0]) is True
        assert ctx.can_manage_group(groups[1]) is False

    def test_view_also_limited(self, db, teacher, groups):
        """Раньше преподаватель мог смотреть материалы любой группы."""
        ctx = AuthContext(teacher, db=db)
        assert ctx.can_view_group(groups[0]) is True
        assert ctx.can_view_group(groups[1]) is False

    def test_groups_loaded_once_per_request(self, db, teacher, groups, monkeypatch):
        """Проверка прав вызывается часто — запрос к базе должен быть один."""
        calls = []
        original = TL.group_ids_for

        def counting(session, user_id):
            calls.append(user_id)
            return original(session, user_id)

        monkeypatch.setattr(TL, "group_ids_for", counting)

        ctx = AuthContext(teacher, db=db)
        for group in groups * 3:
            ctx.can_manage_group(group)

        assert len(calls) == 1

    def test_other_roles_unaffected(self, db, groups):
        admin = M.User(display_name="Админ", role=int(Role.SUPERADMIN))
        student = M.User(display_name="Студент", role=int(Role.STUDENT),
                         group_id=groups[0].id)
        db.add_all([admin, student])
        db.commit()

        assert AuthContext(admin, db=db).can_manage_group(groups[2]) is True
        assert AuthContext(student, db=db).can_view_group(groups[0]) is True
        assert AuthContext(student, db=db).can_view_group(groups[1]) is False


class TestLinks:
    def test_link_is_idempotent(self, db, teacher, groups):
        assert TL.link(db, user_id=teacher.id, group_id=groups[1].id) is True
        assert TL.link(db, user_id=teacher.id, group_id=groups[1].id) is False
        db.commit()
        assert len(TL.group_ids_for(db, teacher.id)) == 2

    def test_manual_beats_schedule(self, db, teacher, groups):
        """
        Ручное закрепление не должно сниматься синхронизацией:
        замены и совместные курсы в расписании не видны.
        """
        TL.link(db, user_id=teacher.id, group_id=groups[1].id,
                source=TL.SOURCE_MANUAL)
        db.commit()

        TL.replace_schedule_links(db, user_id=teacher.id,
                                  group_ids={groups[0].id})
        db.commit()

        assert groups[1].id in TL.group_ids_for(db, teacher.id)

    def test_schedule_links_replaced(self, db, teacher, groups):
        TL.replace_schedule_links(db, user_id=teacher.id,
                                  group_ids={groups[1].id, groups[2].id})
        db.commit()

        ids = TL.group_ids_for(db, teacher.id)
        assert groups[0].id not in ids, "прежняя связь из расписания не снята"
        assert {groups[1].id, groups[2].id} <= ids

    def test_empty_schedule_does_not_strip_rights(self, db, teacher, groups):
        """
        Пустой ответ расписания — это сбой сети, а не увольнение.
        Снимать права из-за недоступности чужого сервиса нельзя.
        """
        added, removed = TL.replace_schedule_links(db, user_id=teacher.id,
                                                   group_ids=set())
        db.commit()

        assert (added, removed) == (0, 0)
        assert groups[0].id in TL.group_ids_for(db, teacher.id)

    def test_unlink(self, db, teacher, groups):
        assert TL.unlink(db, user_id=teacher.id, group_id=groups[0].id) is True
        db.commit()
        assert TL.group_ids_for(db, teacher.id) == set()

    def test_groups_sorted_by_name(self, db, teacher, groups):
        TL.link(db, user_id=teacher.id, group_id=groups[2].id)
        TL.link(db, user_id=teacher.id, group_id=groups[1].id)
        db.commit()

        names = [g.name for g in TL.groups_for(db, teacher)]
        assert names == sorted(names)


class TestNoRegression:
    def test_no_unconditional_true_for_teacher(self):
        """
        Заглушка «return True» для роли TEACHER не должна вернуться —
        именно она и была дырой.
        """
        from pathlib import Path

        root = Path(__file__).resolve().parent.parent
        for name in ("app/core/deps.py", "app/bots/service.py"):
            source = (root / name).read_text(encoding="utf-8")
            marker = "if role == Role.TEACHER:" if "service" in name \
                else "if self.role == Role.TEACHER:"
            start = source.index(marker)
            block = source[start:start + 400]
            assert "return True" not in block.split("\n")[1], \
                f"{name}: преподавателю снова разрешено всё"
