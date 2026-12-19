"""
app/services/watch_service.py — расписания, за которыми следит человек.

Список целей — это то, что раньше выражалось единственным полем
`users.group_id`. Здесь он заводится, упорядочивается и приводится
к виду, пригодному для показа; загрузка самих занятий остаётся
за ruz_client.

Правил всего три, и все они здесь, а не в обработчиках запросов,
потому что список меняется из трёх мест: мини-приложения, бота
Telegram и бота MAX.

  • Целей не больше MAX_PER_USER — иначе экран превращается
    в справочник, а каждое открытие тянет десяток запросов в чужую
    систему.
  • Основная цель ровно одна: с неё открывается приложение.
    Первая добавленная становится основной сама — человек не должен
    выбирать «основное» из одного элемента.
  • Повторно добавить ту же цель нельзя, но попытка — не ошибка:
    возвращается уже существующая запись. Нажатие на найденную
    группу должно работать одинаково, была она в списке или нет.
"""

from __future__ import annotations

import re
from datetime import date, timedelta

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.core.logging_config import get_logger
from app.core.security import Role
from app.models import Group, ScheduleWatch, User, utcnow
from app.services import ruz_client as ruz
from app.services import schedule_data as sd

log = get_logger("watches")

KINDS = ("group", "teacher")


class WatchError(Exception):
    """Ожидаемый отказ, о котором нужно сказать словами."""

    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


# ══════════════════════════════════════════════════════════════════
#  СПИСОК
# ══════════════════════════════════════════════════════════════════

def list_watches(db: Session, user_id: int) -> list[ScheduleWatch]:
    return (
        db.query(ScheduleWatch)
        .filter(ScheduleWatch.user_id == user_id)
        .order_by(ScheduleWatch.position, ScheduleWatch.id)
        .all()
    )


def as_dict(watch: ScheduleWatch) -> dict:
    return {
        "id": watch.id,
        "kind": watch.kind,
        "ruz_id": watch.ruz_id,
        "title": watch.title,
        "subtitle": watch.subtitle or "",
        "position": watch.position,
        "is_primary": bool(watch.is_primary),
        "notify": bool(watch.notify),
    }


def bind_group(db: Session, user: User, watch: ScheduleWatch) -> None:
    """
    Связывает учётную запись с учебной группой по выбранному расписанию.

    Пароль группы обучающемуся больше не выдаётся, и вопрос «в какой
    группе учится этот человек» решается иначе: группой считается та,
    расписание которой он сделал основным. Это не заявление о себе,
    а действие, которое он совершает в любом случае — приложение
    открывают ради расписания.

    Права это никому не добавляет: староста и преподаватель получают
    свой уровень паролем, и трогать их привязку нельзя — у старосты
    она даёт право заводить задания. Поэтому правило действует
    только для обучающегося.
    """
    if int(user.role) > int(Role.STUDENT):
        return
    if watch.kind != "group":
        return

    group = (
        db.query(Group)
        .filter(Group.ruz_id == str(watch.ruz_id), Group.is_active == True)  # noqa: E712
        .first()
    )
    if group is None or user.group_id == group.id:
        return

    user.group_id = group.id
    # Факультет и кафедра берутся у группы: по ним фильтруются
    # материалы, и рассогласование дало бы человеку чужой список
    if group.faculty_id:
        user.faculty_id = group.faculty_id
    if group.department_id:
        user.department_id = group.department_id
    db.commit()
    log.info("Группа определена по расписанию",
             user=user.id, group=group.name)


def primary_watch(db: Session, user_id: int) -> ScheduleWatch | None:
    items = list_watches(db, user_id)
    for item in items:
        if item.is_primary:
            return item
    return items[0] if items else None


# ══════════════════════════════════════════════════════════════════
#  ИЗМЕНЕНИЕ
# ══════════════════════════════════════════════════════════════════

_GUID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
    re.IGNORECASE,
)


def is_valid_ruz_id(kind: str, ruz_id: str) -> bool:
    """
    Код цели похож на настоящий код ruz.fa.ru.

    У группы он всегда числовой. У преподавателя их два разных:
    числовой — из расписания группы (заводит автосинхронизация), и
    GUID — из интерактивного поиска по ФИО (/api/search?type=person,
    см. разбор в app/services/ruz_client.py, _safe_id). Раньше
    принимались только цифры, и добавить преподавателя через поиск
    по имени было невозможно — GUID отбраковывался этой же проверкой,
    причём в двух разных местах (тут и в /api/v2/schedule/week), и
    заметно это было только на втором — код уже проходил в базу,
    а расписание не открывалось.
    """
    ruz_id = (ruz_id or "").strip()
    return bool(ruz_id.isdigit() or (kind == "teacher" and _GUID_RE.match(ruz_id)))


