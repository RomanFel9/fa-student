"""
Тесты обработчиков Telegram-бота.

Объекты aiogram подменяются лёгкими заглушками, поэтому обработчики
выполняются по-настоящему, но без обращения к Telegram.
"""
import asyncio
from datetime import date, timedelta
from types import SimpleNamespace

import pytest

import app.models as M
from app.bots import service as S
from app.bots import telegram_bot as TB
from app.core.security import Role


def run(coro):
    return asyncio.run(coro)


class FakeMessage:
    """Заглушка aiogram.types.Message."""

    def __init__(self, user_id: int, text: str = "", name: str = "Тест"):
        self.text = text
        self.from_user = SimpleNamespace(
            id=user_id, full_name=name, username=f"user{user_id}"
        )
        self.answers: list[dict] = []
        self.deleted = False

    async def answer(self, text, reply_markup=None, **kwargs):
        self.answers.append({"text": text, "markup": reply_markup})
        return self

    async def answer_document(self, document, **kwargs):
        self.answers.append({"document": document})
        return self

    async def delete(self):
        self.deleted = True


class FakeCallback:
    """Заглушка aiogram.types.CallbackQuery."""

    def __init__(self, user_id: int, data: str = "", name: str = "Тест"):
        self.data = data
        self.from_user = SimpleNamespace(id=user_id, full_name=name,
                                         username=f"user{user_id}")
        self.message = FakeMessage(user_id, name=name)
        self.alerts: list[str] = []

    async def answer(self, text: str = "", show_alert: bool = False, **kwargs):
        self.alerts.append(text)


class FakeState:
    """Заглушка FSMContext."""

    def __init__(self):
        self._state = None
        self._data: dict = {}

    async def set_state(self, state):
        self._state = state

    async def get_state(self):
        return self._state

    async def update_data(self, **kwargs):
        self._data.update(kwargs)

    async def get_data(self):
        return dict(self._data)

    async def clear(self):
        self._state = None
        self._data = {}


@pytest.fixture
def state():
    return FakeState()


@pytest.fixture
def student(db, group):
    # Обучающийся заводится без пароля: пароль группы отменён,
    # осталась только личность, подтверждённая мессенджером
    user = S.register_open(db, channel="telegram", external_id=801,
                           display_name="Студент")
    user.group_id = group.id
    db.commit()
    return 801


@pytest.fixture
def editor(db, group):
    S.login_by_group_password(db, channel="telegram", external_id=802,
                              password="EditorPass2026", display_name="Староста")
    return 802


@pytest.fixture
def admin_id(db):
    db.add(M.User(display_name="Админ", telegram_id=803, role=int(Role.SUPERADMIN)))
    db.commit()
    return 803


def body(msg: FakeMessage) -> str:
    return "\n".join(a.get("text", "") for a in msg.answers)


class TestStart:
    def test_new_user_gets_welcome(self, db, state):
        """
        Пароль на входе больше не спрашивают: учётная запись
        заводится сразу, а группу человек выбирает в расписании.
        """
        msg = FakeMessage(700, "/start")
        run(TB.cmd_start(msg, state))
        assert "ФА СТУДЕНТ" in body(msg)
        assert state._state is None
        assert S.get_user(db, channel="telegram", external_id=700) is not None

    def test_new_user_is_asked_for_group(self, db, state):
        msg = FakeMessage(701, "/start")
        run(TB.cmd_start(msg, state))
        assert "группу" in body(msg)

    def test_editor_command_asks_password(self, db, state):
        """Пароль остался там, где он даёт права, — у старосты."""
        msg = FakeMessage(702, "/editor")
        run(TB.cmd_editor(msg, state))
        assert state._state == TB.Flow.password
        assert "пароль" in body(msg).lower()

    def test_known_user_gets_menu(self, db, state, student):
        msg = FakeMessage(student, "/start")
        run(TB.cmd_start(msg, state))
        assert "С возвращением" in body(msg)
        assert msg.answers[-1]["markup"] is not None

    def test_password_message_is_deleted(self, db, state, group):
        """Пароль не должен оставаться в истории чата."""
        msg = FakeMessage(710, "GroupPass2026")
        run(TB.process_password(msg, state))
        assert msg.deleted is True

    def test_correct_password_logs_in(self, db, state, group):
        # Пароль остался один — старосты
        msg = FakeMessage(711, "EditorPass2026")
        run(TB.process_password(msg, state))
        assert S.get_user(db, channel="telegram", external_id=711) is not None
        assert state._state is None

    def test_wrong_password_keeps_state(self, db, state, group):
        msg = FakeMessage(712, "неверный")
        state._state = TB.Flow.password
        run(TB.process_password(msg, state))
        assert S.get_user(db, channel="telegram", external_id=712) is None
        assert state._state == TB.Flow.password


