"""Тесты вспомогательных функций ботов: разбивка текста, даты, callback_data."""
import os
from datetime import date

import pytest

os.environ.setdefault("TELEGRAM_BOT_TOKEN", "123456:test-token")
os.environ.setdefault("MAX_BOT_TOKEN", "test-max-token")


class TestTelegramCallbackData:
    """Telegram ограничивает callback_data 64 байтами."""

    def test_short_value_kept_as_is(self):
        from app.bots.telegram_bot import _cb
        assert _cb("hw", "123") == "hw:123"

    def test_long_cyrillic_value_hashed(self):
        from app.bots.telegram_bot import _cb
        # Кириллица занимает 2 байта на символ — 40 символов это 80 байт
        long_name = "Экономическая безопасность и управление рисками" * 2
        result = _cb("grp", long_name)
        assert len(result.encode()) <= 64
        assert result.startswith("grp:#")

    def test_hash_is_stable(self):
        from app.bots.telegram_bot import _cb
        name = "БАиА25-1 очень длинное название" * 5
        assert _cb("x", name) == _cb("x", name)

    def test_different_values_differ(self):
        from app.bots.telegram_bot import _cb
        a = _cb("x", "Первая длинная строка" * 5)
        b = _cb("x", "Вторая длинная строка" * 5)
        assert a != b

    @pytest.mark.parametrize("value", [
        "БАиА25-1", "Кафедра финансовых рынков и финансового инжиниринга",
        "Ф" * 100, "a" * 200, "",
    ])
    def test_never_exceeds_limit(self, value):
        from app.bots.telegram_bot import _cb
        assert len(_cb("prefix", value).encode()) <= 64


class TestMessageChunking:
    def test_short_text_single_part(self):
        from app.bots.telegram_bot import _chunk
        assert _chunk("короткий текст") == ["короткий текст"]

    def test_long_text_split(self):
        from app.bots.telegram_bot import _chunk
        parts = _chunk("строка текста\n" * 500)
        assert len(parts) > 1
        assert all(len(p) <= 3800 for p in parts)

    def test_lines_not_broken(self):
        from app.bots.telegram_bot import _chunk
        line = "неразрывная строка длиной около сорока символов"
        parts = _chunk((line + "\n") * 200)
        for part in parts:
            for chunk_line in part.split("\n"):
                if chunk_line:
                    assert chunk_line == line

    def test_both_bots_chunk_identically(self):
        from app.bots.max_bot import _chunk as max_chunk
        from app.bots.telegram_bot import _chunk as tg_chunk
        text = "строка\n" * 900
        assert tg_chunk(text) == max_chunk(text)


class TestDateParsing:
    @pytest.mark.parametrize("text,expected", [
        ("25.06.2026", date(2026, 6, 25)),
        ("25.06.26",   date(2026, 6, 25)),
        ("25/06/2026", date(2026, 6, 25)),
        ("2026-06-25", date(2026, 6, 25)),
        ("25-06-2026", date(2026, 6, 25)),
        ("  25.06.2026  ", date(2026, 6, 25)),
    ])
    def test_accepted_formats(self, text, expected):
        from app.bots.telegram_bot import _parse_date
        assert _parse_date(text) == expected

    @pytest.mark.parametrize("text", ["завтра", "32.13.2026", "", "abc", "25 июня"])
    def test_rejected(self, text):
        from app.bots.telegram_bot import _parse_date
        assert _parse_date(text) is None

    def test_both_bots_parse_identically(self):
        from app.bots.max_bot import _parse_date as max_parse
        from app.bots.telegram_bot import _parse_date as tg_parse
        for text in ["25.06.2026", "2026-06-25", "чушь", ""]:
            assert tg_parse(text) == max_parse(text)


