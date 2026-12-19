"""
Тесты обработчиков MAX-бота.

Обработчики вызываются по-настоящему, отправка сообщений подменяется.
Это ловит ошибки времени выполнения, которые не видны при проверке
одних лишь вспомогательных функций.
"""
import asyncio
from datetime import date, timedelta

import pytest

import app.models as M
from app.bots import max_bot as MB
from app.bots import service as S
from app.core.security import Role


@pytest.fixture
def sent(monkeypatch):
    """Перехватывает исходящие сообщения вместо обращения к MAX API."""
    outbox = []

    async def fake_send(chat_id, text, buttons=None):
        outbox.append({"chat_id": chat_id, "text": text, "buttons": buttons})
        return {"message_id": len(outbox)}

    async def fake_answer(callback_id, text=""):
        outbox.append({"callback": callback_id, "text": text})
        return {}

    monkeypatch.setattr(MB.api, "send_message", fake_send)
    monkeypatch.setattr(MB.api, "answer_callback", fake_answer)
    MB.dialogs._items.clear()
    return outbox


@pytest.fixture
def student(db, group):
    """
    Обучающийся. Пароля у него нет — он отменён; учётная запись
    заводится самим фактом обращения к боту.
    """
    user = S.register_open(db, channel="max", external_id=901,
                           display_name="Студент")
    user.group_id = group.id
    db.commit()
    return 901


@pytest.fixture
def editor(db, group):
    S.login_by_group_password(db, channel="max", external_id=902,
                              password="EditorPass2026", display_name="Староста")
    return 902


@pytest.fixture
def admin_user(db):
    u = M.User(display_name="Админ", max_id=903, role=int(Role.SUPERADMIN))
    db.add(u); db.commit()
    return 903


def run(coro):
    return asyncio.run(coro)


def texts(outbox):
    return "\n".join(m.get("text", "") for m in outbox)


class TestEntryPoints:
    def test_start_for_new_user(self, sent, db):
        """Пароль на входе не спрашивают — учётная запись заводится сразу."""
        run(MB.handle_start(555, "Новый"))
        assert "ФА СТУДЕНТ" in texts(sent)
        assert MB.dialogs.get(555).state != MB.ST_PASSWORD
        assert S.get_user(db, channel="max", external_id=555) is not None

    def test_new_user_is_asked_for_group(self, sent, db):
        run(MB.handle_start(556, "Новый"))
        assert "группу" in texts(sent)

    def test_editor_command_asks_password(self, sent, db):
        """Пароль остался у старосты — им он получает право на запись."""
        run(MB.handle_editor(557))
        assert MB.dialogs.get(557).state == MB.ST_PASSWORD
        assert "пароль" in texts(sent).lower()

    def test_start_for_known_user(self, sent, db, student):
        run(MB.handle_start(student, "Студент"))
        body = texts(sent)
        assert "С возвращением" in body
        assert "БАиА25-1" in body
        assert sent[-1]["buttons"], "главное меню не показано"

    def test_password_accepted(self, sent, db, group):
        MB.dialogs.set(777, MB.ST_PASSWORD)
        run(MB.handle_password(777, "EditorPass2026", "Пётр"))
        assert "Добро пожаловать" in texts(sent)
        assert MB.dialogs.get(777).state == ""
        assert S.get_user(db, channel="max", external_id=777) is not None

    def test_password_rejected(self, sent, db, group):
        run(MB.handle_password(778, "неверный", "Пётр"))
        assert "не подошёл" in texts(sent)
        assert S.get_user(db, channel="max", external_id=778) is None

    def test_menu_requires_login(self, sent, db):
        run(MB.handle_menu(999, ))
        assert "/start" in texts(sent)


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

    def test_start_prompts_for_credentials(self, sent, db):
        run(MB.handle_login_start(730))
        assert MB.dialogs.get(730).state == MB.ST_LOGIN
        assert "логин" in texts(sent).lower()

    def test_correct_credentials_link_account_and_grant_role(self, sent, db):
        self._staff(db)
        run(MB.handle_login_input(731, "zavkaf StaffPass2026!", "Кто-то"))

        user = S.get_user(db, channel="max", external_id=731)
        assert user is not None
        assert Role(user.role) == Role.DEPT_ADMIN
        assert MB.dialogs.get(731).state == ""

    def test_wrong_password_rejected(self, sent, db):
        self._staff(db)
        run(MB.handle_login_input(732, "zavkaf неверный", "Кто-то"))
        assert S.get_user(db, channel="max", external_id=732) is None

    def test_missing_password_asks_again(self, sent, db):
        run(MB.handle_login_input(733, "толькологин", "Кто-то"))
        assert "через пробел" in texts(sent)

    def test_occupied_by_real_account_is_refused(self, sent, db, student):
        self._staff(db)
        run(MB.handle_login_input(student, "zavkaf StaffPass2026!", "Кто-то"))
        assert "привязан" in texts(sent).lower()
        user = S.get_user(db, channel="max", external_id=student)
        assert Role(user.role) != Role.DEPT_ADMIN


