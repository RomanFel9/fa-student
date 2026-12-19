"""
app/core/clock.py — текущее время в часовом поясе университета.

Зависеть от часового пояса машины нельзя: контейнеры обычно работают
по UTC, и «сегодня» в расписании сдвинулось бы на три часа. Пояс задан
настройкой TIMEZONE и одинаков для планировщика, ботов и расписания —
иначе «пары на сегодня» в боте и напоминание в 18:00 разъехались бы.
"""

from __future__ import annotations

from datetime import date, datetime

from app.core.compat import UTC
from app.core.config import settings
from app.core.logging_config import get_logger

log = get_logger("clock")


def local_now() -> datetime:
    """Текущее время по TIMEZONE. При неизвестном поясе — UTC."""
    from zoneinfo import ZoneInfo

    try:
        return datetime.now(ZoneInfo(settings.TIMEZONE))
    except Exception:
        log.warning("Часовой пояс недоступен, используется UTC",
                    timezone=settings.TIMEZONE)
        return datetime.now(UTC)


def local_today() -> date:
    return local_now().date()


def naive_local_now() -> datetime:
    """
    То же время, но без сведений о поясе.

    Занятия из ruz.fa.ru приходят без пояса, и сравнивать их с временем,
    у которого пояс есть, Python не даёт: TypeError посреди диалога.
    """
    return local_now().replace(tzinfo=None)
