"""
app/services/comment_service.py — обсуждение заданий и его проверка.

Кто что видит:

  • автор видит свой комментарий всегда — и пока он на проверке,
    и если его отклонили, вместе с причиной. Комментарий, исчезнувший
    без объяснения, человек напишет второй раз, и третий;
  • проверяющий (староста своей группы, преподаватель, деканат)
    видит всё, включая очередь;
  • остальные видят опубликованное.

Кто проверяет — определяется тем же правилом, что и право
редактировать задания: `AuthContext.can_manage_group`. Заводить
для проверки отдельный список прав значило бы завести второе
представление о том, кто отвечает за группу.

Уведомления кладутся в очередь исходящих сообщений, а не шлются
здесь: отправка чужому сервису не должна происходить внутри
транзакции, в которой сохраняется комментарий.
"""

from __future__ import annotations

import json

from sqlalchemy.orm import Session, joinedload

from app.core.logging_config import get_logger
from app.core.security import Role
from app.models import (
    Group,
    Homework,
    HomeworkComment,
    OutboxMessage,
    TeacherGroup,
    User,
    utcnow,
)

log = get_logger("comments")

STATUS_PUBLISHED = HomeworkComment.STATUS_PUBLISHED
STATUS_PENDING = HomeworkComment.STATUS_PENDING
STATUS_REJECTED = HomeworkComment.STATUS_REJECTED


class CommentError(Exception):
    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


# ══════════════════════════════════════════════════════════════════
#  ПРАВА
# ══════════════════════════════════════════════════════════════════

def can_moderate(ctx, group: Group | None) -> bool:
    """Проверять комментарии может тот, кто отвечает за задания группы."""
    return bool(group) and ctx.can_manage_group(group)


def visible_statuses(ctx, group: Group | None) -> set[str]:
    if can_moderate(ctx, group):
        return {STATUS_PUBLISHED, STATUS_PENDING, STATUS_REJECTED}
    return {STATUS_PUBLISHED}


# ══════════════════════════════════════════════════════════════════
#  ЧТЕНИЕ
# ══════════════════════════════════════════════════════════════════

def list_for_homework(db: Session, *, ctx, homework: Homework,
                      limit: int = 300) -> list[HomeworkComment]:
    allowed = visible_statuses(ctx, homework.group)
    rows = (
        db.query(HomeworkComment)
        .filter(HomeworkComment.homework_id == homework.id,
                HomeworkComment.is_deleted == False)  # noqa: E712
        .order_by(HomeworkComment.created_at.asc())
        .limit(limit)
        .all()
    )
    # Свой комментарий автор видит в любом состоянии: иначе он решит,
    # что отправка не сработала, и напишет то же самое ещё раз
    return [c for c in rows
            if c.status in allowed or c.user_id == ctx.user.id]


def pending_for_user(db: Session, *, ctx, limit: int = 50) -> list[HomeworkComment]:
    """
    Очередь проверки — вопросы к заданиям тех групп, за которые
    человек отвечает.
    """
    group_ids = moderated_group_ids(db, ctx)
    if not group_ids:
        return []
    return (
        db.query(HomeworkComment)
        .options(joinedload(HomeworkComment.homework).joinedload(Homework.group))
        .join(Homework, Homework.id == HomeworkComment.homework_id)
        .filter(HomeworkComment.status == STATUS_PENDING,
                HomeworkComment.is_deleted == False,   # noqa: E712
                Homework.is_deleted == False,          # noqa: E712
                Homework.group_id.in_(group_ids))
        .order_by(HomeworkComment.created_at.asc())
        .limit(limit)
        .all()
    )


def moderated_group_ids(db: Session, ctx) -> list[int]:
    """Группы, чьи обсуждения проверяет этот пользователь."""
    if ctx.role >= Role.SUPERADMIN:
        return [gid for (gid,) in db.query(Group.id).all()]
    if ctx.role >= Role.FACULTY_ADMIN and ctx.faculty_id:
        return [gid for (gid,) in db.query(Group.id)
                .filter(Group.faculty_id == ctx.faculty_id).all()]
    if ctx.role >= Role.DEPT_ADMIN and ctx.department_id:
        return [gid for (gid,) in db.query(Group.id)
                .filter(Group.department_id == ctx.department_id).all()]
    if ctx.role == Role.TEACHER:
        return sorted(ctx.teacher_group_ids)
    if ctx.role == Role.EDITOR and ctx.group_id:
        return [ctx.group_id]
    return []


