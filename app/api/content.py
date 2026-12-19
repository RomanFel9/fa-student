"""app/api/content.py — домашние задания, материалы, комментарии."""

from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import func
from sqlalchemy.orm import Session, joinedload

from app.core.config import settings
from app.core.database import get_db
from app.core.deps import AuthContext, get_client_ip, get_current_user, require_editor
from app.core.logging_config import get_logger
from app.core.observability import record_operation
from app.core.security import Role, calendar_feed_id, resolve_calendar_feed_id
from app.models import (
    Attachment,
    Group,
    Homework,
    HomeworkComment,
    HomeworkCompletion,
    StudyMaterial,
    Subject,
    utcnow,
)
from app.schemas import (
    CommentCreate,
    CommentDecision,
    CommentOut,
    CompletionOut,
    HomeworkCreate,
    HomeworkOut,
    HomeworkUpdate,
    MaterialCreate,
    MaterialOut,
    PendingCommentOut,
)
from app.services import comment_service as comments
from app.services import storage
from app.services.auth_service import write_audit

log = get_logger("content")
router = APIRouter(prefix="/api/v2", tags=["Учебный контент"])


# ══════════════════════════════════════════════════════════════════
#  ВСПОМОГАТЕЛЬНОЕ
# ══════════════════════════════════════════════════════════════════

def _attachments_for(db: Session, parent_type: str, parent_id: int) -> list[dict]:
    rows = (
        db.query(Attachment)
        .filter(Attachment.parent_type == parent_type, Attachment.parent_id == parent_id)
        .all()
    )
    return [
        {
            "id": a.id,
            "original_name": a.original_name,
            "size_bytes": a.size_bytes,
            "content_type": a.content_type,
            "url": f"/api/v2/files/{a.id}",
        }
        for a in rows
    ]


def _homework_stats(db: Session, hw_ids: list[int],
                    user_id: int | None = None) -> dict[int, dict]:
    """
    Собирает счётчики сразу для списка заданий: четыре агрегатных
    запроса вместо трёх запросов на каждое задание. Без этого
    список из 200 заданий порождал более 600 обращений к базе.
    """
    if not hw_ids:
        return {}

    stats: dict[int, dict] = {
        hid: {"completions": 0, "comments": 0, "mine": False, "attachments": []}
        for hid in hw_ids
    }

    for hid, count in (
        db.query(HomeworkCompletion.homework_id, func.count(HomeworkCompletion.id))
        .filter(HomeworkCompletion.homework_id.in_(hw_ids))
        .group_by(HomeworkCompletion.homework_id).all()
    ):
        stats[hid]["completions"] = count

    for hid, count in (
        db.query(HomeworkComment.homework_id, func.count(HomeworkComment.id))
        .filter(HomeworkComment.homework_id.in_(hw_ids),
                HomeworkComment.is_deleted == False)  # noqa: E712
        .group_by(HomeworkComment.homework_id).all()
    ):
        stats[hid]["comments"] = count

    if user_id:
        for (hid,) in (
            db.query(HomeworkCompletion.homework_id)
            .filter(HomeworkCompletion.homework_id.in_(hw_ids),
                    HomeworkCompletion.user_id == user_id).all()
        ):
            stats[hid]["mine"] = True

    for a in (
        db.query(Attachment)
        .filter(Attachment.parent_type == "homework", Attachment.parent_id.in_(hw_ids))
        .all()
    ):
        stats[a.parent_id]["attachments"].append({
            "id": a.id, "original_name": a.original_name,
            "size_bytes": a.size_bytes, "content_type": a.content_type,
            "url": f"/api/v2/files/{a.id}",
        })

    return stats


