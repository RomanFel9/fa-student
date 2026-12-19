"""
app/api/health.py — проверки состояния сервиса.

Три разных эндпоинта нужны Kubernetes и балансировщику:
  /health/live   — процесс жив (не перезапускать)
  /health/ready  — готов принимать трафик (зависимости доступны)
  /health        — подробная диагностика для оператора
"""

from __future__ import annotations

import time

from fastapi import APIRouter, Response, status

from app.core import cache, database
from app.core.config import settings

router = APIRouter(tags=["Состояние"])

_started_at = time.time()


@router.get("/health/live", summary="Проба живости")
def liveness():
    """Отвечает 200, пока процесс работает. Не проверяет зависимости."""
    return {"status": "alive", "uptime_seconds": round(time.time() - _started_at)}


@router.get("/health/ready", summary="Проба готовности")
def readiness(response: Response):
    """
    Проверяет БД и кэш. При недоступности БД возвращает 503 —
    балансировщик исключит экземпляр из ротации.
    """
    db_ok, db_msg = database.check_connection()
    cache_ok, cache_msg = cache.check_connection()

    ready = db_ok  # кэш имеет запасной режим, поэтому не критичен
    if not ready:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE

    return {
        "status": "ready" if ready else "not_ready",
        "checks": {
            "database": {"ok": db_ok, "detail": db_msg},
            "cache":    {"ok": cache_ok, "detail": cache_msg},
        },
    }


@router.get("/health", summary="Подробное состояние")
def health(response: Response):
    db_ok, db_msg = database.check_connection()
    cache_ok, cache_msg = cache.check_connection()
    if not db_ok:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE

    return {
        "status": "ok" if db_ok else "degraded",
        "service": settings.APP_NAME,
        "version": settings.APP_VERSION,
        "environment": settings.ENVIRONMENT,
        "uptime_seconds": round(time.time() - _started_at),
        "components": {
            "database": {
                "ok": db_ok,
                "detail": db_msg,
                "engine": "sqlite" if settings.is_sqlite else "postgresql",
                "pool": database.pool_status(),
            },
            "cache": {
                "ok": cache_ok,
                "detail": cache_msg,
                "backend": "redis" if cache.is_redis() else "memory",
            },
        },
    }
