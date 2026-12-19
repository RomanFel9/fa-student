"""
tests/test_schedule_date.py — разбор даты, введённой человеком.

Люди пишут дату как придётся. Раньше расписание открывалось только
на сегодня, завтра и неделю; посмотреть конкретный день было нельзя.
Здесь проверяется, что все ходовые формы записи понимаются, а мусор
отвергается без исключения — иначе бот падал бы на опечатке.
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from app.bots import commands as CMD
from app.bots.schedule_view import parse_user_date

# Четверг
TODAY = date(2026, 9, 3)


class TestNumericForms:
    @pytest.mark.parametrize("text,expected", [
        ("12.05.2026", date(2026, 5, 12)),
        ("12.5.2026", date(2026, 5, 12)),
        ("12/05/2026", date(2026, 5, 12)),
        ("12-05-2026", date(2026, 5, 12)),
        ("2026-05-12", date(2026, 5, 12)),
        ("2026.05.12", date(2026, 5, 12)),
        ("12.05.26", date(2026, 5, 12)),
        ("  12.05.2026  ", date(2026, 5, 12)),
    ])
    def test_full_dates(self, text, expected):
        assert parse_user_date(text, TODAY) == expected

    def test_year_is_completed_to_nearest(self):
        """
        Год не спрашивается, а достраивается ближайшим.

        В сентябре «10.01» — это январь следующего года: до него
        четыре месяца, а до прошедшего января — восемь.
        """
        assert parse_user_date("10.01", TODAY) == date(2027, 1, 10)
        assert parse_user_date("01.09", TODAY) == date(2026, 9, 1)
        assert parse_user_date("20.12", TODAY) == date(2026, 12, 20)

    def test_past_date_within_year_stays_in_past(self):
        # Май этого года ближе, чем май следующего
        assert parse_user_date("12.05", TODAY) == date(2026, 5, 12)


class TestWordForms:
    @pytest.mark.parametrize("text,expected", [
        ("сегодня", TODAY),
        ("завтра", TODAY + timedelta(days=1)),
        ("послезавтра", TODAY + timedelta(days=2)),
        ("вчера", TODAY - timedelta(days=1)),
        ("Завтра", TODAY + timedelta(days=1)),
    ])
    def test_relative_words(self, text, expected):
        assert parse_user_date(text, TODAY) == expected

    @pytest.mark.parametrize("text,expected", [
        ("12 мая", date(2026, 5, 12)),
        ("12 января", date(2027, 1, 12)),
        ("1 сентября 2026", date(2026, 9, 1)),
        ("5 декабря", date(2026, 12, 5)),
    ])
    def test_month_names(self, text, expected):
        assert parse_user_date(text, TODAY) == expected

    def test_weekday_means_nearest_upcoming(self):
        # 3 сентября 2026 — четверг
        assert parse_user_date("в пятницу", TODAY) == date(2026, 9, 4)
        assert parse_user_date("пятница", TODAY) == date(2026, 9, 4)
        assert parse_user_date("пн", TODAY) == date(2026, 9, 7)
        # Сегодняшний день недели — это сегодня, а не через неделю
        assert parse_user_date("четверг", TODAY) == TODAY

    def test_yo_is_optional(self):
        assert parse_user_date("в четверг", TODAY) == TODAY

    def test_day_offset(self):
        assert parse_user_date("+3", TODAY) == TODAY + timedelta(days=3)
        assert parse_user_date("-1", TODAY) == TODAY - timedelta(days=1)


class TestRejection:
    """Мусор должен возвращать None, а не поднимать исключение."""

    @pytest.mark.parametrize("text", [
        "", "   ", "чепуха", "32.01", "12.13", "0.5", None,
        "99999999999999999999", "12.05.2026.07", "мая", "--", "+", "+абв",
        "🙂", "12.мая.чепуха",
    ])
    def test_garbage_returns_none(self, text):
        assert parse_user_date(text, TODAY) is None

    def test_impossible_date_without_year(self):
        # 29 февраля нет ни в одном из трёх ближайших годов
        assert parse_user_date("29.02", TODAY) is None

    def test_leap_day_with_explicit_year(self):
        assert parse_user_date("29.02.2028", TODAY) == date(2028, 2, 29)


class TestCommandRegistered:
    def test_day_command_declared(self):
        names = [name for name, _ in CMD.all_commands()]
        assert "day" in names

    def test_max_limit_respected(self):
        # MAX принимает не больше 32 команд
        assert len(CMD.as_max_payload()["commands"]) <= 32
