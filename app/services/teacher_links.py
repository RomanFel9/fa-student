"""
app/services/teacher_links.py — за какими группами закреплён преподаватель.

Раньше «свои группы» вычислялись так: группы, которым преподаватель
уже выдавал задания. Это замкнутый круг — у нового преподавателя
список пуст, а чтобы он появился, надо выдать задание, но выдавать
некуда. Заодно проверка прав пропускала преподавателя в любую группу.

Теперь закрепление хранится явно. Источников два:

* «schedule» — из расписания, обновляется синхронизацией;
* «manual» — поставлено вручную и синхронизацией не трогается:
  замены, совместные курсы и прочее, чего в расписании не видно.
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.core.logging_config import get_logger
from app.models import Group, TeacherGroup, User

log = get_logger("teacher_links")

SOURCE_SCHEDULE = "schedule"
SOURCE_MANUAL = "manual"


def group_ids_for(db: Session, user_id: int) -> set[int]:
    """Идентификаторы групп преподавателя. Используется при проверке прав."""
    rows = db.query(TeacherGroup.group_id).filter(
        TeacherGroup.user_id == user_id
    ).all()
    return {row[0] for row in rows}


def groups_for(db: Session, user: User) -> list[Group]:
    """Группы преподавателя, по алфавиту."""
    return (
        db.query(Group)
        .join(TeacherGroup, TeacherGroup.group_id == Group.id)
        .filter(TeacherGroup.user_id == user.id)
        .order_by(Group.name)
        .all()
    )


def link(db: Session, *, user_id: int, group_id: int,
         source: str = SOURCE_SCHEDULE) -> bool:
    """
    Закрепляет группу за преподавателем. True, если связь новая.

    Ручное закрепление сильнее: если связь уже есть из расписания,
    а её ставят вручную, источник повышается — иначе следующая
    синхронизация сняла бы то, что назначил человек.
    """
    existing = db.query(TeacherGroup).filter(
        TeacherGroup.user_id == user_id,
        TeacherGroup.group_id == group_id,
    ).first()

    if existing:
        if source == SOURCE_MANUAL and existing.source != SOURCE_MANUAL:
            existing.source = SOURCE_MANUAL
        return False

    db.add(TeacherGroup(user_id=user_id, group_id=group_id, source=source))
    # Сессия настроена с autoflush=False, поэтому без явного flush
    # добавленная связь не видна следующему запросу. Синхронизация
    # вызывает link() сотни раз в одной транзакции: повтор пары дал бы
    # нарушение уникальности при коммите и уронил бы её целиком.
    db.flush()
    return True


def unlink(db: Session, *, user_id: int, group_id: int) -> bool:
    removed = db.query(TeacherGroup).filter(
        TeacherGroup.user_id == user_id,
        TeacherGroup.group_id == group_id,
    ).delete(synchronize_session=False)
    return bool(removed)


def replace_schedule_links(db: Session, *, user_id: int,
                           group_ids: set[int]) -> tuple[int, int]:
    """
    Приводит связи «из расписания» к переданному набору.

    Пустой набор трактуется как «сведений нет» и связи не снимает:
    расписание могло не ответить, а снятие прав у преподавателя
    из-за сбоя чужого сервиса — цена несоразмерная. Убрать
    закрепление всегда можно вручную.

    Возвращает (добавлено, снято).
    """
    if not group_ids:
        return 0, 0

    current = db.query(TeacherGroup).filter(
        TeacherGroup.user_id == user_id,
        TeacherGroup.source == SOURCE_SCHEDULE,
    ).all()
    have = {row.group_id for row in current}

    added = 0
    for group_id in group_ids - have:
        if link(db, user_id=user_id, group_id=group_id, source=SOURCE_SCHEDULE):
            added += 1

    removed = 0
    for row in current:
        if row.group_id not in group_ids:
            db.delete(row)
            removed += 1

    return added, removed


def stats(db: Session) -> dict:
    """Сводка для диагностики: сколько связей и какого происхождения."""
    total = db.query(TeacherGroup).count()
    manual = db.query(TeacherGroup).filter(
        TeacherGroup.source == SOURCE_MANUAL).count()
    teachers = db.query(TeacherGroup.user_id).distinct().count()
    return {"links": total, "manual": manual, "teachers": teachers}
