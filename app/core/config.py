"""
app/core/config.py — типизированная конфигурация приложения.

Все настройки читаются из переменных окружения или файла .env и
валидируются при старте. Приложение не запустится с небезопасными
значениями в production — это осознанное решение: лучше упасть при
деплое, чем работать со слабыми секретами.
"""

from __future__ import annotations

import secrets
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=BASE_DIR / ".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # ── Окружение ────────────────────────────────────────────────
    ENVIRONMENT: Literal["development", "staging", "production"] = "development"
    DEBUG: bool = False
    APP_NAME: str = "ФА Студент"
    APP_VERSION: str = "2.0.0"

    # ── Безопасность ─────────────────────────────────────────────
    SECRET_KEY: str = Field(
        default="",
        description="Ключ подписи JWT. Минимум 32 символа. "
                    "Сгенерировать: python -c \"import secrets;print(secrets.token_urlsafe(48))\"",
    )
    ACCESS_TOKEN_TTL_MINUTES: int = 30
    REFRESH_TOKEN_TTL_DAYS: int = 30
    JWT_ALGORITHM: str = "HS256"
    JWT_ISSUER: str = "fa-student"

    # Пароль первичного суперадминистратора (используется только при
    # первом запуске для создания учётной записи, далее хранится хеш)
    BOOTSTRAP_ADMIN_PASSWORD: str = ""
    BOOTSTRAP_ADMIN_LOGIN: str = "admin"

    # ── База данных ──────────────────────────────────────────────
    DATABASE_URL: str = f"sqlite:///{(BASE_DIR / 'data' / 'fa_student.db').as_posix()}"
    DB_POOL_SIZE: int = 20
    DB_MAX_OVERFLOW: int = 40
    DB_POOL_RECYCLE_SECONDS: int = 1800
    DB_ECHO: bool = False

    # ── Кэш и ограничение частоты ────────────────────────────────
    REDIS_URL: str | None = None          # None → in-memory fallback
    CACHE_TTL_RUZ_SECONDS: int = 600
    RATE_LIMIT_LOGIN_PER_MINUTE: int = 10
    RATE_LIMIT_API_PER_MINUTE: int = 300
    LOGIN_MAX_FAILURES: int = 5
    LOGIN_LOCKOUT_MINUTES: int = 15

    # ── Файлы ────────────────────────────────────────────────────
    DATA_DIR: Path = BASE_DIR / "data"
    WEB_DIR: str = "web"          # каталог с файлами интерфейса
    MAX_UPLOAD_BYTES: int = 20 * 1024 * 1024
    MAX_FILES_PER_ITEM: int = 10
    ALLOWED_UPLOAD_EXTENSIONS: Annotated[list[str], NoDecode] = [
        ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx",
        ".odt", ".ods", ".odp", ".rtf",
        ".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".heic",
        ".zip", ".rar", ".7z", ".tar", ".gz",
        ".txt", ".csv", ".md",
        ".mp3", ".mp4", ".mov", ".wav",
    ]

    # ── Сеть ─────────────────────────────────────────────────────
    CORS_ORIGINS:  Annotated[list[str], NoDecode] = ["*"]
    TRUSTED_HOSTS: Annotated[list[str], NoDecode] = ["*"]
    TIMEZONE: str = "Europe/Moscow"   # часовой пояс университета
    # ── Утренняя рассылка расписания ─────────────────────────────
    # Работает только при запущенных фоновых процессах (run.py all).
    # Сообщение уходит, лишь если на сегодня есть занятия: «пар нет»
    # каждое воскресенье — навязчивость, а не забота.
    MORNING_DIGEST_ENABLED: bool = False
    MORNING_DIGEST_HOUR: int = 7      # час по TIMEZONE

    # Корневые сертификаты Минцифры: ими подписаны platform-api2.max.ru
    # и ruz.fa.ru, а в наборе certifi их нет. Подробности — в app/core/tls.py.
    CERTS_DIR: Path = BASE_DIR / "certs"
    EXTRA_CA_BUNDLE: str | None = None   # путь к .pem, если он лежит отдельно

    # MAX перевёл ботов с platform-api.max.ru на platform-api2.max.ru.
    # Вынесено в настройки: домен нужен и боту, и очереди напоминаний,
    # а задаваться должен в одном месте.
    MAX_API_BASE: str = "https://platform-api2.max.ru"
    RUZ_BASE_URL: str = "https://ruz.fa.ru"
    RUZ_TIMEOUT_SECONDS: int = 25
    RUZ_RETRIES: int = 3

    # ── Автоматическая загрузка групп из расписания ───────────────
    # Планировщик раз в неделю забирает список групп с ruz.fa.ru.
    # Новым группам выпускаются пароли; в базе от них остаются только
    # хеши, поэтому выгрузка в RUZ_SYNC_EXPORT_DIR — единственный
    # способ их узнать. Без успешной записи файла синхронизация
    # откатывается, иначе появились бы группы, в которые не войти.
    RUZ_SYNC_ENABLED: bool = False
    RUZ_SYNC_WEEKDAY: int = 6         # 0 — понедельник, 6 — воскресенье
    RUZ_SYNC_HOUR: int = 4            # час по TIMEZONE
    RUZ_SYNC_WITH_TEACHERS: bool = True
    RUZ_SYNC_EXPORT_DIR: Path = BASE_DIR / "data" / "ruz_sync"

    # ── Наблюдаемость ────────────────────────────────────────────
    LOG_LEVEL: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    LOG_FORMAT: Literal["json", "console"] = "json"
    METRICS_ENABLED: bool = True
    SENTRY_DSN: str | None = None

    # ── Интеграции ───────────────────────────────────────────────
    TELEGRAM_BOT_TOKEN: str | None = None
    TELEGRAM_ADMIN_ID: int | None = None
    # Мини-приложение открывается в веб-версии Telegram внутри кадра.
    # Разрешение выдано точечно и только странице интерфейса: запреты
    # на встраивание всего остального остаются в силе
    TELEGRAM_MINIAPP: bool = True
    MAX_BOT_TOKEN: str | None = None
    MAX_ADMIN_ID: int | None = None
    PUBLIC_BASE_URL: str = "http://localhost:8000"

    VAPID_PUBLIC_KEY: str | None = None
    VAPID_PRIVATE_KEY: str | None = None
    VAPID_CONTACT_EMAIL: str = "academy@fa.ru"

    # ── Производные свойства ─────────────────────────────────────

    @property
    def is_production(self) -> bool:
        return self.ENVIRONMENT == "production"

    @property
    def is_sqlite(self) -> bool:
        return self.DATABASE_URL.startswith("sqlite")

    @property
    def homework_dir(self) -> Path:
        return self.DATA_DIR / "homework_files"

    @property
    def material_dir(self) -> Path:
        return self.DATA_DIR / "material_files"

    @property
    def backup_dir(self) -> Path:
        return self.DATA_DIR / "backups"

    # ── Валидация ────────────────────────────────────────────────

    @field_validator("SECRET_KEY")
    @classmethod
    def _validate_secret(cls, v: str) -> str:
        # В dev допускаем пустое значение — сгенерируем эфемерный ключ.
        # Для production проверка ниже, в _validate_production.
        return v

    @field_validator("CORS_ORIGINS", "TRUSTED_HOSTS", "ALLOWED_UPLOAD_EXTENSIONS", mode="before")
    @classmethod
    def _split_csv(cls, v):
        """
        Принимает как список через запятую (CORS_ORIGINS=https://a.ru,https://b.ru),
        так и JSON-массив (CORS_ORIGINS=["https://a.ru"]).
        """
        if isinstance(v, str):
            raw = v.strip()
            if raw.startswith("["):
                import json
                try:
                    parsed = json.loads(raw)
                    if isinstance(parsed, list):
                        return [str(x).strip() for x in parsed if str(x).strip()]
                except json.JSONDecodeError:
                    pass
            return [item.strip() for item in raw.split(",") if item.strip()]
        return v

    @model_validator(mode="after")
    def _validate_production(self):
        # Гарантируем наличие ключа подписи
        if not self.SECRET_KEY:
            if self.is_production:
                raise ValueError(
                    "SECRET_KEY обязателен в production.\n"
                    "Сгенерируйте: python -c \"import secrets;print(secrets.token_urlsafe(48))\"\n"
                    "и добавьте в .env строкой SECRET_KEY=..."
                )
            # Эфемерный ключ для разработки: при перезапуске сессии сбрасываются
            object.__setattr__(self, "SECRET_KEY", secrets.token_urlsafe(48))

        if self.is_production:
            problems: list[str] = []

            if len(self.SECRET_KEY) < 32:
                problems.append("SECRET_KEY короче 32 символов")
            if self.DEBUG:
                problems.append("DEBUG=true недопустим в production")
            if self.CORS_ORIGINS == ["*"]:
                problems.append(
                    "CORS_ORIGINS='*' небезопасен — укажите домены явно, "
                    "например CORS_ORIGINS=https://student.fa.ru"
                )
            if self.TRUSTED_HOSTS == ["*"]:
                problems.append(
                    "TRUSTED_HOSTS='*' небезопасен — укажите домены явно"
                )
            if self.is_sqlite:
                problems.append(
                    "SQLite не предназначен для production. "
                    "Укажите DATABASE_URL=postgresql+psycopg://user:pass@host:5432/db"
                )
            weak = {"", "admin", "password", "changeme", "fa_admin_2025", "123456"}
            if self.BOOTSTRAP_ADMIN_PASSWORD.lower() in weak:
                problems.append("BOOTSTRAP_ADMIN_PASSWORD слишком простой или не задан")
            elif len(self.BOOTSTRAP_ADMIN_PASSWORD) < 12:
                problems.append("BOOTSTRAP_ADMIN_PASSWORD короче 12 символов")

            if problems:
                raise ValueError(
                    "Конфигурация непригодна для production:\n  - "
                    + "\n  - ".join(problems)
                )

        # Создаём рабочие каталоги
        for path in (self.DATA_DIR, self.homework_dir, self.material_dir, self.backup_dir):
            path.mkdir(parents=True, exist_ok=True)

        return self


@lru_cache
def get_settings() -> Settings:
    """Singleton настроек. lru_cache гарантирует единственный разбор .env."""
    return Settings()


settings = get_settings()
