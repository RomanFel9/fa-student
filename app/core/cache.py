"""
app/core/cache.py — кэш и ограничение частоты запросов.

Работает через Redis, если он доступен, иначе автоматически
переключается на локальный кэш в памяти. Это позволяет запустить
проект на одном сервере без Redis и масштабировать его позже,
не меняя код.

Важно: при нескольких воркерах Gunicorn лимиты корректны только
с Redis — счётчики в памяти у каждого процесса свои.
"""

from __future__ import annotations

import json
import time
from threading import Lock
from typing import Any

from app.core.config import settings
from app.core.logging_config import get_logger

log = get_logger("cache")

_redis = None
_redis_available = False

if settings.REDIS_URL:
    try:
        import redis as _redis_lib

        _redis = _redis_lib.from_url(
            settings.REDIS_URL,
            decode_responses=True,
            socket_connect_timeout=3,
            socket_timeout=3,
            retry_on_timeout=True,
            health_check_interval=30,
        )
        _redis.ping()
        _redis_available = True
        log.info("Redis подключён", url=settings.REDIS_URL.split("@")[-1])
    except Exception as exc:
        log.warning("Redis недоступен, используется кэш в памяти", error=str(exc))
        _redis = None


class _MemoryCache:
    """Потокобезопасный кэш в памяти с вытеснением по времени жизни."""

    def __init__(self, max_entries: int = 10_000):
        self._data: dict[str, tuple[Any, float]] = {}
        self._lock = Lock()
        self._max = max_entries

    def get(self, key: str) -> Any | None:
        with self._lock:
            entry = self._data.get(key)
            if entry is None:
                return None
            value, expires_at = entry
            if expires_at and time.time() > expires_at:
                self._data.pop(key, None)
                return None
            return value

    def set(self, key: str, value: Any, ttl: int | None = None) -> None:
        with self._lock:
            if len(self._data) >= self._max:
                now = time.time()
                expired = [k for k, (_, e) in self._data.items() if e and now > e]
                for k in expired:
                    self._data.pop(k, None)
                if len(self._data) >= self._max:
                    for k in list(self._data)[: self._max // 10]:
                        self._data.pop(k, None)
            self._data[key] = (value, time.time() + ttl if ttl else 0)

    def delete(self, key: str) -> None:
        with self._lock:
            self._data.pop(key, None)

    def incr(self, key: str, ttl: int) -> int:
        with self._lock:
            entry = self._data.get(key)
            now = time.time()
            if entry is None or (entry[1] and now > entry[1]):
                self._data[key] = (1, now + ttl)
                return 1
            value, expires_at = entry
            value = int(value) + 1
            self._data[key] = (value, expires_at)
            return value

    def clear(self) -> None:
        with self._lock:
            self._data.clear()


_memory = _MemoryCache()


def is_redis() -> bool:
    return _redis_available


def cache_get(key: str) -> Any | None:
    if _redis_available:
        try:
            raw = _redis.get(key)
            return json.loads(raw) if raw else None
        except Exception as exc:
            log.warning("Ошибка чтения из Redis", key=key, error=str(exc))
    return _memory.get(key)


def cache_set(key: str, value: Any, ttl: int | None = None) -> None:
    if _redis_available:
        try:
            payload = json.dumps(value, ensure_ascii=False, default=str)
            if ttl:
                _redis.setex(key, ttl, payload)
            else:
                _redis.set(key, payload)
            return
        except Exception as exc:
            log.warning("Ошибка записи в Redis", key=key, error=str(exc))
    _memory.set(key, value, ttl)


def cache_delete(key: str) -> None:
    if _redis_available:
        try:
            _redis.delete(key)
            return
        except Exception:
            pass
    _memory.delete(key)


def rate_limit_check(identifier: str, limit: int, window_seconds: int = 60) -> tuple[bool, int]:
    """
    Возвращает (разрешено, сколько_осталось).
    Счётчик живёт ровно window_seconds, затем обнуляется.
    """
    key = f"rl:{identifier}:{int(time.time() // window_seconds)}"
    if _redis_available:
        try:
            pipe = _redis.pipeline()
            pipe.incr(key)
            pipe.expire(key, window_seconds + 1)
            count = pipe.execute()[0]
        except Exception:
            count = _memory.incr(key, window_seconds + 1)
    else:
        count = _memory.incr(key, window_seconds + 1)
    return count <= limit, max(0, limit - count)


def check_connection() -> tuple[bool, str]:
    if not settings.REDIS_URL:
        return True, "in-memory (Redis не настроен)"
    if not _redis_available:
        return False, "Redis настроен, но недоступен"
    try:
        _redis.ping()
        return True, "ok"
    except Exception as exc:
        return False, str(exc)[:200]