class TestHomeworkScreens:
    def test_empty_list_has_hint(self, sent, db, student):
        run(MB.handle_homeworks(student, True))
        body = texts(sent)
        assert "нет заданий" in body.lower()
        assert "староста" in body

    def test_list_shows_cards(self, sent, db, student, editor, group):
        u = S.get_user(db, channel="max", external_id=editor)
        S.create_homework(db, user=u, group_names=[group.name],
                          subject_name="Матанализ", title="Задачи 1–10",
                          description="", due_date=date.today() + timedelta(days=5))
        sent.clear()
        run(MB.handle_homeworks(student, True))
        body = texts(sent)
        assert "Задачи 1–10" in body
        assert "Матанализ" in body
        assert "через 5 дней" in body
        assert sent[-1]["buttons"], "кнопки заданий не показаны"

    def test_detail_screen(self, sent, db, student, editor, group):
        u = S.get_user(db, channel="max", external_id=editor)
        S.create_homework(db, user=u, group_names=[group.name],
                          subject_name="Право", title="Реферат",
                          description="Тема на выбор",
                          due_date=date.today() + timedelta(days=3))
        hw = db.query(M.Homework).first()
        sent.clear()
        run(MB.handle_view_homework(student, hw.id))
        body = texts(sent)
        assert "Реферат" in body and "Тема на выбор" in body

    def test_detail_unknown_id(self, sent, db, student):
        run(MB.handle_view_homework(student, 999999))
        assert "не найдено" in texts(sent)

    def test_toggle_completion(self, sent, db, student, editor, group):
        u = S.get_user(db, channel="max", external_id=editor)
        S.create_homework(db, user=u, group_names=[group.name], subject_name="X",
                          title="Y", description="",
                          due_date=date.today() + timedelta(days=2))
        hw = db.query(M.Homework).first()

        run(MB.handle_toggle_completion(student, hw.id, "cb1"))
        assert db.query(M.HomeworkCompletion).count() == 1

        run(MB.handle_toggle_completion(student, hw.id, "cb2"))
        assert db.query(M.HomeworkCompletion).count() == 0

    def test_student_cannot_delete(self, sent, db, student, editor, group):
        u = S.get_user(db, channel="max", external_id=editor)
        S.create_homework(db, user=u, group_names=[group.name], subject_name="X",
                          title="Y", description="",
                          due_date=date.today() + timedelta(days=2))
        hw = db.query(M.Homework).first()
        run(MB.handle_delete_homework(student, hw.id, "cb"))
        db.refresh(hw)
        assert hw.is_deleted is False


