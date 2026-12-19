"""Тесты криптографии и токенов."""
import pytest

from app.core.security import (
    Role,
    TokenError,
    create_access_token,
    create_refresh_token,
    decode_token,
    generate_password,
    hash_password,
    is_legacy_sha256,
    verify_legacy_sha256,
    verify_password,
)


class TestPasswordHashing:
    def test_hash_verifies(self):
        h = hash_password("MySecret123!")
        assert verify_password("MySecret123!", h)

    def test_wrong_password_rejected(self):
        h = hash_password("MySecret123!")
        assert not verify_password("WrongPassword", h)

    def test_salt_is_unique(self):
        """Одинаковые пароли дают разные хеши — защита от радужных таблиц."""
        assert hash_password("same") != hash_password("same")

    def test_uses_argon2id(self):
        assert hash_password("x").startswith("$argon2id$")

    def test_empty_password_rejected(self):
        with pytest.raises(ValueError):
            hash_password("")

    def test_verify_handles_garbage(self):
        assert not verify_password("x", "не-хеш")
        assert not verify_password("x", "")

    def test_legacy_sha256_detection(self):
        import hashlib
        old = hashlib.sha256(b"password").hexdigest()
        assert is_legacy_sha256(old)
        assert verify_legacy_sha256("password", old)
        assert not is_legacy_sha256(hash_password("password"))


class TestTokens:
    def test_access_roundtrip(self):
        token, jti, _ = create_access_token(user_id=1, role=Role.EDITOR, group_id=5)
        p = decode_token(token)
        assert p["sub"] == "1" and p["gid"] == 5 and p["jti"] == jti

    def test_type_confusion_blocked(self):
        """Refresh-токен нельзя использовать как access."""
        token, _, _ = create_refresh_token(user_id=1)
        with pytest.raises(TokenError):
            decode_token(token, expected_type="access")

    def test_tampered_token_rejected(self):
        token, _, _ = create_access_token(user_id=1, role=Role.STUDENT)
        with pytest.raises(TokenError):
            decode_token(token[:-6] + "AAAAAA")

    def test_wrong_signature_rejected(self):
        import jwt
        forged = jwt.encode(
            {"sub": "1", "typ": "access", "jti": "x", "exp": 9999999999,
             "iat": 1, "iss": "fa-student"},
            "чужой-ключ", algorithm="HS256",
        )
        with pytest.raises(TokenError):
            decode_token(forged)

    def test_jti_unique(self):
        _, a, _ = create_access_token(user_id=1, role=Role.STUDENT)
        _, b, _ = create_access_token(user_id=1, role=Role.STUDENT)
        assert a != b


class TestRoles:
    def test_hierarchy(self):
        assert Role.SUPERADMIN > Role.FACULTY_ADMIN > Role.DEPT_ADMIN
        assert Role.DEPT_ADMIN > Role.TEACHER > Role.EDITOR > Role.STUDENT

    def test_from_string(self):
        assert Role.from_string("faculty_admin") == Role.FACULTY_ADMIN
        assert Role.from_string("несуществующая") == Role.STUDENT


def test_generated_password_has_no_ambiguous_chars():
    for _ in range(50):
        pwd = generate_password(16)
        assert len(pwd) == 16
        assert not set(pwd) & set("0O1lI5S8B")