class TestPersonalLogin:
    """
    /login — вход личным логином и паролем сотрудника (заведён через
    manage.py create-admin), в отличие от /editor, где пароль общий
    для всех старост группы.
    """

    def _staff(self, db, role=Role.DEPT_ADMIN):
        from app.core.security import hash_password
        u = M.User(login="zavkaf", password_hash=hash_password("StaffPass2026!"),
                  display_name="Завкафедрой", role=int(role))
        db.add(u); db.commit()
        return u

    def test_command_asks_for_credentials(self, db, state):
        msg = FakeMessage(720, "/login")
        run(TB.cmd_login(msg, state))
        assert state._state == TB.Flow.login
        assert "логин" in body(msg).lower()

    def test_correct_credentials_link_account_and_grant_role(self, db, state):
        self._staff(db)
        msg = FakeMessage(721, "zavkaf StaffPass2026!")
        run(TB.process_login(msg, state))

        user = S.get_user(db, channel="telegram", external_id=721)
        assert user is not None
        assert Role(user.role) == Role.DEPT_ADMIN
        assert state._state is None

    def test_message_is_deleted(self, db, state):
        self._staff(db)
        msg = FakeMessage(722, "zavkaf StaffPass2026!")
        run(TB.process_login(msg, state))
        assert msg.deleted is True

    def test_wrong_password_keeps_state(self, db, state):
        self._staff(db)
        state._state = TB.Flow.login
        msg = FakeMessage(723, "zavkaf неверный")
        run(TB.process_login(msg, state))
        assert S.get_user(db, channel="telegram", external_id=723) is None
        assert state._state == TB.Flow.login

    def test_unknown_login_fails(self, db, state):
        msg = FakeMessage(724, "нет-такого пароль")
        run(TB.process_login(msg, state))
        assert S.get_user(db, channel="telegram", external_id=724) is None

    def test_placeholder_start_account_is_reused_not_blocking(self, db, state):
        """
        До /login тот же чат мог уже завести анонимный аккаунт
        обучающегося при /start — это не должно мешать входу личным
        логином тому, для кого чат и существует.
        """
        S.register_open(db, channel="telegram", external_id=725,
                        display_name="Пока безымянный")
        self._staff(db)

        msg = FakeMessage(725, "zavkaf StaffPass2026!")
        run(TB.process_login(msg, state))

        user = S.get_user(db, channel="telegram", external_id=725)
        assert Role(user.role) == Role.DEPT_ADMIN

    def test_occupied_by_real_account_is_refused(self, db, state, student):
        """
        А вот чат, уже принадлежащий чужой настоящей учётной записи
        (например, старосте), личным логином не перехватить.
        """
        self._staff(db)
        msg = FakeMessage(student, "zavkaf StaffPass2026!")
        run(TB.process_login(msg, state))
        assert "привязан" in body(msg).lower()
        user = S.get_user(db, channel="telegram", external_id=student)
        assert Role(user.role) != Role.DEPT_ADMIN


class TestHomeworkScreens:
    def _add_homework(self, db, editor_id, group, title="Задание"):
        u = S.get_user(db, channel="telegram", external_id=editor_id)
        S.create_homework(db, user=u, group_names=[group.name],
                          subject_name="Матанализ", title=title,
                          description="Описание",
                          due_date=date.today() + timedelta(days=5))
        return db.query(M.Homework).order_by(M.Homework.id.desc()).first()

    def test_empty_list(self, db, student):
        cb = FakeCallback(student, "hw:active")
        run(TB.show_homeworks(cb))
        assert "нет заданий" in body(cb.message).lower()

    def test_list_with_items(self, db, student, editor, group):
        self._add_homework(db, editor, group, "Задачи 3.4")
        cb = FakeCallback(student, "hw:active")
        run(TB.show_homeworks(cb))
        text = body(cb.message)
        assert "Задачи 3.4" in text and "Матанализ" in text

    def test_detail(self, db, student, editor, group):
        hw = self._add_homework(db, editor, group, "Реферат")
        cb = FakeCallback(student, f"hwv:{hw.id}")
        run(TB.view_homework(cb))
        assert "Реферат" in body(cb.message)

    def test_detail_missing_shows_alert(self, db, student):
        cb = FakeCallback(student, "hwv:999999")
        run(TB.view_homework(cb))
        assert any("не найдено" in a for a in cb.alerts)

    def test_mark_done(self, db, student, editor, group):
        hw = self._add_homework(db, editor, group)
        cb = FakeCallback(student, f"hwdone:{hw.id}")
        run(TB.mark_done(cb))
        assert db.query(M.HomeworkCompletion).count() == 1

    def test_delete_by_editor(self, db, editor, group):
        hw = self._add_homework(db, editor, group)
        cb = FakeCallback(editor, f"hwdel:{hw.id}")
        run(TB.delete_hw(cb))
        db.refresh(hw)
        assert hw.is_deleted is True

    def test_delete_denied_for_student(self, db, student, editor, group):
        hw = self._add_homework(db, editor, group)
        cb = FakeCallback(student, f"hwdel:{hw.id}")
        run(TB.delete_hw(cb))
        db.refresh(hw)
        assert hw.is_deleted is False

    def test_files_button_without_files(self, db, student, editor, group):
        hw = self._add_homework(db, editor, group)
        cb = FakeCallback(student, f"hwfiles:{hw.id}")
        run(TB.send_files(cb))
        assert any("Файлов нет" in a for a in cb.alerts)

    def test_missing_file_reported_not_crash(self, db, student, editor, group):
        """Запись о файле есть, а самого файла на диске нет."""
        hw = self._add_homework(db, editor, group)
        db.add(M.Attachment(parent_type="homework", parent_id=hw.id,
                            file_path="/nonexistent/файл.pdf",
                            original_name="файл.pdf"))
        db.commit()
        cb = FakeCallback(student, f"hwfiles:{hw.id}")
        run(TB.send_files(cb))
        assert "недоступен" in body(cb.message)