class TestCreationFlow:
    def test_student_blocked(self, sent, db, student):
        run(MB.handle_new_homework(student))
        assert "прав" in texts(sent)
        assert MB.dialogs.get(student).state == ""

    def test_full_flow(self, sent, db, editor, group):
        run(MB.handle_new_homework(editor))
        assert MB.dialogs.get(editor).state == MB.ST_HW_GROUPS
        assert "Шаг 1 из 5" in texts(sent)

        run(MB.handle_groups_input(editor, group.name))
        assert MB.dialogs.get(editor).state == MB.ST_HW_SUBJECT

        run(MB.handle_subject_input(editor, "Экономика"))
        assert MB.dialogs.get(editor).state == MB.ST_HW_TITLE

        run(MB.handle_title_input(editor, "Эссе по теме 4"))
        assert MB.dialogs.get(editor).state == MB.ST_HW_DESC

        run(MB.handle_description_input(editor, "Не менее трёх страниц"))
        assert MB.dialogs.get(editor).state == MB.ST_HW_DUE

        run(MB.handle_due_date_input(editor, "25.12.2026"))
        assert MB.dialogs.get(editor).state == ""

        hw = db.query(M.Homework).first()
        assert hw.title == "Эссе по теме 4"
        assert hw.description == "Не менее трёх страниц"
        assert hw.due_date == date(2026, 12, 25)

    def test_dash_means_no_description(self, sent, db, editor, group):
        MB.dialogs.set(editor, MB.ST_HW_DESC, groups=[group.name],
                       subject="X", title="Y")
        run(MB.handle_description_input(editor, "-"))
        assert MB.dialogs.get(editor).data["description"] == ""

    def test_bad_date_keeps_state(self, sent, db, editor, group):
        MB.dialogs.set(editor, MB.ST_HW_DUE, groups=[group.name],
                       subject="X", title="Y", description="")
        run(MB.handle_due_date_input(editor, "завтра"))
        assert MB.dialogs.get(editor).state == MB.ST_HW_DUE
        assert "формат" in texts(sent).lower()
        assert db.query(M.Homework).count() == 0

    def test_unknown_groups_reported(self, sent, db, editor, group):
        MB.dialogs.set(editor, MB.ST_HW_GROUPS)
        run(MB.handle_groups_input(editor, f"{group.name}, НЕТ-ТАКОЙ"))
        assert "Не найдены" in texts(sent)
        assert MB.dialogs.get(editor).data["groups"] == [group.name]

    def test_all_groups_unknown_stops_flow(self, sent, db, editor):
        MB.dialogs.set(editor, MB.ST_HW_GROUPS)
        run(MB.handle_groups_input(editor, "ААА, БББ"))
        assert MB.dialogs.get(editor).state == MB.ST_HW_GROUPS
        assert "не найдена" in texts(sent).lower()

    def test_empty_title_rejected(self, sent, db, editor, group):
        MB.dialogs.set(editor, MB.ST_HW_TITLE, groups=[group.name], subject="X")
        run(MB.handle_title_input(editor, "   "))
        assert MB.dialogs.get(editor).state == MB.ST_HW_TITLE


class TestInfoScreens:
    def test_profile(self, sent, db, student):
        run(MB.handle_profile(student))
        body = texts(sent)
        assert "ПРОФИЛЬ" in body and "БАиА25-1" in body

    def test_profile_without_login(self, sent, db):
        run(MB.handle_profile(4242))
        assert "/start" in texts(sent)

    def test_help(self, sent, db):
        run(MB.handle_help(1))
        body = texts(sent)
        for cmd in ("/start", "/menu", "/delete_my_data"):
            assert cmd in body

    def test_structure(self, sent, db):
        run(MB.handle_structure(1))
        body = texts(sent)
        assert "Факультетов" in body and "1919" in body

    def test_faculty_known(self, sent, db):
        run(MB.handle_faculty(1, "/faculty ff"))
        assert "Финансовый факультет" in texts(sent)

    def test_faculty_unknown(self, sent, db):
        run(MB.handle_faculty(1, "/faculty xxx"))
        assert "не найден" in texts(sent)

    def test_faculty_without_code(self, sent, db):
        run(MB.handle_faculty(1, "/faculty"))
        assert "код факультета" in texts(sent).lower()

    def test_materials_empty(self, sent, db, student):
        run(MB.handle_materials(student))
        assert "не добавлены" in texts(sent)

    def test_materials_list(self, sent, db, student, group):
        db.add(M.StudyMaterial(title="Конспект", material_type="Зачёт",
                               group_id=group.id))
        db.commit()
        sent.clear()
        run(MB.handle_materials(student))
        assert "Конспект" in texts(sent)


class TestAdminScreens:
    def test_admin_denied_for_student(self, sent, db, student):
        run(MB.handle_admin(student))
        assert "прав" in texts(sent)

    def test_admin_panel(self, sent, db, admin_user, group):
        run(MB.handle_admin(admin_user))
        body = texts(sent)
        assert "УПРАВЛЕНИЕ" in body
        buttons = str(sent[-1]["buttons"])
        assert "admin:import_teachers" in buttons
        assert "admin:group_password" in buttons
        assert "admin:teacher_password" in buttons

    def test_set_password(self, sent, db, admin_user, group):
        run(MB.handle_set_password(admin_user, f"/set_password {group.name}"))
        body = texts(sent)
        assert "установлен" in body
        assert "удалите это сообщение" in body

    def test_set_password_without_argument(self, sent, db, admin_user):
        run(MB.handle_set_password(admin_user, "/set_password"))
        assert "Использование" in texts(sent)

    def test_set_password_denied(self, sent, db, student, group):
        run(MB.handle_set_password(student, f"/set_password {group.name}"))
        assert "прав" in texts(sent).lower()

    def test_groups_list(self, sent, db, admin_user, group):
        run(MB.handle_groups_list(admin_user, "/groups"))
        assert group.name in texts(sent)

    def test_groups_denied(self, sent, db, student):
        run(MB.handle_groups_list(student, "/groups"))
        assert "прав" in texts(sent)


