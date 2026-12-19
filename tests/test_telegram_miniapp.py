"""
tests/test_telegram_miniapp.py — вход в мини-приложение Telegram.

Мини-приложение пускает без пароля, поэтому вся его безопасность
держится на подписи, которую присылает мессенджер. Здесь проверяется,
что подделать её нельзя ни одним из очевидных способов, и что
подтверждение личности в Telegram само по себе не открывает доступ
к системе университета.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from urllib.parse import urlencode

import pytest

import app.models as M
from app.core.security import Role
from app.services.telegram_webapp import InitDataError, verify_init_data

TOKEN = "123456:test-token"   # тот же, что в conftest


def make_init_data(user: dict | None = None, *, token: str = TOKEN,
                   auth_date: int | None = None,
                   extra: dict | None = None) -> str:
    """Собирает строку так же, как это делает Telegram."""
    user = user or {"id": 5001, "first_name": "Вова", "username": "vova"}
    fields = {
        "auth_date": str(auth_date if auth_date is not None else int(time.time())),
        "query_id": "AAHdF6IQAAAAAN0XohDhrOrc",
        "user": json.dumps(user, ensure_ascii=False, separators=(",", ":")),
    }
    fields.update(extra or {})
    check = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    fields["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urlencode(fields)


# ══════════════════════════════════════════════════════════════════
#  ПРОВЕРКА ПОДПИСИ
# ══════════════════════════════════════════════════════════════════

class TestSignature:
    def test_valid_data_accepted(self):
        who = verify_init_data(make_init_data(), TOKEN)
        assert who.telegram_id == 5001
        assert who.display_name == "Вова"

    def test_tampered_user_id_rejected(self):
        """Главная угроза: подменить чужой идентификатор."""
        data = make_init_data({"id": 5001, "first_name": "Вова"})
        forged = data.replace("5001", "5002")
        assert forged != data
        with pytest.raises(InitDataError):
            verify_init_data(forged, TOKEN)

    def test_signature_from_other_token_rejected(self):
        data = make_init_data(token="999:чужой-токен")
        with pytest.raises(InitDataError):
            verify_init_data(data, TOKEN)

    def test_missing_hash_rejected(self):
        with pytest.raises(InitDataError):
            verify_init_data("auth_date=1&user=%7B%22id%22%3A1%7D", TOKEN)

    @pytest.mark.parametrize("bad_hash", [
        "", "abc", "z" * 64, "ы" * 64, "0" * 63, "0" * 65,
    ])
    def test_malformed_hash_rejected(self, bad_hash):
        """
        Кириллица в подписи не должна ронять сервер: compare_digest
        на не-ASCII поднимает TypeError, а это ответ 500 вместо отказа.
        """
        data = make_init_data()
        base = data.rsplit("&hash=", 1)[0]
        with pytest.raises(InitDataError):
            verify_init_data(f"{base}&hash={bad_hash}", TOKEN)

    def test_stale_data_rejected(self):
        """Подписанная строка действительна вечно — ограничиваем сами."""
        old = int(time.time()) - 48 * 3600
        with pytest.raises(InitDataError):
            verify_init_data(make_init_data(auth_date=old), TOKEN)

    def test_fresh_data_within_window_accepted(self):
        recent = int(time.time()) - 3600
        assert verify_init_data(make_init_data(auth_date=recent),
                                TOKEN).telegram_id == 5001

    def test_future_timestamp_rejected(self):
        ahead = int(time.time()) + 3600
        with pytest.raises(InitDataError):
            verify_init_data(make_init_data(auth_date=ahead), TOKEN)

    def test_small_clock_skew_tolerated(self):
        # Часы телефона спешат на минуту — это не повод не пускать
        ahead = int(time.time()) + 60
        assert verify_init_data(make_init_data(auth_date=ahead), TOKEN)

    def test_bot_account_rejected(self):
        data = make_init_data({"id": 42, "first_name": "Бот", "is_bot": True})
        with pytest.raises(InitDataError):
            verify_init_data(data, TOKEN)

    def test_empty_token_rejected(self):
        """Без токена подпись проверить нечем — пускать нельзя."""
        with pytest.raises(InitDataError):
            verify_init_data(make_init_data(), "")

    def test_oversized_input_rejected(self):
        with pytest.raises(InitDataError):
            verify_init_data("a=" + "x" * 9000, TOKEN)

    def test_signature_field_excluded_from_check_string(self):
        """
        Поле signature в расчёт подписи не входит: Telegram добавил
        его позже, и включение сломало бы проверку у новых клиентов.
        """
        data = make_init_data()
        assert verify_init_data(data + "&signature=abc", TOKEN).telegram_id == 5001


# ══════════════════════════════════════════════════════════════════
#  ЭНДПОИНТ ВХОДА
# ══════════════════════════════════════════════════════════════════

class TestLoginEndpoint:
    def test_linked_account_gets_tokens(self, client, db):
        group = M.Group(name="БАиА25-1", is_active=True)
        db.add(group)
        db.flush()
        db.add(M.User(display_name="Вова", role=int(Role.STUDENT),
                      group_id=group.id, telegram_id=5001))
        db.commit()

        response = client.post("/api/v2/auth/telegram",
                               json={"init_data": make_init_data()})
        assert response.status_code == 200
        body = response.json()
        assert body["access_token"]
        assert body["user"]["group_name"] == "БАиА25-1"

    def test_unknown_account_gets_student_role(self, client, db):
        """
        Незнакомый аккаунт заводится сам, без пароля группы.

        Пароль защищал список заданий, но платили за него все:
        человек не мог открыть приложение, пока не найдёт старосту.
        Теперь личность подтверждает Telegram, а группу человек
        выбирает сам — добавляя её расписание.
        """
        response = client.post("/api/v2/auth/telegram",
                               json={"init_data": make_init_data()})
        assert response.status_code == 200
        body = response.json()
        assert body["access_token"]
        assert body["user"]["role"] == "student"
        assert body["user"]["group_id"] is None

        created = db.query(M.User).filter(M.User.telegram_id == 5001).first()
        assert created is not None and created.is_active

    def test_forged_data_refused(self, client, db):
        db.add(M.User(display_name="Вова", role=int(Role.STUDENT),
                      telegram_id=5001))
        db.commit()
        forged = make_init_data(token="подделка")
        response = client.post("/api/v2/auth/telegram",
                               json={"init_data": forged})
        assert response.status_code == 401

    def test_inactive_account_refused(self, client, db):
        db.add(M.User(display_name="Вова", role=int(Role.STUDENT),
                      telegram_id=5001, is_active=False))
        db.commit()
        response = client.post("/api/v2/auth/telegram",
                               json={"init_data": make_init_data()})
        assert response.status_code == 403

    def test_anonymized_account_is_not_recreated(self, client, db):
        """Удалённые по 152-ФЗ данные не должны воскресать входом."""
        db.add(M.User(display_name="Удалён", role=int(Role.STUDENT),
                      telegram_id=5001, is_anonymized=True))
        db.commit()
        response = client.post("/api/v2/auth/telegram",
                               json={"init_data": make_init_data()})
        assert response.status_code == 403

    def test_issued_token_works(self, client, db):
        db.add(M.User(display_name="Вова", role=int(Role.STUDENT),
                      telegram_id=5001))
        db.commit()
        token = client.post("/api/v2/auth/telegram",
                            json={"init_data": make_init_data()}
                            ).json()["access_token"]
        me = client.get("/api/v2/auth/me",
                        headers={"Authorization": f"Bearer {token}"})
        assert me.status_code == 200
        assert me.json()["display_name"] == "Вова"


# ══════════════════════════════════════════════════════════════════
#  ЗАГОЛОВКИ И ССЫЛКА
# ══════════════════════════════════════════════════════════════════

class TestFraming:
    def test_html_allows_telegram_frame(self, client):
        response = client.get("/")
        csp = response.headers.get("Content-Security-Policy", "")
        if response.headers.get("content-type", "").startswith("text/html"):
            assert "web.telegram.org" in csp
            assert "telegram.org" in csp.split("script-src")[1].split(";")[0]
            # Перечислить источники X-Frame-Options не умеет, поэтому
            # для страницы он снимается, а запрет держит frame-ancestors
            assert "X-Frame-Options" not in response.headers

    def test_api_still_forbids_framing(self, client):
        response = client.get("/api/version")
        assert response.headers.get("X-Frame-Options") == "SAMEORIGIN"
        assert "frame-ancestors 'self';" in \
            response.headers.get("Content-Security-Policy", "")

    def test_api_script_src_stays_strict(self, client):
        csp = client.get("/api/version").headers.get("Content-Security-Policy", "")
        assert "telegram.org" not in csp


class TestMiniappUrl:
    @pytest.mark.parametrize("url,expected", [
        ("https://fa.example.ru", "https://fa.example.ru"),
        ("https://fa.example.ru/", "https://fa.example.ru"),
        ("http://fa.example.ru", ""),          # Telegram требует https
        ("http://localhost:8000", ""),
        ("https://localhost:8000", ""),        # https, но недоступен снаружи
        ("https://127.0.0.1", ""),
        ("", ""),
    ])
    def test_only_public_https_accepted(self, url, expected, monkeypatch):
        from app.bots import telegram_bot as TB
        from app.core.config import settings

        monkeypatch.setattr(settings, "PUBLIC_BASE_URL", url)
        assert TB.miniapp_url() == expected

    def test_button_absent_without_public_url(self, monkeypatch):
        from app.bots import telegram_bot as TB
        from app.core.config import settings

        monkeypatch.setattr(settings, "PUBLIC_BASE_URL", "http://localhost:8000")
        assert TB.webapp_button() is None