def add_watch(db: Session, user: User, *, kind: str, ruz_id: str,
              title: str, subtitle: str = "") -> ScheduleWatch:
    kind = (kind or "").strip().lower()
    if kind not in KINDS:
        raise WatchError("Следить можно за группой или преподавателем")

    ruz_id = str(ruz_id or "").strip()
    if not is_valid_ruz_id(kind, ruz_id):
        raise WatchError("Некорректный код в системе расписания")

    title = (title or "").strip()[:200]
    if not title:
        raise WatchError("Не указано название")

    existing = (
        db.query(ScheduleWatch)
        .filter(ScheduleWatch.user_id == user.id,
                ScheduleWatch.kind == kind,
                ScheduleWatch.ruz_id == ruz_id)
        .first()
    )
    if existing:
        return existing

    count = (
        db.query(func.count(ScheduleWatch.id))
        .filter(ScheduleWatch.user_id == user.id).scalar() or 0
    )
    if count >= ScheduleWatch.MAX_PER_USER:
        raise WatchError(
            f"Больше {ScheduleWatch.MAX_PER_USER} расписаний сразу не показать. "
            f"Уберите ненужное, чтобы добавить новое."
        )

    watch = ScheduleWatch(
        user_id=user.id, kind=kind, ruz_id=ruz_id,
        title=title, subtitle=(subtitle or "").strip()[:300] or None,
        position=count,
        is_primary=(count == 0),
        notify=True,
        created_at=utcnow(),
    )
    db.add(watch)
    db.commit()
    db.refresh(watch)
    log.info("Добавлено расписание", user=user.id, kind=kind, ruz_id=ruz_id)

    if watch.is_primary:
        bind_group(db, user, watch)
    return watch


def remove_watch(db: Session, user_id: int, watch_id: int) -> None:
    watch = (
        db.query(ScheduleWatch)
        .filter(ScheduleWatch.id == watch_id,
                ScheduleWatch.user_id == user_id)
        .first()
    )
    if watch is None:
        raise WatchError("Такого расписания в списке нет", status_code=404)

    was_primary = watch.is_primary
    db.delete(watch)
    db.flush()

    remaining = list_watches(db, user_id)
    # Список без основной цели оставил бы приложение без стартового
    # экрана, поэтому признак переходит к первой оставшейся
    if was_primary and remaining:
        remaining[0].is_primary = True
    for index, item in enumerate(remaining):
        item.position = index
    db.commit()


def set_primary(db: Session, user_id: int, watch_id: int) -> ScheduleWatch:
    items = list_watches(db, user_id)
    target = next((x for x in items if x.id == watch_id), None)
    if target is None:
        raise WatchError("Такого расписания в списке нет", status_code=404)
    for item in items:
        item.is_primary = (item.id == watch_id)
    db.commit()
    db.refresh(target)

    user = db.query(User).filter(User.id == user_id).first()
    if user is not None:
        bind_group(db, user, target)
    return target


def set_notify(db: Session, user_id: int, watch_id: int,
               notify: bool) -> ScheduleWatch:
    watch = (
        db.query(ScheduleWatch)
        .filter(ScheduleWatch.id == watch_id,
                ScheduleWatch.user_id == user_id)
        .first()
    )
    if watch is None:
        raise WatchError("Такого расписания в списке нет", status_code=404)
    watch.notify = bool(notify)
    db.commit()
    db.refresh(watch)
    return watch


def reorder(db: Session, user_id: int, order: list[int]) -> list[ScheduleWatch]:
    items = {x.id: x for x in list_watches(db, user_id)}
    position = 0
    for watch_id in order:
        item = items.pop(watch_id, None)
        if item is not None:
            item.position = position
            position += 1
    # Не упомянутые в запросе уходят в конец, а не теряются
    for item in items.values():
        item.position = position
        position += 1
    db.commit()
    return list_watches(db, user_id)


# ══════════════════════════════════════════════════════════════════
#  ПЕРВОЕ ЗАПОЛНЕНИЕ
# ══════════════════════════════════════════════════════════════════

def ensure_default(db: Session, user: User) -> ScheduleWatch | None:
    """
    Заводит первую цель из карточки пользователя.

    Нужно для тех, кто вошёл до появления списка, и для входа из
    бота, где группа известна с самого начала: пустой экран
    расписания у человека с заполненной группой выглядит поломкой.
    """
    if list_watches(db, user.id):
        return primary_watch(db, user.id)

    if user.ruz_teacher_id:
        return add_watch(
            db, user, kind="teacher", ruz_id=str(user.ruz_teacher_id),
            title=user.display_name or "Моё расписание",
            subtitle=user.position or "",
        )

    group: Group | None = user.group
    if group and group.ruz_id:
        return add_watch(
            db, user, kind="group", ruz_id=str(group.ruz_id),
            title=group.name, subtitle=group.ruz_description or "",
        )
    return None


# ══════════════════════════════════════════════════════════════════
#  ЗАГРУЗКА ЗАНЯТИЙ
# ══════════════════════════════════════════════════════════════════

async def lessons_for(kind: str, ruz_id: str,
                      first: date, last: date) -> list[sd.Lesson]:
    """Занятия цели за период, уже свёрнутые в пары."""
    start, finish = ruz.as_ruz_date(first), ruz.as_ruz_date(last)
    if kind == "teacher":
        raw = await ruz.teacher_lessons(str(ruz_id), start, finish)
    else:
        raw = await ruz.group_lessons(str(ruz_id), start, finish)
    return sd.collapse(raw)


async def week_for(kind: str, ruz_id: str, monday: date,
                   *, target: dict | None = None) -> dict:
    lessons = await lessons_for(kind, ruz_id, monday, monday + timedelta(days=6))
    return sd.week_payload(monday, lessons, target=target)


# Насколько вперёд заглядывать за сессией. Экзамены публикуют
# примерно за месяц, два месяца дают запас и не заставляют
# университетскую систему отдавать полгода занятий
EXAM_HORIZON_DAYS = 75


async def exams_for(kind: str, ruz_id: str,
                    since: date | None = None) -> list[dict]:
    since = since or date.today()
    lessons = await lessons_for(kind, ruz_id, since,
                                since + timedelta(days=EXAM_HORIZON_DAYS))
    return sd.exams(lessons)
