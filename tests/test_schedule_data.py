"""
tests/test_schedule_data.py — приведение расписания к виду для показа.

Проверяется то, что видит человек: одна пара вместо трёх строк
подгрупп, правильный номер по сетке звонков, чётность недели как
в ruz.fa.ru, окна между парами и признак изменения расписания.
"""

from __future__ import annotations

from datetime import date, datetime, time

import pytest

from app.services import schedule_data as SD


def row(day: str, start: str, end: str, subject: str, **extra) -> dict:
    base = {
        "date": day, "start": start, "end": end, "subject": subject,
        "kind": "практическое занятие", "teacher": "", "auditorium": "",
        "building": "", "group": "", "stream": "", "note": None,
    }
    base.update(extra)
    return base


class TestCollapse:
    def test_subgroups_become_one_lesson(self):
        """
        Пара с тремя подгруппами приходит тремя строками.
        В ленте это одна пара с тремя аудиториями, а не три пары.
        """
        raw = [
            row("2026.09.07", "10:10", "11:40", "Иностранный язык",
                teacher="Емельянова Э.Л.", auditorium="345", building="ВМ"),
            row("2026.09.07", "10:10", "11:40", "Иностранный язык",
                teacher="Логина М.В.", auditorium="333", building="ВМ"),
            row("2026.09.07", "10:10", "11:40", "Иностранный язык",
                teacher="Фролова Ю.И.", auditorium="448", building="ВМ"),
        ]
        lessons = SD.collapse(raw)
        assert len(lessons) == 1
        assert len(lessons[0].places) == 3
        assert lessons[0].places[0].as_dict()["room"] == "ВМ · 345"

    def test_identical_rows_are_not_duplicated(self):
        """Одна строка приходит дважды, когда пара стоит и у потока."""
        one = row("2026.09.07", "10:10", "11:40", "Математика",
                  teacher="Иванов И.И.", auditorium="157", building="ВМ")
        lessons = SD.collapse([one, dict(one)])
        assert len(lessons[0].places) == 1

    def test_different_subjects_stay_apart(self):
        lessons = SD.collapse([
            row("2026.09.07", "10:10", "11:40", "Математика"),
            row("2026.09.07", "10:10", "11:40", "Физкультура"),
        ])
        assert len(lessons) == 2

    def test_sorted_by_time(self):
        lessons = SD.collapse([
            row("2026.09.07", "14:00", "15:30", "Финансы"),
            row("2026.09.07", "08:30", "10:00", "Математика"),
        ])
        assert [x.subject for x in lessons] == ["Математика", "Финансы"]

    def test_broken_rows_are_skipped(self):
        assert SD.collapse([{"нет": "даты"}, None, 42]) == []


class TestBells:
    @pytest.mark.parametrize("moment,expected", [
        ("08:30", 1), ("10:10", 2), ("11:50", 3),
        ("14:00", 4), ("15:40", 5), ("17:20", 6), ("19:00", 7),
    ])
    def test_numbers_by_bell(self, moment, expected):
        assert SD.bell_number(SD.parse_time(moment)) == expected

    def test_shifted_start_still_counts(self):
        """Военная подготовка начинается в 08:30 и идёт весь день."""
        assert SD.bell_number(time(8, 40)) == 1

    def test_exam_outside_grid_has_no_number(self):
        """
        Экзамен в 09:00 не попадает ни в одну пару. Выдумать номер
        хуже, чем не показать: студент придёт не в то время.
        """
        assert SD.bell_number(time(9, 0)) is None


class TestParity:
    @pytest.mark.parametrize("day,title", [
        (date(2026, 9, 7), "Нечётная"),
        (date(2026, 9, 14), "Чётная"),
        (date(2026, 9, 21), "Нечётная"),
        (date(2026, 9, 28), "Чётная"),
    ])
    def test_matches_ruz(self, day, title):
        """Сверено с тем, что показывает ruz.fa.ru в сентябре 2026."""
        assert SD.parity_title(SD.week_parity(day)) == title

    def test_whole_week_has_one_parity(self):
        week = {SD.week_parity(date(2026, 9, 7 + shift)) for shift in range(7)}
        assert len(week) == 1


class TestWeekPayload:
    def test_seven_days_even_when_empty(self):
        payload = SD.week_payload(date(2026, 9, 7), [])
        assert len(payload["days"]) == 7
        assert payload["total"] == 0

    def test_titles(self):
        payload = SD.week_payload(date(2026, 9, 7), [])
        assert payload["month"] == "Сентябрь"
        assert payload["range_title"] == "7 – 13 сентября"

    def test_range_across_months(self):
        assert SD.week_range_title(date(2026, 9, 28)) == "28 сентября – 4 октября"


class TestGaps:
    def test_long_break_is_a_window(self):
        lessons = SD.collapse([
            row("2026.09.07", "10:10", "11:40", "Математика"),
            row("2026.09.07", "14:00", "15:30", "Финансы"),
        ])
        gaps = SD.gaps(lessons)
        assert len(gaps) == 1
        assert gaps[0]["title"] == "2 ч 20 мин"

    def test_short_break_is_not(self):
        """Перемена в десять минут — не окно, и показывать её нечего."""
        lessons = SD.collapse([
            row("2026.09.07", "08:30", "10:00", "Математика"),
            row("2026.09.07", "10:10", "11:40", "Финансы"),
        ])
        assert SD.gaps(lessons) == []


