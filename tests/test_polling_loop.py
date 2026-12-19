"""
Тесты цикла опроса MAX-бота.

Цикл работает непрерывно месяцами, поэтому проверяем именно
поведение при сбоях: без пауз бот забил бы API запросами,
без защиты от повторов — разослал бы дубликаты сообщений.
"""
import asyncio
import contextlib

import pytest

from app.bots import max_bot as MB


class LoopHarness:
    """
    Подменяет получение событий и обработчики, останавливает цикл
    после заданного числа опросов.
    """

    def __init__(self, monkeypatch, responses, max_polls=10):
        self.responses = list(responses)
        self.polls = 0
        self.max_polls = max_polls
        self.handled: list[str] = []
        self.sleeps: list[float] = []

        async def fake_get_updates(marker=None, timeout=30):
            self.polls += 1
            if self.polls > self.max_polls:
                raise asyncio.CancelledError()
            return self.responses.pop(0) if self.responses else {"updates": [],
                                                                  "marker": 1}

        async def fake_sleep(seconds):
            self.sleeps.append(seconds)
            if len(self.sleeps) > 40:
                raise asyncio.CancelledError()

        async def fake_message(update):
            self.handled.append(
                update.get("message", {}).get("body", {}).get("mid", "?")
            )

        async def fake_callback(update):
            self.handled.append(update.get("callback", {}).get("callback_id", "?"))

        async def fake_get_me():
            return {"name": "Тест", "user_id": 1}

        async def fake_close():
            pass

        monkeypatch.setattr(MB.api, "get_updates", fake_get_updates)
        monkeypatch.setattr(MB.api, "get_me", fake_get_me)
        monkeypatch.setattr(MB.api, "close", fake_close)
        monkeypatch.setattr(MB, "route_message", fake_message)
        monkeypatch.setattr(MB, "route_callback", fake_callback)
        monkeypatch.setattr(MB.asyncio, "sleep", fake_sleep)

    def run(self):
        with contextlib.suppress(asyncio.CancelledError):
            asyncio.run(MB.run())


def message_update(mid: str, text: str = "привет"):
    return {
        "update_type": "message_created",
        "message": {"sender": {"user_id": 1, "name": "Тест"},
                    "body": {"mid": mid, "text": text}},
    }


@pytest.fixture(autouse=True)
def token(monkeypatch):
    monkeypatch.setattr(MB.settings, "MAX_BOT_TOKEN", "test-token")


class TestFailureHandling:
    def test_pause_after_failed_poll(self, monkeypatch):
        """
        При сбое запроса цикл обязан выждать.
        Без паузы неверный токен привёл бы к тысячам запросов в секунду.
        """
        h = LoopHarness(monkeypatch, [None] * 6, max_polls=6)
        h.run()
        assert h.sleeps, "цикл не сделал ни одной паузы при сбоях"

    def test_backoff_grows(self, monkeypatch):
        h = LoopHarness(monkeypatch, [None] * 6, max_polls=6)
        h.run()
        assert h.sleeps[0] < h.sleeps[-1], "задержка не увеличивается"

    def test_backoff_capped(self, monkeypatch):
        h = LoopHarness(monkeypatch, [None] * 30, max_polls=30)
        h.run()
        assert max(h.sleeps) <= 60, "задержка выросла свыше минуты"

    def test_backoff_resets_after_success(self, monkeypatch):
        h = LoopHarness(monkeypatch, [
            None, None, None,
            {"updates": [], "marker": 10},
            None,
        ], max_polls=5)
        h.run()
        assert h.sleeps[-1] < max(h.sleeps), "задержка не сброшена после успеха"

    def test_no_sleep_while_healthy(self, monkeypatch):
        h = LoopHarness(monkeypatch,
                        [{"updates": [], "marker": i} for i in range(5)],
                        max_polls=5)
        h.run()
        assert h.sleeps == [], "лишние паузы при исправной работе"


class TestDuplicateProtection:
    def test_same_update_processed_once(self, monkeypatch):
        """Сервер не вернул маркер — те же события придут снова."""
        same = {"updates": [message_update("msg-1")]}   # маркера нет
        h = LoopHarness(monkeypatch, [same, dict(same), dict(same)], max_polls=3)
        h.run()
        assert h.handled.count("msg-1") == 1, (
            f"событие обработано {h.handled.count('msg-1')} раз(а) — "
            f"пользователь получил бы дубликаты"
        )

    def test_different_updates_all_processed(self, monkeypatch):
        h = LoopHarness(monkeypatch, [
            {"updates": [message_update("m1")], "marker": 1},
            {"updates": [message_update("m2")], "marker": 2},
            {"updates": [message_update("m3")], "marker": 3},
        ], max_polls=3)
        h.run()
        assert h.handled == ["m1", "m2", "m3"]

    def test_batch_with_duplicates(self, monkeypatch):
        h = LoopHarness(monkeypatch, [
            {"updates": [message_update("a"), message_update("b")], "marker": 1},
            {"updates": [message_update("b"), message_update("c")], "marker": 2},
        ], max_polls=2)
        h.run()
        assert h.handled == ["a", "b", "c"]

    def test_memory_is_bounded(self, monkeypatch):
        """Список обработанных событий не должен расти бесконечно."""
        responses = [
            {"updates": [message_update(f"m{i}")], "marker": i}
            for i in range(600)
        ]
        h = LoopHarness(monkeypatch, responses, max_polls=600)
        h.run()
        assert len(h.handled) == 600


