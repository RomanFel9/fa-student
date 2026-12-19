"""Тесты общей логики ботов — без запуска самих ботов."""
from datetime import date, timedelta

import pytest

import app.models as M
from app.bots import service as S
from app.core.security import Role


@pytest.fixture
def tg_student(db, group):
    # Пароль обучающегося отменён: учётная запись заводится сама,
    # группа берётся из выбранного расписания
    user = S.register_open(db, channel="telegram", external_id=1001,
                           display_name="Иван")
    user.group_id = group.id
    db.commit()
    return S.get_user(db, channel="telegram", external_id=1001)


@pytest.fixture
def tg_editor(db, group):
    S.login_by_group_password(db, channel="telegram", external_id=1002,
                              password="EditorPass2026", display_name="Староста")
    return S.get_user(db, channel="telegram", external_id=1002)


@pytest.fixture
def teacher(db):
    u = M.User(display_name="Преподаватель", telegram_id=2001, role=int(Role.TEACHER))
    db.add(u); db.commit(); db.refresh(u)
    return u


@pytest.fixture
def assigned_teacher(db, teacher, two_groups):
    """
    Преподаватель, закреплённый за обеими группами.

    Раньше закрепление было не нужно: проверка прав пропускала
    преподавателя в любую группу. Теперь это надо задать явно —
    и тесты ниже как раз проверяют, что без закрепления доступа нет.
    """
    from app.services import teacher_links as TL
    for group in two_groups:
        TL.link(db, user_id=teacher.id, group_id=group.id)
    db.commit()
    return teacher


@pytest.fixture
def two_groups(db):
    out = []
    for name in ("ПИ25-1", "ПИ25-2"):
        g = M.Group(name=name, subscription_active=True)
        db.add(g); out.append(g)
    db.commit()
    return out


class TestLogin:
    def test_creates_user(self, db, group):
        """Пароль старосты заводит учётную запись с правами старосты."""
        r = S.login_by_group_password(db, channel="telegram", external_id=5001,
                                      password="EditorPass2026", display_name="Пётр")
        assert r.ok and group.name in r.message
        u = S.get_user(db, channel="telegram", external_id=5001)
        assert u.group_id == group.id and u.role == int(Role.EDITOR)

    def test_open_signup_creates_student(self, db, group):
        """Обучающийся заводится без пароля вовсе."""
        user = S.register_open(db, channel="telegram", external_id=5011,
                               display_name="Вова")
        assert user.role == int(Role.STUDENT)
        assert S.get_user(db, channel="telegram", external_id=5011) is not None

    def test_editor_flag(self, db, group):
        S.login_by_group_password(db, channel="telegram", external_id=5002,
                                  password="EditorPass2026")
        u = S.get_user(db, channel="telegram", external_id=5002)
        assert u.role == int(Role.EDITOR)

    def test_wrong_password(self, db, group):
        r = S.login_by_group_password(db, channel="telegram", external_id=5003,
                                      password="неверный")
        assert not r.ok
        assert S.get_user(db, channel="telegram", external_id=5003) is None

    def test_empty_password(self, db, group):
        assert not S.login_by_group_password(db, channel="telegram",
                                             external_id=5004, password="  ").ok

    def test_suspended_group(self, db, group):
        group.subscription_active = False
        db.commit()
        r = S.login_by_group_password(db, channel="telegram", external_id=5005,
                                      password="EditorPass2026")
        assert not r.ok and "приостановлен" in r.message

    def test_repeat_login_does_not_downgrade_role(self, db, group):
        """Администратор, вошедший по паролю группы, сохраняет свои права."""
        u = M.User(display_name="Админ", telegram_id=5006, role=int(Role.SUPERADMIN))
        db.add(u); db.commit()
        S.login_by_group_password(db, channel="telegram", external_id=5006,
                                  password="GroupPass2026")
        db.refresh(u)
        assert u.role == int(Role.SUPERADMIN)

    def test_telegram_and_max_are_separate(self, db, group):
        S.login_by_group_password(db, channel="telegram", external_id=7001,
                                  password="GroupPass2026")
        assert S.get_user(db, channel="max", external_id=7001) is None

    def test_max_channel_works(self, db, group):
        r = S.login_by_group_password(db, channel="max", external_id=7002,
                                      password="EditorPass2026")
        assert r.ok
        assert S.get_user(db, channel="max", external_id=7002) is not None


