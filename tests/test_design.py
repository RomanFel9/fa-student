"""Тесты системы оформления сообщений."""
from datetime import date, timedelta

import pytest

from app.bots import design as D


class TestPluralization:
    @pytest.mark.parametrize("n,expected", [
        (1, "день"), (2, "дня"), (3, "дня"), (4, "дня"),
        (5, "дней"), (11, "дней"), (12, "дней"), (14, "дней"),
        (21, "день"), (22, "дня"), (25, "дней"), (100, "дней"),
        (101, "день"), (111, "дней"),
    ])
    def test_days(self, n, expected):
        assert D.plural(n, "день", "дня", "дней") == expected

    def test_people(self):
        assert D.plural(1, "человек", "человека", "человек") == "человек"
        assert D.plural(3, "человек", "человека", "человек") == "человека"
        assert D.plural(7, "человек", "человека", "человек") == "человек"


class TestDateFormatting:
    def test_full_date_in_genitive(self):
        assert D.format_date(date(2026, 6, 15)) == "15 июня 2026"
        assert D.format_date(date(2026, 1, 1)) == "1 января 2026"
        assert D.format_date(date(2026, 12, 31)) == "31 декабря 2026"

    def test_short_date(self):
        assert D.format_date_short(date(2026, 9, 3)) == "3 сентября"

    @pytest.mark.parametrize("month,name", enumerate(
        ["января","февраля","марта","апреля","мая","июня",
         "июля","августа","сентября","октября","ноября","декабря"], 1))
    def test_all_months(self, month, name):
        assert name in D.format_date(date(2026, month, 10))


class TestDeadlineStatus:
    def test_overdue(self):
        icon, note = D.deadline_status(date.today() - timedelta(days=3))
        assert icon == "🔴" and "просрочено на 3 дня" in note

    def test_today(self):
        icon, note = D.deadline_status(date.today())
        assert icon == "🟠" and note == "сегодня"

    def test_tomorrow(self):
        icon, note = D.deadline_status(date.today() + timedelta(days=1))
        assert icon == "🟡" and note == "завтра"

    def test_soon_is_yellow(self):
        icon, note = D.deadline_status(date.today() + timedelta(days=3))
        assert icon == "🟡" and "через 3 дня" in note

    def test_far_is_green(self):
        icon, note = D.deadline_status(date.today() + timedelta(days=10))
        assert icon == "🟢" and "через 10 дней" in note

    def test_completed_overrides(self):
        """Выполненное задание не показывается просроченным."""
        icon, note = D.deadline_status(date.today() - timedelta(days=5),
                                       completed=True)
        assert icon == "⚪️" and note == "выполнено"


class TestCards:
    def test_homework_card_structure(self):
        card = D.homework_card(
            index=1, title="Задачи 3.4–3.12", subject="Математический анализ",
            due=date.today() + timedelta(days=5), html=False,
        )
        assert "1. Задачи 3.4–3.12" in card
        assert "Математический анализ" in card
        assert "через 5 дней" in card
        assert card.startswith("🟢")

    def test_card_shows_attachments_and_comments(self):
        card = D.homework_card(index=1, title="X", subject="Y",
                               due=date.today() + timedelta(days=2),
                               files=3, comments=2, html=False)
        assert "📎 3" in card and "💬 2" in card

    def test_card_hides_empty_counters(self):
        card = D.homework_card(index=1, title="X", subject="Y",
                               due=date.today() + timedelta(days=2), html=False)
        assert "📎" not in card and "💬" not in card

    def test_group_shown_only_when_requested(self):
        args = {"index": 1, "title": "X", "subject": "Y", "group": "БАиА25-1",
                "due": date.today() + timedelta(days=2), "html": False}
        assert "БАиА25-1" not in D.homework_card(**args)
        assert "БАиА25-1" in D.homework_card(**args, show_group=True)

    def test_detail_contains_all_fields(self):
        text = D.homework_detail(
            title="Кейс", subject="Бизнес-анализ", group="БАиА25-1",
            due=date.today() + timedelta(days=4),
            description="Разобрать пример", author="Смирнова А.",
            files=2, completed_count=7, html=False,
        )
        for fragment in ("Кейс", "Бизнес-анализ", "БАиА25-1",
                         "Разобрать пример", "Смирнова А.", "7 человек"):
            assert fragment in text

    def test_detail_marks_own_completion(self):
        text = D.homework_detail(title="X", subject=None, group=None,
                                 due=date.today(), is_completed=True, html=False)
        assert "выполненным" in text

    def test_material_card(self):
        card = D.material_card(index=2, title="Конспект", kind="Зачёт",
                               subject="История", files=1, html=False)
        assert "2. Конспект" in card
        assert "Зачёт · История" in card
        assert "1 файл" in card