# ══════════════════════════════════════════════════════════════════
#  ЗАПИСЬ
# ══════════════════════════════════════════════════════════════════

# Сколько вопросов одного человека могут ждать проверки одновременно.
#
# Ограничение не на общее число комментариев: отвечать на вопросы —
# это то, ради чего обсуждение и заводилось, и запрещать четвёртый
# вопрос за семестр нелепо. Ограничена именно очередь: пока прежние
# не разобраны, новые не принимаются.
#
# Так решаются сразу две задачи. Староста не получает две сотни
# сообщений от одного человека за вечер, а сам человек не пишет
# в пустоту: три неотвеченных вопроса — верный признак, что его
# не читают, и четвёртый ничего не изменит.
MAX_PENDING_PER_USER = 3


def pending_count(db: Session, user_id: int) -> int:
    """Сколько вопросов этого человека ещё ждут проверки."""
    from sqlalchemy import func

    return (
        db.query(func.count(HomeworkComment.id))
        .filter(HomeworkComment.user_id == user_id,
                HomeworkComment.status == STATUS_PENDING,
                HomeworkComment.is_deleted == False)  # noqa: E712
        .scalar() or 0
    )


def add(db: Session, *, ctx, homework: Homework, text: str) -> HomeworkComment:
    """
    Добавляет комментарий.

    Комментарий проверяющего публикуется сразу: требовать от старосты
    одобрения собственного ответа — бессмыслица, а ответ, ждущий
    очереди, приходит к студенту с опозданием на день.
    """
    text = (text or "").strip()
    if not text:
        raise CommentError("Комментарий пустой")

    moderator = can_moderate(ctx, homework.group)

    if not moderator:
        waiting = pending_count(db, ctx.user.id)
        if waiting >= MAX_PENDING_PER_USER:
            raise CommentError(
                f"У вас уже {waiting} "
                f"{'вопрос' if waiting == 1 else 'вопроса'} на проверке. "
                f"Дождитесь ответа — новые вопросы можно будет задать "
                f"после того, как разберут прежние.",
                status_code=429,
            )
    comment = HomeworkComment(
        homework_id=homework.id,
        user_id=ctx.user.id,
        author_name=ctx.user.display_name,
        text=text,
        status=STATUS_PUBLISHED if moderator else STATUS_PENDING,
        moderated_by=ctx.user.id if moderator else None,
        moderated_at=utcnow() if moderator else None,
    )
    db.add(comment)
    db.flush()

    if not moderator:
        # В мессенджер и в кабинет одновременно: сообщение доходит
        # быстрее, запись в кабинете не теряется
        queue_notifications(db, homework=homework, comment=comment)

        from app.services import notify_service as NS

        NS.comment_awaits_moderation(
            db, comment=comment, homework=homework,
            moderators=moderators_for(db, homework.group_id),
        )
    db.commit()
    db.refresh(comment)
    return comment


def decide(db: Session, *, ctx, comment: HomeworkComment,
           approve: bool, reason: str = "") -> HomeworkComment:
    homework = comment.homework
    if not can_moderate(ctx, homework.group if homework else None):
        raise CommentError("Проверять комментарии этой группы нельзя",
                           status_code=403)

    comment.status = STATUS_PUBLISHED if approve else STATUS_REJECTED
    comment.moderated_by = ctx.user.id
    comment.moderated_at = utcnow()
    comment.reject_reason = None if approve else (reason or "").strip()[:300] or None

    # Автору сообщаем в обоих случаях: и что вопрос виден группе,
    # и что не виден — иначе он ждёт ответа на то, чего никто не читал
    queue_author_notice(db, comment=comment, approved=approve)

    from app.services import notify_service as NS

    if homework is not None:
        NS.comment_decided(db, comment=comment, homework=homework,
                           approved=approve)

        # Опубликованный вопрос — уже обращение к преподавателю.
        # До проверки показывать его рано: там может быть что угодно,
        # и разбирать это должен староста, а не тот, кто читает курс
        if approve:
            NS.comment_published(
                db, comment=comment, homework=homework,
                recipients=teachers_of(db, homework.group_id),
            )

    db.commit()
    db.refresh(comment)
    log.info("Комментарий проверен", comment=comment.id,
             approved=approve, by=ctx.user.id)
    return comment


