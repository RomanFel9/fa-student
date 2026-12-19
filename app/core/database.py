"""
app/core/database.py — подключение к БД.

Пул соединений настраивается по-разному для SQLite и PostgreSQL:
SQLite не поддерживает пул в привычном смысле, для него включается
WAL-режим, который позволяет читать во время записи.
"""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager

from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import Session, declarative_base, sessionmaker
from sqlalchemy.pool import QueuePool, StaticPool

from app.core.config import settings
from app.core.logging_config import get_logger

log = get_logger("database")

if settings.is_sqlite:
    engine = create_engine(
        settings.DATABASE_URL,
        connect_args={"check_same_thread": False, "timeout": 30},
        poolclass=StaticPool if ":memory:" in settings.DATABASE_URL else None,
        echo=settings.DB_ECHO,
        future=True,
    )

    @event.listens_for(engine, "connect")
    def _sqlite_pragmas(dbapi_conn, _):
        cur = dbapi_conn.cursor()
        # WAL позволяет читателям не блокировать писателя и наоборот
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA synchronous=NORMAL")
        cur.execute("PRAGMA foreign_keys=ON")
        cur.execute("PRAGMA busy_timeout=30000")
        cur.execute("PRAGMA cache_size=-64000")
        cur.close()
else:
    engine = create_engine(
        settings.DATABASE_URL,
        poolclass=QueuePool,
        pool_size=settings.DB_POOL_SIZE,
        max_overflow=settings.DB_MAX_OVERFLOW,
        pool_pre_ping=True,               # проверка живости перед выдачей
        pool_recycle=settings.DB_POOL_RECYCLE_SECONDS,
        echo=settings.DB_ECHO,
        future=True,
        connect_args={
            "application_name": f"fa-student-{settings.APP_VERSION}",
            "connect_timeout": 10,
        },
    )

SessionLocal = sessionmaker(
    bind=engine, autocommit=False, autoflush=False, expire_on_commit=False, future=True
)

Base = declarative_base()


def get_db() -> Generator[Session, None, None]:
    """Зависимость FastAPI: сессия на время обработки запроса."""
    db = SessionLocal()
    try:
        yield db
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


@contextmanager
def session_scope() -> Generator[Session, None, None]:
    """
    Транзакция для фоновых задач и скриптов.
    Коммитит при успехе, откатывает при исключении.
    """
    db = SessionLocal()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def add_missing_columns() -> list[str]:
    """
    Дописывает столбцы, появившиеся в моделях после создания базы.

    `create_all()` создаёт только отсутствующие таблицы и никогда
    не трогает уже существующие. Проект на личном компьютере живёт
    без миграций, поэтому новый столбец в модели ломал бы работающую
    установку: любой запрос к таблице падал бы с «no such column»,
    причём после обновления, а не при первом запуске.

    Операция строго добавляющая: столбцы не удаляются и не меняются.
    Индексы и ограничения не создаются — за этим в production следит
    Alembic, здесь задача одна: не сломать существующую базу.
    """
    from sqlalchemy import inspect
    from sqlalchemy.schema import CreateColumn

    try:
        inspector = inspect(engine)
        tables = set(inspector.get_table_names())
    except Exception as exc:
        # Внутри try и сам inspect(): при недоступной базе он тоже
        # поднимает исключение, и снаружи оно уронило бы запуск.
        log.warning("Не удалось прочитать схему", error=str(exc)[:150])
        return []

    added: list[str] = []
    for table in Base.metadata.sorted_tables:
        if table.name not in tables:
            continue          # таблицу целиком создаст create_all
        present = {c["name"] for c in inspector.get_columns(table.name)}
        for column in table.columns:
            if column.name in present:
                continue
            definition = CreateColumn(column).compile(dialect=engine.dialect)
            try:
                with engine.begin() as conn:
                    conn.execute(text(
                        f"ALTER TABLE {table.name} ADD COLUMN {definition}"
                    ))
            except Exception as exc:
                # Не повод останавливать запуск: сообщаем и идём дальше,
                # иначе одна несовместимая правка положила бы всю систему
                log.warning("Не удалось добавить столбец",
                            table=table.name, column=column.name,
                            error=str(exc)[:200])
                continue
            added.append(f"{table.name}.{column.name}")

    if added:
        log.info("Схема дополнена новыми столбцами", columns=added)
    return added


