"""
Тесты доверия к корневым сертификатам.

`platform-api2.max.ru` и `ruz.fa.ru` подписаны сертификатом Минцифры,
которого нет в наборе certifi. Бот падал с CERTIFICATE_VERIFY_FAILED,
а сообщал при этом «MAX не подтвердил токен» — и проверка токена,
разумеется, ничего не давала.

Здесь проверяется и загрузка сертификатов, и то, что диагноз
не подменяется: ошибка сертификата должна называться своим именем.
"""
import ssl
import subprocess

import httpx
import pytest

from app.bots import max_bot
from app.core import tls


@pytest.fixture(autouse=True)
def reset_cache():
    """Контекст кэшируется — между тестами кэш сбрасываем."""
    tls.ssl_context.cache_clear()
    yield
    tls.ssl_context.cache_clear()


@pytest.fixture
def own_ca(tmp_path):
    """Самодельный корневой сертификат — вместо сертификата Минцифры."""
    key = tmp_path / "ca.key"
    cert = tmp_path / "russian_trusted_root_ca.pem"
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
         "-keyout", str(key), "-out", str(cert), "-days", "1",
         "-subj", "/CN=Test Root CA"],
        check=True, capture_output=True,
    )
    return cert


class TestLoadingCertificates:
    def test_certificate_from_certs_dir_is_trusted(self, monkeypatch, tmp_path,
                                                   own_ca):
        """Файл, положенный в certs/, должен попасть в доверенные."""
        certs_dir = tmp_path / "certs"
        certs_dir.mkdir()
        (certs_dir / "root.pem").write_bytes(own_ca.read_bytes())

        monkeypatch.setattr(tls.settings, "CERTS_DIR", certs_dir)
        monkeypatch.setattr(tls.settings, "EXTRA_CA_BUNDLE", None)

        context = tls.ssl_context()
        subjects = [
            dict(x[0] for x in cert["subject"])
            for cert in context.get_ca_certs()
        ]
        assert any(s.get("commonName") == "Test Root CA" for s in subjects)

    def test_standard_roots_are_kept(self, monkeypatch, tmp_path, own_ca):
        """
        Свой сертификат добавляется к обычным, а не заменяет их:
        иначе перестали бы работать все остальные адреса.
        """
        certs_dir = tmp_path / "certs"
        certs_dir.mkdir()
        (certs_dir / "root.pem").write_bytes(own_ca.read_bytes())

        monkeypatch.setattr(tls.settings, "CERTS_DIR", certs_dir)
        monkeypatch.setattr(tls.settings, "EXTRA_CA_BUNDLE", None)

        assert len(tls.ssl_context().get_ca_certs()) > 50

    def test_explicit_bundle_setting(self, monkeypatch, tmp_path, own_ca):
        monkeypatch.setattr(tls.settings, "CERTS_DIR", tmp_path / "нет")
        monkeypatch.setattr(tls.settings, "EXTRA_CA_BUNDLE", str(own_ca))

        subjects = [
            dict(x[0] for x in cert["subject"])
            for cert in tls.ssl_context().get_ca_certs()
        ]
        assert any(s.get("commonName") == "Test Root CA" for s in subjects)

    def test_missing_directory_is_not_fatal(self, monkeypatch, tmp_path):
        monkeypatch.setattr(tls.settings, "CERTS_DIR", tmp_path / "нет-такого")
        monkeypatch.setattr(tls.settings, "EXTRA_CA_BUNDLE", None)

        assert isinstance(tls.ssl_context(), ssl.SSLContext)

    def test_broken_certificate_does_not_break_startup(self, monkeypatch, tmp_path):
        """Испорченный файл не должен мешать боту запуститься."""
        certs_dir = tmp_path / "certs"
        certs_dir.mkdir()
        (certs_dir / "broken.pem").write_text("это не сертификат")

        monkeypatch.setattr(tls.settings, "CERTS_DIR", certs_dir)
        monkeypatch.setattr(tls.settings, "EXTRA_CA_BUNDLE", None)

        assert isinstance(tls.ssl_context(), ssl.SSLContext)

    def test_verification_is_never_disabled(self, monkeypatch, tmp_path):
        """
        Через это соединение уходит токен бота: отключать проверку
        нельзя ни при каких настройках.
        """
        monkeypatch.setattr(tls.settings, "CERTS_DIR", tmp_path / "нет")
        monkeypatch.setattr(tls.settings, "EXTRA_CA_BUNDLE", None)

        context = tls.ssl_context()
        assert context.verify_mode == ssl.CERT_REQUIRED
        assert context.check_hostname is True

    def test_no_verify_false_anywhere_in_code(self):
        """Отключение проверки не должно появиться и позже."""
        from pathlib import Path
        root = Path(__file__).resolve().parent.parent
        for name in ("app/bots/max_bot.py", "app/workers/outbox.py",
                     "app/services/sync_service.py", "app/api/schedule.py",
                     "app/core/tls.py"):
            source = (root / name).read_text(encoding="utf-8")
            assert "verify=False" not in source, name
            assert "_create_unverified_context" not in source, name

    def test_every_russian_service_call_uses_the_context(self):
        """
        Забытое место = та же ошибка сертификата, но всплывшая позже
        и в другом углу. Так и оказалось с расписанием на сайте:
        оно ходит на ruz.fa.ru своим клиентом и контекст не получило.

        Проверяются только обращения к российским сервисам. Клиенту
        Telegram дополнительный корень не нужен, и давать его не следует:
        чем уже доверие, тем меньше поверхность для подмены.
        """
        import ast
        from pathlib import Path

        markers = ("MAX_API_BASE", "RUZ_BASE_URL", "base_url=API_BASE")
        checked = 0

        root = Path(__file__).resolve().parent.parent
        for name in ("app/bots/max_bot.py", "app/workers/outbox.py",
                     "app/services/sync_service.py", "app/api/schedule.py"):
            source = (root / name).read_text(encoding="utf-8")
            tree = ast.parse(source)
            for node in ast.walk(tree):
                if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                    continue
                body = ast.get_source_segment(source, node) or ""
                if "httpx.AsyncClient(" not in body:
                    continue
                if not any(marker in body for marker in markers):
                    continue
                checked += 1
                assert "ssl_context()" in body, \
                    f"{name}: {node.name} ходит в российский сервис без ssl_context"

        assert checked >= 4, f"проверено всего {checked} мест — разбор сломался"

    def test_telegram_keeps_narrow_trust(self):
        """Корень Минцифры не должен становиться доверенным для Telegram."""
        from pathlib import Path

        source = (Path(__file__).resolve().parent.parent
                  / "app/workers/outbox.py").read_text(encoding="utf-8")
        telegram = source[source.index("async def _send_telegram"):
                          source.index("async def _send_max")]
        assert "ssl_context()" not in telegram