class TestCreationFlow:
    def test_student_denied(self, db, state, student):
        cb = FakeCallback(student, "hw:new")
        run(TB.new_homework(cb, state))
        assert any("прав" in a for a in cb.alerts)
        assert state._state is None

    def test_editor_starts_flow(self, db, state, editor, group):
        cb = FakeCallback(editor, "hw:new")
        run(TB.new_homework(cb, state))
        assert state._state == TB.Flow.hw_groups
        assert "Шаг 1 из 5" in body(cb.message)

    def test_full_flow_creates_homework(self, db, state, editor, group):
        state._state = TB.Flow.hw_groups

        run(TB.input_groups(FakeMessage(editor, group.name), state))
        assert state._state == TB.Flow.hw_subject

        run(TB.input_subject(FakeMessage(editor, "Экономика"), state))
        run(TB.input_title(FakeMessage(editor, "Эссе"), state))
        run(TB.input_description(FakeMessage(editor, "Три страницы"), state))
        run(TB.input_due_date(FakeMessage(editor, "25.12.2026"), state))

        hw = db.query(M.Homework).first()
        assert hw is not None
        assert hw.title == "Эссе" and hw.due_date == date(2026, 12, 25)
        assert state._state is None

    def test_bad_date_keeps_state(self, db, state, editor, group):
        state._state = TB.Flow.hw_due_date
        state._data = {"groups": [group.name], "subject": "X",
                       "title": "Y", "description": ""}
        msg = FakeMessage(editor, "послезавтра")
        run(TB.input_due_date(msg, state))
        assert state._state == TB.Flow.hw_due_date
        assert db.query(M.Homework).count() == 0

    def test_quick_date_button(self, db, state, editor, group):
        state._state = TB.Flow.hw_due_date
        state._data = {"groups": [group.name], "subject": "X",
                       "title": "Y", "description": ""}
        target = (date.today() + timedelta(days=7)).isoformat()
        run(TB.quick_date(FakeCallback(editor, f"hwd:{target}"), state))
        hw = db.query(M.Homework).first()
        assert hw.due_date == date.today() + timedelta(days=7)

    def test_unknown_groups_reported(self, db, state, editor, group):
        state._state = TB.Flow.hw_groups
        msg = FakeMessage(editor, f"{group.name}, НЕСУЩЕСТВУЮЩАЯ")
        run(TB.input_groups(msg, state))
        assert "Не найдены" in body(msg)
        assert state._data["groups"] == [group.name]

    def test_empty_title_rejected(self, db, state, editor):
        state._state = TB.Flow.hw_title
        msg = FakeMessage(editor, "   ")
        run(TB.input_title(msg, state))
        assert state._state == TB.Flow.hw_title


class TestInfoCommands:
    def test_profile(self, db, student):
        msg = FakeMessage(student, "/whoami")
        run(TB.show_profile(msg))
        assert "ПРОФИЛЬ" in body(msg)

    def test_profile_without_login(self, db):
        msg = FakeMessage(6000, "/whoami")
        run(TB.show_profile(msg))
        assert "/start" in body(msg)

    def test_help(self, db):
        msg = FakeMessage(1, "/help")
        run(TB.show_help(msg))
        assert "/delete_my_data" in body(msg)

    def test_structure(self, db):
        msg = FakeMessage(1, "/structure")
        run(TB.cmd_structure(msg))
        assert "1919" in body(msg)

    def test_faculty(self, db):
        msg = FakeMessage(1, "/faculty ff")
        run(TB.cmd_faculty(msg))
        assert "Финансовый факультет" in body(msg)

    def test_faculty_unknown(self, db):
        msg = FakeMessage(1, "/faculty неизвестный")
        run(TB.cmd_faculty(msg))
        assert "не найден" in body(msg)

    def test_materials_empty(self, db, student):
        cb = FakeCallback(student, "materials")
        run(TB.show_materials(cb))
        assert "не добавлены" in body(cb.message)

    def test_cancel_clears_state(self, db, state, student):
        state._state = TB.Flow.hw_title
        msg = FakeMessage(student, "/cancel")
        run(TB.cmd_cancel(msg, state))
        assert state._state is None
        assert "отменено" in body(msg)

    def test_cancel_without_action(self, db, state, student):
        msg = FakeMessage(student, "/cancel")
        run(TB.cmd_cancel(msg, state))
        assert "Нечего отменять" in body(msg)


