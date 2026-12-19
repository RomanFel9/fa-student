"""
app/services/storage.py — работа с загруженными файлами.

Меры безопасности:
  • Размер проверяется потоково, до полной загрузки в память.
  • Расширение сверяется с белым списком; сигнатура файла проверяется
    по первым байтам — переименованный .exe не пройдёт.
  • Имя файла обеззараживается: обход каталогов через «../» невозможен.
  • Считается sha256 — одинаковые файлы не дублируются на диске.
"""

from __future__ import annotations

import hashlib
import unicodedata
import uuid
from pathlib import Path

from fastapi import HTTPException, UploadFile

from app.core.config import settings
from app.core.logging_config import get_logger

log = get_logger("storage")

# Сигнатуры исполняемых форматов: такие файлы отклоняем,
# как бы они ни назывались
_DANGEROUS_SIGNATURES = [
    (b"MZ",            "исполняемый файл Windows"),
    (b"\x7fELF",       "исполняемый файл Linux"),
    (b"\xca\xfe\xba\xbe", "исполняемый файл macOS"),
    (b"#!",            "исполняемый скрипт"),
    (b"<?php",         "скрипт PHP"),
]

_CHUNK = 1024 * 1024  # 1 МиБ


def sanitize_filename(name: str) -> str:
    """
    Приводит имя файла к безопасному виду.
    Убирает пути, управляющие символы, ограничивает длину.
    """
    if not name:
        return "file"
    # Отбрасываем любые каталоги — защита от «../../etc/passwd»
    name = Path(name).name
    name = unicodedata.normalize("NFKD", name)
    cleaned = "".join(
        ch if (ch.isalnum() or ch in " ._-()[]") else "_"
        for ch in name
        if ch.isprintable()
    ).strip(" .")
    if not cleaned:
        cleaned = "file"
    if len(cleaned) > 120:
        stem, dot, ext = cleaned.rpartition(".")
        cleaned = (stem[:110] + dot + ext[:8]) if dot else cleaned[:120]
    return cleaned


def validate_extension(filename: str) -> str:
    ext = Path(filename or "").suffix.lower()
    if not ext:
        raise HTTPException(422, "У файла отсутствует расширение")
    if ext not in settings.ALLOWED_UPLOAD_EXTENSIONS:
        allowed = ", ".join(sorted(settings.ALLOWED_UPLOAD_EXTENSIONS)[:14])
        raise HTTPException(
            422,
            f"Файлы «{ext}» не принимаются. Допустимые форматы: {allowed} и другие документы.",
        )
    return ext


def _check_signature(head: bytes, filename: str) -> None:
    for sig, description in _DANGEROUS_SIGNATURES:
        if head.startswith(sig):
            log.warning("Отклонён файл с исполняемой сигнатурой",
                        filename=filename, kind=description)
            raise HTTPException(
                422, f"Файл отклонён: содержимое опознано как {description}"
            )


async def save_upload(
    upload: UploadFile, *, kind: str = "homework", uploaded_by: int | None = None,
) -> dict:
    """
    Сохраняет файл и возвращает сведения о нём.
    kind: homework | material
    """
    filename = upload.filename or "file"
    validate_extension(filename)

    target_dir = settings.homework_dir if kind == "homework" else settings.material_dir
    target_dir.mkdir(parents=True, exist_ok=True)

    safe_name = sanitize_filename(filename)
    tmp_path = target_dir / f".upload_{uuid.uuid4().hex}"

    digest = hashlib.sha256()
    total = 0
    first_chunk = True

    try:
        with open(tmp_path, "wb") as out:
            while chunk := await upload.read(_CHUNK):
                if first_chunk:
                    _check_signature(chunk[:16], filename)
                    first_chunk = False
                total += len(chunk)
                # Проверяем размер по мере чтения, а не после
                if total > settings.MAX_UPLOAD_BYTES:
                    raise HTTPException(
                        413,
                        f"Файл больше допустимых "
                        f"{settings.MAX_UPLOAD_BYTES // 1024 // 1024} МБ",
                    )
                digest.update(chunk)
                out.write(chunk)

        if total == 0:
            raise HTTPException(422, "Файл пустой")

        sha = digest.hexdigest()
        final_path = target_dir / f"{sha[:16]}_{safe_name}"

        if final_path.exists():
            # Такой файл уже загружен — повторно не храним
            tmp_path.unlink(missing_ok=True)
            log.info("Файл уже существует, используется имеющийся", sha=sha[:16])
        else:
            tmp_path.rename(final_path)

        return {
            "file_path": str(final_path),
            "original_name": filename[:300],
            "content_type": upload.content_type,
            "size_bytes": total,
            "sha256": sha,
            "uploaded_by": uploaded_by,
        }
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    finally:
        await upload.close()


def resolve_stored_path(file_path: str) -> Path:
    """
    Проверяет, что путь ведёт внутрь каталога данных.
    Защита от чтения произвольных файлов сервера.
    """
    try:
        resolved = Path(file_path).resolve()
        root = settings.DATA_DIR.resolve()
    except Exception:
        raise HTTPException(400, "Некорректный путь к файлу") from None

    if root not in resolved.parents and resolved != root:
        log.warning("Попытка доступа к файлу вне каталога данных", path=file_path)
        raise HTTPException(403, "Доступ к файлу запрещён")
    if not resolved.exists() or not resolved.is_file():
        raise HTTPException(404, "Файл не найден")
    return resolved


def delete_stored_file(file_path: str) -> bool:
    try:
        path = resolve_stored_path(file_path)
        path.unlink()
        return True
    except HTTPException:
        return False
    except Exception as exc:
        log.warning("Не удалось удалить файл", path=file_path, error=str(exc))
        return False


def content_disposition(filename: str) -> str:
    """
    Формирует заголовок по RFC 5987.
    HTTP-заголовки допускают только latin-1, поэтому кириллица
    передаётся в процентном кодировании.
    """
    from urllib.parse import quote

    ascii_name = "".join(
        ch if (ch.isascii() and (ch.isalnum() or ch in "._-")) else "_"
        for ch in (filename or "file")
    ) or "file"
    return f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(filename or 'file')}"