def _homework_to_dict(db: Session, hw: Homework, ctx: AuthContext | None = None,
                      stats: dict | None = None) -> dict:
    if stats is None:
        stats = _homework_stats(
            db, [hw.id], ctx.user.id if ctx else None
        ).get(hw.id, {})
    return {
        "id": hw.id,
        "title": hw.title,
        "description": hw.description,
        "due_date": hw.due_date,
        "group_id": hw.group_id,
        "group_name": hw.group.name if hw.group else None,
        "subject_id": hw.subject_id,
        "subject_name": hw.subject.name if hw.subject else None,
        "author_name": hw.author_name,
        "created_at": hw.created_at,
        "attachments": stats.get("attachments", []),
        "completions_count": stats.get("completions", 0),
        "comments_count": stats.get("comments", 0),
        "is_completed_by_me": stats.get("mine", False),
        "days_left": (hw.due_date - date.today()).days if hw.due_date else None,
    }


def _validate(model_cls, **kwargs):
    """
    Валидирует данные формы через pydantic-схему.
    Форма multipart разбирается FastAPI как отдельные поля, поэтому
    схему применяем вручную — и преобразуем ошибку в ответ 422,
    иначе клиент получил бы 500.
    """
    from pydantic import ValidationError

    try:
        return model_cls(**kwargs)
    except ValidationError as exc:
        errors = [
            {"field": ".".join(str(p) for p in e["loc"]), "message": e["msg"]}
            for e in exc.errors()
        ]
        raise HTTPException(422, {"detail": "Ошибка в данных формы", "errors": errors}) from None


def _resolve_group(db: Session, name: str) -> Group:
    group = db.query(Group).filter(Group.name == name.strip()).first()
    if not group:
        raise HTTPException(404, f"Группа «{name}» не найдена")
    return group


def _ensure_can_manage(ctx: AuthContext, group: Group | None) -> None:
    """
    Право изменять материалы группы.

    Отсутствие группы — отказ, а не пропуск проверки. Раньше вызовы
    обёртывались условием «if hw.group:», и при пустой группе проверка
    не выполнялась вовсе. Группа зануляется штатно: у заданий
    и материалов внешний ключ объявлен с ON DELETE SET NULL, поэтому
    после удаления группы её записи оставались доступны всем подряд.
    """
    if group is None:
        if ctx.role >= Role.SUPERADMIN:
            return          # администратор разбирает осиротевшие записи
        raise HTTPException(
            403, "Запись не привязана к учебной группе — доступ ограничен")
    if not ctx.can_manage_group(group):
        raise HTTPException(
            403,
            f"Недостаточно прав для изменения материалов группы «{group.name}». "
            f"Ваша роль: {ctx.role.title}",
        )


def _ensure_can_view(ctx: AuthContext, group: Group | None) -> None:
    """Право просматривать материалы группы. Пустая группа — отказ."""
    if group is None:
        if ctx.role >= Role.SUPERADMIN:
            return
        raise HTTPException(
            403, "Запись не привязана к учебной группе — доступ ограничен")
    if not ctx.can_view_group(group):
        raise HTTPException(403, f"Нет доступа к материалам группы «{group.name}»")


# ══════════════════════════════════════════════════════════════════
#  ДОМАШНИЕ ЗАДАНИЯ
# ══════════════════════════════════════════════════════════════════