class TestAdminCommands:
    def test_panel_denied(self, db, student):
        cb = FakeCallback(student, "admin")
        run(TB.admin_panel(cb))
        assert any("прав" in a for a in cb.alerts)

    def test_panel_for_admin(self, db, admin_id, group):
        cb = FakeCallback(admin_id, "admin")
        run(TB.admin_panel(cb))
        assert "УПРАВЛЕНИЕ" in body(cb.message)

    def test_set_password(self, db, admin_id, group):
        msg = FakeMessage(admin_id, f"/set_password {group.name}")
        run(TB.cmd_set_password(msg))
        assert "установлен" in body(msg)

    def test_set_password_denied(self, db, student, group):
        msg = FakeMessage(student, f"/set_password {group.name}")
        run(TB.cmd_set_password(msg))
        assert "❌" in body(msg)


class TestMainMenuByRole:
    """
    Сотруднику (DEPT_ADMIN и выше), вошедшему через /login, кнопки
    студенческого меню (расписание, материалы, задания) не нужны —
    у него нет ни группы, ни курса. Раньше они показывались всем
    ролям без разбора.
    """

    def _button_texts(self, markup):
        return [b.text for row in markup.inline_keyboard for b in row]

    def test_admin_menu_has_no_student_items(self, db):
        texts_ = self._button_texts(TB.main_menu(Role.DEPT_ADMIN))
        assert "📅 Расписание" not in texts_
        assert "📚 Актуальные задания" not in texts_
        assert "➕ Добавить задание" not in texts_
        assert "⚙️ Управление" in texts_

    def test_superadmin_menu_has_no_student_items(self, db):
        texts_ = self._button_texts(TB.main_menu(Role.SUPERADMIN))
        assert "📅 Расписание" not in texts_

    def test_student_menu_unaffected(self, db):
        texts_ = self._button_texts(TB.main_menu(Role.STUDENT))
        assert "📅 Расписание" in texts_
        assert "⚙️ Управление" not in texts_

    def test_editor_menu_unaffected(self, db):
        texts_ = self._button_texts(TB.main_menu(Role.EDITOR))
        assert "➕ Добавить задание" in texts_
        assert "⚙️ Управление" not in texts_


class TestAdminPanelButtons:
    def test_group_password_button_starts_flow(self, db, admin_id):
        cb = FakeCallback(admin_id, "admin:group_password")
        state = FakeState()
        run(TB.btn_group_password(cb, state))
        assert state._state == TB.Flow.group_password

    def test_group_password_flow_completes(self, db, admin_id, group):
        state = FakeState()
        run(state.set_state(TB.Flow.group_password))
        msg = FakeMessage(admin_id, group.name)
        run(TB.process_group_password(msg, state))
        assert "установлен" in body(msg)
        assert state._state is None

    def test_teacher_password_button_starts_flow(self, db, admin_id):
        cb = FakeCallback(admin_id, "admin:teacher_password")
        state = FakeState()
        run(TB.btn_teacher_password(cb, state))
        assert state._state == TB.Flow.teacher_password

    def test_teacher_password_flow_completes(self, db, admin_id):
        from app.services.sync_service import upsert_teacher
        upsert_teacher(db, {"name": "Смирнова Вера Игоревна"})
        db.commit()

        state = FakeState()
        run(state.set_state(TB.Flow.teacher_password))
        msg = FakeMessage(admin_id, "Смирнова Вера Игоревна")
        run(TB.process_teacher_password(msg, state))
        assert "установлен" in body(msg)
        assert state._state is None

    def test_groups_list_button(self, db, admin_id, group):
        cb = FakeCallback(admin_id, "admin:groups_list")
        run(TB.btn_groups_list(cb))
        assert group.name in body(cb.message)

    def test_import_groups_button_starts_flow(self, db, admin_id):
        cb = FakeCallback(admin_id, "admin:import_groups")
        state = FakeState()
        run(TB.btn_import_groups(cb, state))
        assert state._state == TB.Flow.groups_upload

    def test_import_teachers_button_starts_flow(self, db, admin_id):
        cb = FakeCallback(admin_id, "admin:import_teachers")
        state = FakeState()
        run(TB.btn_import_teachers(cb, state))
        assert state._state == TB.Flow.teachers_import

    def test_set_teacher_password_command(self, db, admin_id):
        from app.services.sync_service import upsert_teacher
        upsert_teacher(db, {"name": "Егоров Максим Викторович"})
        db.commit()
        msg = FakeMessage(admin_id, "/set_teacher_password Егоров Максим Викторович")
        run(TB.cmd_set_teacher_password(msg))
        assert "установлен" in body(msg)

    def test_set_password_typo_does_not_create_group(self, db, admin_id):
        """Опечатка в названии не должна тихо заводить новую группу."""
        msg = FakeMessage(admin_id, "/set_password НесуществующаяГруппа25-9")
        run(TB.cmd_set_password(msg))
        assert "❌" in body(msg)
        assert db.query(M.Group).filter(
            M.Group.name == "НесуществующаяГруппа25-9").first() is None

    def test_set_password_create_flag_works(self, db, admin_id):
        msg = FakeMessage(admin_id, "/set_password НоваяГруппа25-9 --create")
        run(TB.cmd_set_password(msg))
        assert "установлен" in body(msg)
        assert db.query(M.Group).filter(
            M.Group.name == "НоваяГруппа25-9").first()

    def test_groups_list(self, db, admin_id, group):
        msg = FakeMessage(admin_id, "/groups")
        run(TB.cmd_groups(msg))
        assert group.name in body(msg)