class TestMainMenuByRole:
    """
    Сотруднику (DEPT_ADMIN и выше), вошедшему через /login, кнопки
    студенческого меню не нужны — у него нет ни группы, ни курса.
    """

    def _button_texts(self, rows):
        return [b["text"] for row in rows for b in row]

    def test_admin_menu_has_no_student_items(self, db):
        texts_ = self._button_texts(MB.main_menu(Role.DEPT_ADMIN))
        assert "📅 Расписание" not in texts_
        assert "📚 Актуальные задания" not in texts_
        assert "⚙️ Управление" in texts_

    def test_student_menu_unaffected(self, db):
        texts_ = self._button_texts(MB.main_menu(Role.STUDENT))
        assert "📅 Расписание" in texts_
        assert "⚙️ Управление" not in texts_


class TestAdminPasswordButtons:
    def test_group_password_button_starts_flow(self, sent, db, admin_user):
        run(MB.handle_group_password_prompt(admin_user))
        assert MB.dialogs.get(admin_user).state == MB.ST_GROUP_PASSWORD

    def test_group_password_flow_completes(self, sent, db, admin_user, group):
        MB.dialogs.set(admin_user, MB.ST_GROUP_PASSWORD)
        run(MB.handle_group_password_input(admin_user, group.name))
        assert "установлен" in texts(sent)
        assert MB.dialogs.get(admin_user).state == ""

    def test_teacher_password_button_starts_flow(self, sent, db, admin_user):
        run(MB.handle_teacher_password_prompt(admin_user))
        assert MB.dialogs.get(admin_user).state == MB.ST_TEACHER_PASSWORD

    def test_teacher_password_flow_completes(self, sent, db, admin_user):
        from app.services.sync_service import upsert_teacher
        upsert_teacher(db, {"name": "Фролова Ксения Андреевна"})
        db.commit()

        MB.dialogs.set(admin_user, MB.ST_TEACHER_PASSWORD)
        run(MB.handle_teacher_password_input(admin_user, "Фролова Ксения Андреевна"))
        assert "установлен" in texts(sent)
        assert MB.dialogs.get(admin_user).state == ""

    def test_set_teacher_password_command(self, sent, db, admin_user):
        from app.services.sync_service import upsert_teacher
        upsert_teacher(db, {"name": "Беляев Никита Романович"})
        db.commit()
        run(MB.handle_set_teacher_password(
            admin_user, "/set_teacher_password Беляев Никита Романович"))
        assert "установлен" in texts(sent)

    def test_set_teacher_password_without_argument(self, sent, db, admin_user):
        run(MB.handle_set_teacher_password(admin_user, "/set_teacher_password"))
        assert "Использование" in texts(sent)


