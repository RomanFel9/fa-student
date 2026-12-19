"""
app/core/logging_config.py — структурное логирование.

В production логи пишутся в формате JSON: их напрямую принимают
Loki, ELK, Datadog и другие системы сбора. В разработке — цветной
человекочитаемый вывод.

Каждая запись содержит request_id, что позволяет проследить
весь путь запроса через сервис по одному идентификатору.
"""

from __future__ import annotations

import logging
import sys
from contextvars import ContextVar
from typing import Any

import structlog

from app.core.config import settings

# Идентификатор запроса, доступный из любого места без явной передачи
request_id_ctx: ContextVar[str] = ContextVar("request_id", default="-")
user_id_ctx: ContextVar[str] = ContextVar("user_id", default="-")


def _add_request_context(logger, method_name, event_dict: dict[str, Any]) -> dict[str, Any]:
    """Добавляет request_id и user_id в каждую запись лога."""
    rid = request_id_ctx.get()
    uid = user_id_ctx.get()
    if rid and rid != "-":
        event_dict["request_id"] = rid
    if uid and uid != "-":
        event_dict["user_id"] = uid
    return event_dict


def _add_app_context(logger, method_name, event_dict: dict[str, Any]) -> dict[str, Any]:
    event_dict["service"] = "fa-student"
    event_dict["version"] = settings.APP_VERSION
    event_dict["env"] = settings.ENVIRONMENT
    return event_dict


class _RedactSecrets:
    """
    Вырезает чувствительные значения из логов.
    Пароли, токены и ключи не должны попадать в файлы логов —
    это требование и здравого смысла, и 152-ФЗ.
    """

    SENSITIVE_KEYS = {
        "password", "passwd", "pwd", "secret", "token", "access_token",
        "refresh_token", "authorization", "api_key", "secret_key",
        "bot_token", "x-admin-token", "x-editor-group", "x-teacher-token",
        "private_key", "vapid_private_key", "cookie", "set-cookie",
    }

    def __call__(self, logger, method_name, event_dict: dict[str, Any]) -> dict[str, Any]:
        for key in list(event_dict.keys()):
            if key.lower() in self.SENSITIVE_KEYS:
                event_dict[key] = "***"
            elif isinstance(event_dict[key], dict):
                event_dict[key] = self._redact_dict(event_dict[key])
        return event_dict

    def _redact_dict(self, d: dict) -> dict:
        return {
            k: ("***" if k.lower() in self.SENSITIVE_KEYS else v)
            for k, v in d.items()
        }


def configure_logging() -> None:
    """Настраивает structlog и стандартный logging единообразно."""

    processors: list = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        _add_request_context,
        _add_app_context,
        _RedactSecrets(),
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
        structlog.processors.UnicodeDecoder(),
    ]

    if settings.LOG_FORMAT == "json":
        processors.append(structlog.processors.JSONRenderer(ensure_ascii=False))
    else:
        processors.append(structlog.dev.ConsoleRenderer(colors=True))

    structlog.configure(
        processors=processors,
        wrapper_class=structlog.make_filtering_bound_logger(
            getattr(logging, settings.LOG_LEVEL)
        ),
        logger_factory=structlog.PrintLoggerFactory(file=sys.stdout),
        cache_logger_on_first_use=True,
    )

    # Стандартный logging направляем в тот же поток
    logging.basicConfig(
        format="%(message)s",
        stream=sys.stdout,
        level=getattr(logging, settings.LOG_LEVEL),
        force=True,
    )

    # Приглушаем избыточно болтливые библиотеки
    for noisy in ("httpx", "httpcore", "urllib3", "asyncio", "multipart"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    logging.getLogger("uvicorn.access").disabled = True  # свой access-лог


def get_logger(name: str = "app"):
    return structlog.get_logger(name)