class TestHomeworkCreation:
    def test_editor_creates_for_own_group(self, db, tg_editor, group):
        r = S.create_homework(db, user=tg_editor, group_names=[group.name],
                              subject_name="Матанализ", title="Задачи 1–10",
                              description="", due_date=date.today() + timedelta(days=5))
        assert r.ok
        assert db.query(M.Homework).count() == 1

    def test_student_cannot_create(self, db, tg_student, group):
        r = S.create_homework(db, user=tg_student, group_names=[group.name],
                              subject_name="X", title="Y", description="",
                              due_date=date.today() + timedelta(days=5))
        assert not r.ok and "прав" in r.message

    def test_editor_cannot_use_other_group(self, db, tg_editor, two_groups):
        r = S.create_homework(db, user=tg_editor, group_names=[two_groups[0].name],
                              subject_name="X", title="Y", description="",
                              due_date=date.today() + timedelta(days=5))
        assert not r.ok
        assert db.query(M.Homework).count() == 0

    def test_teacher_creates_for_several_groups(self, db, assigned_teacher,
                                                two_groups):
        r = S.create_homework(
            db, user=assigned_teacher, group_names=[g.name for g in two_groups],
            subject_name="Программирование", title="Лабораторная 3",
            description="Сдать в срок", due_date=date.today() + timedelta(days=7),
        )
        assert r.ok
        assert len(r.data["created"]) == 2
        assert db.query(M.Homework).count() == 2

    def test_unknown_group_skipped(self, db, assigned_teacher, two_groups):
        r = S.create_homework(
            db, user=assigned_teacher, group_names=[two_groups[0].name, "НЕТ-ТАКОЙ"],
            subject_name="X", title="Y", description="",
            due_date=date.today() + timedelta(days=3),
        )
        assert r.ok
        assert len(r.data["created"]) == 1
        assert "НЕТ-ТАКОЙ" in r.data["skipped"][0]

    def test_past_due_date_rejected(self, db, tg_editor, group):
        r = S.create_homework(db, user=tg_editor, group_names=[group.name],
                              subject_name="X", title="Y", description="",
                              due_date=date.today() - timedelta(days=1))
        assert not r.ok and "прошлом" in r.message

    def test_empty_title_rejected(self, db, tg_editor, group):
        r = S.create_homework(db, user=tg_editor, group_names=[group.name],
                              subject_name="X", title="   ", description="",
                              due_date=date.today() + timedelta(days=3))
        assert not r.ok

    def test_subject_reused_not_duplicated(self, db, tg_editor, group):
        for i in range(3):
            S.create_homework(db, user=tg_editor, group_names=[group.name],
                              subject_name="Матанализ", title=f"Задание {i}",
                              description="", due_date=date.today() + timedelta(days=i + 1))
        assert db.query(M.Subject).filter(M.Subject.name == "Матанализ").count() == 1