class TestGroupsImportParsing:
    """
    Разбор .xlsx для деканата: свой список, не автосинхронизация
    с ruz.fa.ru — поэтому имена не фильтруются по виду названия,
    берётся всё, что есть в столбце A.
    """

    def _xlsx(self, rows: list[list]) -> bytes:
        import io

        from openpyxl import Workbook

        wb = Workbook()
        ws = wb.active
        for row in rows:
            ws.append(row)
        buf = io.BytesIO()
        wb.save(buf)
        return buf.getvalue()

    def test_reads_column_a(self):
        content = self._xlsx([["БАиА25-1"], ["БАиА25-2"], ["БАиА25-3"]])
        assert TB._read_group_names_from_xlsx(content) == [
            "БАиА25-1", "БАиА25-2", "БАиА25-3",
        ]

    def test_skips_header_row(self):
        content = self._xlsx([["Группа"], ["БАиА25-1"]])
        assert TB._read_group_names_from_xlsx(content) == ["БАиА25-1"]

    def test_first_row_kept_when_not_a_header(self):
        """Первая строка — не заголовок, а уже название: не теряем её."""
        content = self._xlsx([["БАиА25-1"], ["БАиА25-2"]])
        assert TB._read_group_names_from_xlsx(content) == ["БАиА25-1", "БАиА25-2"]

    def test_skips_empty_cells_and_strips_whitespace(self):
        content = self._xlsx([["  БАиА25-1  "], [None], ["БАиА25-2"], [""]])
        assert TB._read_group_names_from_xlsx(content) == ["БАиА25-1", "БАиА25-2"]

    def test_deduplicates(self):
        content = self._xlsx([["БАиА25-1"], ["БАиА25-1"], ["БАиА25-2"]])
        assert TB._read_group_names_from_xlsx(content) == ["БАиА25-1", "БАиА25-2"]

    def test_other_columns_ignored(self):
        content = self._xlsx([["БАиА25-1", "Финансовый факультет", "лишнее"]])
        assert TB._read_group_names_from_xlsx(content) == ["БАиА25-1"]

    def test_empty_sheet(self):
        assert TB._read_group_names_from_xlsx(self._xlsx([])) == []


class TestGroupsImportFlow:
    def test_confirm_creates_groups_and_sends_workbook(self, db, admin_id):
        cb = FakeCallback(admin_id, "gimp:confirm")
        state = FakeState()
        run(state.set_state(TB.Flow.groups_upload))
        run(state.update_data(names=["ИмпГрупп25-1", "ИмпГрупп25-2"]))

        run(TB.confirm_groups_import(cb, state))

        assert db.query(M.Group).filter(
            M.Group.name == "ИмпГрупп25-1").first().editor_password_hash
        assert db.query(M.Group).filter(
            M.Group.name == "ИмпГрупп25-2").first().editor_password_hash
        assert "Создано: 2" in body(cb.message)
        assert any("document" in a for a in cb.message.answers)
        assert state._state is None  # состояние очищено после завершения

    def test_confirm_reissues_existing_group_password(self, db, admin_id, group):
        old_hash = group.editor_password_hash
        cb = FakeCallback(admin_id, "gimp:confirm")
        state = FakeState()
        run(state.update_data(names=[group.name]))

        run(TB.confirm_groups_import(cb, state))

        db.refresh(group)
        assert group.editor_password_hash != old_hash
        assert "Обновлено: 1" in body(cb.message)

    def test_denied_for_student(self, db, student, group):
        cb = FakeCallback(student, "gimp:confirm")
        state = FakeState()
        run(state.update_data(names=[group.name]))

        run(TB.confirm_groups_import(cb, state))

        assert "прав" in body(cb.message).lower()

    def test_cancel_clears_state_without_creating_anything(self, db, admin_id):
        cb = FakeCallback(admin_id, "gimp:cancel")
        state = FakeState()
        run(state.set_state(TB.Flow.groups_upload))
        run(state.update_data(names=["НеСозданнаяГруппа25-9"]))

        run(TB.cancel_groups_import(cb, state))

        assert state._state is None
        assert db.query(M.Group).filter(
            M.Group.name == "НеСозданнаяГруппа25-9").first() is None