class TestUpdateRouting:
    def test_messages_and_callbacks(self, monkeypatch):
        h = LoopHarness(monkeypatch, [{
            "updates": [
                message_update("m1"),
                {"update_type": "message_callback",
                 "callback": {"callback_id": "c1", "sender": {"user_id": 1},
                              "payload": "menu"}},
            ],
            "marker": 1,
        }], max_polls=1)
        h.run()
        assert h.handled == ["m1", "c1"]

    def test_unknown_type_ignored(self, monkeypatch):
        h = LoopHarness(monkeypatch, [{
            "updates": [{"update_type": "bot_added", "timestamp": 1}],
            "marker": 1,
        }], max_polls=1)
        h.run()
        assert h.handled == []

    def test_handler_error_does_not_stop_loop(self, monkeypatch):
        """Сбой на одном событии не должен ронять весь бот."""
        calls = []

        async def failing(update):
            mid = update.get("message", {}).get("body", {}).get("mid")
            calls.append(mid)
            if mid == "bad":
                raise ValueError("сбой обработчика")

        h = LoopHarness(monkeypatch, [
            {"updates": [message_update("bad")], "marker": 1},
            {"updates": [message_update("good")], "marker": 2},
        ], max_polls=2)
        # Заглушку ставим после LoopHarness — иначе она будет перезаписана
        monkeypatch.setattr(MB, "route_message", failing)
        h.run()
        assert calls == ["bad", "good"], "цикл остановился после ошибки"


class TestMarker:
    def test_marker_advances(self, monkeypatch):
        seen_markers = []

        async def track(marker=None, timeout=30):
            seen_markers.append(marker)
            if len(seen_markers) > 3:
                raise asyncio.CancelledError()
            return {"updates": [], "marker": len(seen_markers) * 10}

        async def fake_me():
            return {"name": "Тест", "user_id": 1}

        async def noop(*a, **k):
            return None

        monkeypatch.setattr(MB.api, "get_updates", track)
        monkeypatch.setattr(MB.api, "get_me", fake_me)
        monkeypatch.setattr(MB.api, "close", noop)
        with contextlib.suppress(asyncio.CancelledError):
            asyncio.run(MB.run())
        assert seen_markers[0] is None
        assert seen_markers[1] == 10
        assert seen_markers[2] == 20

    def test_marker_kept_on_failure(self, monkeypatch):
        """После сбоя опрос продолжается с того же места, события не теряются."""
        seen_markers = []

        async def track(marker=None, timeout=30):
            seen_markers.append(marker)
            if len(seen_markers) > 3:
                raise asyncio.CancelledError()
            return {"updates": [], "marker": 42} if len(seen_markers) == 1 else None

        async def fake_me(*a, **k):
            return {"name": "Тест", "user_id": 1}

        async def noop(*a, **k):
            return None

        async def fake_sleep(_):
            pass

        monkeypatch.setattr(MB.api, "get_updates", track)
        monkeypatch.setattr(MB.api, "get_me", fake_me)
        monkeypatch.setattr(MB.api, "close", noop)
        monkeypatch.setattr(MB.asyncio, "sleep", fake_sleep)
        with contextlib.suppress(asyncio.CancelledError):
            asyncio.run(MB.run())
        assert seen_markers[1] == 42 and seen_markers[2] == 42


def test_token_required(monkeypatch):
    monkeypatch.setattr(MB.settings, "MAX_BOT_TOKEN", "")
    with pytest.raises(RuntimeError, match="MAX_BOT_TOKEN"):
        asyncio.run(MB.run())


class TestStartupValidation:
    """
    Ошибки запуска должны быть понятными: в Docker контейнер
    перезапускается по кругу, и без внятного сообщения причину
    приходится искать наугад.
    """

    def test_invalid_token_gives_clear_message(self, monkeypatch):
        async def empty_me():
            return {}

        async def noop(*a, **k):
            return None

        monkeypatch.setattr(MB.api, "get_me", empty_me)
        monkeypatch.setattr(MB.api, "close", noop)

        with pytest.raises(RuntimeError) as exc:
            asyncio.run(MB.run())
        message = str(exc.value)
        assert "MAX_BOT_TOKEN" in message
        assert "dev.max.ru" in message

    def test_missing_token_gives_clear_message(self, monkeypatch):
        monkeypatch.setattr(MB.settings, "MAX_BOT_TOKEN", "")
        with pytest.raises(RuntimeError, match="MAX_BOT_TOKEN"):
            asyncio.run(MB.run())


class TestTelegramStartupHints:
    """Подсказки должны указывать на причину, а не просто повторять ошибку."""

    def test_invalid_token(self):
        from app.bots.telegram_bot import _startup_hint
        hint = _startup_hint(Exception("Unauthorized"))
        assert "BotFather" in hint

    def test_certificate_problem(self):
        from app.bots.telegram_bot import _startup_hint
        hint = _startup_hint(Exception("CERTIFICATE_VERIFY_FAILED"))
        assert "ca-certificates" in hint

    def test_network_problem(self):
        from app.bots.telegram_bot import _startup_hint
        hint = _startup_hint(Exception("Cannot connect to host"))
        assert "сети" in hint

    def test_unknown_error_still_readable(self):
        from app.bots.telegram_bot import _startup_hint
        hint = _startup_hint(Exception("нечто неожиданное"))
        assert "нечто неожиданное" in hint
