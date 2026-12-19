"""
Тесты дополнения схемы при обновлении.

`create_all()` создаёт только отсутствующие таблицы и никогда не
трогает уже существующие. Проект на личном компьютере живёт без
миграций, поэтому новый столбец в моделях ломал бы работающую
установку: запрос падал бы с «no such column» — причём не при первом
запуске, а после обновления, у человека с накопленными данными.
"""
import sqlalchemy as sa

import app.models as M
from app.core.database import Base, add_missing_columns, engine


def columns_of(table: str) -> set[str]:
    return {c["name"] for c in sa.inspect(engine).get_columns(table)}


def drop_column(table: str, column: str) -> None:
    """
    Убирает столбец, изображая базу, созданную прежней версией.
    SQLite умеет DROP COLUMN начиная с 3.35.
    """
    with engine.begin() as conn:
        conn.execute(sa.text(f"ALTER TABLE {table} DROP COLUMN {column}"))


class TestAddsMissingColumns:
    def test_adds_column_absent_in_old_database(self, db):
        drop_column("users", "morning_digest")
        assert "morning_digest" not in columns_of("users")

        added = add_missing_columns()

        assert "users.morning_digest" in added
        assert "morning_digest" in columns_of("users")

    def test_existing_rows_get_the_default(self, db):
        """Строки, заведённые до обновления, не должны остаться с NULL."""
        drop_column("users", "morning_digest")
        with engine.begin() as conn:
            conn.execute(sa.text(
                "INSERT INTO users (display_name, role, is_active, is_anonymized,"
                " is_auto_created, failed_login_count, created_at, updated_at)"
                " VALUES ('Старый', 10, 1, 0, 0, 0, '2026-01-01', '2026-01-01')"
            ))

        add_missing_columns()

        with engine.begin() as conn:
            value = conn.execute(sa.text(
                "SELECT morning_digest FROM users WHERE display_name='Старый'"
            )).scalar()
        assert value in (1, True), "у старой строки осталось пустое значение"

    def test_queries_work_after_upgrade(self, db):
        """Ради этого всё и делается: ORM снова видит таблицу целиком."""
        drop_column("users", "morning_digest")
        add_missing_columns()

        db.expire_all()
        assert db.query(M.User).count() == 0   # запрос не падает


class TestSafety:
    def test_idempotent(self, db):
        assert add_missing_columns() == []
        assert add_missing_columns() == []

    def test_never_drops_anything(self, db):
        before = columns_of("users")
        add_missing_columns()
        assert columns_of("users") == before

    def test_missing_table_is_left_to_create_all(self, db):
        """Целую таблицу дополнять нечего — её создаёт create_all."""
        with engine.begin() as conn:
            conn.execute(sa.text("DROP TABLE IF EXISTS outbox_messages"))

        added = add_missing_columns()

        assert not any(name.startswith("outbox_messages.") for name in added)
        Base.metadata.create_all(bind=engine)
        assert "outbox_messages" in sa.inspect(engine).get_table_names()

    def test_broken_database_does_not_raise(self, db, monkeypatch):
        """Сбой чтения схемы не должен мешать запуску приложения."""
        def broken(_engine):
            raise sa.exc.OperationalError("SELECT 1", {}, Exception("нет доступа"))

        # inspect импортируется внутри функции, поэтому подменяем
        # его в самом sqlalchemy, а не в модуле database
        monkeypatch.setattr(sa, "inspect", broken)
        assert add_missing_columns() == []


class TestMigrationExists:
    def test_alembic_revision_covers_the_column(self):
        """
        В production схемой управляет Alembic — дополнение на лету
        там не работает, поэтому нужна миграция.
        """
        from pathlib import Path

        versions = Path(__file__).resolve().parent.parent / "alembic" / "versions"
        text = "\n".join(p.read_text(encoding="utf-8")
                         for p in versions.glob("*.py"))
        assert "morning_digest" in text, "нет миграции для нового столбца"
        assert "server_default" in text, "без значения по умолчанию строки будут NULL"


class TestEveryEntryPointSyncsSchema:
    """
    Схему обязана подтягивать каждая точка входа, а не только веб.

    Столбец `passwords_exported_at` добавили в модель — и `manage.py
    sync-ruz` упал с «no such column» у человека, который ничего
    не менял, а просто обновил программу. Сама функция дополнения
    была написана и работала; её просто неоткуда было вызвать.
    """

    def test_ensure_schema_adds_missing_column(self, db):
        from app.core.database import ensure_schema

        drop_column("groups", "passwords_exported_at")
        assert "passwords_exported_at" not in columns_of("groups")

        ensure_schema()
        assert "passwords_exported_at" in columns_of("groups")

    def test_ensure_schema_is_quiet_when_nothing_to_do(self, db):
        from app.core.database import ensure_schema

        assert ensure_schema() == []

    def test_ensure_schema_skipped_in_production(self, db, monkeypatch):
        """
        Боевую базу при запуске править нельзя — там Alembic.
        Иначе неудачная правка модели меняла бы схему без спроса.
        """
        from app.core import database
        from app.core.config import settings

        drop_column("groups", "passwords_exported_at")
        monkeypatch.setattr(settings, "ENVIRONMENT", "production")
        assert database.ensure_schema() == []
        assert "passwords_exported_at" not in columns_of("groups")

    def test_every_entry_point_calls_it(self):
        """
        Проверка по разбору кода: каждая точка входа должна вызывать
        ensure_schema. Иначе однажды добавят четвёртую и забудут.

        Поиск подстроки здесь не годится: имя остаётся в строке
        импорта, даже когда сам вызов убрали, — так эта проверка
        и промолчала при первой попытке.
        """
        import ast
        import pathlib

        root = pathlib.Path(__file__).resolve().parent.parent
        entry_points = [
            "app/bots/telegram_bot.py",
            "app/bots/max_bot.py",
            "app/workers/__main__.py",
            "manage.py",
        ]
        for relative in entry_points:
            tree = ast.parse((root / relative).read_text(encoding="utf-8"))
            called = {
                node.func.id
                for node in ast.walk(tree)
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
            }
            assert "ensure_schema" in called, \
                f"{relative} поднимается без синхронизации схемы"

    def test_web_application_syncs_too(self):
        import pathlib

        root = pathlib.Path(__file__).resolve().parent.parent
        source = (root / "app" / "main.py").read_text(encoding="utf-8")
        assert "add_missing_columns" in source or "ensure_schema" in source


class TestNewColumnIsUsable:
    """
    Столбец отметки о выгрузке паролей должен работать на базе,
    созданной прежней версией: именно там всё и сломалось.
    """

    def test_lost_password_query_works_after_upgrade(self, db):
        from app.core.database import ensure_schema
        from app.models import utcnow
        from app.services.sync_service import groups_with_lost_passwords

        drop_column("groups", "passwords_exported_at")
        ensure_schema()

        db.add(M.Group(name="ПОСЛЕОБНОВЛЕНИЯ25-1", is_active=True,
                       editor_password_hash="h", password_set_at=utcnow()))
        db.commit()
        assert [g.name for g in groups_with_lost_passwords(db)] \
            == ["ПОСЛЕОБНОВЛЕНИЯ25-1"]