class TestTeachersImportParsing:
    def test_splits_by_newline(self):
        assert TB._parse_teacher_names(
            "Иванов Иван Иванович\nПетров Пётр Петрович"
        ) == ["Иванов Иван Иванович", "Петров Пётр Петрович"]

    def test_splits_by_comma(self):
        assert TB._parse_teacher_names(
            "Иванов Иван Иванович, Петров Пётр Петрович"
        ) == ["Иванов Иван Иванович", "Петров Пётр Петрович"]

    def test_strips_whitespace_and_drops_empty(self):
        assert TB._parse_teacher_names(
            "  Иванов Иван Иванович  \n\n,  \n"
        ) == ["Иванов Иван Иванович"]

    def test_deduplicates(self):
        assert TB._parse_teacher_names(
            "Иванов Иван Иванович\nИванов Иван Иванович"
        ) == ["Иванов Иван Иванович"]

    def test_empty_text(self):
        assert TB._parse_teacher_names("") == []


class TestTeachersImportXlsxParsing:
    """Тот же разбор .xlsx, что у групп (/import_groups) — с ФИО в столбце A."""

    def _xlsx(self, rows: list[list]) -> bytes:
        import io

        from openpyxl import Workbook

        wb = Workbook()
        ws = wb.active
        for row in rows:
            ws.append(row)
        buf = io.BytesIO()
        wb.save(buf)
        return buf.getvalue()

    def test_reads_column_a(self):
        content = self._xlsx([["Иванов Иван Иванович"], ["Петров Пётр Петрович"]])
        assert TB._read_teacher_names_from_xlsx(content) == [
            "Иванов Иван Иванович", "Петров Пётр Петрович",
        ]

    def test_skips_header_row(self):
        content = self._xlsx([["ФИО"], ["Иванов Иван Иванович"]])
        assert TB._read_teacher_names_from_xlsx(content) == ["Иванов Иван Иванович"]

    def test_first_row_kept_when_not_a_header(self):
        content = self._xlsx([["Иванов Иван Иванович"], ["Петров Пётр Петрович"]])
        assert TB._read_teacher_names_from_xlsx(content) == [
            "Иванов Иван Иванович", "Петров Пётр Петрович",
        ]

    def test_skips_empty_cells_and_strips_whitespace(self):
        content = self._xlsx([["  Иванов Иван Иванович  "], [None],
                              ["Петров Пётр Петрович"], [""]])
        assert TB._read_teacher_names_from_xlsx(content) == [
            "Иванов Иван Иванович", "Петров Пётр Петрович",
        ]

    def test_deduplicates(self):
        content = self._xlsx([["Иванов Иван Иванович"], ["Иванов Иван Иванович"]])
        assert TB._read_teacher_names_from_xlsx(content) == ["Иванов Иван Иванович"]

    def test_empty_sheet(self):
        assert TB._read_teacher_names_from_xlsx(self._xlsx([])) == []