class TestNowStatus:
    def _day(self):
        return SD.collapse([
            row("2026.09.07", "10:10", "11:40", "Иностранный язык"),
            row("2026.09.07", "14:00", "15:30", "Финансы"),
        ])

    def test_current_lesson_and_progress(self):
        status = SD.now_status(self._day(), datetime(2026, 9, 7, 10, 40))
        assert status["current"]["subject"] == "Иностранный язык"
        assert status["current"]["progress"] == 33
        assert status["current"]["left_title"] == "1 ч"

    def test_next_lesson_between_pairs(self):
        status = SD.now_status(self._day(), datetime(2026, 9, 7, 12, 0))
        assert status["current"] is None
        assert status["next"]["subject"] == "Финансы"
        assert status["next"]["in_title"] == "2 ч"

    def test_nothing_after_last(self):
        status = SD.now_status(self._day(), datetime(2026, 9, 7, 20, 0))
        assert status["current"] is None and status["next"] is None


class TestExams:
    def test_only_session_kinds(self):
        lessons = SD.collapse([
            row("2026.09.07", "10:10", "11:40", "Математика"),
            row("2026.12.20", "09:00", "12:00", "Финансы", kind="экзамен"),
            row("2026.12.15", "09:00", "10:30", "Финансы", kind="консультация"),
        ])
        found = SD.exams(lessons)
        assert [x["subject"] for x in found] == ["Финансы", "Финансы"]
        assert found[0]["kind"] == "Консультация"   # раньше по дате


class TestFingerprint:
    def _lessons(self, room="345"):
        return SD.collapse([
            row("2026.09.07", "10:10", "11:40", "Математика",
                teacher="Иванов И.И.", auditorium=room, building="ВМ"),
        ])

    def test_same_content_same_mark(self):
        assert SD.fingerprint(self._lessons()) == SD.fingerprint(self._lessons())

    def test_moved_room_changes_mark(self):
        assert SD.fingerprint(self._lessons()) != SD.fingerprint(self._lessons("400"))

    def test_subgroup_order_does_not_matter(self):
        """
        Перестановка подгрупп в ответе системы — не изменение
        расписания. Иначе группу будило бы каждое обновление кэша.
        """
        first = SD.collapse([
            row("2026.09.07", "10:10", "11:40", "Язык", teacher="А", auditorium="1"),
            row("2026.09.07", "10:10", "11:40", "Язык", teacher="Б", auditorium="2"),
        ])
        second = SD.collapse([
            row("2026.09.07", "10:10", "11:40", "Язык", teacher="Б", auditorium="2"),
            row("2026.09.07", "10:10", "11:40", "Язык", teacher="А", auditorium="1"),
        ])
        assert SD.fingerprint(first) == SD.fingerprint(second)


class TestDiff:
    def test_added_lesson(self):
        was = []
        now = SD.collapse([row("2026.09.08", "10:10", "11:40", "Математика")])
        assert SD.diff(was, now) == ["Вторник, 10:10 · добавили — Математика"]

    def test_removed_lesson(self):
        was = [x.as_dict() for x in
               SD.collapse([row("2026.09.07", "10:10", "11:40", "Математика")])]
        assert SD.diff(was, []) == ["Понедельник, 10:10 · отменили — Математика"]

    def test_moved_room(self):
        was = [x.as_dict() for x in SD.collapse([
            row("2026.09.07", "10:10", "11:40", "Математика",
                auditorium="157", building="ВМ")])]
        now = SD.collapse([
            row("2026.09.07", "10:10", "11:40", "Математика",
                auditorium="400", building="ВМ")])
        assert SD.diff(was, now) == [
            "Понедельник, 10:10 · Математика: ВМ · 157 → ВМ · 400"]

    def test_no_changes(self):
        lessons = SD.collapse([row("2026.09.07", "10:10", "11:40", "Математика")])
        assert SD.diff([x.as_dict() for x in lessons], lessons) == []


class TestIcons:
    @pytest.mark.parametrize("subject,icon", [
        ("Военная подготовка", "military"),
        ("Физическая культура и спорт", "sport"),
        ("Иностранный язык", "language"),
        ("Алгоритмы и структуры данных в языке Python", "code"),
        ("Цифровая математика на языке R и Excel", "math"),
        ("Финансы", "money"),
        ("Теория организации и управление изменениями", "chart"),
        ("Неизвестная дисциплина", "book"),
    ])
    def test_icon_by_subject(self, subject, icon):
        assert SD.icon_for(subject) == icon


class TestRoomTitle:
    def test_building_and_room(self):
        assert SD.room_title("ВМ", "345") == "ВМ · 345"

    def test_building_already_in_room(self):
        assert SD.room_title("ВМ", "ВМ_стр1 ауд.205") == "ВМ_стр1 ауд.205"

    def test_long_address_is_shortened(self):
        title = SD.room_title("Малый Златоустинский пер., д.7, корп.1", "205")
        assert title.startswith("Малый Златоустинский пер.")
        assert "корп.1" not in title
