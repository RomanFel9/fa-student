"""
Тесты соответствия протоколу MAX Bot API.

Бот получал команды, но на каждый ответ MAX возвращал
400 «Unknown recipient», и пользователь не видел ничего.

Причина: получатель отправлялся в теле запроса как
{"recipient": {"chat_id": ...}}, тогда как API ждёт его в
query-параметре ?user_id= или ?chat_id=, а в теле принимает только
NewMessageBody (text, attachments, format, notify, link).
Вдобавок в chat_id подставлялся идентификатор пользователя.

Формат запросов задаётся внешней системой и молча ломается при её
обновлении — эти тесты фиксируют его дословно.
"""
import asyncio
import json
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from app.bots.max_bot import MaxAPI


def run(coro):
    return asyncio.run(coro)


class RecordingTransport(httpx.AsyncBaseTransport):
    """Запоминает запросы и всегда отвечает успехом."""

    def __init__(self):
        self.requests = []

    async def handle_async_request(self, request):
        self.requests.append(request)
        return httpx.Response(200, json={"message": {"body": {"mid": "1"}}})


@pytest.fixture
def api():
    client_api = MaxAPI("test-token")
    transport = RecordingTransport()
    client_api._client = httpx.AsyncClient(
        base_url="https://platform-api2.max.ru",
        headers={"Authorization": "test-token"},
        transport=transport,
    )
    return client_api, transport


def query_of(request):
    return {k: v[0] for k, v in parse_qs(urlparse(str(request.url)).query).items()}


def body_of(request):
    return json.loads(request.content) if request.content else {}


class TestRecipient:
    def test_user_id_goes_to_query_not_body(self, api):
        client_api, transport = api
        run(client_api.send_message(555, "привет"))

        request = transport.requests[0]
        assert query_of(request) == {"user_id": "555"}

    def test_body_has_no_recipient_field(self, api):
        """Именно лишнее поле recipient вызывало «Unknown recipient»."""
        client_api, transport = api
        run(client_api.send_message(555, "привет"))

        body = body_of(transport.requests[0])
        assert "recipient" not in body
        assert body["text"] == "привет"

    def test_user_id_never_sent_as_chat_id(self, api):
        """
        Идентификатор пользователя и идентификатор чата — разные
        пространства. Подстановка первого вместо второго и была
        исходной ошибкой.
        """
        client_api, transport = api
        run(client_api.send_message(555, "привет"))

        assert "chat_id" not in query_of(transport.requests[0])

    def test_group_chat_uses_chat_id(self, api):
        client_api, transport = api
        run(client_api.send_message(None, "привет", chat_id=-100))

        assert query_of(transport.requests[0]) == {"chat_id": "-100"}

    def test_chat_id_wins_over_user_id(self, api):
        """Ответ в групповой чат не должен уходить в личку."""
        client_api, transport = api
        run(client_api.send_message(555, "привет", chat_id=-100))

        query = query_of(transport.requests[0])
        assert query == {"chat_id": "-100"}

    def test_no_recipient_sends_nothing(self, api):
        client_api, transport = api
        result = run(client_api.send_message(None, "привет"))

        assert result == {}
        assert transport.requests == [], "запрос без получателя не должен уходить"


class TestMessageBody:
    def test_body_contains_only_documented_fields(self, api):
        client_api, transport = api
        run(client_api.send_message(555, "привет"))

        allowed = {"text", "attachments", "format", "notify", "link"}
        assert set(body_of(transport.requests[0])) <= allowed

    def test_no_type_field(self, api):
        """Поля type в NewMessageBody нет — оно оставалось от старой схемы."""
        client_api, transport = api
        run(client_api.send_message(555, "привет"))

        assert "type" not in body_of(transport.requests[0])

    def test_buttons_go_to_attachments(self, api):
        client_api, transport = api
        buttons = [[{"type": "callback", "text": "Меню", "payload": "menu"}]]
        run(client_api.send_message(555, "привет", buttons))

        body = body_of(transport.requests[0])
        assert body["attachments"][0]["type"] == "inline_keyboard"
        assert body["attachments"][0]["payload"]["buttons"] == buttons

    def test_long_text_split_keeps_recipient_in_every_part(self, api):
        """Длинный текст уходит частями — получатель нужен в каждой."""
        client_api, transport = api
        run(client_api.send_message(555, "я" * 9000))

        assert len(transport.requests) > 1
        for request in transport.requests:
            assert query_of(request) == {"user_id": "555"}

    def test_buttons_only_on_last_part(self, api):
        client_api, transport = api
        buttons = [[{"type": "callback", "text": "Меню", "payload": "menu"}]]
        run(client_api.send_message(555, "я" * 9000, buttons))

        bodies = [body_of(r) for r in transport.requests]
        assert "attachments" not in bodies[0]
        assert "attachments" in bodies[-1]


class TestAnswerCallback:
    def test_callback_id_goes_to_query(self, api):
        client_api, transport = api
        run(client_api.answer_callback("cb-42"))

        request = transport.requests[0]
        assert urlparse(str(request.url)).path == "/answers"
        assert query_of(request) == {"callback_id": "cb-42"}

    def test_body_does_not_overwrite_original_message(self, api):
        """
        В теле /answers допустим только message, и он ЗАМЕНЯЕТ
        исходное сообщение. Пустое тело — просто подтверждение нажатия,
        карточка задания остаётся на месте.
        """
        client_api, transport = api
        run(client_api.answer_callback("cb-42"))

        assert body_of(transport.requests[0]) == {}


class TestEndpoints:
    def test_current_domain(self):
        """MAX перевёл ботов на platform-api2 — старый домен устарел."""
        from app.core.config import settings
        assert settings.MAX_API_BASE == "https://platform-api2.max.ru"

    def test_bot_and_outbox_use_same_domain(self):
        """
        Напоминания шлёт отдельный процесс своим кодом. Если домены
        разойдутся, половина сообщений будет уходить в никуда.
        """
        from app.bots import max_bot
        from app.core.config import settings
        assert max_bot.API_BASE == settings.MAX_API_BASE

    def test_token_in_header_not_query(self, api):
        """Передача токена через query-параметры больше не поддерживается."""
        client_api, transport = api
        run(client_api.send_message(555, "привет"))

        request = transport.requests[0]
        assert request.headers["Authorization"] == "test-token"
        assert "access_token" not in query_of(request)


class TestOutboxSender:
    """Очередь напоминаний повторяла ту же ошибку в своём коде."""

    def test_outbox_sends_user_id_in_query(self, monkeypatch):
        from app.workers import outbox

        captured = {}

        class FakeClient:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            async def post(self, url, headers=None, params=None, json=None):
                captured.update(url=url, headers=headers, params=params, json=json)
                return httpx.Response(200, json={})

        monkeypatch.setattr(outbox.settings, "MAX_BOT_TOKEN", "test-token")
        monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: FakeClient())

        run(outbox._send_max(777, "напоминание"))

        assert captured["params"] == {"user_id": 777}
        assert captured["json"] == {"text": "напоминание"}
        assert "recipient" not in captured["json"]
        assert captured["url"].startswith("https://platform-api2.max.ru")