class TestTeachersImportFileFlow:
    """
    Загрузка файлом — та же ветка подтверждения, что и у текстового
    ввода (_preview_teachers_import), только источник имён другой.
    """

    def _xlsx(self, rows: list[list]) -> bytes:
        import io

        from openpyxl import Workbook

        wb = Workbook()
        ws = wb.active
        for row in rows:
            ws.append(row)
        buf = io.BytesIO()
        wb.save(buf)
        return buf.getvalue()

    def _attach(self, msg, monkeypatch, content: bytes, filename: str):
        import io as _io

        async def fake_get_file(file_id):
            return SimpleNamespace(file_path="fake/path")

        async def fake_download_file(file_path):
            return _io.BytesIO(content)

        monkeypatch.setattr(TB.bot, "get_file", fake_get_file)
        monkeypatch.setattr(TB.bot, "download_file", fake_download_file)
        msg.document = SimpleNamespace(file_name=filename, file_id="abc")

    def test_file_upload_shows_preview(self, db, admin_id, monkeypatch):
        content = self._xlsx([["Новикова Дарья Романовна"],
                              ["Соколов Артём Андреевич"]])
        msg = FakeMessage(admin_id, "")
        self._attach(msg, monkeypatch, content, "преподаватели.xlsx")
        state = FakeState()
        run(state.set_state(TB.Flow.teachers_import))

        run(TB.receive_teachers_file(msg, state))

        assert "Найдено имён: <b>2</b>" in body(msg)
        data = run(state.get_data())
        assert data["names"] == ["Новикова Дарья Романовна", "Соколов Артём Андреевич"]

    def test_rejects_non_xlsx_extension(self, db, admin_id):
        msg = FakeMessage(admin_id, "")
        msg.document = SimpleNamespace(file_name="список.csv", file_id="abc")
        state = FakeState()
        run(state.set_state(TB.Flow.teachers_import))

        run(TB.receive_teachers_file(msg, state))

        assert ".xlsx" in body(msg)

    def test_empty_file_asks_again(self, db, admin_id, monkeypatch):
        content = self._xlsx([])
        msg = FakeMessage(admin_id, "")
        self._attach(msg, monkeypatch, content, "пусто.xlsx")
        state = FakeState()
        run(state.set_state(TB.Flow.teachers_import))

        run(TB.receive_teachers_file(msg, state))

        assert "не нашлось" in body(msg).lower()

    def test_confirm_after_file_upload_creates_teachers(self, db, admin_id,
                                                         tmp_path, monkeypatch):
        from app.services import password_book as book

        monkeypatch.setattr(book, "book_dir", lambda: tmp_path)
        content = self._xlsx([["Орлова Мария Сергеевна"]])
        msg = FakeMessage(admin_id, "")
        self._attach(msg, monkeypatch, content, "преподаватели.xlsx")
        state = FakeState()
        run(state.set_state(TB.Flow.teachers_import))
        run(TB.receive_teachers_file(msg, state))

        cb = FakeCallback(admin_id, "timp:confirm")
        run(state.update_data(names=["Орлова Мария Сергеевна"]))
        run(TB.confirm_teachers_import(cb, state))

        assert db.query(M.User).filter(
            M.User.display_name == "Орлова Мария Сергеевна").first().password_hash
        assert "Создано: 1" in body(cb.message)


class TestTeachersImportFlow:
    def test_confirm_creates_teachers_and_sends_workbook(self, db, admin_id,
                                                          tmp_path, monkeypatch):
        from app.services import password_book as book
        monkeypatch.setattr(book, "book_dir", lambda: tmp_path)

        cb = FakeCallback(admin_id, "timp:confirm")
        state = FakeState()
        run(state.set_state(TB.Flow.teachers_import))
        run(state.update_data(names=["Новикова Дарья Романовна",
                                     "Соколов Артём Андреевич"]))

        run(TB.confirm_teachers_import(cb, state))

        assert db.query(M.User).filter(
            M.User.display_name == "Новикова Дарья Романовна").first().password_hash
        assert db.query(M.User).filter(
            M.User.display_name == "Соколов Артём Андреевич").first().password_hash
        assert "Создано: 2" in body(cb.message)
        assert any("document" in a for a in cb.message.answers)
        assert state._state is None

    def test_confirm_reissues_existing_teacher_password(self, db, admin_id,
                                                         tmp_path, monkeypatch):
        from app.services import password_book as book
        from app.services.sync_service import upsert_teacher

        monkeypatch.setattr(book, "book_dir", lambda: tmp_path)
        upsert_teacher(db, {"name": "Волкова Елена Игоревна"})
        db.commit()
        teacher = db.query(M.User).filter(
            M.User.display_name == "Волкова Елена Игоревна").first()
        old_hash = teacher.password_hash

        cb = FakeCallback(admin_id, "timp:confirm")
        state = FakeState()
        run(state.update_data(names=["Волкова Елена Игоревна"]))

        run(TB.confirm_teachers_import(cb, state))

        db.refresh(teacher)
        assert teacher.password_hash != old_hash
        assert "Обновлено: 1" in body(cb.message)
        assert db.query(M.User).filter(
            M.User.display_name == "Волкова Елена Игоревна").count() == 1

    def test_denied_for_student(self, db, student):
        cb = FakeCallback(student, "timp:confirm")
        state = FakeState()
        run(state.update_data(names=["Кто-то Кто-тович"]))

        run(TB.confirm_teachers_import(cb, state))

        assert "прав" in body(cb.message).lower()
        assert db.query(M.User).filter(
            M.User.display_name == "Кто-то Кто-тович").first() is None

    def test_cancel_clears_state_without_creating_anything(self, db, admin_id):
        cb = FakeCallback(admin_id, "timp:cancel")
        state = FakeState()
        run(state.set_state(TB.Flow.teachers_import))
        run(state.update_data(names=["Незаведённый Препод Иванович"]))

        run(TB.cancel_teachers_import(cb, state))

        assert state._state is None
        assert db.query(M.User).filter(
            M.User.display_name == "Незаведённый Препод Иванович").first() is None


