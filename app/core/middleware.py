"""
app/core/middleware.py — промежуточные обработчики запросов.

Порядок важен: чем раньше зарегистрирован middleware, тем позже
он обрабатывает ответ (модель «луковицы»).
"""

from __future__ import annotations

import time
import uuid

from fastapi import Request, Response
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

from app.core.cache import rate_limit_check
from app.core.config import settings
from app.core.deps import get_client_ip
from app.core.logging_config import get_logger, request_id_ctx, user_id_ctx

log = get_logger("http")


class RequestContextMiddleware(BaseHTTPMiddleware):
    """
    Присваивает каждому запросу идентификатор и пишет access-лог.
    По request_id можно найти все записи, относящиеся к одному запросу,
    включая ошибки во вложенных вызовах.
    """

    async def dispatch(self, request: Request, call_next):
        rid = request.headers.get("X-Request-ID") or uuid.uuid4().hex[:16]
        request_id_ctx.set(rid)
        user_id_ctx.set("-")
        request.state.request_id = rid

        started = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception as exc:
            duration_ms = round((time.perf_counter() - started) * 1000, 2)
            log.exception(
                "Необработанная ошибка",
                method=request.method, path=request.url.path,
                duration_ms=duration_ms, error=str(exc),
            )
            return JSONResponse(
                status_code=500,
                content={
                    "detail": "Внутренняя ошибка сервера",
                    "request_id": rid,
                },
                headers={"X-Request-ID": rid},
            )

        duration_ms = round((time.perf_counter() - started) * 1000, 2)
        response.headers["X-Request-ID"] = rid
        response.headers["X-Response-Time-ms"] = str(duration_ms)

        # Кто выполнил запрос. Проверка прав уже опознала человека
        # и положила его номер в контекст — остаётся отдать его
        # наружу. Без этого «кто это сделал» выяснялось сверкой
        # времени в журнале, а на общем входе группы и это
        # не помогало
        who = getattr(request.state, "user_id", None)
        if who:
            response.headers["X-User-Id"] = str(who)
            telegram_id = getattr(request.state, "telegram_id", None)
            if telegram_id:
                response.headers["X-Telegram-Id"] = str(telegram_id)
        else:
            who = "-"

        # Служебные проверки не засоряют лог
        if not request.url.path.startswith(("/health", "/metrics", "/static")):
            level = log.warning if response.status_code >= 400 else log.info
            level(
                "request",
                method=request.method,
                path=request.url.path,
                status=response.status_code,
                duration_ms=duration_ms,
                user=who,
            )
        return response


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """
    Заголовки безопасности.
    Защищают от кликджекинга, MIME-sniffing и утечки Referer.
    """

    async def dispatch(self, request: Request, call_next):
        response: Response = await call_next(request)
        h = response.headers

        # Мини-приложение Telegram: веб-версия мессенджера открывает
        # страницу внутри кадра, и SAMEORIGIN закрыл бы её наглухо.
        # Послабление касается только самой страницы интерфейса —
        # API и файлы по-прежнему встраивать нельзя
        as_miniapp = (
            settings.TELEGRAM_MINIAPP
            and response.headers.get("content-type", "").startswith("text/html")
        )

        h["X-Content-Type-Options"] = "nosniff"
        # X-Frame-Options не умеет перечислять источники, поэтому там,
        # где нужен список, работает только frame-ancestors
        if not as_miniapp:
            h["X-Frame-Options"] = "SAMEORIGIN"
        h["Referrer-Policy"] = "strict-origin-when-cross-origin"
        h["Permissions-Policy"] = "geolocation=(), microphone=(), camera=(), payment=()"
        h["Cross-Origin-Opener-Policy"] = "same-origin"

        if settings.is_production:
            h["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"

        # CSP: скрипты и стили только свои и inline (интерфейс — единый HTML-файл),
        # соединения — свои и ruz.fa.ru
        if not request.url.path.startswith(("/docs", "/redoc", "/openapi.json")):
            # Скрипт мини-приложения обязан приходить с telegram.org:
            # он меняется вместе с мессенджером, и встроить его копию
            # значило бы однажды работать по устаревшим правилам
            script_src = ("'self' 'unsafe-inline' https://telegram.org"
                          if as_miniapp else "'self' 'unsafe-inline'")
            frame_ancestors = (
                "'self' https://web.telegram.org https://telegram.org"
                if as_miniapp else "'self'"
            )
            h["Content-Security-Policy"] = (
                "default-src 'self'; "
                f"script-src {script_src}; "
                "style-src 'self' 'unsafe-inline'; "
                "img-src 'self' data: blob: https:; "
                "font-src 'self' data:; "
                "connect-src 'self' https://ruz.fa.ru; "
                f"frame-ancestors {frame_ancestors}; "
                "base-uri 'self'; "
                "form-action 'self'"
            )
        return response


class RateLimitMiddleware(BaseHTTPMiddleware):
    """
    Ограничение частоты запросов.
    Для /api/auth/* лимит жёстче: там происходит подбор паролей.
    """

    # Вход в мини-приложение здесь же: подобрать подпись нельзя,
    # но обстрел этого адреса не должен обходиться дешевле входа.
    # change-password — тоже проверка пароля (текущего), просто не
    # при входе: с угнанным токеном (XSS, чужое устройство) можно
    # было бы подбирать его под общим лимитом API — 300 в минуту
    # вместо 10, в тридцать раз мягче
    AUTH_PATHS = ("/api/auth/login", "/api/auth/refresh",
                  "/api/v2/auth/login", "/api/v2/auth/telegram",
                  "/api/v2/auth/change-password")

    async def dispatch(self, request: Request, call_next):
        path = request.url.path

        if path.startswith(("/health", "/metrics")):
            return await call_next(request)

        ip = get_client_ip(request)

        if any(path.startswith(p) for p in self.AUTH_PATHS):
            limit, scope = settings.RATE_LIMIT_LOGIN_PER_MINUTE, "auth"
        elif path.startswith("/api/"):
            limit, scope = settings.RATE_LIMIT_API_PER_MINUTE, "api"
        else:
            return await call_next(request)

        allowed, remaining = rate_limit_check(f"{scope}:{ip}", limit, 60)
        if not allowed:
            log.warning("Превышен лимит запросов", ip=ip, path=path, scope=scope)
            return JSONResponse(
                status_code=429,
                content={"detail": "Слишком много запросов. Повторите через минуту."},
                headers={"Retry-After": "60", "X-RateLimit-Limit": str(limit)},
            )

        response = await call_next(request)
        response.headers["X-RateLimit-Limit"] = str(limit)
        response.headers["X-RateLimit-Remaining"] = str(remaining)
        return response


class BodySizeLimitMiddleware(BaseHTTPMiddleware):
    """
    Отклоняет слишком большие тела запросов до чтения в память.
    Прежняя версия читала файл целиком, а потом проверяла размер —
    это позволяло исчерпать память сервера одним запросом.
    """

    async def dispatch(self, request: Request, call_next):
        content_length = request.headers.get("content-length")
        if content_length:
            try:
                size = int(content_length)
            except ValueError:
                size = 0
            max_body = settings.MAX_UPLOAD_BYTES * settings.MAX_FILES_PER_ITEM + 1024 * 1024
            if size > max_body:
                return JSONResponse(
                    status_code=413,
                    content={
                        "detail": f"Размер запроса {size // 1024 // 1024} МБ превышает "
                                  f"допустимый {max_body // 1024 // 1024} МБ"
                    },
                )
        return await call_next(request)
