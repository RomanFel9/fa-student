"""
tests/test_client_ip.py — определение настоящего IP клиента.

Nginx в этом проекте использует `$proxy_add_x_forwarded_for`
(docker/proxy_params_fa) — он ДОПИСЫВАЕТ реальный адрес клиента
в конец заголовка X-Forwarded-For, а не заменяет его. Значение,
которое клиент прислал сам, остаётся первым в списке.

Раньше брался первый адрес — и это позволяло одним произвольным
заголовком обойти ограничение частоты входа (подбор пароля старосты)
и подделать IP в журнале аудита: перед каждым запросом достаточно
было сменить X-Forwarded-For на новое случайное значение.
"""
from __future__ import annotations

from starlette.requests import Request

from app.core.deps import get_client_ip


def _request(headers: dict[str, str], client_host: str | None = "127.0.0.1") -> Request:
    scope = {
        "type": "http",
        "headers": [
            (k.lower().encode(), v.encode()) for k, v in headers.items()
        ],
        "client": (client_host, 12345) if client_host else None,
    }
    return Request(scope)


class TestGetClientIp:
    def test_takes_last_address_appended_by_nginx(self):
        """
        Реальный вид заголовка после nginx: то, что прислал клиент,
        плюс его настоящий адрес в конце.
        """
        req = _request({"X-Forwarded-For": "1.2.3.4, 203.0.113.9"})
        assert get_client_ip(req) == "203.0.113.9"

    def test_spoofed_prefix_does_not_win(self):
        """
        Атакующий не может подменить определяемый IP, вписав
        перед настоящим адресом что угодно.
        """
        req = _request({"X-Forwarded-For": "9.9.9.9, 203.0.113.9"})
        assert get_client_ip(req) != "9.9.9.9"
        assert get_client_ip(req) == "203.0.113.9"

    def test_single_hop_still_works(self):
        """Без цепочки прокси (прямой запрос к nginx) — просто один адрес."""
        req = _request({"X-Forwarded-For": "203.0.113.9"})
        assert get_client_ip(req) == "203.0.113.9"

    def test_falls_back_to_x_real_ip(self):
        req = _request({"X-Real-IP": "203.0.113.9"})
        assert get_client_ip(req) == "203.0.113.9"

    def test_falls_back_to_direct_connection(self):
        req = _request({}, client_host="198.51.100.7")
        assert get_client_ip(req) == "198.51.100.7"

    def test_no_client_info_at_all(self):
        req = _request({}, client_host=None)
        assert get_client_ip(req) == "unknown"

    def test_length_is_capped(self):
        """Заголовок целиком приходит от клиента — не должен раздувать журнал."""
        req = _request({"X-Forwarded-For": "x" * 500})
        assert len(get_client_ip(req)) <= 45