class TestTeachersImport:
    """
    /import_teachers в MAX: список ФИО обычным текстом, не файлом —
    MAX не умеет ни принимать, ни отправлять файлы (см. app/bots/
    commands.py). Итоговая таблица паролей всё равно сохраняется на
    сервере через app/services/password_book.py, как и при любом
    другом перевыпуске, а не только уходит текстом в чат.
    """

    def _book_dir(self, monkeypatch, tmp_path):
        from app.services import password_book as book
        monkeypatch.setattr(book, "book_dir", lambda: tmp_path)

    def test_start_denied_for_student(self, sent, db, student):
        run(MB.handle_import_teachers_start(student))
        assert "прав" in texts(sent)

    def test_start_prompts_for_list(self, sent, db, admin_user):
        run(MB.handle_import_teachers_start(admin_user))
        assert MB.dialogs.get(admin_user).state == MB.ST_TEACHERS_IMPORT
        assert "ФИО" in texts(sent)

    def test_list_input_shows_preview_and_confirm_button(self, sent, db, admin_user):
        MB.dialogs.set(admin_user, MB.ST_TEACHERS_IMPORT)
        run(MB.handle_teachers_list_input(
            admin_user, "Новикова Дарья Романовна\nСоколов Артём Андреевич"))
        assert "Найдено имён: 2" in texts(sent)
        assert sent[-1]["buttons"], "кнопка подтверждения не показана"
        assert MB.dialogs.get(admin_user).data["names"] == [
            "Новикова Дарья Романовна", "Соколов Артём Андреевич"]

    def test_list_input_empty_asks_again(self, sent, db, admin_user):
        MB.dialogs.set(admin_user, MB.ST_TEACHERS_IMPORT)
        run(MB.handle_teachers_list_input(admin_user, "   \n , "))
        assert "не нашлось" in texts(sent).lower()

    def test_confirm_creates_teachers(self, sent, db, admin_user, tmp_path, monkeypatch):
        self._book_dir(monkeypatch, tmp_path)
        MB.dialogs.set(admin_user, MB.ST_TEACHERS_IMPORT,
                       names=["Новикова Дарья Романовна", "Соколов Артём Андреевич"])

        run(MB.handle_teachers_import_confirm(admin_user))

        assert db.query(M.User).filter(
            M.User.display_name == "Новикова Дарья Романовна").first().password_hash
        assert db.query(M.User).filter(
            M.User.display_name == "Соколов Артём Андреевич").first().password_hash
        assert "Создано: 2" in texts(sent)
        assert MB.dialogs.get(admin_user).state == ""

    def test_confirm_reissues_existing_teacher_password(self, sent, db, admin_user,
                                                         tmp_path, monkeypatch):
        from app.services.sync_service import upsert_teacher

        self._book_dir(monkeypatch, tmp_path)
        upsert_teacher(db, {"name": "Волкова Елена Игоревна"})
        db.commit()
        teacher = db.query(M.User).filter(
            M.User.display_name == "Волкова Елена Игоревна").first()
        old_hash = teacher.password_hash

        MB.dialogs.set(admin_user, MB.ST_TEACHERS_IMPORT,
                       names=["Волкова Елена Игоревна"])
        run(MB.handle_teachers_import_confirm(admin_user))

        db.refresh(teacher)
        assert teacher.password_hash != old_hash
        assert "Обновлено: 1" in texts(sent)
        assert db.query(M.User).filter(
            M.User.display_name == "Волкова Елена Игоревна").count() == 1

    def test_confirm_denied_for_student(self, sent, db, student):
        MB.dialogs.set(student, MB.ST_TEACHERS_IMPORT,
                       names=["Кто-то Кто-тович"])
        run(MB.handle_teachers_import_confirm(student))
        assert "прав" in texts(sent).lower()
        assert db.query(M.User).filter(
            M.User.display_name == "Кто-то Кто-тович").first() is None

    def test_confirm_without_names_asks_to_restart(self, sent, db, admin_user):
        MB.dialogs.set(admin_user, MB.ST_TEACHERS_IMPORT)
        run(MB.handle_teachers_import_confirm(admin_user))
        assert "/import_teachers" in texts(sent)


class TestErasure:
    def test_warning_then_confirm(self, sent, db, student):
        run(MB.handle_erase_request(student))
        assert "необратимо" in texts(sent)
        assert S.get_user(db, channel="max", external_id=student) is not None

        sent.clear()
        run(MB.handle_erase_confirm(student))
        assert "удалены" in texts(sent)
        assert S.get_user(db, channel="max", external_id=student) is None

    def test_confirm_twice_is_safe(self, sent, db, student):
        run(MB.handle_erase_confirm(student))
        sent.clear()
        run(MB.handle_erase_confirm(student))
        assert "уже удалены" in texts(sent)