class TestErasure:
    def test_warning_shown(self, db, state, student):
        msg = FakeMessage(student, "/delete_my_data")
        run(TB.cmd_delete_data(msg, state))
        assert "необратимо" in body(msg)
        assert S.get_user(db, channel="telegram", external_id=student) is not None

    def test_confirm_erases(self, db, student):
        cb = FakeCallback(student, "erase:confirm")
        run(TB.confirm_erase(cb))
        assert S.get_user(db, channel="telegram", external_id=student) is None

    def test_confirm_twice_is_safe(self, db, student):
        run(TB.confirm_erase(FakeCallback(student, "erase:confirm")))
        cb = FakeCallback(student, "erase:confirm")
        run(TB.confirm_erase(cb))
        assert any("уже удалены" in a for a in cb.alerts)


class TestFallback:
    def test_unknown_text_for_known_user(self, db, state, student):
        msg = FakeMessage(student, "просто текст")
        run(TB.fallback(msg, state))
        assert "/menu" in body(msg)

    def test_unknown_text_for_stranger(self, db, state):
        msg = FakeMessage(5555, "привет")
        run(TB.fallback(msg, state))
        assert "/start" in body(msg)

    def test_silent_during_active_flow(self, db, state, student):
        """Во время сценария посторонний текст обрабатывает сам сценарий."""
        state._state = TB.Flow.hw_title
        msg = FakeMessage(student, "текст")
        run(TB.fallback(msg, state))
        assert msg.answers == []


class TestDesignConsistency:
    """
    Оба бота должны показывать одно и то же.
    Ранее экран профиля в Telegram отстал от общего оформления
    и разошёлся с MAX — этот набор ловит такие случаи.
    """

    def _strip_html(self, text: str) -> str:
        import re
        return re.sub(r"</?[a-z]+>", "", text)

    def test_profile_matches_max(self, db, student, group):
        import asyncio as aio

        from app.bots import max_bot as MB

        # Учётные записи мессенджеров раздельные: тому же человеку
        # в MAX нужна своя, иначе сравнивать нечего
        max_user = S.register_open(db, channel="max", external_id=student,
                                   display_name="Студент")
        max_user.group_id = group.id
        db.commit()

        msg = FakeMessage(student, "/whoami")
        run(TB.show_profile(msg))
        tg_text = self._strip_html(body(msg))

        outbox = []

        async def fake_send(chat_id, text, buttons=None):
            outbox.append(text)
            return {}

        original = MB.api.send_message
        MB.api.send_message = fake_send
        try:
            # Тот же пользователь, но в MAX
            S.login_by_group_password(db, channel="max", external_id=student,
                                      password="GroupPass2026",
                                      display_name="Студент")
            aio.run(MB.handle_profile(student))
        finally:
            MB.api.send_message = original

        max_text = "\n".join(outbox)
        assert "ПРОФИЛЬ" in tg_text and "ПРОФИЛЬ" in max_text
        for label in ("Имя", "Роль", "Группа"):
            assert label in tg_text, f"в Telegram нет поля «{label}»"
            assert label in max_text, f"в MAX нет поля «{label}»"

    def test_help_matches_max(self, db):
        import asyncio as aio

        from app.bots import max_bot as MB

        msg = FakeMessage(1, "/help")
        run(TB.show_help(msg))
        tg_text = self._strip_html(body(msg))

        outbox = []

        async def fake_send(chat_id, text, buttons=None):
            outbox.append(text)
            return {}

        original = MB.api.send_message
        MB.api.send_message = fake_send
        try:
            aio.run(MB.handle_help(1))
        finally:
            MB.api.send_message = original

        max_text = "\n".join(outbox)
        for command in ("/start", "/menu", "/whoami", "/structure",
                        "/cancel", "/delete_my_data"):
            assert command in tg_text, f"в Telegram не упомянута {command}"
            assert command in max_text, f"в MAX не упомянута {command}"

    def test_no_handler_builds_text_manually(self):
        """
        Экраны должны собираться модулем оформления, а не вручную:
        иначе боты снова разойдутся.
        """
        from pathlib import Path
        source = Path("app/bots/telegram_bot.py").read_text(encoding="utf-8")
        forbidden = [
            '"👤 <b>Ваш профиль</b>"',
            '"ℹ️ <b>ФА Студент</b>\\n\\n"',
            '"⚙️ <b>Управление</b>\\n\\n"',
        ]
        for fragment in forbidden:
            assert fragment not in source, (
                f"Экран собирается вручную: {fragment}. "
                f"Используйте app/bots/design.py"
            )
