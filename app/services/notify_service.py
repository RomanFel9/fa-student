"""
app/services/notify_service.py — уведомления внутри системы.

Сообщение в мессенджер доходит не всегда: его отключают, оно тонет
в потоке чатов, а преподаватель, заходящий раз в неделю, читает
не переписку с ботом, а свой кабинет. Поэтому у каждого события
два адреса: очередь исходящих сообщений и запись здесь, которую
видно по счётчику на колокольчике.

Одно другому не мешает. Мессенджер быстрее — он застаёт человека
там, где тот сейчас; кабинет надёжнее — он ничего не теряет и
показывает накопившееся целиком.
"""

from __future__ import annotations

from sqlalchemy import func
from sqlalchemy.orm import Session, joinedload

from app.core.logging_config import get_logger
from app.models import Homework, HomeworkComment, Notification, User, utcnow

log = get_logger("notify")

# Сколько уведомлений показывать разом. Больше человек всё равно
# не разберёт, а старые перестают что-либо значить
PAGE_SIZE = 30

# Сколько хранить. Уведомление недельной давности о вопросе,
# на который давно ответили, — мусор, мешающий увидеть новое
KEEP_DAYS = 60


def notify(db: Session, *, user_id: int, kind: str, title: str,
           body: str = "", homework_id: int | None = None,
           comment_id: int | None = None) -> Notification:
    """Кладёт уведомление в кабинет. Commit оставлен вызывающему."""
    item = Notification(
        user_id=user_id, kind=kind, title=title[:200], body=body or None,
        homework_id=homework_id, comment_id=comment_id,
    )
    db.add(item)
    return item


def notify_many(db: Session, *, user_ids: list[int], **fields) -> int:
    seen: set[int] = set()
    for user_id in user_ids:
        if user_id in seen:
            continue
        seen.add(user_id)
        notify(db, user_id=user_id, **fields)
    return len(seen)


# ══════════════════════════════════════════════════════════════════
#  ЧТЕНИЕ
# ══════════════════════════════════════════════════════════════════

def unread_count(db: Session, user_id: int) -> int:
    return (
        db.query(func.count(Notification.id))
        .filter(Notification.user_id == user_id,
                Notification.is_read == False)  # noqa: E712
        .scalar() or 0
    )


def listing(db: Session, user_id: int, *, limit: int = PAGE_SIZE,
            unread_only: bool = False) -> list[Notification]:
    query = (
        db.query(Notification)
        .options(joinedload(Notification.homework))
        .filter(Notification.user_id == user_id)
    )
    if unread_only:
        query = query.filter(Notification.is_read == False)  # noqa: E712
    return query.order_by(Notification.created_at.desc()).limit(limit).all()


def as_dict(item: Notification) -> dict:
    return {
        "id": item.id,
        "kind": item.kind,
        "title": item.title,
        "body": item.body or "",
        "homework_id": item.homework_id,
        "homework_title": item.homework.title if item.homework else None,
        "comment_id": item.comment_id,
        "is_read": bool(item.is_read),
        "created_at": item.created_at.isoformat() if item.created_at else None,
    }


def mark_read(db: Session, user_id: int, ids: list[int] | None = None) -> int:
    """
    Отмечает прочитанным. Без списка — всё сразу.

    Чужие уведомления не трогаются даже при явном перечислении:
    номера приходят из браузера, и подставить туда чужой ничего
    не стоит.
    """
    query = db.query(Notification).filter(
        Notification.user_id == user_id,
        Notification.is_read == False,  # noqa: E712
    )
    if ids:
        query = query.filter(Notification.id.in_(ids[:200]))

    updated = query.update(
        {Notification.is_read: True, Notification.read_at: utcnow()},
        synchronize_session=False,
    )
    db.commit()
    return updated


def cleanup(db: Session, *, days: int = KEEP_DAYS) -> int:
    """Убирает прочитанное старше срока."""
    from datetime import timedelta

    edge = utcnow() - timedelta(days=days)
    removed = (
        db.query(Notification)
        .filter(Notification.is_read == True,  # noqa: E712
                Notification.created_at < edge)
        .delete(synchronize_session=False)
    )
    db.commit()
    return removed


# ══════════════════════════════════════════════════════════════════
#  СОБЫТИЯ ОБСУЖДЕНИЯ
# ══════════════════════════════════════════════════════════════════

def comment_awaits_moderation(db: Session, *, comment: HomeworkComment,
                              homework: Homework, moderators: list[User]) -> int:
    """Вопрос задан и ждёт проверки — тем, кто его разбирает."""
    preview = comment.text[:140] + ("…" if len(comment.text) > 140 else "")
    return notify_many(
        db,
        user_ids=[m.id for m in moderators if m.id != comment.user_id],
        kind=Notification.KIND_COMMENT_PENDING,
        title=f"Вопрос к заданию «{homework.title}»",
        body=f"{comment.author_name or 'Обучающийся'}: {preview}",
        homework_id=homework.id,
        comment_id=comment.id,
    )


def comment_published(db: Session, *, comment: HomeworkComment,
                      homework: Homework, recipients: list[User]) -> int:
    """
    Вопрос прошёл проверку — тем, кто на него отвечает.

    Именно этого уведомления ждёт преподаватель: до проверки вопрос
    ему показывать рано (там может быть что угодно), а после —
    это уже обращение к нему, и оно не должно потеряться.
    """
    preview = comment.text[:140] + ("…" if len(comment.text) > 140 else "")
    return notify_many(
        db,
        user_ids=[r.id for r in recipients if r.id != comment.user_id],
        kind=Notification.KIND_COMMENT,
        title=f"Новый вопрос: «{homework.title}»",
        body=f"{comment.author_name or 'Обучающийся'}: {preview}",
        homework_id=homework.id,
        comment_id=comment.id,
    )


def comment_decided(db: Session, *, comment: HomeworkComment,
                    homework: Homework, approved: bool) -> None:
    """Автору — что стало с его вопросом."""
    if not comment.user_id:
        return
    if approved:
        title = "Ваш вопрос опубликован"
        body = f"«{homework.title}» — вопрос виден группе."
    else:
        title = "Вопрос не опубликован"
        reason = f" Причина: {comment.reject_reason}" if comment.reject_reason else ""
        body = (f"«{homework.title}» — вопрос видите только вы.{reason} "
                f"Можно переформулировать и написать снова.")

    notify(db, user_id=comment.user_id,
           kind=Notification.KIND_COMMENT, title=title, body=body,
           homework_id=homework.id, comment_id=comment.id)
