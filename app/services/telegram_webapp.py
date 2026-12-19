"""
app/services/telegram_webapp.py — вход в мини-приложение Telegram.

Мини-приложение открывается внутри мессенджера, и заново вводить
пароль группы там незачем: Telegram сам сообщает, кто открыл окно.
Но сообщает он это строкой в адресе, которую подделать проще всего
на свете, — поэтому строка приходит с подписью, и вся ценность
этого модуля в том, чтобы подпись проверить.

Порядок проверки задан Telegram и отклонений не терпит:

    secret = HMAC_SHA256(key="WebAppData", message=токен бота)
    hash   = HMAC_SHA256(key=secret, message=строка_проверки)

где строка_проверки — все поля, кроме hash и signature,
отсортированные по имени и склеенные через перевод строки.

Отдельно проверяется возраст: подписанная строка остаётся
действительной вечно, поэтому перехваченный однажды адрес пускал бы
в чужой аккаунт и через год. Срок жизни ограничен сутками.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from dataclasses import dataclass
from urllib.parse import parse_qsl

from app.core.clock import local_now
from app.core.compat import UTC
from app.core.logging_config import get_logger

log = get_logger("tg-webapp")

# Сутки: за это время окно мини-приложения точно успевает открыться,
# а украденная строка успевает протухнуть
MAX_AGE_SECONDS = 24 * 60 * 60


class InitDataError(Exception):
    """Строка не прошла проверку. Причина наружу не сообщается."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass
class WebAppUser:
    """Кто открыл мини-приложение — по данным Telegram."""
    telegram_id: int
    first_name: str = ""
    last_name: str = ""
    username: str = ""
    language_code: str = ""

    @property
    def display_name(self) -> str:
        full = " ".join(p for p in (self.first_name, self.last_name) if p)
        return full or self.username or f"Пользователь {self.telegram_id}"


def _check_string(pairs: list[tuple[str, str]]) -> str:
    """
    Строка, которую подписал Telegram.

    Исключаются hash (сама подпись) и signature (подпись Ed25519
    для сторонней проверки — в этот расчёт она не входит).
    """
    return "\n".join(
        f"{key}={value}"
        for key, value in sorted(pairs)
        if key not in ("hash", "signature")
    )


def verify_init_data(
    init_data: str,
    bot_token: str,
    *,
    max_age_seconds: int = MAX_AGE_SECONDS,
) -> WebAppUser:
    """
    Проверяет подпись и возвращает пользователя.

    Любая неудача — исключение. Отдавать наружу разные причины отказа
    нельзя: это подсказывало бы подбирающему, насколько он близок.
    """
    if not bot_token:
        raise InitDataError("токен бота не задан")
    if not init_data or len(init_data) > 8192:
        # Разумный предел: настоящая строка укладывается в пару сотен
        # байт, а без ограничения сюда можно прислать мегабайт
        raise InitDataError("пустая или слишком длинная строка")

    try:
        pairs = parse_qsl(init_data, keep_blank_values=True, strict_parsing=True)
    except ValueError:
        raise InitDataError("строка не разбирается") from None

    values = dict(pairs)
    received = values.get("hash", "")
    # Подпись обязана быть шестнадцатеричной строкой нужной длины:
    # compare_digest на не-ASCII поднимает TypeError, а это уже 500
    if len(received) != 64 or any(c not in "0123456789abcdefABCDEF"
                                  for c in received):
        raise InitDataError("подпись отсутствует или искажена")

    secret = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    expected = hmac.new(secret, _check_string(pairs).encode(),
                        hashlib.sha256).hexdigest()

    if not hmac.compare_digest(expected, received.lower()):
        raise InitDataError("подпись не совпала")

    # Возраст строки. auth_date — секунды Unix
    raw_date = values.get("auth_date", "")
    if not raw_date.isdigit():
        raise InitDataError("нет отметки времени")
    age = local_now().astimezone(UTC).timestamp() - int(raw_date)
    if age > max_age_seconds:
        raise InitDataError("строка устарела")
    # Небольшой запас вперёд: часы клиента могут спешить на минуту
    if age < -300:
        raise InitDataError("отметка времени из будущего")

    try:
        user = json.loads(values.get("user") or "{}")
    except (ValueError, TypeError):
        raise InitDataError("сведения о пользователе не разбираются") from None

    telegram_id = user.get("id")
    if not isinstance(telegram_id, int) or telegram_id <= 0:
        raise InitDataError("нет идентификатора пользователя")
    if user.get("is_bot"):
        raise InitDataError("вход от имени бота")

    def text(key: str) -> str:
        value = user.get(key)
        return value[:150] if isinstance(value, str) else ""

    return WebAppUser(
        telegram_id=telegram_id,
        first_name=text("first_name"),
        last_name=text("last_name"),
        username=text("username"),
        language_code=text("language_code"),
    )
