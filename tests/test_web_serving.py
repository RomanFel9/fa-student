"""
Тесты раздачи интерфейса.

Приложение должно работать самостоятельно, без nginx: при запуске
на одной машине иначе сайт был бы недоступен.
"""
import pytest
from fastapi.testclient import TestClient

from app.core.database import get_db
from app.main import create_app


@pytest.fixture
def web_dir(tmp_path, monkeypatch):
    from app.core.config import settings

    directory = tmp_path / "web"
    directory.mkdir()
    (directory / "index.html").write_text(
        "<html><body>ФА Студент</body></html>", encoding="utf-8"
    )
    (directory / "manifest.json").write_text('{"name":"ФА Студент"}', encoding="utf-8")
    monkeypatch.setattr(settings, "WEB_DIR", str(directory))
    return directory


@pytest.fixture
def web_client(db, web_dir):
    app = create_app()
    app.dependency_overrides[get_db] = lambda: db
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


class TestStaticServing:
    def test_index_served(self, web_client):
        r = web_client.get("/")
        assert r.status_code == 200
        assert "ФА Студент" in r.text

    def test_named_file_served(self, web_client):
        r = web_client.get("/manifest.json")
        assert r.status_code == 200
        assert "ФА Студент" in r.text

    def test_invite_link_returns_index(self, web_client):
        """Ссылка /join/КОД обрабатывается интерфейсом, а не сервером."""
        r = web_client.get("/join/abc123xyz")
        assert r.status_code == 200
        assert "ФА Студент" in r.text

    def test_unknown_path_returns_index(self, web_client):
        assert web_client.get("/любой/путь").status_code == 200

    def test_api_not_intercepted(self, web_client):
        r = web_client.get("/api/version")
        assert r.status_code == 200
        assert r.json()["name"]

    def test_unknown_api_gives_404(self, web_client):
        """Ошибочный адрес API не должен возвращать HTML вместо ответа."""
        r = web_client.get("/api/такого-нет")
        assert r.status_code == 404

    def test_health_not_intercepted(self, web_client):
        assert web_client.get("/health/live").json()["status"] == "alive"

    def test_path_traversal_blocked(self, web_client):
        """Попытка выйти за пределы каталога отдаёт index, а не файл системы."""
        r = web_client.get("/../../etc/passwd")
        assert "root:" not in r.text


class TestWithoutWebDirectory:
    def test_api_works_without_interface(self, db, tmp_path, monkeypatch):
        """Отсутствие файлов интерфейса не должно ломать API."""
        from app.core.config import settings

        monkeypatch.setattr(settings, "WEB_DIR", str(tmp_path / "нет-такого"))
        app = create_app()
        app.dependency_overrides[get_db] = lambda: db
        with TestClient(app) as c:
            assert c.get("/api/version").status_code == 200
            assert c.get("/health/live").status_code == 200
