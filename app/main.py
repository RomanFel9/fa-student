"""
app/main.py — сборка приложения.

Фабрика create_app() позволяет создавать изолированные экземпляры
в тестах, не полагаясь на глобальное состояние.
"""

from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.config import settings
from app.core.logging_config import configure_logging, get_logger
from app.core.middleware import (
    BodySizeLimitMiddleware,
    RateLimitMiddleware,
    RequestContextMiddleware,
    SecurityHeadersMiddleware,
)
from app.core.observability import MetricsMiddleware, metrics_response

configure_logging()
log = get_logger("main")


@asynccontextmanager
async def lifespan(app: FastAPI):
    log.info(
        "Запуск приложения",
        version=settings.APP_VERSION,
        environment=settings.ENVIRONMENT,
        database="sqlite" if settings.is_sqlite else "postgresql",
    )

    import app.models  # noqa: F401  — регистрирует модели в метаданных
    from app.core.database import Base, engine

    # В разработке создаём схему автоматически.
    # В production схемой управляет Alembic: `alembic upgrade head`.
    if not settings.is_production:
        from app.core.database import add_missing_columns

        Base.metadata.create_all(bind=engine)
        # create_all не трогает уже созданные таблицы, поэтому столбцы,
        # добавленные в модели после первого запуска, дописываем отдельно
        add_missing_columns()
        log.info("Схема БД синхронизирована", tables=len(Base.metadata.tables))

    from app.core.database import check_connection
    ok, msg = check_connection()
    if not ok:
        log.error("База данных недоступна", detail=msg)
    else:
        log.info("База данных подключена")

    yield

    log.info("Остановка приложения")
    # Для in-memory SQLite dispose() уничтожил бы саму базу:
    # она существует только внутри соединения пула.
    if ":memory:" not in settings.DATABASE_URL:
        engine.dispose()


def create_app() -> FastAPI:
    app = FastAPI(
        title=f"{settings.APP_NAME} — API",
        description=(
            "Информационная система учёта домашних заданий\n\n"
            "Финансовый университет при Правительстве Российской Федерации"
        ),
        version=settings.APP_VERSION,
        lifespan=lifespan,
        docs_url=None if settings.is_production else "/docs",
        redoc_url=None if settings.is_production else "/redoc",
        openapi_url=None if settings.is_production else "/openapi.json",
    )

    # Middleware регистрируются снаружи внутрь
    app.add_middleware(RequestContextMiddleware)
    if settings.METRICS_ENABLED:
        app.add_middleware(MetricsMiddleware)
    app.add_middleware(SecurityHeadersMiddleware)
    app.add_middleware(RateLimitMiddleware)
    app.add_middleware(BodySizeLimitMiddleware)
    app.add_middleware(GZipMiddleware, minimum_size=1024)

    if settings.TRUSTED_HOSTS != ["*"]:
        app.add_middleware(TrustedHostMiddleware, allowed_hosts=settings.TRUSTED_HOSTS)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.CORS_ORIGINS,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PATCH", "PUT", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "X-Request-ID"],
        # Заголовки, которые браузер разрешает прочитать странице.
        # Без перечисления здесь они приходят, но JavaScript их
        # не видит — и «покажите номер пользователя» не работает
        expose_headers=["X-Request-ID", "X-RateLimit-Remaining",
                        "X-User-Id", "X-Telegram-Id", "X-Response-Time-ms"],
        max_age=600,
    )

    # Единый формат ошибок: клиент всегда получает JSON с request_id
    @app.exception_handler(StarletteHTTPException)
    async def http_error(request, exc: StarletteHTTPException):
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "detail": exc.detail,
                "request_id": getattr(request.state, "request_id", None),
            },
            headers=getattr(exc, "headers", None),
        )

    from app.api import admin as admin_api
    from app.api import auth as auth_api
    from app.api import content as content_api
    from app.api import health as health_api
    from app.api import schedule as schedule_api

    app.include_router(health_api.router)
    app.include_router(auth_api.router)
    app.include_router(content_api.router)
    app.include_router(admin_api.router)
    app.include_router(schedule_api.router)

    if settings.METRICS_ENABLED:
        @app.get("/metrics", include_in_schema=False)
        def metrics():
            return metrics_response()

    @app.get("/api/version", tags=["Состояние"])
    def version():
        return {
            "name": settings.APP_NAME,
            "version": settings.APP_VERSION,
            "environment": settings.ENVIRONMENT,
        }

    _mount_web(app)
    return app


def _mount_web(app: FastAPI) -> None:
    """
    Отдаёт файлы интерфейса из каталога web/.

    В production статику обычно раздаёт nginx, но при запуске
    на одной машине приложение должно работать самостоятельно —
    без этого сайт был бы недоступен.
    """
    from pathlib import Path

    from fastapi.responses import FileResponse
    from fastapi.staticfiles import StaticFiles

    web_dir = Path(settings.WEB_DIR)
    if not web_dir.is_absolute():
        web_dir = Path(__file__).resolve().parent.parent / web_dir

    index = web_dir / "index.html"
    if not index.exists():
        log.warning(
            "Каталог с интерфейсом не найден, доступен только API",
            path=str(web_dir),
        )
        return

    app.mount("/static", StaticFiles(directory=str(web_dir)), name="static")

    @app.get("/{full_path:path}", include_in_schema=False)
    async def serve_web(full_path: str):
        """
        Отдаёт запрошенный файл, а для остальных адресов — index.html,
        чтобы работали ссылки-приглашения вида /join/КОД.
        """
        if full_path.startswith(("api/", "health", "metrics", "docs", "redoc", "openapi")):
            from fastapi import HTTPException

            raise HTTPException(404, "Не найдено")

        # Страница и служебный сценарий не кэшируются браузером:
        # приложение собрано в один файл, и старая копия в кэше
        # означает, что человек неделями видит прежнюю версию,
        # не понимая, почему исправления не появляются
        fresh = {"Cache-Control": "no-cache, must-revalidate"}

        candidate = (web_dir / full_path).resolve()
        # Защита от выхода за пределы каталога
        if web_dir.resolve() in candidate.parents and candidate.is_file():
            if candidate.name in ("index.html", "sw.js"):
                return FileResponse(candidate, headers=fresh)
            return FileResponse(candidate)
        return FileResponse(index, headers=fresh)

    log.info("Интерфейс подключён", path=str(web_dir))


app = create_app()