class TestHomeworkListing:
    def test_student_sees_own_group(self, db, tg_editor, tg_student, group):
        S.create_homework(db, user=tg_editor, group_names=[group.name],
                          subject_name="X", title="Задание", description="",
                          due_date=date.today() + timedelta(days=3))
        rows = S.list_homeworks(db, user=tg_student)
        assert len(rows) == 1

    def test_teacher_sees_only_own(self, db, assigned_teacher, tg_editor,
                                   two_groups, group):
        teacher = assigned_teacher
        S.create_homework(db, user=teacher, group_names=[two_groups[0].name],
                          subject_name="A", title="От преподавателя", description="",
                          due_date=date.today() + timedelta(days=3))
        S.create_homework(db, user=tg_editor, group_names=[group.name],
                          subject_name="B", title="От старосты", description="",
                          due_date=date.today() + timedelta(days=3))
        rows = S.list_homeworks(db, user=teacher)
        assert len(rows) == 1 and rows[0].title == "От преподавателя"

    def test_only_active_filter(self, db, tg_editor, group):
        db.add(M.Homework(title="Просроченное", due_date=date.today() - timedelta(days=5),
                          group_id=group.id, created_by=tg_editor.id))
        db.commit()
        S.create_homework(db, user=tg_editor, group_names=[group.name],
                          subject_name="X", title="Актуальное", description="",
                          due_date=date.today() + timedelta(days=3))

        assert len(S.list_homeworks(db, user=tg_editor, only_active=True)) == 1
        assert len(S.list_homeworks(db, user=tg_editor, only_active=False)) == 2

    def test_user_without_group_gets_nothing(self, db):
        u = M.User(display_name="Ничей", telegram_id=9001, role=int(Role.STUDENT))
        db.add(u); db.commit()
        assert S.list_homeworks(db, user=u) == []


class TestCompletionAndDeletion:
    def test_toggle_completion(self, db, tg_editor, tg_student, group):
        S.create_homework(db, user=tg_editor, group_names=[group.name],
                          subject_name="X", title="Задание", description="",
                          due_date=date.today() + timedelta(days=3))
        hw = db.query(M.Homework).first()

        assert S.toggle_completion(db, user=tg_student, homework_id=hw.id).data["completed"]
        assert not S.toggle_completion(db, user=tg_student, homework_id=hw.id).data["completed"]

    def test_delete_is_soft(self, db, tg_editor, group):
        S.create_homework(db, user=tg_editor, group_names=[group.name],
                          subject_name="X", title="Задание", description="",
                          due_date=date.today() + timedelta(days=3))
        hw = db.query(M.Homework).first()
        assert S.delete_homework(db, user=tg_editor, homework_id=hw.id).ok
        db.refresh(hw)
        assert hw.is_deleted is True

    def test_student_cannot_delete(self, db, tg_editor, tg_student, group):
        S.create_homework(db, user=tg_editor, group_names=[group.name],
                          subject_name="X", title="Задание", description="",
                          due_date=date.today() + timedelta(days=3))
        hw = db.query(M.Homework).first()
        assert not S.delete_homework(db, user=tg_student, homework_id=hw.id).ok


class TestProfileAndErasure:
    def test_profile(self, db, tg_student, group):
        p = S.user_profile(db, user=tg_student)
        assert p["group_name"] == group.name
        assert p["role_title"] == "Обучающийся"
        assert p["level_name"] == "Бакалавриат"

    def test_erasure(self, db, tg_student):
        assert S.erase_user_data(db, user=tg_student).ok
        assert S.get_user(db, channel="telegram", external_id=1001) is None

    def test_admin_cannot_be_erased(self, db):
        u = M.User(display_name="Админ", telegram_id=9999, role=int(Role.SUPERADMIN))
        db.add(u); db.commit()
        assert not S.erase_user_data(db, user=u).ok


