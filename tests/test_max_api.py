"""
Тесты клиента MAX API.

Проверяют поведение при сбоях внешнего сервиса: таймауты, ошибки 5xx,
превышение лимитов, некорректные ответы. Всё это неизбежно случится
в эксплуатации, и бот не должен от этого падать.
"""
import asyncio

import httpx

from app.bots.max_bot import MaxAPI, _chunk


def run(coro):
    return asyncio.run(coro)


class FakeTransport(httpx.AsyncBaseTransport):
    """Подменяет сеть: отдаёт заранее заданные ответы."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []

    async def handle_async_request(self, request):
        self.requests.append(request)
        item = self.responses.pop(0) if self.responses else httpx.Response(200, json={})
        if isinstance(item, Exception):
            raise item
        return item


def api_with(responses):
    api = MaxAPI("test-token")
    transport = FakeTransport(responses)
    api._client = httpx.AsyncClient(
        base_url="https://platform-api.max.ru",
        headers={"Authorization": "test-token"},
        transport=transport,
    )
    return api, transport


class TestRequestHandling:
    def test_successful_response(self):
        api, _ = api_with([httpx.Response(200, json={"ok": True})])
        assert run(api.request("GET", "/me")) == {"ok": True}

    def test_empty_body_returns_dict(self):
        api, _ = api_with([httpx.Response(200, content=b"")])
        assert run(api.request("GET", "/x")) == {}

    def test_client_error_returns_empty_not_raises(self):
        """Ошибка 4xx не должна ронять цикл опроса."""
        api, _ = api_with([httpx.Response(400, json={"error": "bad"})])
        assert run(api.request("POST", "/messages")) == {}

    def test_server_error_is_retried(self):
        api, transport = api_with([
            httpx.Response(500),
            httpx.Response(500),
            httpx.Response(200, json={"ok": True}),
        ])
        assert run(api.request("GET", "/updates")) == {"ok": True}
        assert len(transport.requests) == 3

    def test_server_error_gives_up_after_retries(self):
        api, transport = api_with([httpx.Response(503)] * 5)
        assert run(api.request("GET", "/updates")) == {}
        assert len(transport.requests) <= 3

    def test_timeout_is_retried(self):
        api, transport = api_with([
            httpx.TimeoutException("timeout"),
            httpx.Response(200, json={"ok": True}),
        ])
        assert run(api.request("GET", "/updates")) == {"ok": True}

    def test_persistent_timeout_returns_empty(self):
        api, _ = api_with([httpx.TimeoutException("t")] * 5)
        assert run(api.request("GET", "/updates")) == {}

    def test_network_failure_does_not_raise(self):
        api, _ = api_with([httpx.ConnectError("нет сети")])
        assert run(api.request("GET", "/me")) == {}

    def test_malformed_json_does_not_raise(self):
        api, _ = api_with([httpx.Response(200, content="не json".encode())])
        assert run(api.request("GET", "/me")) == {}


class TestRateLimit:
    def test_waits_and_retries(self, monkeypatch):
        slept = []

        async def fake_sleep(seconds):
            slept.append(seconds)

        monkeypatch.setattr(asyncio, "sleep", fake_sleep)
        api, transport = api_with([
            httpx.Response(429, headers={"Retry-After": "3"}),
            httpx.Response(200, json={"ok": True}),
        ])
        assert run(api.request("POST", "/messages")) == {"ok": True}
        assert 3 in slept, "не учтён заголовок Retry-After"

    def test_missing_retry_after_uses_default(self, monkeypatch):
        slept = []

        async def fake_sleep(seconds):
            slept.append(seconds)

        monkeypatch.setattr(asyncio, "sleep", fake_sleep)
        api, _ = api_with([httpx.Response(429), httpx.Response(200, json={})])
        run(api.request("POST", "/messages"))
        assert slept, "пауза после 429 не сделана"


class TestSendMessage:
    def test_single_message(self):
        api, transport = api_with([httpx.Response(200, json={"mid": "1"})])
        run(api.send_message(42, "Короткий текст"))
        assert len(transport.requests) == 1

    def test_long_text_split_into_parts(self):
        long_text = "строка текста\n" * 500
        parts = len(_chunk(long_text))
        api, transport = api_with([httpx.Response(200, json={})] * (parts + 2))
        run(api.send_message(42, long_text))
        assert len(transport.requests) == parts > 1

    def test_buttons_attached_only_to_last_part(self):
        import json

        long_text = "строка\n" * 500
        parts = len(_chunk(long_text))
        api, transport = api_with([httpx.Response(200, json={})] * (parts + 2))
        run(api.send_message(42, long_text, [[{"type": "callback",
                                               "text": "Кнопка", "payload": "x"}]]))
        bodies = [json.loads(r.content) for r in transport.requests]
        with_buttons = [i for i, b in enumerate(bodies) if "attachments" in b]
        assert with_buttons == [len(bodies) - 1], (
            "кнопки должны прикрепляться только к последнему сообщению"
        )

    def test_empty_text_does_not_crash(self):
        api, transport = api_with([httpx.Response(200, json={})])
        run(api.send_message(42, ""))
        assert len(transport.requests) == 1


class TestUpdates:
    def test_marker_passed_as_parameter(self):
        api, transport = api_with([httpx.Response(200, json={"updates": []})])
        run(api.get_updates(marker=12345))
        assert "marker=12345" in str(transport.requests[0].url)

    def test_first_call_without_marker(self):
        api, transport = api_with([httpx.Response(200, json={"updates": []})])
        run(api.get_updates())
        assert "marker" not in str(transport.requests[0].url)

    def test_failure_returns_none(self):
        """
        При сбое возвращается None, а не пустой словарь: цикл опроса
        должен отличать «сервер не ответил» от «событий нет»,
        иначе он не сделает паузу и забьёт API запросами.
        """
        api, _ = api_with([httpx.ConnectError("нет сети")])
        assert run(api.get_updates()) is None

    def test_empty_updates_is_not_failure(self):
        api, _ = api_with([httpx.Response(200, json={"updates": [], "marker": 5})])
        result = run(api.get_updates())
        assert result is not None and result["marker"] == 5


class TestClientLifecycle:
    def test_client_is_reused(self):
        """Повторное создание соединения на каждый запрос тратило бы время на TLS."""
        api, transport = api_with([httpx.Response(200, json={})] * 3)
        first = run(api._get_client())
        run(api.request("GET", "/a"))
        second = run(api._get_client())
        assert first is second

    def test_close_is_idempotent(self):
        api, _ = api_with([])
        run(api.close())
        run(api.close())

    def test_client_recreated_after_close(self):
        api, _ = api_with([httpx.Response(200, json={})])
        run(api.close())
        client = run(api._get_client())
        assert not client.is_closed