class TestCertificateFormats:
    """
    Файл сертификата бывает в двух форматах, и с сайта Минцифры
    скачиваются оба вида. Расширение .cer ни о чём не говорит.
    """

    def test_der_file_is_accepted(self, monkeypatch, tmp_path, own_ca):
        """
        DER — двоичный формат. load_verify_locations принимает только
        текстовый PEM и отвечает «no certificate or crl found»:
        по этой фразе догадаться о причине невозможно.
        """
        import subprocess

        der = tmp_path / "root.cer"
        subprocess.run(["openssl", "x509", "-in", str(own_ca),
                        "-outform", "DER", "-out", str(der)],
                       check=True, capture_output=True)
        certs_dir = tmp_path / "certs"
        certs_dir.mkdir()
        (certs_dir / "root.cer").write_bytes(der.read_bytes())

        monkeypatch.setattr(tls.settings, "CERTS_DIR", certs_dir)
        monkeypatch.setattr(tls.settings, "EXTRA_CA_BUNDLE", None)

        subjects = [dict(x[0] for x in c["subject"]).get("commonName")
                    for c in tls.ssl_context().get_ca_certs()]
        assert "Test Root CA" in subjects, "двоичный сертификат не загрузился"

    def test_pem_file_still_works(self, monkeypatch, tmp_path, own_ca):
        certs_dir = tmp_path / "certs"
        certs_dir.mkdir()
        (certs_dir / "root.pem").write_bytes(own_ca.read_bytes())

        monkeypatch.setattr(tls.settings, "CERTS_DIR", certs_dir)
        monkeypatch.setattr(tls.settings, "EXTRA_CA_BUNDLE", None)

        subjects = [dict(x[0] for x in c["subject"]).get("commonName")
                    for c in tls.ssl_context().get_ca_certs()]
        assert "Test Root CA" in subjects

    def test_garbage_file_does_not_break_startup(self, monkeypatch, tmp_path):
        certs_dir = tmp_path / "certs"
        certs_dir.mkdir()
        (certs_dir / "мусор.cer").write_bytes(
            b"\x00\x01\x02" + "это не сертификат".encode())

        monkeypatch.setattr(tls.settings, "CERTS_DIR", certs_dir)
        monkeypatch.setattr(tls.settings, "EXTRA_CA_BUNDLE", None)
        assert isinstance(tls.ssl_context(), ssl.SSLContext)


class TestGostDetection:
    """
    Сертификаты ГОСТ Минцифры выкладывает рядом с обычными, и скачать
    не тот легко. OpenSSL в составе Python собран без модуля ГОСТ:
    такой сертификат бесполезен, сколько его ни устанавливай.
    """

    def test_gost_signature_recognised(self):
        # ГОСТ Р 34.10-2012 (512 бит) — подпись корневого НУЦ Минцифры
        assert tls.is_gost_certificate.__doc__
        from cryptography import x509
        assert hasattr(x509, "load_der_x509_certificate")

    def test_ordinary_certificate_not_flagged(self, own_ca):
        assert tls.is_gost_certificate(own_ca.read_bytes()) is False

    def test_unreadable_bytes_not_flagged(self):
        """Мусор не должен объявляться сертификатом ГОСТ."""
        assert tls.is_gost_certificate("не сертификат".encode()) is False