class TestScreens:
    def test_welcome_mentions_data_processing(self):
        """Требование 152-ФЗ: пользователь уведомлён до сбора данных."""
        text = D.welcome_screen(html=False)
        assert "delete_my_data" in text
        assert "учебная группа" in text
        assert "пароль" in text.lower()

    def test_profile_hides_missing_fields(self):
        text = D.profile_screen({
            "display_name": "Иванов", "role_title": "Обучающийся",
            "group_name": "БАиА25-1", "faculty_name": None,
            "level_name": None, "form_name": None, "course": None,
        }, html=False)
        assert "Иванов" in text and "Факультет" not in text

    def test_profile_shows_academic_data(self):
        text = D.profile_screen({
            "display_name": "Иванов", "role_title": "Обучающийся",
            "group_name": "БАиА25-1", "faculty_name": "Финансовый факультет",
            "level_name": "Бакалавриат", "form_name": "Очная", "course": 2,
        }, html=False)
        for fragment in ("Финансовый факультет", "Бакалавриат", "Очная", "2"):
            assert fragment in text

    def test_help_lists_commands(self):
        text = D.help_screen(html=False)
        for cmd in ("/start", "/menu", "/whoami", "/structure",
                    "/faculty", "/cancel", "/delete_my_data"):
            assert cmd in text

    def test_groups_screen_warns_about_missing_passwords(self):
        text = D.groups_screen([("АА25-1", True, True), ("ББ25-1", False, True)],
                               html=False)
        assert "без пароля" in text
        assert "недоступны обучающимся" in text

    def test_groups_screen_silent_when_all_have_passwords(self):
        text = D.groups_screen([("АА25-1", True, True)], html=False)
        assert "недоступны обучающимся" not in text

    def test_password_screen_warns_to_delete_message(self):
        text = D.password_issued("БАиА25-1", "AbCdEf123456", html=False)
        assert "AbCdEf123456" in text
        assert "удалите это сообщение" in text

    def test_erasure_warning_is_explicit(self):
        text = D.erasure_warning(html=False)
        assert "необратимо" in text
        assert "Сохранятся" in text

    def test_faculty_screen_separates_base_departments(self):
        text = D.faculty_screen({
            "short": "ФФ", "name": "Финансовый факультет",
            "departments": [
                {"name": "Кафедра общественных финансов"},
                {"name": "Базовая кафедра ВТБ", "base": True},
            ],
        }, html=False)
        assert "партнёрами" in text
        assert "🤝 Базовая кафедра ВТБ" in text


class TestHtmlModes:
    def test_html_mode_adds_tags(self):
        assert "<b>" in D.header("Заголовок", html=True)
        assert "<b>" not in D.header("Заголовок", html=False)

    def test_field_bolds_value_in_html(self):
        assert D.field("Группа", "БАиА25-1", html=True) == "Группа: <b>БАиА25-1</b>"
        assert D.field("Группа", "БАиА25-1", html=False) == "Группа: БАиА25-1"

    def test_empty_value_becomes_dash(self):
        assert D.field("Группа", None, html=False) == "Группа: —"
        assert D.field("Группа", "", html=False) == "Группа: —"

    def test_screens_render_in_both_modes(self):
        """Ни один экран не должен падать в обоих режимах."""
        for html in (True, False):
            assert D.welcome_screen(html=html)
            assert D.help_screen(html=html)
            assert D.erasure_warning(html=html)
            assert D.admin_screen({"groups": 1, "users": 2, "homeworks": 3}, html=html)


class TestProgressIndicator:
    def test_shows_current_step(self):
        text = D.progress(2, 5, "Предмет", html=False)
        assert "Шаг 2 из 5" in text and "Предмет" in text
        assert "●●○○○" in text

    def test_first_and_last(self):
        assert "●○○○○" in D.progress(1, 5, "X", html=False)
        assert "●●●●●" in D.progress(5, 5, "X", html=False)
