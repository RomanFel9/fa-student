"""
app/core/security.py — криптография, токены, разграничение доступа.

Основные решения:
  • Пароли хешируются Argon2id — победитель Password Hashing Competition,
    устойчив к атакам на GPU и ASIC. Соль генерируется автоматически.
  • Сессии на JWT: короткоживущий access-токен (30 мин) + refresh-токен (30 дней).
    Refresh хранится в БД и может быть отозван — в отличие от прежней схемы,
    где перехваченный заголовок давал доступ навсегда.
  • Каждый токен содержит jti (идентификатор), что позволяет отзывать
    конкретную сессию, не трогая остальные устройства пользователя.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import uuid
from datetime import datetime, timedelta
from enum import IntEnum
from typing import Any

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from app.core.compat import UTC
from app.core.config import settings

# ══════════════════════════════════════════════════════════════════
#  ХЕШИРОВАНИЕ ПАРОЛЕЙ
# ══════════════════════════════════════════════════════════════════

# Параметры подобраны так, чтобы одна проверка занимала ~50-100 мс
# на типовом сервере: достаточно быстро для пользователя и достаточно
# дорого для перебора.
_hasher = PasswordHasher(
    time_cost=3,          # число итераций
    memory_cost=65536,    # 64 МиБ памяти на хеш
    parallelism=4,
    hash_len=32,
    salt_len=16,
)


def hash_password(password: str) -> str:
    """Возвращает Argon2id-хеш со встроенной случайной солью."""
    if not password:
        raise ValueError("Пароль не может быть пустым")
    return _hasher.hash(password)


def verify_password(password: str, stored_hash: str) -> bool:
    """
    Проверяет пароль. Возвращает False при любой ошибке,
    не поднимая исключений наружу.
    """
    if not password or not stored_hash:
        return False
    try:
        _hasher.verify(stored_hash, password)
        return True
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False
    except Exception:
        return False


def needs_rehash(stored_hash: str) -> bool:
    """True, если хеш создан старыми параметрами и его стоит обновить."""
    try:
        return _hasher.check_needs_rehash(stored_hash)
    except Exception:
        return True


def is_legacy_sha256(stored_hash: str) -> bool:
    """
    Распознаёт хеши прежнего формата (unsalted SHA-256, 64 hex-символа).
    Нужно для «прозрачной» миграции: при первом успешном входе
    пароль перехешируется в Argon2id.
    """
    return (
        isinstance(stored_hash, str)
        and len(stored_hash) == 64
        and all(c in "0123456789abcdef" for c in stored_hash.lower())
    )


def verify_legacy_sha256(password: str, stored_hash: str) -> bool:
    """Проверка пароля против старого SHA-256 (только для миграции)."""
    calculated = hashlib.sha256(password.encode()).hexdigest()
    return hmac.compare_digest(calculated, stored_hash.lower())


# ══════════════════════════════════════════════════════════════════
#  РОЛИ И ПРАВА
# ══════════════════════════════════════════════════════════════════


class Role(IntEnum):
    """
    Числовые уровни позволяют сравнивать права оператором >=,
    что делает проверки читаемыми: `if user.role >= Role.DEPT_ADMIN`.
    """
    # Обучающемуся пароль больше не нужен: его личность подтверждает
    # Telegram, а учебную группу он выбирает сам в приложении.
    # Пароль остался там, где он что-то значит, — у старосты,
    # который заводит задания всей группе.
    STUDENT        = 10   # просмотр материалов своей группы
    EDITOR         = 20   # староста: добавление ДЗ своей группе
    TEACHER        = 30   # преподаватель: ДЗ всем своим группам
    DEPT_ADMIN     = 40   # заведующий кафедрой
    FACULTY_ADMIN  = 50   # деканат
    SUPERADMIN     = 100  # полный доступ

    @classmethod
    def from_string(cls, value: str) -> Role:
        mapping = {
            "student": cls.STUDENT,
            "editor": cls.EDITOR,
            "teacher": cls.TEACHER,
            "dept_admin": cls.DEPT_ADMIN,
            "faculty_admin": cls.FACULTY_ADMIN,
            "superadmin": cls.SUPERADMIN,
            "admin": cls.SUPERADMIN,
        }
        return mapping.get((value or "").lower(), cls.STUDENT)

    @property
    def slug(self) -> str:
        return {
            Role.STUDENT: "student",
            Role.EDITOR: "editor",
            Role.TEACHER: "teacher",
            Role.DEPT_ADMIN: "dept_admin",
            Role.FACULTY_ADMIN: "faculty_admin",
            Role.SUPERADMIN: "superadmin",
        }[self]

    @property
    def title(self) -> str:
        return {
            Role.STUDENT: "Обучающийся",
            Role.EDITOR: "Староста",
            Role.TEACHER: "Преподаватель",
            Role.DEPT_ADMIN: "Администратор кафедры",
            Role.FACULTY_ADMIN: "Администратор факультета",
            Role.SUPERADMIN: "Администратор системы",
        }[self]


# ══════════════════════════════════════════════════════════════════
#  JWT
# ══════════════════════════════════════════════════════════════════

class TokenError(Exception):
    """Токен отсутствует, повреждён, просрочен или отозван."""


def _now() -> datetime:
    return datetime.now(UTC)


def create_access_token(
    *,
    user_id: int,
    role: Role,
    group_id: int | None = None,
    faculty_id: int | None = None,
    department_id: int | None = None,
    extra: dict[str, Any] | None = None,
) -> tuple[str, str, datetime]:
    """
    Создаёт access-токен.
    Возвращает (токен, jti, момент истечения).
    """
    jti = uuid.uuid4().hex
    expires = _now() + timedelta(minutes=settings.ACCESS_TOKEN_TTL_MINUTES)
    payload: dict[str, Any] = {
        "sub": str(user_id),
        "typ": "access",
        "role": int(role),
        "role_slug": role.slug,
        "gid": group_id,
        "fid": faculty_id,
        "did": department_id,
        "jti": jti,
        "iat": int(_now().timestamp()),
        "exp": int(expires.timestamp()),
        "iss": settings.JWT_ISSUER,
    }
    if extra:
        payload.update(extra)
    token = jwt.encode(payload, settings.SECRET_KEY, algorithm=settings.JWT_ALGORITHM)
    return token, jti, expires


def create_refresh_token(*, user_id: int) -> tuple[str, str, datetime]:
    """
    Создаёт refresh-токен.
    Возвращает (токен, jti, момент истечения).
    jti сохраняется в БД — по нему сессию можно отозвать.
    """
    jti = uuid.uuid4().hex
    expires = _now() + timedelta(days=settings.REFRESH_TOKEN_TTL_DAYS)
    payload = {
        "sub": str(user_id),
        "typ": "refresh",
        "jti": jti,
        "iat": int(_now().timestamp()),
        "exp": int(expires.timestamp()),
        "iss": settings.JWT_ISSUER,
    }
    token = jwt.encode(payload, settings.SECRET_KEY, algorithm=settings.JWT_ALGORITHM)
    return token, jti, expires


def decode_token(token: str, *, expected_type: str = "access") -> dict[str, Any]:
    """
    Разбирает и проверяет токен.
    Поднимает TokenError с понятным сообщением при любой проблеме.
    """
    if not token:
        raise TokenError("Токен не передан")
    try:
        payload = jwt.decode(
            token,
            settings.SECRET_KEY,
            algorithms=[settings.JWT_ALGORITHM],
            issuer=settings.JWT_ISSUER,
            options={"require": ["exp", "iat", "sub", "jti"]},
        )
    except jwt.ExpiredSignatureError:
        raise TokenError("Срок действия токена истёк") from None
    except jwt.InvalidIssuerError:
        raise TokenError("Неверный издатель токена") from None
    except jwt.InvalidTokenError as exc:
        raise TokenError(f"Некорректный токен: {exc}") from None

    if payload.get("typ") != expected_type:
        raise TokenError(
            f"Ожидался токен типа «{expected_type}», получен «{payload.get('typ')}»"
        )
    return payload


def hash_token(token: str) -> str:
    """
    SHA-256 от токена для хранения в БД.
    Сам refresh-токен в базе не хранится: при утечке дампа
    злоумышленник не сможет восстановить действующие сессии.
    """
    return hashlib.sha256(token.encode()).hexdigest()


# ══════════════════════════════════════════════════════════════════
#  ПРОЧИЕ УТИЛИТЫ
# ══════════════════════════════════════════════════════════════════

# Символы без визуально неразличимых пар: исключены 0/O, 1/l/I, 5/S, 8/B, 2/Z, 6/G
_SAFE_ALPHABET = "abcdefhjkmnpqrstuvwxyACDEFHJKLMNPQRTUVWXY34679"


def generate_password(length: int = 12) -> str:
    """Генерирует пароль, который можно продиктовать по телефону."""
    return "".join(secrets.choice(_SAFE_ALPHABET) for _ in range(length))


def calendar_feed_id(group_id: int) -> str:
    """
    Неугадываемый идентификатор календарной ленты группы.

    Ленту нельзя защитить заголовком Authorization: календарные
    приложения обновляют её сами и заголовков не передают. Раньше
    адрес состоял из названия группы — а названия строятся по системе
    (БАиА25-1, БАиА25-2, ПИ25-1), то есть перебираются за минуты.
    Любой человек из интернета читал задания любой группы вместе
    с описаниями.

    Подпись выводится из SECRET_KEY, поэтому хранить её не нужно,
    а смена ключа делает все прежние ссылки недействительными.
    """
    payload = f"calendar:{group_id}".encode()
    digest = hmac.new(settings.SECRET_KEY.encode(), payload,
                      hashlib.sha256).hexdigest()[:32]
    return f"{group_id}-{digest}"


def resolve_calendar_feed_id(feed_id: str) -> int | None:
    """Возвращает идентификатор группы, если подпись верна."""
    raw, _, signature = (feed_id or "").partition("-")
    if not raw.isdigit():
        return None
    # Форма подписи проверяется до сравнения: hmac.compare_digest
    # на строке с не-ASCII поднимает TypeError, и запрос с кириллицей
    # в адресе отвечал бы кодом 500 вместо «не найдено»
    if len(signature) != 32 or any(c not in "0123456789abcdef" for c in signature):
        return None
    group_id = int(raw)
    expected = calendar_feed_id(group_id).partition("-")[2]
    # Сравнение за постоянное время: посимвольное позволяло бы
    # подбирать подпись по времени ответа
    if not hmac.compare_digest(signature, expected):
        return None
    return group_id


def generate_invite_code(length: int = 24) -> str:
    """Криптостойкий код приглашения для URL."""
    return secrets.token_urlsafe(length)


def constant_time_compare(a: str, b: str) -> bool:
    """Сравнение строк за постоянное время (защита от timing-атак)."""
    return hmac.compare_digest((a or "").encode(), (b or "").encode())