@router.get("/homeworks", response_model=list[HomeworkOut], summary="Список заданий")
def list_homeworks(
    group_name: str | None = Query(None, description="Название группы"),
    group_id: int | None = None,
    only_active: bool = Query(False, description="Только не просроченные"),
    limit: int = Query(200, ge=1, le=500),
    offset: int = Query(0, ge=0),
    ctx: AuthContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    q = (
        db.query(Homework)
        .options(joinedload(Homework.group), joinedload(Homework.subject))
        .filter(Homework.is_deleted == False)  # noqa: E712
    )

    if group_name or group_id:
        group = (_resolve_group(db, group_name) if group_name
                 else db.query(Group).filter(Group.id == group_id).first())
        if not group:
            raise HTTPException(404, "Группа не найдена")
        _ensure_can_view(ctx, group)
        q = q.filter(Homework.group_id == group.id)
    elif ctx.role >= Role.DEPT_ADMIN:
        # Руководителям показываем подведомственные группы
        if ctx.role == Role.DEPT_ADMIN and ctx.department_id:
            sub = db.query(Group.id).filter(Group.department_id == ctx.department_id).subquery()
            q = q.filter(Homework.group_id.in_(sub))
        elif ctx.role == Role.FACULTY_ADMIN and ctx.faculty_id:
            sub = db.query(Group.id).filter(Group.faculty_id == ctx.faculty_id).subquery()
            q = q.filter(Homework.group_id.in_(sub))
    elif ctx.role == Role.TEACHER:
        q = q.filter(Homework.created_by == ctx.user.id)
    else:
        if not ctx.group_id:
            return []
        q = q.filter(Homework.group_id == ctx.group_id)

    if only_active:
        q = q.filter(Homework.due_date >= date.today())

    rows = q.order_by(Homework.due_date.asc()).offset(offset).limit(limit).all()
    stats = _homework_stats(db, [hw.id for hw in rows], ctx.user.id)
    return [_homework_to_dict(db, hw, ctx, stats.get(hw.id, {})) for hw in rows]


@router.get("/homeworks/{hw_id}", response_model=HomeworkOut, summary="Одно задание")
def get_homework(hw_id: int, ctx: AuthContext = Depends(get_current_user),
                 db: Session = Depends(get_db)):
    hw = (
        db.query(Homework)
        .options(joinedload(Homework.group), joinedload(Homework.subject))
        .filter(Homework.id == hw_id, Homework.is_deleted == False)  # noqa: E712
        .first()
    )
    if not hw:
        raise HTTPException(404, "Задание не найдено")
    _ensure_can_view(ctx, hw.group)
    return _homework_to_dict(db, hw, ctx)


@router.post("/homeworks", response_model=HomeworkOut, status_code=201,
             summary="Создать задание")
async def create_homework(
    request: Request,
    group_name: str = Form(...),
    subject_name: str = Form(...),
    title: str = Form(...),
    description: str = Form(""),
    due_date: date = Form(...),
    files: list[UploadFile] = File(default=[]),
    ctx: AuthContext = Depends(require_editor),
    db: Session = Depends(get_db),
):
    """
    Создаёт задание. Файлы передаются в том же запросе (multipart/form-data).
    Права: староста своей группы, преподаватель, кафедра, деканат, администратор.
    """
    payload = _validate(
        HomeworkCreate,
        group_name=group_name, subject_name=subject_name,
        title=title, description=description, due_date=due_date,
    )
    group = _resolve_group(db, payload.group_name)
    _ensure_can_manage(ctx, group)

    if len(files) > settings.MAX_FILES_PER_ITEM:
        raise HTTPException(422, f"Не более {settings.MAX_FILES_PER_ITEM} файлов за раз")

    subject = db.query(Subject).filter(
        Subject.name == payload.subject_name, Subject.group_id == group.id
    ).first()
    if not subject:
        subject = Subject(name=payload.subject_name, group_id=group.id)
        db.add(subject)
        db.flush()

    hw = Homework(
        title=payload.title,
        description=payload.description,
        due_date=payload.due_date,
        group_id=group.id,
        subject_id=subject.id,
        created_by=ctx.user.id,
        author_name=ctx.user.display_name,
    )
    db.add(hw)
    db.flush()

    saved = 0
    for upload in files:
        if not upload.filename:
            continue
        info = await storage.save_upload(upload, kind="homework", uploaded_by=ctx.user.id)
        db.add(Attachment(parent_type="homework", parent_id=hw.id, **info))
        saved += 1

    write_audit(db, action="homework_created", user=ctx.user, target_type="homework",
                target_id=hw.id, target_name=hw.title, detail=f"группа {group.name}",
                ip=get_client_ip(request),
                request_id=getattr(request.state, "request_id", ""))
    db.commit()
    db.refresh(hw)
    record_operation("homework_created")
    log.info("Создано задание", homework_id=hw.id, group=group.name, files=saved)
    return _homework_to_dict(db, hw, ctx)


@router.patch("/homeworks/{hw_id}", response_model=HomeworkOut, summary="Изменить задание")
def update_homework(hw_id: int, body: HomeworkUpdate, request: Request,
                    ctx: AuthContext = Depends(require_editor),
                    db: Session = Depends(get_db)):
    hw = db.query(Homework).options(joinedload(Homework.group)).filter(
        Homework.id == hw_id, Homework.is_deleted == False).first()  # noqa: E712
    if not hw:
        raise HTTPException(404, "Задание не найдено")
    _ensure_can_manage(ctx, hw.group)

    if body.title is not None:
        hw.title = body.title.strip()
    if body.description is not None:
        hw.description = body.description
    if body.due_date is not None:
        hw.due_date = body.due_date
    if body.subject_name:
        subject = db.query(Subject).filter(
            Subject.name == body.subject_name.strip(), Subject.group_id == hw.group_id
        ).first()
        if not subject:
            subject = Subject(name=body.subject_name.strip(), group_id=hw.group_id)
            db.add(subject)
            db.flush()
        hw.subject_id = subject.id

    write_audit(db, action="homework_updated", user=ctx.user, target_type="homework",
                target_id=hw.id, target_name=hw.title, ip=get_client_ip(request))
    db.commit()
    db.refresh(hw)
    return _homework_to_dict(db, hw, ctx)


@router.delete("/homeworks/{hw_id}", summary="Удалить задание")
def delete_homework(hw_id: int, request: Request,
                    ctx: AuthContext = Depends(require_editor),
                    db: Session = Depends(get_db)):
    """
    Мягкое удаление: запись помечается удалённой, но остаётся в БД.
    Это позволяет восстановить данные при ошибочном действии и
    сохраняет журнал аудита осмысленным.
    """
    hw = db.query(Homework).options(joinedload(Homework.group)).filter(
        Homework.id == hw_id, Homework.is_deleted == False).first()  # noqa: E712
    if not hw:
        raise HTTPException(404, "Задание не найдено")
    _ensure_can_manage(ctx, hw.group)

    hw.is_deleted = True
    write_audit(db, action="homework_deleted", user=ctx.user, target_type="homework",
                target_id=hw.id, target_name=hw.title, ip=get_client_ip(request))
    db.commit()
    record_operation("homework_deleted")
    return {"ok": True, "detail": "Задание удалено"}


# ── Отметки о выполнении ─────────────────────────────────────────

@router.post("/homeworks/{hw_id}/complete", summary="Отметить выполнение")
def toggle_completion(hw_id: int, note: str = Form(""),
                      ctx: AuthContext = Depends(get_current_user),
                      db: Session = Depends(get_db)):
    """Повторный вызов снимает отметку."""
    hw = db.query(Homework).options(joinedload(Homework.group)).filter(
        Homework.id == hw_id,
        Homework.is_deleted == False).first()  # noqa: E712
    if not hw:
        raise HTTPException(404, "Задание не найдено")
    # Отметка ставится по идентификатору задания, поэтому без проверки
    # можно было отмечать выполнение в чужих группах
    _ensure_can_view(ctx, hw.group)

    existing = db.query(HomeworkCompletion).filter(
        HomeworkCompletion.homework_id == hw_id,
        HomeworkCompletion.user_id == ctx.user.id,
    ).first()

    if existing:
        db.delete(existing)
        db.commit()
        return {"ok": True, "completed": False, "detail": "Отметка снята"}

    db.add(HomeworkCompletion(homework_id=hw_id, user_id=ctx.user.id, note=note.strip()[:2000]))
    db.commit()
    record_operation("homework_completed")
    return {"ok": True, "completed": True, "detail": "Отмечено как выполненное"}


@router.get("/homeworks/{hw_id}/completions", response_model=list[CompletionOut],
            summary="Кто выполнил задание")
def list_completions(hw_id: int, ctx: AuthContext = Depends(require_editor),
                     db: Session = Depends(get_db)):
    hw = db.query(Homework).options(joinedload(Homework.group)).filter(
        Homework.id == hw_id).first()
    if not hw:
        raise HTTPException(404, "Задание не найдено")
    _ensure_can_manage(ctx, hw.group)

    rows = (
        db.query(HomeworkCompletion)
        .options(joinedload(HomeworkCompletion.user))
        .filter(HomeworkCompletion.homework_id == hw_id)
        .order_by(HomeworkCompletion.completed_at.asc())
        .all()
    )
    return [
        CompletionOut(
            user_id=c.user_id,
            user_name=(c.user.display_name if c.user else None) or f"#{c.user_id}",
            completed_at=c.completed_at,
            note=c.note,
        )
        for c in rows
    ]


# ── Комментарии ──────────────────────────────────────────────────

@router.get("/homeworks/{hw_id}/comments", response_model=list[CommentOut],
            summary="Комментарии к заданию")
def list_comments(hw_id: int, ctx: AuthContext = Depends(get_current_user),
                  db: Session = Depends(get_db)):
    # Проверки здесь не было вовсе: по числовому идентификатору любой
    # вошедший читал обсуждение задания чужой группы. Запись
    # комментария при этом проверялась — читать оказалось свободнее,
    # чем писать.
    hw = db.query(Homework).options(joinedload(Homework.group)).filter(
        Homework.id == hw_id, Homework.is_deleted == False).first()  # noqa: E712
    if not hw:
        raise HTTPException(404, "Задание не найдено")
    _ensure_can_view(ctx, hw.group)

    rows = comments.list_for_homework(db, ctx=ctx, homework=hw)
    moderator = comments.can_moderate(ctx, hw.group)
    return [
        CommentOut(id=c.id, text=c.text, author_name=c.author_name,
                   user_id=c.user_id, created_at=c.created_at,
                   is_mine=(c.user_id == ctx.user.id),
                   status=c.status, reject_reason=c.reject_reason,
                   can_moderate=moderator)
        for c in rows
    ]


@router.get("/notifications", summary="Уведомления кабинета")
def list_notifications(
    unread_only: bool = Query(False, description="Только непрочитанные"),
    limit: int = Query(30, ge=1, le=100),
    ctx: AuthContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """
    Список уведомлений и счётчик непрочитанных.

    Счётчик отдаётся вместе со списком: колокольчик показывает его
    на каждом экране, и отдельный запрос ради одного числа удваивал
    бы обращения на ровном месте.
    """
    from app.services import notify_service as NS

    items = NS.listing(db, ctx.user.id, limit=limit, unread_only=unread_only)
    return {
        "items": [NS.as_dict(x) for x in items],
        "unread": NS.unread_count(db, ctx.user.id),
    }


class ReadRequest(BaseModel):
    ids: list[int] = Field(default_factory=list, max_length=200)


@router.post("/notifications/read", summary="Отметить прочитанными")
def read_notifications(body: ReadRequest,
                       ctx: AuthContext = Depends(get_current_user),
                       db: Session = Depends(get_db)):
    """Без списка номеров отмечает всё."""
    from app.services import notify_service as NS

    marked = NS.mark_read(db, ctx.user.id, body.ids or None)
    return {"marked": marked, "unread": NS.unread_count(db, ctx.user.id)}


@router.get("/comments/pending", response_model=list[PendingCommentOut],
            summary="Вопросы, ожидающие проверки")
def pending_comments(ctx: AuthContext = Depends(get_current_user),
                     db: Session = Depends(get_db)):
    """
    Очередь проверки: вопросы к заданиям тех групп, за которые
    отвечает этот пользователь. Для остальных список пуст — это
    не отказ, а отсутствие подведомственных групп.
    """
    rows = comments.pending_for_user(db, ctx=ctx)
    return [
        PendingCommentOut(
            id=c.id, text=c.text, author_name=c.author_name,
            user_id=c.user_id, created_at=c.created_at,
            is_mine=(c.user_id == ctx.user.id),
            status=c.status, reject_reason=c.reject_reason, can_moderate=True,
            homework_id=c.homework_id,
            homework_title=c.homework.title if c.homework else None,
            group_name=(c.homework.group.name
                        if c.homework and c.homework.group else None),
        )
        for c in rows
    ]


@router.post("/comments/{comment_id}/decide", response_model=CommentOut,
             summary="Опубликовать или отклонить вопрос")
def decide_comment(comment_id: int, body: CommentDecision,
                   ctx: AuthContext = Depends(get_current_user),
                   db: Session = Depends(get_db)):
    comment = (
        db.query(HomeworkComment)
        .options(joinedload(HomeworkComment.homework).joinedload(Homework.group))
        .filter(HomeworkComment.id == comment_id,
                HomeworkComment.is_deleted == False)  # noqa: E712
        .first()
    )
    if comment is None:
        raise HTTPException(404, "Комментарий не найден")

    try:
        comment = comments.decide(db, ctx=ctx, comment=comment,
                                  approve=body.approve, reason=body.reason)
    except comments.CommentError as exc:
        raise HTTPException(exc.status_code, exc.message) from None

    return CommentOut(id=comment.id, text=comment.text,
                      author_name=comment.author_name, user_id=comment.user_id,
                      created_at=comment.created_at,
                      is_mine=(comment.user_id == ctx.user.id),
                      status=comment.status,
                      reject_reason=comment.reject_reason, can_moderate=True)


@router.post("/homeworks/{hw_id}/comments", response_model=CommentOut, status_code=201,
             summary="Добавить комментарий")
def add_comment(hw_id: int, body: CommentCreate,
                ctx: AuthContext = Depends(get_current_user),
                db: Session = Depends(get_db)):
    hw = db.query(Homework).options(joinedload(Homework.group)).filter(
        Homework.id == hw_id, Homework.is_deleted == False).first()  # noqa: E712
    if not hw:
        raise HTTPException(404, "Задание не найдено")
    _ensure_can_view(ctx, hw.group)

    try:
        c = comments.add(db, ctx=ctx, homework=hw, text=body.text)
    except comments.CommentError as exc:
        raise HTTPException(exc.status_code, exc.message) from None

    return CommentOut(id=c.id, text=c.text, author_name=c.author_name,
                      user_id=c.user_id, created_at=c.created_at, is_mine=True,
                      status=c.status, reject_reason=c.reject_reason,
                      can_moderate=comments.can_moderate(ctx, hw.group))


@router.delete("/homeworks/{hw_id}/comments/{comment_id}", summary="Удалить комментарий")
def delete_comment(hw_id: int, comment_id: int,
                   ctx: AuthContext = Depends(get_current_user),
                   db: Session = Depends(get_db)):
    c = db.query(HomeworkComment).filter(
        HomeworkComment.id == comment_id, HomeworkComment.homework_id == hw_id
    ).first()
    if not c:
        raise HTTPException(404, "Комментарий не найден")
    if c.user_id != ctx.user.id and ctx.role < Role.DEPT_ADMIN:
        raise HTTPException(403, "Можно удалять только свои комментарии")
    c.is_deleted = True
    db.commit()
    return {"ok": True}


# ══════════════════════════════════════════════════════════════════
#  УЧЕБНЫЕ МАТЕРИАЛЫ
# ══════════════════════════════════════════════════════════════════

def _material_to_dict(db: Session, m: StudyMaterial) -> dict:
    return {
        "id": m.id, "title": m.title, "description": m.description,
        "material_type": m.material_type,
        "group_id": m.group_id,
        "group_name": m.group.name if m.group else None,
        "subject_name": m.subject.name if m.subject else None,
        "author_name": m.author_name, "created_at": m.created_at,
        "attachments": _attachments_for(db, "material", m.id),
    }


@router.get("/materials", response_model=list[MaterialOut], summary="Список материалов")
def list_materials(
    group_name: str | None = None,
    material_type: str | None = None,
    limit: int = Query(200, ge=1, le=500),
    ctx: AuthContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    q = (
        db.query(StudyMaterial)
        .options(joinedload(StudyMaterial.group), joinedload(StudyMaterial.subject))
        .filter(StudyMaterial.is_deleted == False)  # noqa: E712
    )
    if group_name:
        group = _resolve_group(db, group_name)
        _ensure_can_view(ctx, group)
        q = q.filter(StudyMaterial.group_id == group.id)
    elif ctx.role < Role.DEPT_ADMIN:
        if not ctx.group_id:
            return []
        q = q.filter(StudyMaterial.group_id == ctx.group_id)

    if material_type:
        q = q.filter(StudyMaterial.material_type == material_type)

    rows = q.order_by(StudyMaterial.created_at.desc()).limit(limit).all()
    return [_material_to_dict(db, m) for m in rows]


@router.post("/materials", response_model=MaterialOut, status_code=201,
             summary="Добавить материал")
async def create_material(
    request: Request,
    group_name: str = Form(...),
    title: str = Form(...),
    description: str = Form(""),
    material_type: str = Form("Другое"),
    subject_name: str = Form(""),
    files: list[UploadFile] = File(default=[]),
    ctx: AuthContext = Depends(require_editor),
    db: Session = Depends(get_db),
):
    group = _resolve_group(db, group_name)
    _ensure_can_manage(ctx, group)

    _validate(MaterialCreate, group_name=group_name, title=title,
              description=description, material_type=material_type,
              subject_name=subject_name)
    if len(files) > settings.MAX_FILES_PER_ITEM:
        raise HTTPException(422, f"Не более {settings.MAX_FILES_PER_ITEM} файлов за раз")

    subject_id = None
    if subject_name.strip():
        subject = db.query(Subject).filter(
            Subject.name == subject_name.strip(), Subject.group_id == group.id
        ).first()
        if not subject:
            subject = Subject(name=subject_name.strip(), group_id=group.id)
            db.add(subject)
            db.flush()
        subject_id = subject.id

    m = StudyMaterial(
        title=title.strip()[:300], description=description,
        material_type=material_type.strip()[:50] or "Другое",
        group_id=group.id, subject_id=subject_id,
        created_by=ctx.user.id, author_name=ctx.user.display_name,
    )
    db.add(m)
    db.flush()

    for upload in files:
        if not upload.filename:
            continue
        info = await storage.save_upload(upload, kind="material", uploaded_by=ctx.user.id)
        db.add(Attachment(parent_type="material", parent_id=m.id, **info))

    write_audit(db, action="material_created", user=ctx.user, target_type="material",
                target_id=m.id, target_name=m.title, ip=get_client_ip(request))
    db.commit()
    db.refresh(m)
    record_operation("material_created")
    return _material_to_dict(db, m)


@router.delete("/materials/{material_id}", summary="Удалить материал")
def delete_material(material_id: int, request: Request,
                    ctx: AuthContext = Depends(require_editor),
                    db: Session = Depends(get_db)):
    m = db.query(StudyMaterial).options(joinedload(StudyMaterial.group)).filter(
        StudyMaterial.id == material_id, StudyMaterial.is_deleted == False).first()  # noqa: E712
    if not m:
        raise HTTPException(404, "Материал не найден")
    _ensure_can_manage(ctx, m.group)
    m.is_deleted = True
    write_audit(db, action="material_deleted", user=ctx.user, target_type="material",
                target_id=m.id, target_name=m.title, ip=get_client_ip(request))
    db.commit()
    return {"ok": True}


# ══════════════════════════════════════════════════════════════════
#  ФАЙЛЫ
# ══════════════════════════════════════════════════════════════════

@router.get("/files/{attachment_id}", summary="Скачать вложение")
def download_file(attachment_id: int, ctx: AuthContext = Depends(get_current_user),
                  db: Session = Depends(get_db)):
    att = db.query(Attachment).filter(Attachment.id == attachment_id).first()
    if not att:
        raise HTTPException(404, "Файл не найден")

    # Проверяем право на просмотр родительской записи
    if att.parent_type == "homework":
        parent = db.query(Homework).options(joinedload(Homework.group)).filter(
            Homework.id == att.parent_id).first()
    else:
        parent = db.query(StudyMaterial).options(joinedload(StudyMaterial.group)).filter(
            StudyMaterial.id == att.parent_id).first()
    # Осиротевшее вложение (родитель удалён) недоступно: раньше
    # проверка в этом случае пропускалась целиком, и файл отдавался
    # любому, кто подобрал числовой идентификатор
    if parent is None:
        raise HTTPException(404, "Файл не найден")
    _ensure_can_view(ctx, parent.group)

    path = storage.resolve_stored_path(att.file_path)
    return FileResponse(
        path,
        media_type=att.content_type or "application/octet-stream",
        headers={"Content-Disposition": storage.content_disposition(att.original_name or path.name)},
    )


# ══════════════════════════════════════════════════════════════════
#  КАЛЕНДАРЬ
# ══════════════════════════════════════════════════════════════════

@router.get("/calendar/my", summary="Ссылка на свой календарь")
def my_calendar_link(ctx: AuthContext = Depends(get_current_user)):
    """Персональный адрес ленты. Ссылку выдаём только владельцу доступа."""
    group = ctx.user.group
    if not group:
        raise HTTPException(400, "Учебная группа не выбрана")
    return {
        "url": f"/api/v2/calendar/{calendar_feed_id(group.id)}.ics",
        "group_name": group.name,
    }


@router.get("/calendar/{feed_id}.ics", summary="Календарь дедлайнов (iCalendar)")
def calendar_feed(feed_id: str, db: Session = Depends(get_db)):
    """
    Лента для Google Calendar и Apple Calendar.

    Заголовок Authorization здесь невозможен: календарные приложения
    обновляют ленту сами и заголовков не передают. Поэтому доступ даёт
    неугадываемый адрес.

    Прежде адрес состоял из названия группы, а названия строятся
    по системе и перебираются за минуты — задания любой группы вместе
    с описаниями читал кто угодно без входа в систему. Теперь в адресе
    подпись на SECRET_KEY; получить её можно только через
    /api/v2/calendar/my, то есть уже войдя.
    """
    from fastapi.responses import PlainTextResponse

    group_id = resolve_calendar_feed_id(feed_id)
    if group_id is None:
        # Одинаковый ответ на неверную подпись и на несуществующую
        # группу: иначе перебор различал бы эти случаи
        raise HTTPException(404, "Календарь не найден")
    group = db.query(Group).filter(Group.id == group_id).first()
    if not group:
        raise HTTPException(404, "Календарь не найден")
    name = group.name

    from datetime import timedelta
    rows = (
        db.query(Homework).options(joinedload(Homework.subject))
        .filter(Homework.group_id == group.id,
                Homework.is_deleted == False,  # noqa: E712
                Homework.due_date >= date.today() - timedelta(days=30))
        .order_by(Homework.due_date).limit(500).all()
    )

    def esc(text: str) -> str:
        return (text or "").replace("\\", "\\\\").replace("\n", "\\n") \
                           .replace(",", "\\,").replace(";", "\\;")

    lines = [
        "BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Финансовый университет//ФА Студент//RU",
        f"X-WR-CALNAME:Задания {esc(name)}", "X-WR-TIMEZONE:Europe/Moscow",
        "CALSCALE:GREGORIAN", "METHOD:PUBLISH",
    ]
    for hw in rows:
        stamp = (hw.created_at or utcnow()).strftime("%Y%m%dT%H%M%SZ")
        subject = hw.subject.name if hw.subject else "Задание"
        lines += [
            "BEGIN:VEVENT",
            f"UID:hw-{hw.id}@fa-student",
            f"DTSTART;VALUE=DATE:{hw.due_date.strftime('%Y%m%d')}",
            f"DTEND;VALUE=DATE:{hw.due_date.strftime('%Y%m%d')}",
            f"SUMMARY:{esc(subject)}: {esc(hw.title)}",
            f"DESCRIPTION:{esc(hw.description or '')}",
            f"DTSTAMP:{stamp}",
            "END:VEVENT",
        ]
    lines.append("END:VCALENDAR")

    return PlainTextResponse(
        "\r\n".join(lines),
        media_type="text/calendar; charset=utf-8",
        headers={"Content-Disposition": storage.content_disposition(f"{name}.ics")},
    )