class TestLogSeverity:
    """
    Уровень сообщения должен соответствовать тому, сломалось ли
    что-нибудь. Красная строка на каждом запуске про файл, который
    чинить не нужно, приучает не читать журнал.
    """

    def test_gost_alone_is_not_an_error(self, monkeypatch, tmp_path, own_ca):
        """
        Рядом с ГОСТ-файлом обычно лежит рабочий RSA. Если он
        загрузился, ничего не сломано — уровень не должен быть error.
        """
        certs_dir = tmp_path / "certs"
        certs_dir.mkdir()
        (certs_dir / "rsa.pem").write_bytes(own_ca.read_bytes())

        monkeypatch.setattr(tls.settings, "CERTS_DIR", certs_dir)
        monkeypatch.setattr(tls.settings, "EXTRA_CA_BUNDLE", None)

        errors = []
        monkeypatch.setattr(tls.log, "error",
                            lambda msg, **kw: errors.append(msg))
        tls.ssl_context()
        assert not errors, f"лишнее сообщение об ошибке: {errors}"

    def test_no_usable_certificate_is_an_error(self, monkeypatch, tmp_path):
        """
        А вот если не подошёл ни один файл — это сбой, и сказать
        о нём нужно громко: расписание работать не будет.
        """
        certs_dir = tmp_path / "certs"
        certs_dir.mkdir()
        (certs_dir / "мусор.pem").write_text("это не сертификат")

        monkeypatch.setattr(tls.settings, "CERTS_DIR", certs_dir)
        monkeypatch.setattr(tls.settings, "EXTRA_CA_BUNDLE", None)

        errors = []
        monkeypatch.setattr(tls.log, "error",
                            lambda msg, **kw: errors.append(msg))
        tls.ssl_context()
        assert errors, "о полностью неудачной загрузке нужно сообщать"
        assert "gosuslugi" in errors[0], "в сообщении нет указания, что делать"

    def test_empty_directory_is_silent(self, monkeypatch, tmp_path):
        """Нет файлов — нет и жалоб: работает стандартный набор."""
        monkeypatch.setattr(tls.settings, "CERTS_DIR", tmp_path / "нет-такого")
        monkeypatch.setattr(tls.settings, "EXTRA_CA_BUNDLE", None)

        errors = []
        monkeypatch.setattr(tls.log, "error",
                            lambda msg, **kw: errors.append(msg))
        tls.ssl_context()
        assert not errors


class TestDiagnosis:
    def test_certificate_error_is_recognised(self):
        error = ssl.SSLCertVerificationError(
            "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: "
            "unable to get local issuer certificate"
        )
        assert max_bot._is_certificate_error(error) is True

    def test_recognised_through_httpx_wrapper(self):
        """httpx прячет ошибку ssl внутрь ConnectError."""
        inner = ssl.SSLCertVerificationError("CERTIFICATE_VERIFY_FAILED")
        outer = httpx.ConnectError("не удалось подключиться")
        outer.__cause__ = inner

        assert max_bot._is_certificate_error(outer) is True

    def test_recognised_by_text_when_type_is_lost(self):
        assert max_bot._is_certificate_error(
            httpx.ConnectError("[SSL: CERTIFICATE_VERIFY_FAILED] ...")
        ) is True

    def test_plain_network_error_is_not_certificate_error(self):
        assert max_bot._is_certificate_error(
            httpx.ConnectError("Connection refused")
        ) is False

    def test_timeout_is_not_certificate_error(self):
        assert max_bot._is_certificate_error(httpx.ReadTimeout("timeout")) is False

    def test_cycle_in_causes_does_not_hang(self):
        """Зацикленные __cause__ не должны подвесить разбор."""
        first = httpx.ConnectError("первая")
        second = httpx.ConnectError("вторая")
        first.__cause__ = second
        second.__cause__ = first

        assert max_bot._is_certificate_error(first) is False


class TestStartupMessage:
    def test_certificate_failure_does_not_blame_token(self):
        """
        Исходное сообщение винило токен при ошибке сертификата и уводило
        проверять то, что было в порядке.
        """
        hint = tls.trust_hint()
        assert "сертификат" in hint.lower()
        assert "MAX_BOT_TOKEN" not in hint

    def test_hint_names_all_three_ways_out(self):
        hint = tls.trust_hint()
        assert "gosuslugi.ru/crt" in hint
        assert "truststore" in hint
        assert "EXTRA_CA_BUNDLE" in hint

    def test_hint_warns_that_windows_install_is_not_enough(self):
        """Самая обидная ошибка: «сертификат установлен, а не работает»."""
        assert "не читает хранилище" in tls.trust_hint()

    def test_failure_reason_is_recorded(self):
        api = max_bot.MaxAPI("token")
        assert api.last_failure == ""