class TestGroupHelpers:
    def test_search(self, db, two_groups):
        assert len(S.search_groups(db, query="ПИ25")) == 2
        assert S.search_groups(db, query="П") == []

    def test_teacher_groups_come_from_assignment(self, db, teacher, two_groups):
        """
        Прежде список брался из уже выданных заданий — замкнутый круг:
        у нового преподавателя он пуст, а выдать задание некуда.
        """
        from app.services import teacher_links as TL

        assert S.teacher_groups(db, user=teacher) == []

        TL.link(db, user_id=teacher.id, group_id=two_groups[0].id)
        db.commit()

        groups = S.teacher_groups(db, user=teacher)
        assert len(groups) == 1 and groups[0].name == two_groups[0].name

    def test_set_group_password(self, db, two_groups):
        admin = M.User(display_name="Админ", telegram_id=8001, role=int(Role.SUPERADMIN))
        db.add(admin); db.commit()

        r = S.set_group_password(db, user=admin, group_name=two_groups[0].name)
        assert r.ok and len(r.data["password"]) == 12

        # Новым паролем можно войти
        login = S.login_by_group_password(db, channel="telegram", external_id=8100,
                                          password=r.data["password"])
        assert login.ok

    def test_editor_cannot_set_password(self, db, tg_editor, two_groups):
        assert not S.set_group_password(db, user=tg_editor,
                                        group_name=two_groups[0].name).ok

    def test_typo_does_not_create_phantom_group(self, db):
        """
        Раньше опечатка в названии группы молча заводила новую запись,
        которой нет на ruz.fa.ru, — без единого предупреждения. Теперь
        без --create команда отказывает, а не создаёт группу тихо.
        """
        admin = M.User(display_name="Админ", telegram_id=8002, role=int(Role.SUPERADMIN))
        db.add(admin); db.commit()

        r = S.set_group_password(db, user=admin, group_name="ОпечаткаНесуществует25-9")
        assert not r.ok
        assert db.query(M.Group).filter(
            M.Group.name == "ОпечаткаНесуществует25-9").first() is None

    def test_create_flag_allows_new_group(self, db):
        """Явное согласие по-прежнему заводит новую группу — так и было в CLI."""
        admin = M.User(display_name="Админ", telegram_id=8003, role=int(Role.SUPERADMIN))
        db.add(admin); db.commit()

        r = S.set_group_password(db, user=admin, group_name="НоваяГруппа25-9",
                                 create=True)
        assert r.ok
        assert db.query(M.Group).filter(M.Group.name == "НоваяГруппа25-9").first()


class TestTeacherPasswordHelper:
    """
    set_teacher_password — перевыпуск пароля одному преподавателю,
    аналог set_group_password для того же сценария («выдать пароль
    прямо в боте», кнопка «Пароль преподавателя»).
    """

    def _admin(self, db, telegram_id=8010):
        admin = M.User(display_name="Админ", telegram_id=telegram_id,
                       role=int(Role.SUPERADMIN))
        db.add(admin); db.commit()
        return admin

    def test_reissues_existing_by_login(self, db):
        from app.services.sync_service import upsert_teacher

        admin = self._admin(db)
        upsert_teacher(db, {"name": "Кузнецова Анна Ивановна"})
        db.commit()
        teacher = db.query(M.User).filter(
            M.User.display_name == "Кузнецова Анна Ивановна").first()
        old_hash = teacher.password_hash

        r = S.set_teacher_password(db, user=admin, name_or_login=teacher.login)
        db.refresh(teacher)

        assert r.ok and len(r.data["password"]) == 12
        assert teacher.password_hash != old_hash

    def test_reissues_existing_by_full_name(self, db):
        from app.services.sync_service import upsert_teacher

        admin = self._admin(db)
        upsert_teacher(db, {"name": "Орлов Пётр Сергеевич"})
        db.commit()

        r = S.set_teacher_password(db, user=admin, name_or_login="Орлов Пётр Сергеевич")
        assert r.ok
        assert db.query(M.User).filter(
            M.User.display_name == "Орлов Пётр Сергеевич").count() == 1

    def test_editor_cannot_reissue(self, db, tg_editor):
        r = S.set_teacher_password(db, user=tg_editor, name_or_login="кто-то")
        assert not r.ok

    def test_unknown_without_create_is_refused(self, db):
        admin = self._admin(db)
        r = S.set_teacher_password(db, user=admin, name_or_login="Нет Такого Человека")
        assert not r.ok
        assert db.query(M.User).filter(
            M.User.display_name == "Нет Такого Человека").first() is None

    def test_create_flag_allows_new_teacher(self, db):
        admin = self._admin(db)
        r = S.set_teacher_password(db, user=admin, name_or_login="Волкова Дарья Олеговна",
                                   create=True)
        assert r.ok
        assert db.query(M.User).filter(
            M.User.display_name == "Волкова Дарья Олеговна").first()

    def test_issued_password_lands_in_a_table(self, db, tmp_path, monkeypatch):
        from app.services import password_book as book

        monkeypatch.setattr(book, "book_dir", lambda: tmp_path)
        admin = self._admin(db)
        S.set_teacher_password(db, user=admin, name_or_login="Титова Ирина Андреевна",
                               create=True)
        assert list(tmp_path.glob("*.xlsx")), "таблица с паролем не записана"


