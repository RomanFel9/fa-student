"""
app/core/observability.py — метрики Prometheus и проверки состояния.

Метрики снимаются Prometheus по адресу /metrics и отображаются
в Grafana. Позволяют увидеть деградацию раньше, чем о ней сообщат
пользователи.
"""

from __future__ import annotations

import time

from fastapi import Request
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    Counter,
    Gauge,
    Histogram,
    generate_latest,
)
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import Response

http_requests = Counter(
    "fa_http_requests_total", "Количество HTTP-запросов",
    ["method", "endpoint", "status"],
)
http_duration = Histogram(
    "fa_http_request_duration_seconds", "Время обработки запроса",
    ["method", "endpoint"],
    buckets=(0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0),
)
db_pool_gauge = Gauge("fa_db_pool_connections", "Соединения в пуле БД", ["state"])
auth_events = Counter("fa_auth_events_total", "События аутентификации", ["event"])
ruz_requests = Counter("fa_ruz_requests_total", "Запросы к ruz.fa.ru", ["result"])
business_ops = Counter("fa_business_operations_total", "Бизнес-операции", ["operation"])
active_sessions = Gauge("fa_active_sessions", "Активные сессии")


def _normalize(path: str) -> str:
    """
    Заменяет числовые сегменты на {id}: иначе каждый идентификатор
    породит отдельную метрику и Prometheus захлебнётся кардинальностью.
    """
    parts = []
    for seg in path.split("/"):
        if seg.isdigit():
            parts.append("{id}")
        elif len(seg) > 24 and not seg.count(".") and seg.replace("-", "").replace("_", "").isalnum():
            parts.append("{code}")
        else:
            parts.append(seg)
    return "/".join(parts)[:120]


class MetricsMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        if request.url.path == "/metrics":
            return await call_next(request)

        started = time.perf_counter()
        status_code = 500
        try:
            response = await call_next(request)
            status_code = response.status_code
            return response
        finally:
            endpoint = _normalize(request.url.path)
            elapsed = time.perf_counter() - started
            http_requests.labels(request.method, endpoint, str(status_code)).inc()
            http_duration.labels(request.method, endpoint).observe(elapsed)


def metrics_response() -> Response:
    from app.core.database import pool_status

    try:
        st = pool_status()
        for key in ("checked_in", "checked_out", "overflow"):
            if key in st:
                db_pool_gauge.labels(key).set(st[key])
    except Exception:
        pass
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


def record_auth(event: str) -> None:
    auth_events.labels(event).inc()


def record_ruz(result: str) -> None:
    ruz_requests.labels(result).inc()


def record_operation(operation: str) -> None:
    business_ops.labels(operation).inc()