class TestDialogStore:
    def test_set_and_get(self):
        from app.bots.max_bot import DialogStore
        store = DialogStore()
        store.set(1, "password", attempt=1)
        assert store.get(1).state == "password"
        assert store.get(1).data["attempt"] == 1

    def test_data_accumulates(self):
        from app.bots.max_bot import DialogStore
        store = DialogStore()
        store.set(1, "step1", a=1)
        store.set(1, "step2", b=2)
        d = store.get(1)
        assert d.state == "step2" and d.data == {"a": 1, "b": 2}

    def test_clear(self):
        from app.bots.max_bot import DialogStore
        store = DialogStore()
        store.set(1, "x")
        store.clear(1)
        assert store.get(1).state == ""

    def test_expires(self):
        from datetime import datetime, timedelta

        from app.bots.max_bot import DialogStore
        store = DialogStore()
        store.set(1, "x")
        store._items[1].updated_at = datetime.utcnow() - timedelta(hours=2)
        assert store.get(1).state == ""

    def test_cleanup_removes_stale(self):
        from datetime import datetime, timedelta

        from app.bots.max_bot import DialogStore
        store = DialogStore()
        for i in range(5):
            store.set(i, "x")
        for i in range(3):
            store._items[i].updated_at = datetime.utcnow() - timedelta(hours=2)
        assert store.cleanup() == 3
        assert len(store._items) == 2

    def test_users_isolated(self):
        from app.bots.max_bot import DialogStore
        store = DialogStore()
        store.set(1, "a", value=1)
        store.set(2, "b", value=2)
        assert store.get(1).data["value"] == 1
        assert store.get(2).data["value"] == 2


class TestMenuByRole:
    def test_student_menu_has_no_admin_items(self):
        from app.bots.telegram_bot import main_menu
        from app.core.security import Role
        texts = [b.text for row in main_menu(Role.STUDENT).inline_keyboard for b in row]
        assert not any("Добавить" in t for t in texts)
        assert not any("Управление" in t for t in texts)

    def test_editor_can_add(self):
        from app.bots.telegram_bot import main_menu
        from app.core.security import Role
        texts = [b.text for row in main_menu(Role.EDITOR).inline_keyboard for b in row]
        assert any("Добавить" in t for t in texts)
        assert not any("Управление" in t for t in texts)

    def test_admin_sees_only_management(self):
        """
        Администратор (DEPT_ADMIN и выше) обычно входит личным логином
        (/login), а не через группу — своей группы или курса у него
        нет. Пункты студенческого меню (расписание, задания, «Добавить»)
        вели бы в пустоту или требовали вручную вводить чужую группу,
        поэтому для этой роли меню — только управление.
        """
        from app.bots.telegram_bot import main_menu
        from app.core.security import Role
        texts = [b.text for row in main_menu(Role.SUPERADMIN).inline_keyboard for b in row]
        assert not any("Добавить" in t for t in texts)
        assert not any("Расписание" in t for t in texts)
        assert any("Управление" in t for t in texts)

    def test_max_menu_matches_telegram(self):
        """
        Меню в мессенджерах совпадают — кроме мини-приложения.

        Кнопка «Открыть приложение» появляется в Telegram только при
        заданном публичном адресе, а в MAX мини-приложений нет вовсе.
        Прежде тест этого не учитывал и падал, стоило прописать адрес
        для Telegram: расхождение показывалось как поломка, хотя
        такова задумка.
        """
        from app.bots.max_bot import main_menu as max_menu
        from app.bots.telegram_bot import main_menu as tg_menu
        from app.core.security import Role

        def without_webapp(items):
            return [t for t in items if "приложение" not in t.lower()]

        for role in (Role.STUDENT, Role.EDITOR, Role.TEACHER, Role.SUPERADMIN):
            tg = [b.text for row in tg_menu(role).inline_keyboard for b in row]
            mx = [b["text"] for row in max_menu(role) for b in row]
            assert without_webapp(tg) == without_webapp(mx), \
                f"Меню различаются для роли {role.slug}"