class TestMassPasswordExport:
    """
    export_group_passwords / export_teacher_passwords — «дайте свежие
    пароли на всех» вместо одной группы/преподавателя за раз. Пароль
    нельзя посмотреть — только перевыпустить, поэтому вызов реально
    меняет хэши; область действия та же иерархия прав, что и везде
    (своя кафедра/факультет, суперадминистратору — всё).
    """

    def _admin(self, db, role=Role.SUPERADMIN, telegram_id=8020, **kw):
        admin = M.User(display_name="Админ", telegram_id=telegram_id,
                       role=int(role), **kw)
        db.add(admin); db.commit()
        return admin

    def test_editor_cannot_preview_or_export(self, db, tg_editor, two_groups):
        assert not S.preview_group_passwords_export(db, user=tg_editor).ok
        assert not S.export_group_passwords(db, user=tg_editor).ok
        assert not S.preview_teacher_passwords_export(db, user=tg_editor).ok
        assert not S.export_teacher_passwords(db, user=tg_editor).ok

    def test_superadmin_exports_all_groups(self, db, two_groups):
        admin = self._admin(db)
        preview = S.preview_group_passwords_export(db, user=admin)
        assert preview.ok and preview.data["count"] == 2

        old_hashes = {g.id: g.editor_password_hash for g in two_groups}
        result = S.export_group_passwords(db, user=admin)
        assert result.ok and result.data["count"] == 2
        assert result.data["workbook"] is not None
        for g in two_groups:
            db.refresh(g)
            assert g.editor_password_hash != old_hashes[g.id]

    def test_faculty_admin_sees_only_own_faculty(self, db):
        faculty = M.Faculty(name="Институт А", short_name="ИА")
        other_faculty = M.Faculty(name="Институт Б", short_name="ИБ")
        db.add_all([faculty, other_faculty]); db.commit()

        own = M.Group(name="ИА25-1", subscription_active=True, faculty_id=faculty.id)
        foreign = M.Group(name="ИБ25-1", subscription_active=True,
                          faculty_id=other_faculty.id)
        db.add_all([own, foreign]); db.commit()

        admin = self._admin(db, role=Role.FACULTY_ADMIN, telegram_id=8021,
                            faculty_id=faculty.id)
        preview = S.preview_group_passwords_export(db, user=admin)
        assert preview.ok and preview.data["count"] == 1

        result = S.export_group_passwords(db, user=admin)
        assert result.ok and [r["group"] for r in result.data["rows"]] == ["ИА25-1"]

    def test_dept_admin_without_department_sees_nothing(self, db, two_groups):
        """
        Роль DEPT_ADMIN без назначенной кафедры — не «вся база», а
        ничего: тот же принцип, что и в can_manage_group, где отсутствие
        department_id/faculty_id не расширяет доступ, а обнуляет его.
        """
        admin = self._admin(db, role=Role.DEPT_ADMIN, telegram_id=8022)
        assert not S.preview_group_passwords_export(db, user=admin).ok
        assert not S.export_group_passwords(db, user=admin).ok

    def test_teacher_who_changed_password_is_skipped(self, db):
        from app.services.sync_service import upsert_teacher

        admin = self._admin(db, telegram_id=8023)
        upsert_teacher(db, {"name": "Смирнова Ольга Викторовна"})
        db.commit()
        t = db.query(M.User).filter(
            M.User.display_name == "Смирнова Ольга Викторовна").first()
        t.password_is_temporary = False
        db.commit()

        assert not S.preview_teacher_passwords_export(db, user=admin).ok
        result = S.export_teacher_passwords(db, user=admin)
        assert not result.ok

    def test_teacher_with_temporary_password_is_reissued(self, db):
        from app.services.sync_service import upsert_teacher

        admin = self._admin(db, telegram_id=8024)
        upsert_teacher(db, {"name": "Беляев Игорь Фёдорович"})
        db.commit()
        t = db.query(M.User).filter(
            M.User.display_name == "Беляев Игорь Фёдорович").first()
        old_hash = t.password_hash

        preview = S.preview_teacher_passwords_export(db, user=admin)
        assert preview.ok and preview.data["count"] == 1

        result = S.export_teacher_passwords(db, user=admin)
        db.refresh(t)
        assert result.ok and result.data["count"] == 1
        assert t.password_hash != old_hash

    def test_export_saves_to_password_book(self, db, tmp_path, monkeypatch, two_groups):
        from app.services import password_book as book

        monkeypatch.setattr(book, "book_dir", lambda: tmp_path)
        admin = self._admin(db, telegram_id=8025)
        result = S.export_group_passwords(db, user=admin)
        assert result.ok
        assert list(tmp_path.glob("*.xlsx")), "таблица с паролями не записана"