# ══════════════════════════════════════════════════════════════════
#  УВЕДОМЛЕНИЯ
# ══════════════════════════════════════════════════════════════════

def teachers_of(db: Session, group_id: int) -> list[User]:
    """
    Преподаватели, закреплённые за группой.

    Именно им адресован опубликованный вопрос: староста его пропустил,
    но ответить по существу может тот, кто читает предмет.
    """
    return (
        db.query(User)
        .join(TeacherGroup, TeacherGroup.user_id == User.id)
        .filter(TeacherGroup.group_id == group_id,
                User.is_active == True,           # noqa: E712
                User.is_anonymized == False)      # noqa: E712
        .all()
    )


def editors_of(db: Session, group_id: int) -> list[User]:
    """Старосты группы, не отключившие уведомления."""
    return (
        db.query(User)
        .filter(User.group_id == group_id,
                User.role == int(Role.EDITOR),
                User.is_active == True,           # noqa: E712
                User.is_anonymized == False,      # noqa: E712
                User.comment_notify == True)      # noqa: E712
        .all()
    )


def moderators_for(db: Session, group_id: int) -> list[User]:
    """
    Кому показывать вопрос, ещё не прошедший проверку.

    Это дело старосты. Преподавателю непроверенный вопрос не
    показывают вовсе: там может оказаться что угодно, а он читает
    курс, а не разбирает переписку группы. К нему вопрос попадает
    после одобрения — уже как обращение по существу.

    Исключение — группа без старосты: тогда разбирать вопросы
    некому, и они попадают преподавателю. Иначе они висели бы
    в очереди вечно, а автор ждал бы ответа, которого никто
    не собирается давать.

    Деканат и администраторы не входят сюда никогда: у них таких
    групп сотни, и поток вопросов сделал бы уведомления бесполезными.
    Очередь остаётся доступной им по запросу — в приложении.
    """
    editors = editors_of(db, group_id)
    if editors:
        return editors

    return [t for t in teachers_of(db, group_id) if t.comment_notify]


def _enqueue(db: Session, user: User, text: str, group_id: int | None) -> int:
    queued = 0
    for channel, attr in (("telegram", "telegram_id"), ("max", "max_id")):
        recipient = getattr(user, attr, None)
        if not recipient:
            continue
        db.add(OutboxMessage(
            channel=channel, recipient_id=recipient, group_id=group_id,
            payload=json.dumps({"text": text}, ensure_ascii=False),
        ))
        queued += 1
    return queued


def queue_notifications(db: Session, *, homework: Homework,
                        comment: HomeworkComment) -> int:
    """Сообщает проверяющим, что появился вопрос."""
    if not homework.group_id:
        return 0

    preview = comment.text[:180] + ("…" if len(comment.text) > 180 else "")
    text = (
        "💬 Новый вопрос к заданию\n\n"
        f"«{homework.title}»\n"
        f"{comment.author_name or 'Обучающийся'}: {preview}\n\n"
        "Проверить — /questions\n"
        "Отключить эти уведомления — /questions_off"
    )

    queued = 0
    for user in moderators_for(db, homework.group_id):
        if user.id == comment.user_id:
            continue           # себе о своём вопросе не пишем
        queued += _enqueue(db, user, text, homework.group_id)
    return queued


def queue_author_notice(db: Session, *, comment: HomeworkComment,
                        approved: bool) -> int:
    author = comment.user
    if author is None or not author.is_active:
        return 0

    title = comment.homework.title if comment.homework else "задание"
    if approved:
        text = (f"✅ Ваш вопрос к заданию «{title}» опубликован — "
                f"его видит группа.")
    else:
        reason = f"\n\nПричина: {comment.reject_reason}" if comment.reject_reason else ""
        text = (f"Ваш вопрос к заданию «{title}» не опубликован.{reason}\n\n"
                f"Его видите только вы. Можно переформулировать и написать снова.")

    group_id = comment.homework.group_id if comment.homework else None
    return _enqueue(db, author, text, group_id)


# ══════════════════════════════════════════════════════════════════
#  НАСТРОЙКА
# ══════════════════════════════════════════════════════════════════

def set_notify(db: Session, *, user: User, enabled: bool) -> bool:
    user.comment_notify = bool(enabled)
    db.commit()
    return user.comment_notify