def ensure_schema() -> list[str]:
    """
    Приводит базу в соответствие с моделями. Для точек входа.

    Раньше это делалось только при запуске веб-приложения и при `init`.
    Боты и фоновые процессы поднимались без проверки, и столбец,
    добавленный в модель после обновления программы, ронял их с
    «no such column» — при том что человек ничего не менял, а просто
    обновился. Ошибка при этом всплывала не сразу, а на первом
    обращении к таблице, то есть посреди работы.

    В production схемой управляет Alembic, поэтому там функция
    ничего не делает: автоматическая правка боевой базы при запуске —
    отдельный способ всё сломать.
    """
    if settings.is_production:
        return []

    import app.models  # noqa: F401  — регистрирует модели в метаданных

    try:
        Base.metadata.create_all(bind=engine)
    except Exception as exc:
        log.warning("Не удалось создать схему", error=str(exc)[:200])
        return []

    added = add_missing_columns()
    if added:
        backfill_new_columns(added)
    return added


def backfill_new_columns(added: list[str]) -> None:
    """
    Заполняет разумными значениями столбцы, только что появившиеся.

    Новый столбец создаётся пустым, и для строк, заведённых раньше,
    NULL означает не «значения нет», а «мы не знаем». Разница важная:
    отметка о выгрузке паролей, оставленная пустой, объявила бы
    потерянными пароли всех групп разом — включая те, что давно
    розданы и работают.

    Поэтому у существующих строк отметка приравнивается к моменту
    выпуска пароля: они заведены до появления учёта, и трогать их
    нельзя. Всё, что заведено после обновления, учитывается честно.
    """
    if "groups.passwords_exported_at" not in added:
        return
    try:
        with engine.begin() as conn:
            result = conn.execute(text(
                "UPDATE groups SET passwords_exported_at = password_set_at "
                "WHERE passwords_exported_at IS NULL "
                "AND password_set_at IS NOT NULL"
            ))
        log.info("Отметки о выдаче паролей проставлены существующим группам",
                 rows=result.rowcount)
    except Exception as exc:
        log.warning("Не удалось проставить отметки о выдаче паролей",
                    error=str(exc)[:200])


def writable_now() -> tuple[bool, str]:
    """
    Можно ли прямо сейчас писать в базу.

    SQLite пускает к записи одного. Проверять это заранее важно там,
    где записи предшествует долгая работа: перевыпуск паролей считает
    четыре сотни хешей Argon2 больше минуты, а потом падает на коммите
    с «database is locked» — и вся эта минута пропадает впустую.

    Проверка дешёвая: транзакция открывается и тут же откатывается,
    данные не меняются.
    """
    try:
        with engine.connect() as conn:
            conn.execute(text("BEGIN IMMEDIATE"))
            conn.execute(text("ROLLBACK"))
        return True, ""
    except Exception as exc:
        message = str(exc)
        if "locked" in message.lower() or "busy" in message.lower():
            return False, "занята другим процессом"
        return False, message[:200]


def explain_db_error(exc: Exception) -> str:
    """
    Переводит ошибку базы на человеческий язык.

    «database is locked» ничего не говорит о том, что делать,
    хотя причина почти всегда одна и устраняется в одно движение.
    """
    message = str(exc)
    if "database is locked" in message.lower():
        return (
            "База занята другим процессом.\n\n"
            "  Скорее всего, в соседнем окне идёт синхронизация\n"
            "  или запущен сервер. Дождитесь их завершения либо\n"
            "  закройте — и повторите команду.\n\n"
            "  Данные не пострадали: незавершённая запись отменена."
        )
    if "no such column" in message.lower():
        return (
            f"В базе нет столбца, который есть в программе.\n\n"
            f"  Выполните: python manage.py init\n"
            f"  Она допишет недостающее, ничего не удаляя.\n\n"
            f"  Подробности: {message[:200]}"
        )
    return message[:500]


def check_connection() -> tuple[bool, str]:
    """Проверка доступности БД для health-check."""
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return True, "ok"
    except Exception as exc:
        return False, str(exc)[:200]


def pool_status() -> dict:
    """Состояние пула соединений — для метрик и диагностики."""
    pool = engine.pool
    try:
        return {
            "size": pool.size(),
            "checked_in": pool.checkedin(),
            "checked_out": pool.checkedout(),
            "overflow": pool.overflow(),
        }
    except Exception:
        return {"type": type(pool).__name__}