class TestScheduleTarget:
    """
    schedule_service.target_for_user — общая для обоих ботов логика
    «чьё расписание показывать». Преподавателю — своё, по
    ruz_teacher_id, без необходимости искать себя вручную.
    """

    def test_teacher_gets_own_schedule_by_default(self, db):
        from app.bots.schedule_service import Target, target_for_user

        t = M.User(display_name="Кузнецов А.Б.", role=int(Role.TEACHER),
                   ruz_teacher_id="555", telegram_id=8501)
        db.add(t); db.commit()

        result = target_for_user(t, db)
        assert isinstance(result, Target)
        assert result.kind == "teacher"
        assert result.ruz_id == "555"

    def test_student_without_group_gets_problem(self, db):
        from app.bots.schedule_service import Problem, target_for_user

        student = M.User(display_name="Студент", role=int(Role.STUDENT),
                         telegram_id=8502)
        db.add(student); db.commit()

        result = target_for_user(student, db)
        assert isinstance(result, Problem)

    def test_manually_created_teacher_without_ruz_id_gets_problem(self, db):
        """
        Преподаватель, заведённый вручную через /import_teachers или
        /set_teacher_password --create, ещё не привязан к ruz.fa.ru —
        своего расписания пока нет, и это ожидаемое состояние, а не
        сбой: связь появится сама при ближайшей автосинхронизации,
        если он встретится в чьём-то расписании (см. upsert_teacher).
        """
        from app.bots.schedule_service import Problem, target_for_user
        from app.services.sync_service import upsert_teacher

        t, _ = upsert_teacher(db, {"name": "Новый Преподаватель Иванович"})
        db.commit()

        result = target_for_user(t, db)
        assert isinstance(result, Problem)

    def test_watch_choice_overrides_ruz_teacher_id(self, db):
        """
        Преподаватель мог осознанно выбрать другое расписание —
        например, поток военной подготовки; свой выбор важнее
        значения по умолчанию.
        """
        from app.bots.schedule_service import Target, target_for_user
        from app.services import watch_service as WS

        t = M.User(display_name="Орлова В.С.", role=int(Role.TEACHER),
                   ruz_teacher_id="555", telegram_id=8503)
        db.add(t); db.commit()
        WS.add_watch(db, t, kind="group", ruz_id="999", title="Другое расписание")

        result = target_for_user(t, db)
        assert isinstance(result, Target)
        assert result.kind == "group" and result.ruz_id == "999"


def test_homework_formatting(db, tg_editor, group):
    S.create_homework(db, user=tg_editor, group_names=[group.name],
                      subject_name="Матанализ", title="Задачи",
                      description="", due_date=date.today() + timedelta(days=3))
    hw = db.query(M.Homework).options().first()
    line = S.format_homework_line(hw, 1)
    assert "Задачи" in line and "Матанализ" in line and "через 3 дн." in line