class TestRouting:
    def _msg(self, user_id, text, name="Тест"):
        return {"message": {"sender": {"user_id": user_id, "name": name},
                            "body": {"text": text}}}

    def test_command_overrides_dialog_state(self, sent, db, student):
        """Команда должна работать даже посреди сценария."""
        MB.dialogs.set(student, MB.ST_HW_TITLE)
        run(MB.route_message(self._msg(student, "/menu")))
        assert MB.dialogs.get(student).state == ""

    def test_cancel_clears_state(self, sent, db, student):
        MB.dialogs.set(student, MB.ST_HW_SUBJECT)
        run(MB.route_message(self._msg(student, "/cancel")))
        assert MB.dialogs.get(student).state == ""
        assert "отменено" in texts(sent)

    def test_unknown_text_for_known_user(self, sent, db, student):
        run(MB.route_message(self._msg(student, "привет")))
        assert "/menu" in texts(sent)

    def test_unknown_text_for_stranger(self, sent, db):
        run(MB.route_message(self._msg(12345, "привет")))
        assert "/start" in texts(sent)

    def test_message_without_user_id_ignored(self, sent, db):
        run(MB.route_message({"message": {"sender": {}, "body": {"text": "x"}}}))
        assert sent == []

    def test_empty_message_does_not_crash(self, sent, db, student):
        run(MB.route_message({"message": {"sender": {"user_id": student},
                                          "body": {}}}))

    def test_callback_routing(self, sent, db, student):
        run(MB.route_callback({"callback": {"sender": {"user_id": student},
                                            "payload": "profile",
                                            "callback_id": "c1"}}))
        assert "ПРОФИЛЬ" in texts(sent)

    def test_malformed_callback_does_not_crash(self, sent, db, student):
        for payload in ("hwv:абв", "hwv:", "unknown:1", "", "hwd:не-дата"):
            run(MB.route_callback({"callback": {"sender": {"user_id": student},
                                                "payload": payload,
                                                "callback_id": "c"}}))

    def test_callback_without_user_ignored(self, sent, db):
        run(MB.route_callback({"callback": {"sender": {}, "payload": "menu"}}))
        assert sent == []


class TestRoutingCompleteness:
    """
    Прогоняет каждую команду и каждый callback через маршрутизатор.
    Ловит опечатки в именах обработчиков: без такого теста ошибка
    обнаружилась бы только у пользователя.
    """

    ALL_COMMANDS = [
        "/start", "/menu", "/help", "/whoami", "/cancel",
        "/structure", "/faculty", "/faculty ff", "/faculty xxx",
        "/delete_my_data", "/set_password", "/set_password БАиА25-1",
        "/groups", "/groups БАиА",
    ]

    ALL_CALLBACKS = [
        "menu", "help", "profile", "materials", "admin",
        "hw:active", "hw:all", "hw:new", "hwg:all", "erase:confirm",
    ]

    @pytest.mark.parametrize("command", ALL_COMMANDS)
    def test_every_command_runs(self, sent, db, admin_user, command):
        """Ни одна команда не должна падать с ошибкой."""
        run(MB.route_message({
            "message": {"sender": {"user_id": admin_user, "name": "Админ"},
                        "body": {"text": command}},
        }))

    @pytest.mark.parametrize("payload", ALL_CALLBACKS)
    def test_every_callback_runs(self, sent, db, admin_user, payload):
        run(MB.route_callback({
            "callback": {"sender": {"user_id": admin_user},
                         "payload": payload, "callback_id": "cb"},
        }))

    @pytest.mark.parametrize("command", ALL_COMMANDS)
    def test_commands_work_for_anonymous(self, sent, db, command):
        """Незарегистрированный пользователь не должен получить сбой."""
        run(MB.route_message({
            "message": {"sender": {"user_id": 88888, "name": "Гость"},
                        "body": {"text": command}},
        }))

    @pytest.mark.parametrize("payload", ALL_CALLBACKS)
    def test_callbacks_work_for_anonymous(self, sent, db, payload):
        run(MB.route_callback({
            "callback": {"sender": {"user_id": 88889},
                         "payload": payload, "callback_id": "cb"},
        }))

    def test_command_case_insensitive(self, sent, db, student):
        run(MB.route_message({
            "message": {"sender": {"user_id": student}, "body": {"text": "/MENU"}},
        }))
        assert texts(sent)

    @pytest.mark.parametrize("command", [
        "/menu@fa_student_bot", "/help@bot", "/structure@fa_student_bot",
    ])
    def test_command_with_bot_suffix(self, sent, db, student, command):
        """
        В групповых чатах клиенты дописывают имя бота к команде.
        Такая команда должна выполняться, а не считаться обычным текстом.
        """
        run(MB.route_message({
            "message": {"sender": {"user_id": student}, "body": {"text": command}},
        }))
        body = texts(sent)
        assert "Не понимаю команду" not in body, (
            f"Команда {command} не распознана из-за суффикса @имя_бота"
        )
