"""Общие фикстуры. Каждый тест получает чистую БД в памяти."""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

os.environ.update({
    "ENVIRONMENT": "development",
    "DATABASE_URL": "sqlite:///:memory:",
    "SECRET_KEY": "test-secret-key-минимум-32-символа-длиной-для-проверки",
    "RATE_LIMIT_LOGIN_PER_MINUTE": "10000",
    "RATE_LIMIT_API_PER_MINUTE": "10000",
    "LOG_LEVEL": "ERROR",
    "LOG_FORMAT": "console",
    "TELEGRAM_BOT_TOKEN": "123456:test-token",
    "MAX_BOT_TOKEN": "test-max-token",
})

import pytest
from fastapi.testclient import TestClient

import app.models as M
from app.core.database import Base, SessionLocal, engine, get_db
from app.core.security import Role, hash_password
from app.main import create_app


@pytest.fixture(scope="function")
def db():
    """
    Чистая схема на каждый тест.
    Для :memory: база живёт в единственном соединении StaticPool,
    поэтому пересоздаём таблицы, а соединение не трогаем.
    """
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    session = SessionLocal()
    try:
        yield session
    finally:
        session.rollback()
        session.close()


@pytest.fixture(scope="function")
def client(db):
    app = create_app()
    app.dependency_overrides[get_db] = lambda: db
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


@pytest.fixture
def group(db):
    g = M.Group(
        name="БАиА25-1",
        # У группы два пароля: роль определяется тем, какой введён
        student_password_hash=hash_password("GroupPass2026"),
        editor_password_hash=hash_password("EditorPass2026"),
        password_set_at=M.utcnow(),
        subscription_active=True,
        education_level="bachelor",
        education_form="full_time",
        course=1,
    )
    db.add(g); db.commit(); db.refresh(g)
    return g


@pytest.fixture
def admin(db):
    u = M.User(
        login="admin",
        password_hash=hash_password("AdminPassword2026!"),
        display_name="Администратор",
        role=int(Role.SUPERADMIN),
    )
    db.add(u); db.commit(); db.refresh(u)
    return u


@pytest.fixture
def auth_headers(client, group):
    """
    Обычный обучающийся. Пароля у него нет: он отменён — достаточно
    назвать группу.
    """
    r = client.post("/api/v2/auth/login/student",
                    json={"group_name": group.name})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


@pytest.fixture
def editor_headers(client, group):
    """Староста — единственный, кому нужен пароль."""
    r = client.post("/api/v2/auth/login/group",
                    json={"group_name": group.name, "password": "EditorPass2026"})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


@pytest.fixture
def admin_headers(client, admin):
    r = client.post("/api/v2/auth/login",
                    json={"login": "admin", "password": "AdminPassword2026!"})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}
