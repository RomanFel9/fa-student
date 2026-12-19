"""Тесты эндпоинтов аутентификации."""
import contextlib

import pytest

import app.models as M
from app.core.security import Role


class TestGroupLogin:
    def test_success(self, client, group):
        r = client.post("/api/v2/auth/login/student",
                        json={"group_name": group.name})
        assert r.status_code == 200
        d = r.json()
        assert d["token_type"] == "bearer"
        assert d["user"]["role"] == "student"
        assert len(d["access_token"]) > 50

    def test_editor_role(self, client, group):
        r = client.post("/api/v2/auth/login/group",
                        json={"group_name": group.name, "password": "EditorPass2026"})
        assert r.json()["user"]["role"] == "editor"

    def test_wrong_password(self, client, group):
        r = client.post("/api/v2/auth/login/group",
                        json={"group_name": group.name, "password": "неверный"})
        assert r.status_code == 401

    def test_unknown_group(self, client, group):
        r = client.post("/api/v2/auth/login/group",
                        json={"group_name": "НЕТ-ТАКОЙ", "password": "x"})
        assert r.status_code == 401

    def test_error_message_does_not_leak_existence(self, client, group):
        """Сообщение одинаково для несуществующей группы и неверного пароля."""
        a = client.post("/api/v2/auth/login/group",
                        json={"group_name": group.name, "password": "wrong"}).json()
        b = client.post("/api/v2/auth/login/group",
                        json={"group_name": "НЕТ", "password": "wrong"}).json()
        assert a["detail"] == b["detail"]

    def test_suspended_group_blocked(self, client, group, db):
        group.subscription_active = False
        db.commit()
        r = client.post("/api/v2/auth/login/student",
                        json={"group_name": group.name})
        assert r.status_code == 403


class TestProtectedEndpoints:
    def test_me_requires_token(self, client):
        assert client.get("/api/v2/auth/me").status_code == 401

    def test_me_rejects_garbage(self, client):
        r = client.get("/api/v2/auth/me", headers={"Authorization": "Bearer not-a-valid-jwt-token"})
        assert r.status_code == 401

    def test_me_with_valid_token(self, client, auth_headers):
        r = client.get("/api/v2/auth/me", headers=auth_headers)
        assert r.status_code == 200
        assert r.json()["role"] == "student"


class TestTokenRotation:
    def test_refresh_returns_new_pair(self, client, group):
        login = client.post("/api/v2/auth/login/student",
                            json={"group_name": group.name}).json()
        r = client.post("/api/v2/auth/refresh",
                        json={"refresh_token": login["refresh_token"]})
        assert r.status_code == 200
        assert r.json()["refresh_token"] != login["refresh_token"]

    def test_reused_refresh_revokes_everything(self, client, group):
        """
        Повторное использование отозванного токена трактуется как кража:
        все сессии пользователя аннулируются.
        """
        login = client.post("/api/v2/auth/login/student",
                            json={"group_name": group.name}).json()
        old = login["refresh_token"]
        new = client.post("/api/v2/auth/refresh", json={"refresh_token": old}).json()["refresh_token"]

        assert client.post("/api/v2/auth/refresh", json={"refresh_token": old}).status_code == 401
        assert client.post("/api/v2/auth/refresh", json={"refresh_token": new}).status_code == 401

    def test_access_token_not_accepted_as_refresh(self, client, group):
        login = client.post("/api/v2/auth/login/student",
                            json={"group_name": group.name}).json()
        r = client.post("/api/v2/auth/refresh", json={"refresh_token": login["access_token"]})
        assert r.status_code == 401


class TestBruteForceProtection:
    def test_account_locks_after_failures(self, client, admin):
        codes = [
            client.post("/api/v2/auth/login",
                        json={"login": "admin", "password": f"bad{i}"}).status_code
            for i in range(6)
        ]
        assert codes[-1] == 423
        # Даже верный пароль не пройдёт при блокировке
        r = client.post("/api/v2/auth/login",
                        json={"login": "admin", "password": "AdminPassword2026!"})
        assert r.status_code == 423


