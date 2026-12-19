"""
app/core/tls.py — доверие к корневым сертификатам российских сервисов.

`platform-api2.max.ru` и `ruz.fa.ru` подписаны сертификатами Минцифры.
В наборе `certifi`, которым по умолчанию пользуется httpx, этих корней
нет, поэтому запрос обрывается на рукопожатии:

    [SSL: CERTIFICATE_VERIFY_FAILED] unable to get local issuer certificate

Установка сертификата в Windows сама по себе не помогает: Python
не обращается к хранилищу сертификатов операционной системы, а читает
только файл certifi. Отсюда самая обидная разновидность этой ошибки —
«сертификат же установлен, а всё равно не работает».

Порядок поиска доверенных корней:

1. Файл из настройки `EXTRA_CA_BUNDLE`, если она задана.
2. Все файлы `*.pem` и `*.crt` в каталоге `certs/` рядом с проектом.
3. Хранилище операционной системы — если установлен пакет `truststore`.
   Тогда достаточно установить сертификат Минцифры в Windows обычным
   двойным щелчком.
4. Только `certifi` — как было раньше.

Проверка сертификата нигде не отключается: через это соединение
уходит токен бота, и его перехват означал бы полный доступ к боту.
"""

from __future__ import annotations

import ssl
from functools import lru_cache
from pathlib import Path

import certifi

from app.core.config import settings
from app.core.logging_config import get_logger

log = get_logger("tls")

CA_SUFFIXES = (".pem", ".crt", ".cer")


def extra_ca_files() -> list[Path]:
    """Дополнительные корневые сертификаты, найденные на диске."""
    if settings.EXTRA_CA_BUNDLE:
        path = Path(settings.EXTRA_CA_BUNDLE)
        return [path] if path.is_file() else []

    directory = Path(settings.CERTS_DIR)
    if not directory.is_dir():
        return []
    return sorted(
        p for p in directory.iterdir()
        if p.is_file() and p.suffix.lower() in CA_SUFFIXES
    )


def is_gost_certificate(pem_or_der: bytes) -> bool:
    """
    Подписан ли сертификат российскими алгоритмами ГОСТ.

    Отличать важно: OpenSSL, на котором работает Python, собран без
    модуля ГОСТ, и такой сертификат бесполезен — проверить подпись
    нечем. Ошибка при этом выглядит невнятно, а человек уверен,
    что скачал правильный файл.

    Все алгоритмы ГОСТ живут в российской ветви OID 1.2.643.
    """
    try:
        from cryptography import x509
    except ImportError:
        return False
    try:
        cert = (x509.load_pem_x509_certificate(pem_or_der)
                if b"-----BEGIN" in pem_or_der
                else x509.load_der_x509_certificate(pem_or_der))
        return cert.signature_algorithm_oid.dotted_string.startswith("1.2.643.")
    except Exception:
        return False


def _load_certificate(context: ssl.SSLContext, path: Path) -> bool:
    """
    Добавляет сертификат в контекст. True, если получилось.

    Понимает оба формата. Файлы с расширением .cer чаще всего
    двоичные (DER), а load_verify_locations принимает только
    текстовый PEM и отвечает невразумительным
    «no certificate or crl found».
    """
    try:
        raw = path.read_bytes()
    except OSError as exc:
        log.warning("Файл сертификата не читается",
                    file=str(path), error=str(exc)[:150])
        return False

    if is_gost_certificate(raw):
        # Не ошибка: файл просто не подходит этому инструменту.
        # Рядом почти всегда лежит рабочий RSA-вариант, и если он
        # загрузился, ничего не сломано. Красная строка на каждом
        # запуске про то, что чинить не нужно, — лишний шум; о том,
        # что подходящих сертификатов не нашлось вовсе, сообщает
        # отдельная проверка в ssl_context().
        log.info(
            "Сертификат ГОСТ пропущен: OpenSSL в составе Python собран "
            "без поддержки этих алгоритмов, подходит только вариант на RSA",
            file=path.name,
        )
        return False

    # DER распознаём по первому байту: 0x30 — начало структуры ASN.1
    if b"-----BEGIN" not in raw:
        try:
            pem = ssl.DER_cert_to_PEM_cert(raw)
        except Exception as exc:
            log.warning("Файл не похож ни на PEM, ни на DER",
                        file=path.name, error=str(exc)[:150])
            return False
        try:
            context.load_verify_locations(cadata=pem)
        except (OSError, ssl.SSLError) as exc:
            log.warning("Сертификат в формате DER загрузить не удалось",
                        file=path.name, error=str(exc)[:150])
            return False
        log.info("Сертификат переведён из DER в PEM", file=path.name)
        return True

    try:
        context.load_verify_locations(cafile=str(path))
    except (OSError, ssl.SSLError) as exc:
        log.warning("Сертификат не удалось загрузить",
                    file=path.name, error=str(exc)[:150])
        return False
    return True


@lru_cache(maxsize=1)
def ssl_context() -> ssl.SSLContext:
    """
    Контекст TLS для обращений к российским сервисам.

    Результат кэшируется: контекст неизменен, а разбор сертификатов
    на каждый запрос — лишняя работа. В тестах сбрасывается через
    `ssl_context.cache_clear()`.
    """
    files = extra_ca_files()
    if files:
        context = ssl.create_default_context(cafile=certifi.where())
        loaded = []
        for path in files:
            if _load_certificate(context, path):
                loaded.append(path.name)
        if loaded:
            log.info("Дополнительные корневые сертификаты загружены",
                     files=loaded)
            return context
        # Файлы есть, но ни один не пригодился — вот это уже сбой,
        # и человеку нужно сказать прямо, чего именно не хватает
        log.error(
            "Ни один сертификат из каталога не подошёл. Скачайте "
            "корневой и выпускающий на gosuslugi.ru/crt — вариант "
            "на RSA, файлы с «gost» в названии Python использовать "
            "не может",
            directory=str(settings.CERTS_DIR),
            files=[p.name for p in files],
        )

    try:
        import truststore
    except ImportError:
        log.debug("Пакет truststore не установлен, используется только certifi")
    else:
        log.info("Используется хранилище сертификатов операционной системы")
        return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)

    return ssl.create_default_context(cafile=certifi.where())


def trust_hint() -> str:
    """Подсказка для сообщения об ошибке проверки сертификата."""
    return (
        "Не удалось проверить сертификат сервера.\n\n"
        "Российские сервисы подписаны корневым сертификатом Минцифры,\n"
        "которого нет в стандартном наборе Python. Установки сертификата\n"
        "в Windows недостаточно: Python не читает хранилище системы.\n\n"
        "Как исправить — любой из способов:\n\n"
        "  1. Скачайте сертификаты с https://www.gosuslugi.ru/crt\n"
        f"     и положите файлы .pem в каталог {settings.CERTS_DIR}\n\n"
        "  2. Либо установите пакет, читающий хранилище Windows:\n"
        "         python -m pip install truststore\n"
        "     и добавьте сертификат Минцифры в доверенные корневые\n"
        "     центры сертификации Windows.\n\n"
        "  3. Либо укажите путь к файлу напрямую в .env:\n"
        "         EXTRA_CA_BUNDLE=C:\\путь\\к\\russian_trusted_root_ca.pem"
    )
