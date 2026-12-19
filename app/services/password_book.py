"""
app/services/password_book.py — таблица паролей: выгрузка и приём правок.

Пароль существует в открытом виде ровно один раз — в тот момент,
когда его выпустили. Дальше в базе остаётся необратимый отпечаток,
и узнать пароль неоткуда. Поэтому единственная защита от «пароль
выпущен, а раздать нечего» — записать его в файл сразу, тем же
действием, а не отдельной командой, которую можно забыть.

Раньше выгрузка была именно отдельной: синхронизация писала файл,
а перевыпуск пароля через бота или админку — нет. Пароль менялся,
человек его не узнавал, и группа теряла доступ молча.

Обратная сторона того же файла — правка. Таблицу открывают, чтобы
раздать пароли, и там же удобнее всего их поменять: вписать свой
для конкретной группы. Файл читается обратно, и вписанное вручную
становится действующим паролем. Проверка «изменилось ли» идёт
сверкой с отпечатком: совпал — трогать нечего, не совпал — это
новый пароль.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from sqlalchemy.orm import Session

from app.core.clock import local_now
from app.core.config import settings
from app.core.logging_config import get_logger
from app.core.security import hash_password, verify_password
from app.models import Group, User, utcnow

log = get_logger("passwords")

# Где лежат таблицы. Отдельная папка, а не общая свалка: файлы
# содержат открытые пароли, и держать их вперемешку с выгрузками
# расписания — верный способ однажды переслать не то
BOOK_DIR_NAME = "passwords"

GROUP_SHEET = "Группы"
TEACHER_SHEET = "Преподаватели"


def book_dir() -> Path:
    """
    Папка с таблицами паролей.

    Та же, куда пишет синхронизация: две папки означали бы, что
    половина паролей лежит в одной, половина в другой, и человек
    ищет не там. Настройка одна — RUZ_SYNC_EXPORT_DIR.
    """
    directory = Path(settings.RUZ_SYNC_EXPORT_DIR or f"./data/{BOOK_DIR_NAME}")
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def _safe(text: str) -> str:
    """Кусок имени файла без того, что Windows не разрешает."""
    return re.sub(r"[^\w\-. ]+", "_", text, flags=re.UNICODE).strip("_ ") or "пароли"


# ══════════════════════════════════════════════════════════════════
#  ВЫГРУЗКА
# ══════════════════════════════════════════════════════════════════

@dataclass
class PasswordBook:
    """Что выпущено за одно действие."""
    reason: str = "обновление"
    groups: list[dict] = field(default_factory=list)
    teachers: list[dict] = field(default_factory=list)

    @property
    def is_empty(self) -> bool:
        return not self.groups and not self.teachers


def save(book: PasswordBook, *, directory: Path | None = None) -> Path | None:
    """
    Записывает таблицу и возвращает путь к ней.

    Пустую книгу не пишем: файл без единого пароля только сбивает
    с толку — кажется, что пароли где-то есть.
    """
    if book.is_empty:
        return None

    from app.services.sync_service import SyncResult, build_workbook

    # Переиспользуем сборку таблицы из синхронизации: у файла один
    # вид независимо от того, что послужило поводом
    result = SyncResult()
    result.group_rows = list(book.groups)
    result.teacher_rows = list(book.teachers)

    moment: datetime = local_now()
    name = f"пароли_{moment:%Y-%m-%d_%H-%M}_{_safe(book.reason)}.xlsx"
    path = (directory or book_dir()) / name

    try:
        path.write_bytes(build_workbook(result))
    except Exception as exc:
        # Молча пропустить нельзя: пароли уже выпущены, и если файла
        # нет, они потеряны безвозвратно
        log.error("Не удалось записать таблицу паролей",
                  path=str(path), error=str(exc)[:200])
        raise

    log.info("Таблица паролей записана", path=str(path),
             groups=len(book.groups), teachers=len(book.teachers),
             reason=book.reason)
    return path


def mark_exported(db: Session, book: PasswordBook) -> int:
    """
    Отмечает, что пароли этих групп попали в файл.

    Без отметки нельзя отличить группу, пароль которой раздан, от
    группы, пароль которой выпущен и потерян вместе с прерванным
    процессом. Первую трогать нельзя — люди уже вошли; вторую нужно
    перевыпускать.
    """
    names = [row["group"] for row in book.groups if row.get("group")]
    if not names:
        return 0

    moment = utcnow()
    updated = 0
    for start in range(0, len(names), 400):
        chunk = names[start:start + 400]
        updated += (
            db.query(Group)
            .filter(Group.name.in_(chunk))
            .update({Group.passwords_exported_at: moment},
                    synchronize_session=False)
        )
    db.commit()
    return updated


def record(db: Session, *, reason: str,
           groups: list[dict] | None = None,
           teachers: list[dict] | None = None) -> Path | None:
    """
    Записать выпущенные пароли и отметить их выгруженными.

    Точка, через которую обязано проходить любое изменение пароля.
    Вызов из одного места вместо трёх — не аккуратность ради
    аккуратности: пропущенный вызов означает потерянный пароль,
    а заметить пропуск можно только когда кто-то не смог войти.
    """
    book = PasswordBook(reason=reason, groups=groups or [], teachers=teachers or [])
    path = save(book)
    if path is not None:
        mark_exported(db, book)
    return path


def group_row(group: Group, *, editor_password: str = "") -> dict:
    """Строка таблицы для одной группы."""
    from app import fa_structure as FA

    faculty = group.faculty
    level = FA.LEVEL_BY_CODE.get(group.education_level or "bachelor", {})
    form = FA.FORM_BY_CODE.get(group.education_form or "full_time", {})
    return {
        "group": group.name,
        "faculty": faculty.short_name if faculty else "—",
        "course": group.course or "—",
        "level": level.get("short", "—"),
        "form": form.get("short", "—"),
        "editor_password": editor_password,
    }


def teacher_row(user: User, password: str) -> dict:
    return {
        "name": user.display_name or "Преподаватель",
        "department": (user.department.name if user.department else "—"),
        "login": user.login or "—",
        "password": password,
    }


# ══════════════════════════════════════════════════════════════════
#  ПРИЁМ ПРАВОК
# ══════════════════════════════════════════════════════════════════

@dataclass
class ApplyReport:
    """Что дало чтение таблицы обратно."""
    changed_groups: list[str] = field(default_factory=list)
    changed_teachers: list[str] = field(default_factory=list)
    unchanged: int = 0
    missing: list[str] = field(default_factory=list)
    weak: list[str] = field(default_factory=list)

    @property
    def total_changed(self) -> int:
        return len(self.changed_groups) + len(self.changed_teachers)


# Пароль короче этого не защищает ничего. Такое значение в таблице —
# почти наверняка описка или остаток от правки, и принимать его
# опаснее, чем отвергнуть с объяснением
MIN_PASSWORD_LEN = 6


def _cell(value) -> str:
    return str(value).strip() if value is not None else ""


def apply_workbook(db: Session, path: Path) -> ApplyReport:
    """
    Применяет пароли из таблицы к системе.

    Читаются те же листы, что и пишутся. Для каждой строки пароль
    сверяется с отпечатком в базе: совпал — строку пропускаем,
    не совпал — это правка, и она становится новым паролем.

    Сверка обязательна. Без неё повторный запуск переустанавливал бы
    все пароли подряд: хеш соли каждый раз новый, и «одинаковые»
    пароли выглядели бы разными — а заодно у каждой группы менялась
    бы отметка времени, и понять, что именно правили, стало бы
    невозможно.
    """
    from openpyxl import load_workbook

    report = ApplyReport()
    wb = load_workbook(path, data_only=True)

    if GROUP_SHEET in wb.sheetnames:
        _apply_groups(db, wb[GROUP_SHEET], report)
    if TEACHER_SHEET in wb.sheetnames:
        _apply_teachers(db, wb[TEACHER_SHEET], report)

    db.commit()
    log.info("Таблица паролей применена", path=str(path),
             groups=len(report.changed_groups),
             teachers=len(report.changed_teachers),
             unchanged=report.unchanged, missing=len(report.missing))
    return report


def _header_map(sheet) -> dict[str, int]:
    """
    Ищет строку заголовков и возвращает номера нужных столбцов.

    Заголовок не в первой строке: над ним стоит название с датой
    выдачи. Искать по содержимому надёжнее, чем по номеру строки, —
    файл могли открыть и что-то сверху дописать.
    """
    for row in sheet.iter_rows(min_row=1, max_row=8):
        titles = {_cell(c.value).lower(): c.column for c in row}
        if "группа" in titles or "преподаватель" in titles:
            return titles
    return {}


def _apply_groups(db: Session, sheet, report: ApplyReport) -> None:
    titles = _header_map(sheet)
    name_col = titles.get("группа")
    if not name_col:
        return

    editor_col = titles.get("пароль старосты")
    header_row = next(
        (row[0].row for row in sheet.iter_rows(min_row=1, max_row=8)
         if any(_cell(c.value).lower() == "группа" for c in row)), 1)

    for row in sheet.iter_rows(min_row=header_row + 1):
        name = _cell(row[name_col - 1].value) if name_col <= len(row) else ""
        if not name:
            continue

        group = db.query(Group).filter(Group.name == name).first()
        if group is None:
            report.missing.append(name)
            continue

        changed = False
        for column, field_name, label in (
            (editor_col, "editor_password_hash", "старосты"),
        ):
            if not column or column > len(row):
                continue
            value = _cell(row[column - 1].value)
            if not value:
                continue

            current = getattr(group, field_name)
            if current and verify_password(value, current):
                continue                      # пароль не меняли

            if len(value) < MIN_PASSWORD_LEN:
                report.weak.append(f"{name} ({label})")
                continue

            setattr(group, field_name, hash_password(value))
            changed = True

        if changed:
            # Прежний общий пароль больше не действует: иначе у группы
            # осталось бы два рабочих пароля, о втором из которых
            # никто не помнит
            group.password_hash = None
            group.password_set_at = utcnow()
            group.passwords_exported_at = utcnow()
            report.changed_groups.append(name)
        else:
            report.unchanged += 1


def _apply_teachers(db: Session, sheet, report: ApplyReport) -> None:
    titles = _header_map(sheet)
    login_col = titles.get("логин")
    password_col = titles.get("пароль")
    if not login_col or not password_col:
        return

    header_row = next(
        (row[0].row for row in sheet.iter_rows(min_row=1, max_row=8)
         if any(_cell(c.value).lower() == "логин" for c in row)), 1)

    for row in sheet.iter_rows(min_row=header_row + 1):
        if login_col > len(row) or password_col > len(row):
            continue
        login = _cell(row[login_col - 1].value)
        value = _cell(row[password_col - 1].value)
        if not login or login == "—" or not value:
            continue

        user = db.query(User).filter(User.login == login).first()
        if user is None:
            report.missing.append(login)
            continue

        if user.password_hash and verify_password(value, user.password_hash):
            report.unchanged += 1
            continue

        if len(value) < MIN_PASSWORD_LEN:
            report.weak.append(login)
            continue

        user.password_hash = hash_password(value)
        user.password_changed_at = utcnow()
        # Пароль вписан человеком осознанно — это уже не выданный
        # системой временный, и подсказывать сменить его незачем
        user.password_is_temporary = False
        report.changed_teachers.append(login)