class TestBotCredentialLogin:
    """
    verify_login_credentials — та же проверка пароля, что и на сайте,
    но без выпуска веб-токенов: используется ботами для /login,
    привязки личного логина сотрудника к мессенджеру.
    """

    def test_correct_credentials(self, db, admin):
        from app.services.auth_service import verify_login_credentials

        user = verify_login_credentials(db, login="admin", password="AdminPassword2026!")
        assert user.id == admin.id

    def test_wrong_password_raises(self, db, admin):
        from app.services.auth_service import AuthError, verify_login_credentials

        with pytest.raises(AuthError, match="Неверный"):
            verify_login_credentials(db, login="admin", password="неверный")

    def test_unknown_login_raises(self, db):
        from app.services.auth_service import AuthError, verify_login_credentials

        with pytest.raises(AuthError):
            verify_login_credentials(db, login="нет-такого", password="что-угодно")

    def test_lockout_applies(self, db, admin):
        from app.services.auth_service import AuthError, verify_login_credentials

        for _ in range(6):
            with contextlib.suppress(AuthError):
                verify_login_credentials(db, login="admin", password="bad")

        with pytest.raises(AuthError, match="(?i)заблокирован"):
            verify_login_credentials(db, login="admin", password="AdminPassword2026!")


class TestLegacyPasswordMigration:
    def test_sha256_upgraded_on_login(self, client, db):
        import hashlib
        u = M.User(login="legacy", display_name="Старый",
                   password_hash=hashlib.sha256(b"OldPass123").hexdigest(),
                   role=int(Role.TEACHER))
        db.add(u); db.commit()

        r = client.post("/api/v2/auth/login", json={"login": "legacy", "password": "OldPass123"})
        assert r.status_code == 200

        db.refresh(u)
        assert u.password_hash.startswith("$argon2id$")

        # Новый хеш продолжает работать
        assert client.post("/api/v2/auth/login",
                           json={"login": "legacy", "password": "OldPass123"}).status_code == 200


class TestDataErasure:
    def test_anonymizes_user(self, client, auth_headers, db):
        r = client.delete("/api/v2/auth/me", headers=auth_headers)
        assert r.status_code == 200
        u = db.query(M.User).filter(M.User.is_anonymized == True).first()  # noqa: E712
        assert u is not None
        assert u.display_name == "Удалённый пользователь"
        assert u.group_id is None
        assert not u.is_active

    def test_token_invalid_after_erasure(self, client, auth_headers):
        client.delete("/api/v2/auth/me", headers=auth_headers)
        assert client.get("/api/v2/auth/me", headers=auth_headers).status_code == 401

    def test_superadmin_cannot_self_delete(self, client, admin_headers):
        assert client.delete("/api/v2/auth/me", headers=admin_headers).status_code == 403


class TestSessions:
    def test_list_and_revoke(self, client, group):
        login = client.post("/api/v2/auth/login/student",
                            json={"group_name": group.name}).json()
        h = {"Authorization": f"Bearer {login['access_token']}"}

        sessions = client.get("/api/v2/auth/sessions", headers=h).json()
        assert len(sessions) >= 1

        r = client.post("/api/v2/auth/logout-all", headers=h)
        assert r.status_code == 200 and r.json()["revoked"] >= 1

        # После выхода refresh уже не работает
        assert client.post("/api/v2/auth/refresh",
                           json={"refresh_token": login["refresh_token"]}).status_code == 401


class TestRateLimitScope:
    """
    change-password проверяет пароль (текущий), как и вход, — значит
    и подбирать его можно так же, если не поставить под тот же жёсткий
    лимит, что у /login. Общий лимит API (300/мин) в тридцать раз
    мягче лимита входа (10/мин); с угнанным токеном (XSS, чужое
    устройство) этого достаточно для перебора за разумное время.
    """

    def test_change_password_uses_auth_scope_not_general_api_scope(self):
        from app.core.middleware import RateLimitMiddleware
        assert "/api/v2/auth/change-password" in RateLimitMiddleware.AUTH_PATHS


class TestSecurityHeaders:
    def test_headers_present(self, client):
        h = client.get("/api/version").headers
        assert h["X-Content-Type-Options"] == "nosniff"
        assert h["X-Frame-Options"] == "SAMEORIGIN"
        assert "Content-Security-Policy" in h
        assert "X-Request-ID" in h

    def test_request_id_is_echoed(self, client):
        r = client.get("/api/version", headers={"X-Request-ID": "my-trace-id"})
        assert r.headers["X-Request-ID"] == "my-trace-id"


class TestHealth:
    def test_liveness(self, client):
        assert client.get("/health/live").json()["status"] == "alive"

    def test_readiness(self, client):
        assert client.get("/health/ready").json()["status"] == "ready"

    def test_metrics_exposed(self, client):
        assert "fa_http_requests_total" in client.get("/metrics").text
