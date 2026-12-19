"""
Тесты обработки нажатий на кнопки в MAX.

Кнопки не работали вовсе, и молча: обработчик выходил в первой строке,
потому что искал отправителя не в том поле. В журнале при этом не было
ничего — событие приходило, обрабатывалось за миллисекунду и исчезало.

Здесь зафиксирована форма события, а не только «работает или нет»:
именно расхождение формы с ожиданиями кода и было причиной.
"""
import asyncio

import pytest

from app.bots import max_bot as MB


def run(coro):
    return asyncio.run(coro)


def callback_update(payload="menu", user_id=555, callback_id="cb-1",
                    holder="user", mid="bot-message-1"):
    """
    Событие нажатия кнопки.

    holder — имя поля с отправителем: MAX кладёт его в `user`,
    прежний код искал в `sender`. Проверяем оба.
    """
    return {
        "update_type": "message_callback",
        "timestamp": 1755300000000,
        "callback": {
            "timestamp": 1755300000000,
            "callback_id": callback_id,
            "payload": payload,
            holder: {"user_id": user_id, "name": "Студент", "is_bot": False},
        },
        # В событии нажатия есть и сообщение — то, к которому
        # прикреплены кнопки. Оно принадлежит боту.
        "message": {
            "sender": {"user_id": 7664862499, "name": "ФА Студент", "is_bot": True},
            "recipient": {"chat_id": -1, "chat_type": "dialog", "user_id": user_id},
            "body": {"mid": mid, "seq": 1, "text": "Главное меню"},
        },
    }


def message_update(text="/menu", user_id=555, mid="msg-1"):
    return {
        "update_type": "message_created",
        "timestamp": 1755300000000,
        "message": {
            "sender": {"user_id": user_id, "name": "Студент", "is_bot": False},
            "recipient": {"chat_id": -1, "chat_type": "dialog", "user_id": user_id},
            "body": {"mid": mid, "seq": 1, "text": text},
        },
    }


class TestSenderLookup:
    def test_finds_user_field(self):
        """MAX кладёт отправителя нажатия в callback.user."""
        assert MB.sender_id({"user": {"user_id": 555}}) == 555

    def test_finds_sender_field(self):
        """В событии сообщения — в message.sender."""
        assert MB.sender_id({"sender": {"user_id": 555}}) == 555

    def test_returns_none_when_absent(self):
        assert MB.sender_id({}) is None
        assert MB.sender_id({"user": {}}) is None
        assert MB.sender_id({"user": "не словарь"}) is None


class TestCallbackRouting:
    @pytest.mark.parametrize("holder", ["user", "sender"])
    def test_button_press_reaches_handler(self, monkeypatch, holder):
        """
        Главная проверка: нажатие доходит до обработчика независимо
        от того, как названо поле с отправителем.
        """
        called = []

        async def fake_menu(user_id):
            called.append(user_id)

        async def noop(*a, **k):
            return {}

        monkeypatch.setattr(MB, "handle_menu", fake_menu)
        monkeypatch.setattr(MB.api, "answer_callback", noop)

        run(MB.route_callback(callback_update("menu", holder=holder)))

        assert called == [555], "нажатие кнопки не дошло до обработчика"

    def test_schedule_button_works(self, monkeypatch):
        called = []

        async def fake(user_id, offset):
            called.append((user_id, offset))

        async def noop(*a, **k):
            return {}

        monkeypatch.setattr(MB, "handle_schedule_day", fake)
        monkeypatch.setattr(MB.api, "answer_callback", noop)

        run(MB.route_callback(callback_update("sch:today")))
        assert called == [(555, 0)]

    def test_prefixed_button_passes_value(self, monkeypatch):
        seen = []

        async def fake(user_id, hw_id):
            seen.append((user_id, hw_id))

        async def noop(*a, **k):
            return {}

        monkeypatch.setattr(MB, "handle_view_homework", fake)
        monkeypatch.setattr(MB.api, "answer_callback", noop)

        run(MB.route_callback(callback_update("hwv:42")))
        assert seen == [(555, 42)]

    def test_press_is_acknowledged(self, monkeypatch):
        """Без подтверждения кнопка в интерфейсе остаётся «нажатой»."""
        acked = []

        async def ack(callback_id):
            acked.append(callback_id)
            return {}

        async def fake_menu(user_id):
            return None

        monkeypatch.setattr(MB, "handle_menu", fake_menu)
        monkeypatch.setattr(MB.api, "answer_callback", ack)

        run(MB.route_callback(callback_update("menu", callback_id="cb-99")))
        assert acked == ["cb-99"]

    def test_missing_sender_is_logged_not_silent(self, monkeypatch):
        """
        Молчаливый выход и был причиной, по которой ошибку не нашли
        сразу: в журнале не оставалось ничего.
        """
        recorded = {}

        def capture(message, **kwargs):
            recorded["message"] = message

        monkeypatch.setattr(MB.log, "warning", capture)

        broken = {"update_type": "message_callback",
                  "callback": {"callback_id": "x", "payload": "menu"}}
        run(MB.route_callback(broken))

        assert "отправитель" in recorded.get("message", "").lower()


class TestDeduplication:
    def test_two_presses_on_same_message_both_handled(self):
        """
        Прежний ключ брался из message.body.mid, а в событии нажатия
        это сообщение бота с кнопками — одно и то же для всех нажатий.
        Из-за этого срабатывала только первая кнопка.
        """
        first = MB._update_key(callback_update(callback_id="cb-1"),
                               "message_callback")
        second = MB._update_key(callback_update(callback_id="cb-2"),
                                "message_callback")
        assert first != second, "разные нажатия получили одинаковый ключ"

    def test_same_press_twice_is_one_key(self):
        """Повтор того же события всё ещё должен отсеиваться."""
        update = callback_update(callback_id="cb-7")
        assert (MB._update_key(update, "message_callback")
                == MB._update_key(update, "message_callback"))

    def test_message_key_uses_message_id(self):
        assert MB._update_key(message_update(mid="msg-5"),
                              "message_created") == "msg-5"

    def test_key_never_empty(self):
        assert MB._update_key({}, "bot_started")

    def test_callback_key_ignores_message_id(self):
        """Ключ нажатия не должен зависеть от сообщения с кнопками."""
        a = MB._update_key(callback_update(callback_id="cb-1", mid="m-1"),
                           "message_callback")
        b = MB._update_key(callback_update(callback_id="cb-1", mid="m-2"),
                           "message_callback")
        assert a == b == "cb-1"


class TestMessageRoutingStillWorks:
    def test_command_reaches_handler(self, monkeypatch):
        """Правка отправителя не должна сломать текстовые команды."""
        called = []

        async def fake_menu(user_id):
            called.append(user_id)

        monkeypatch.setattr(MB, "handle_menu", fake_menu)
        run(MB.route_message(message_update("/menu")))
        assert called == [555]
