"""
Тесты показа расписания в ботах.

Данные приходят из чужой системы: даты в разных форматах, пустые поля,
занятия вне запрошенного периода. Всё это должно превращаться
в читаемое сообщение, а не в исключение посреди диалога.
"""
from datetime import date, datetime, time, timedelta

import pytest

from app.bots import schedule_view as V


def lesson(day="2026.08.17", start="09:00", end="10:30", **extra):
    base = {
        "date": day, "start": start, "end": end,
        "subject": "Математический анализ", "kind": "Лекция",
        "teacher": "Иванов И. И.", "auditorium": "305",
        "building": "Ленинградский", "group": "БАиА25-1",
        "stream": None, "note": None,
    }
    base.update(extra)
    return base


MONDAY = date(2026, 8, 17)


class TestParsing:
    @pytest.mark.parametrize("value,expected", [
        ("2026.08.17", date(2026, 8, 17)),
        ("2026-08-17", date(2026, 8, 17)),
        ("17.08.2026", date(2026, 8, 17)),
        ("2026.08.17T00:00:00", date(2026, 8, 17)),
    ])
    def test_date_formats(self, value, expected):
        """Система расписания пишет дату по-разному в разных разделах."""
        assert V.parse_date(value) == expected

    @pytest.mark.parametrize("value", [None, "", "не дата", "2026.13.45"])
    def test_bad_date_is_none_not_crash(self, value):
        assert V.parse_date(value) is None

    @pytest.mark.parametrize("value,expected", [
        ("09:00", time(9, 0)), ("09:00:00", time(9, 0)), ("9.30", time(9, 30)),
    ])
    def test_time_formats(self, value, expected):
        assert V.parse_time(value) == expected

    @pytest.mark.parametrize("value", [None, "", "полдень"])
    def test_bad_time_is_none(self, value):
        assert V.parse_time(value) is None


class TestGrouping:
    def test_sorted_by_time_within_day(self):
        lessons = [lesson(start="14:00"), lesson(start="09:00"),
                   lesson(start="11:00")]
        starts = [x["start"] for x in V.on_day(lessons, MONDAY)]
        assert starts == ["09:00", "11:00", "14:00"]

    def test_days_are_sorted(self):
        lessons = [lesson(day="2026.08.19"), lesson(day="2026.08.17")]
        assert list(V.by_day(lessons)) == [date(2026, 8, 17), date(2026, 8, 19)]

    def test_lesson_without_date_is_skipped_not_fatal(self):
        lessons = [lesson(), lesson(day=None), lesson(day="мусор")]
        assert len(V.on_day(lessons, MONDAY)) == 1

    def test_other_days_not_mixed_in(self):
        lessons = [lesson(day="2026.08.17"), lesson(day="2026.08.18")]
        assert len(V.on_day(lessons, MONDAY)) == 1


class TestDayScreen:
    def test_contains_essentials(self):
        text = V.day_screen([lesson()], MONDAY)
        for fragment in ("09:00", "10:30", "Математический анализ",
                         "ауд. 305", "Иванов И. И.", "Понедельник"):
            assert fragment in text, fragment

    def test_empty_day_explains_itself(self):
        text = V.day_screen([], MONDAY)
        assert "Занятий нет" in text
        assert "17 августа" in text

    def test_counts_lessons(self):
        text = V.day_screen([lesson(start="09:00"), lesson(start="11:00")], MONDAY)
        assert "Всего: 2 пары" in text

    def test_plain_text_has_no_tags(self):
        """MAX не разбирает html, теги пришли бы как есть."""
        text = V.day_screen([lesson()], MONDAY, html=False)
        assert "<b>" not in text and "</b>" not in text

    def test_missing_fields_do_not_leave_debris(self):
        """Пустые поля не должны давать «None» или висящие разделители."""
        text = V.day_screen(
            [lesson(teacher=None, auditorium=None, building=None, kind=None)],
            MONDAY,
        )
        assert "None" not in text
        assert "·" not in text

    def test_room_prefix_not_duplicated(self):
        text = V.day_screen([lesson(auditorium="ауд. 305")], MONDAY)
        assert "ауд. ауд." not in text

    @pytest.mark.parametrize("room", ["спортзал", "онлайн", "актовый зал"])
    def test_no_prefix_for_named_rooms(self, room):
        """«ауд. спортзал» — не аудитория, а нелепость."""
        text = V.day_screen([lesson(auditorium=room)], MONDAY)
        assert f"ауд. {room}" not in text
        assert room in text

    def test_prefix_added_to_numbers(self):
        assert "ауд. 305" in V.day_screen([lesson(auditorium="305")], MONDAY)


class TestWeekScreen:
    def test_lists_days_with_lessons_only(self):
        lessons = [lesson(day="2026.08.17"), lesson(day="2026.08.19")]
        text = V.week_screen(lessons, MONDAY)
        assert "Понедельник" in text and "Среда" in text
        assert "Вторник" not in text

    def test_empty_week_says_so(self):
        text = V.week_screen([], MONDAY)
        assert "занятий нет" in text.lower()

    def test_counts_whole_week(self):
        lessons = [lesson(day="2026.08.17", start="09:00"),
                   lesson(day="2026.08.17", start="11:00"),
                   lesson(day="2026.08.20", start="09:00")]
        assert "Всего за неделю: 3 пары" in V.week_screen(lessons, MONDAY)

    def test_building_omitted_in_week_overview(self):
        """
        Корпус повторялся бы в каждой из десятка строк, а меняется
        редко — в обзоре недели он только зашумляет.
        """
        text = V.week_screen([lesson()], MONDAY)
        assert "ауд. 305" in text
        assert "Ленинградский" not in text

    def test_building_kept_in_day_view(self):
        """В карточке дня корпус нужен: строк мало, а найти надо."""
        assert "Ленинградский" in V.day_screen([lesson()], MONDAY)

    def test_ignores_lessons_outside_the_week(self):
        """Система может вернуть больше, чем просили."""
        lessons = [lesson(day="2026.08.17"), lesson(day="2026.09.01")]
        text = V.week_screen(lessons, MONDAY)
        assert "Всего за неделю: 1 пара" in text


class TestNowAndNext:
    def test_current_lesson_detected(self):
        lessons = [lesson(start="09:00", end="10:30")]
        text = V.now_next_screen(lessons, datetime(2026, 8, 17, 9, 30))
        assert "Идёт сейчас" in text
        assert "До конца: 1 час" in text

    def test_next_lesson_today(self):
        lessons = [lesson(start="14:00", end="15:30")]
        text = V.now_next_screen(lessons, datetime(2026, 8, 17, 9, 0))
        assert "Дальше — сегодня" in text
        assert "Начало через 5 часов" in text

    def test_evening_looks_into_tomorrow(self):
        """
        Вечером «на сегодня всё» бесполезно: нужна первая пара завтра.
        """
        lessons = [lesson(day="2026.08.17", start="09:00", end="10:30"),
                   lesson(day="2026.08.18", start="09:00", end="10:30")]
        text = V.now_next_screen(lessons, datetime(2026, 8, 17, 20, 0))
        assert "Дальше — завтра" in text

    def test_next_week_named_by_weekday(self):
        lessons = [lesson(day="2026.08.24", start="09:00", end="10:30")]
        text = V.now_next_screen(lessons, datetime(2026, 8, 21, 18, 0))
        assert "понедельник" in text.lower()

    def test_nothing_ahead_is_not_an_error(self):
        text = V.now_next_screen([], datetime(2026, 8, 17, 9, 0))
        assert "Ближайших занятий нет" in text

    def test_past_lessons_ignored(self):
        lessons = [lesson(day="2026.08.10", start="09:00", end="10:30")]
        text = V.now_next_screen(lessons, datetime(2026, 8, 17, 9, 0))
        assert "Ближайших занятий нет" in text

    def test_minutes_not_seconds(self):
        lessons = [lesson(start="09:00", end="10:30")]
        text = V.now_next_screen(lessons, datetime(2026, 8, 17, 8, 45))
        assert "15 минут" in text
        assert "сек" not in text


class TestHumanize:
    @pytest.mark.parametrize("minutes,expected", [
        (0, "меньше минуты"), (1, "1 минута"), (5, "5 минут"),
        (60, "1 час"), (90, "1 ч 30 мин"), (120, "2 часа"),
    ])
    def test_wording(self, minutes, expected):
        assert V._humanize(timedelta(minutes=minutes)) == expected


class TestUnavailable:
    def test_explains_and_does_not_blame_user(self):
        text = V.unavailable_screen("превышено время ожидания")
        assert "ruz.fa.ru" in text
        assert "превышено время ожидания" in text
