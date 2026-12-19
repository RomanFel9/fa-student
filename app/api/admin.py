"""app/api/admin.py — управление группами, структурой, пользователями."""

from __future__ import annotations

import io
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session, joinedload

from app import fa_structure as FA
from app.core.config import settings
from app.core.database import get_db
from app.core.deps import (
    AuthContext,
    get_client_ip,
    get_current_user,
    require_dept_admin,
    require_faculty_admin,
    require_superadmin,
)
from app.core.logging_config import get_logger
from app.core.security import Role, generate_invite_code, generate_password, hash_password
from app.models import (
    AuditLog,
    Branch,
    Department,
    Faculty,
    Group,
    GroupInvite,
    Homework,
    OutboxMessage,
    StudyMaterial,
    User,
    utcnow,
)
from app.schemas import (
    AuditOut,
    BroadcastCreate,
    GroupCreate,
    GroupDetailOut,
    GroupUpdate,
    InviteCreate,
    InviteOut,
    SetGroupPassword,
    SetUserRole,
    UserOut,
)
from app.services.auth_service import revoke_all_sessions, write_audit

log = get_logger("admin")
router = APIRouter(prefix="/api/v2", tags=["Администрирование"])


# ══════════════════════════════════════════════════════════════════
#  СПРАВОЧНИК СТРУКТУРЫ (публичный)
# ══════════════════════════════════════════════════════════════════

@router.get("/structure/reference", tags=["Структура"], summary="Справочник университета")
def structure_reference():
    """Официальная структура Финансового университета из справочника."""
    return {
        "university": FA.UNIVERSITY,
        "faculties": [
            {"code": f["code"], "name": f["name"], "short": f["short"],
             "departments_count": len(f["departments"])}
            for f in FA.FACULTIES
        ],
        "branches": FA.BRANCHES,
        "colleges": FA.COLLEGES,
        "education_levels": FA.EDUCATION_LEVELS,
        "education_forms": FA.EDUCATION_FORMS,
        "stats": FA.stats(),
    }


@router.get("/structure/faculty/{code}", tags=["Структура"], summary="Факультет и кафедры")
def structure_faculty(code: str):
    fac = FA.FACULTY_BY_CODE.get(code.lower())
    if not fac:
        raise HTTPException(404, f"Факультет «{code}» не найден")
    return fac


@router.get("/structure/parse-group", tags=["Структура"], summary="Разбор кода группы")
def parse_group_code(name: str = Query(..., min_length=2, max_length=100)):
    """Определяет факультет, уровень, форму обучения и курс по коду группы."""
    parsed = FA.parse_group_name(name)
    code = FA.guess_faculty(name)
    fac = FA.FACULTY_BY_CODE.get(code) if code else None
    return {
        **parsed,
        "faculty_code": code,
        "faculty_name": fac["name"] if fac else None,
        "faculty_short": fac["short"] if fac else None,
        "level_name": FA.LEVEL_BY_CODE.get(parsed["level"], {}).get("name"),
        "form_name": FA.FORM_BY_CODE.get(parsed["form"], {}).get("name"),
    }


# ══════════════════════════════════════════════════════════════════
#  ГРУППЫ
# ══════════════════════════════════════════════════════════════════

def _classify(db: Session, group: Group) -> None:
    """Определяет факультет, уровень, форму и курс по коду группы."""
    parsed = FA.parse_group_name(group.name)
    if not parsed["valid"]:
        return
    group.education_level = parsed["level"]
    group.education_form = parsed["form"]
    group.admission_year = parsed["year"]
    group.course = parsed["course"]

    code = FA.guess_faculty(group.name)
    if code and not group.faculty_id:
        fac = db.query(Faculty).filter(Faculty.code == code).first()
        if fac:
            group.faculty_id = fac.id
    if not group.branch_id:
        moscow = db.query(Branch).filter(Branch.code == "moscow").first()
        if moscow:
            group.branch_id = moscow.id


def _group_counts(db: Session, group_ids: list[int]) -> dict[int, dict]:
    """Счётчики заданий и материалов для списка групп двумя запросами."""
    from sqlalchemy import func as _f

    counts = {gid: {"homeworks": 0, "materials": 0} for gid in group_ids}
    if not group_ids:
        return counts

    for gid, n in (
        db.query(Homework.group_id, _f.count(Homework.id))
        .filter(Homework.group_id.in_(group_ids),
                Homework.is_deleted == False)  # noqa: E712
        .group_by(Homework.group_id).all()
    ):
        counts[gid]["homeworks"] = n

    for gid, n in (
        db.query(StudyMaterial.group_id, _f.count(StudyMaterial.id))
        .filter(StudyMaterial.group_id.in_(group_ids),
                StudyMaterial.is_deleted == False)  # noqa: E712
        .group_by(StudyMaterial.group_id).all()
    ):
        counts[gid]["materials"] = n

    return counts


def _group_detail(db: Session, g: Group, counts: dict | None = None) -> dict:
    lvl = FA.LEVEL_BY_CODE.get(g.education_level or "bachelor", {})
    frm = FA.FORM_BY_CODE.get(g.education_form or "full_time", {})
    if counts is None:
        counts = _group_counts(db, [g.id]).get(g.id, {})
    return {
        "id": g.id, "name": g.name,
        "subscription_active": bool(g.subscription_active),
        "faculty_id": g.faculty_id,
        "faculty_name": g.faculty.name if g.faculty else None,
        "faculty_short": g.faculty.short_name if g.faculty else None,
        "department_id": g.department_id,
        "department_name": g.department.name if g.department else None,
        "branch_name": g.branch.name if g.branch else None,
        "education_level": g.education_level or "bachelor",
        "level_name": lvl.get("short", "Бакалавриат"),
        "education_form": g.education_form or "full_time",
        "form_name": frm.get("short", "Очно"),
        "admission_year": g.admission_year,
        "course": g.course,
        "has_password": bool(g.editor_password_hash),
        "homeworks_count": counts.get("homeworks", 0),
        "materials_count": counts.get("materials", 0),
    }


@router.get("/groups", response_model=list[GroupDetailOut], summary="Список групп")
def list_groups(
    faculty: str | None = Query(None, description="Код факультета"),
    level: str | None = None,
    form: str | None = None,
    course: int | None = Query(None, ge=1, le=6),
    search: str | None = Query(None, min_length=1, max_length=100),
    limit: int = Query(500, ge=1, le=2000),
    ctx: AuthContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    q = db.query(Group).options(
        joinedload(Group.faculty), joinedload(Group.department), joinedload(Group.branch)
    ).filter(Group.is_active == True)  # noqa: E712

    if faculty:
        fac = db.query(Faculty).filter(Faculty.code == faculty).first()
        if fac:
            q = q.filter(Group.faculty_id == fac.id)
    if level:
        q = q.filter(Group.education_level == level)
    if form:
        q = q.filter(Group.education_form == form)
    if course:
        q = q.filter(Group.course == course)
    if search:
        q = q.filter(Group.name.ilike(f"%{search.strip()}%"))

    rows = q.order_by(Group.name).limit(limit).all()
    counts = _group_counts(db, [g.id for g in rows])
    return [_group_detail(db, g, counts.get(g.id, {})) for g in rows]


@router.get("/groups/{group_id}", response_model=GroupDetailOut, summary="Карточка группы")
def get_group(group_id: int, ctx: AuthContext = Depends(get_current_user),
              db: Session = Depends(get_db)):
    g = db.query(Group).options(
        joinedload(Group.faculty), joinedload(Group.department), joinedload(Group.branch)
    ).filter(Group.id == group_id).first()
    if not g:
        raise HTTPException(404, "Группа не найдена")
    return _group_detail(db, g)


@router.post("/groups", response_model=GroupDetailOut, status_code=201,
             summary="Создать группу")
def create_group(body: GroupCreate, request: Request,
                 ctx: AuthContext = Depends(require_dept_admin),
                 db: Session = Depends(get_db)):
    if db.query(Group).filter(Group.name == body.name).first():
        raise HTTPException(409, f"Группа «{body.name}» уже существует")

    g = Group(name=body.name, description=body.description,
              department_id=body.department_id, faculty_id=body.faculty_id,
              subscription_active=True)
    if body.password:
        g.password_hash = hash_password(body.password)
        g.password_set_at = utcnow()
    db.add(g)
    db.flush()
    _classify(db, g)

    write_audit(db, action="group_created", user=ctx.user, target_type="group",
                target_id=g.id, target_name=g.name, ip=get_client_ip(request))
    db.commit()
    db.refresh(g)
    return _group_detail(db, g)


@router.patch("/groups/{group_id}", response_model=GroupDetailOut, summary="Изменить группу")
def update_group(group_id: int, body: GroupUpdate, request: Request,
                 ctx: AuthContext = Depends(require_dept_admin),
                 db: Session = Depends(get_db)):
    g = db.query(Group).filter(Group.id == group_id).first()
    if not g:
        raise HTTPException(404, "Группа не найдена")
    if not ctx.can_manage_group(g):
        raise HTTPException(403, "Группа вне вашей зоны ответственности")

    for field in ("description", "department_id", "faculty_id",
                  "subscription_active", "ruz_id"):
        value = getattr(body, field)
        if value is not None:
            setattr(g, field, value)

    write_audit(db, action="group_updated", user=ctx.user, target_type="group",
                target_id=g.id, target_name=g.name, ip=get_client_ip(request))
    db.commit()
    db.refresh(g)
    return _group_detail(db, g)


@router.post("/groups/{group_id}/password", summary="Задать пароль группы")
def set_group_password(group_id: int, body: SetGroupPassword, request: Request,
                       ctx: AuthContext = Depends(require_dept_admin),
                       db: Session = Depends(get_db)):
    """
    Выдаёт группе два пароля: для обучающихся и для старосты.

    Роль определяется тем, какой пароль введён при входе. Пароли
    показываются один раз и в базе хранятся только в виде хешей.
    """
    g = db.query(Group).filter(Group.id == group_id).first()
    if not g:
        raise HTTPException(404, "Группа не найдена")
    if not ctx.can_manage_group(g):
        raise HTTPException(403, "Группа вне вашей зоны ответственности")

    # Пароль у группы один — старосты. Обучающемуся пароль не нужен:
    # он входит из Telegram и выбирает группу сам
    editor_password = body.editor_password or generate_password(12)
    g.editor_password_hash = hash_password(editor_password)
    g.student_password_hash = None
    g.password_hash = None          # прежние пароли больше не действуют
    g.password_set_at = utcnow()

    write_audit(db, action="group_password_set", user=ctx.user, target_type="group",
                target_id=g.id, target_name=g.name, ip=get_client_ip(request))
    db.commit()
    log.info("Выданы пароли группы", group=g.name, by=ctx.user.id)

    # Таблица пишется тем же действием, что и выпуск. Отдельной
    # командой её забывают, а пароль после этого не узнать ниоткуда:
    # в базе он только отпечатком
    from app.services import password_book as book

    saved = book.record(
        db, reason=f"группа {g.name}",
        groups=[book.group_row(g, editor_password=editor_password)],
    )

    return {
        "ok": True,
        "group": g.name,
        "editor_password": editor_password,
        "saved_to": str(saved) if saved else None,
        "detail": "Пароль показан один раз — передайте его лично старосте. "
                  "Остальным пароль не нужен: они входят без него. "
                  "Копия сохранена в таблицу на сервере.",
    }


@router.post("/groups/{group_id}/invite", response_model=InviteOut,
             summary="Ссылка-приглашение в группу")
def create_invite(group_id: int, body: InviteCreate, request: Request,
                  ctx: AuthContext = Depends(require_dept_admin),
                  db: Session = Depends(get_db)):
    g = db.query(Group).filter(Group.id == group_id).first()
    if not g:
        raise HTTPException(404, "Группа не найдена")
    if not ctx.can_manage_group(g):
        raise HTTPException(403, "Группа вне вашей зоны ответственности")

    db.query(GroupInvite).filter(
        GroupInvite.group_id == g.id, GroupInvite.is_active == True  # noqa: E712
    ).update({"is_active": False}, synchronize_session=False)

    inv = GroupInvite(
        code=generate_invite_code(),
        group_id=g.id,
        created_by=ctx.user.id,
        max_uses=body.max_uses,
        expires_at=(utcnow() + timedelta(days=body.expires_in_days))
        if body.expires_in_days else None,
    )
    db.add(inv)
    write_audit(db, action="invite_created", user=ctx.user, target_type="group",
                target_id=g.id, target_name=g.name, ip=get_client_ip(request))
    db.commit()

    return InviteOut(
        code=inv.code,
        url=f"{settings.PUBLIC_BASE_URL.rstrip('/')}/join/{inv.code}",
        group_name=g.name, expires_at=inv.expires_at,
        max_uses=inv.max_uses, used_count=0,
    )


@router.get("/invite/{code}", tags=["Структура"], summary="Проверить приглашение")
def check_invite(code: str, db: Session = Depends(get_db)):
    inv = db.query(GroupInvite).options(joinedload(GroupInvite.group)).filter(
        GroupInvite.code == code).first()
    if not inv or not inv.is_valid:
        raise HTTPException(404, "Ссылка недействительна или срок её действия истёк")
    return {"group_id": inv.group_id, "group_name": inv.group.name, "code": code}


@router.post("/invite/{code}/join", summary="Присоединиться по приглашению")
def join_by_invite(code: str, request: Request,
                   ctx: AuthContext = Depends(get_current_user),
                   db: Session = Depends(get_db)):
    inv = db.query(GroupInvite).options(joinedload(GroupInvite.group)).filter(
        GroupInvite.code == code).first()
    if not inv or not inv.is_valid:
        raise HTTPException(404, "Ссылка недействительна")

    ctx.user.group_id = inv.group_id
    ctx.user.faculty_id = inv.group.faculty_id
    ctx.user.department_id = inv.group.department_id
    inv.used_count = (inv.used_count or 0) + 1

    write_audit(db, action="joined_by_invite", user=ctx.user, target_type="group",
                target_id=inv.group_id, target_name=inv.group.name,
                ip=get_client_ip(request))
    db.commit()
    return {"ok": True, "group_name": inv.group.name}


# ══════════════════════════════════════════════════════════════════
#  ЗАПОЛНЕНИЕ СТРУКТУРЫ
# ══════════════════════════════════════════════════════════════════

@router.post("/admin/structure/seed", summary="Загрузить структуру университета")
def seed_structure(request: Request, ctx: AuthContext = Depends(require_superadmin),
                   db: Session = Depends(get_db)):
    """Безопасно для повторного запуска: существующие записи обновляются."""
    created = {"branches": 0, "faculties": 0, "departments": 0}

    items = (
        [{**b, "kind": "branch"} for b in FA.BRANCHES]
        + [{**c, "kind": "college"} for c in FA.COLLEGES]
        + [{"code": "moscow", "name": "Головной вуз (Москва)", "city": "Москва",
            "url": FA.UNIVERSITY["website"], "kind": "main"}]
    )
    for b in items:
        row = db.query(Branch).filter(Branch.code == b["code"]).first()
        if row:
            row.name, row.city, row.url, row.kind = b["name"], b.get("city"), b.get("url"), b["kind"]
        else:
            db.add(Branch(code=b["code"], name=b["name"], city=b.get("city"),
                          url=b.get("url"), kind=b["kind"]))
            created["branches"] += 1
    db.flush()
    moscow = db.query(Branch).filter(Branch.code == "moscow").first()

    for f in FA.FACULTIES:
        fac = db.query(Faculty).filter(Faculty.code == f["code"]).first()
        if not fac:
            fac = Faculty(code=f["code"], name=f["name"], short_name=f["short"])
            db.add(fac)
            created["faculties"] += 1
        fac.name, fac.short_name = f["name"], f["short"]
        fac.url, fac.email = f.get("url"), f.get("email")
        fac.address, fac.phone = f.get("address"), f.get("phone")
        fac.branch_id = moscow.id if moscow else None
        db.flush()

        for d in f["departments"]:
            dep = db.query(Department).filter(
                Department.name == d["name"], Department.faculty_id == fac.id).first()
            if not dep:
                dep = Department(name=d["name"], faculty_id=fac.id)
                db.add(dep)
                created["departments"] += 1
            dep.short_name = d.get("short")
            dep.email = d.get("email")
            dep.is_base = bool(d.get("base"))

    write_audit(db, action="structure_seeded", user=ctx.user,
                detail=str(created), ip=get_client_ip(request))
    db.commit()
    return {"ok": True, "created": created, "stats": FA.stats()}


@router.post("/admin/structure/classify-groups", summary="Классифицировать группы")
def classify_groups(ctx: AuthContext = Depends(require_superadmin),
                    db: Session = Depends(get_db)):
    """Определяет факультет, курс, уровень и форму обучения по кодам групп."""
    groups = db.query(Group).all()
    classified = 0
    for g in groups:
        if FA.parse_group_name(g.name)["valid"]:
            _classify(db, g)
            classified += 1
    db.commit()
    return {"ok": True, "classified": classified, "total": len(groups)}


# ══════════════════════════════════════════════════════════════════
#  ПОЛЬЗОВАТЕЛИ
# ══════════════════════════════════════════════════════════════════

@router.get("/admin/users", response_model=list[UserOut], summary="Список пользователей")
def list_users(role: str | None = None, search: str | None = None,
               limit: int = Query(200, ge=1, le=1000),
               ctx: AuthContext = Depends(require_faculty_admin),
               db: Session = Depends(get_db)):
    q = db.query(User).options(joinedload(User.group)).filter(
        User.is_anonymized == False)  # noqa: E712
    if role:
        q = q.filter(User.role == int(Role.from_string(role)))
    if search:
        q = q.filter(User.display_name.ilike(f"%{search}%") | User.login.ilike(f"%{search}%"))
    if ctx.role < Role.SUPERADMIN and ctx.faculty_id:
        q = q.filter(User.faculty_id == ctx.faculty_id)

    rows = q.order_by(User.role.desc(), User.id).limit(limit).all()
    return [
        UserOut(
            id=u.id, login=u.login, display_name=u.display_name, role=u.role,
            role_slug=Role(u.role).slug, role_title=Role(u.role).title,
            group_id=u.group_id, group_name=u.group.name if u.group else None,
            faculty_id=u.faculty_id, department_id=u.department_id,
            is_active=u.is_active, last_login_at=u.last_login_at,
        )
        for u in rows
    ]


@router.post("/admin/users/{user_id}/role", summary="Назначить роль")
def set_user_role(user_id: int, body: SetUserRole, request: Request,
                  ctx: AuthContext = Depends(require_superadmin),
                  db: Session = Depends(get_db)):
    u = db.query(User).filter(User.id == user_id).first()
    if not u:
        raise HTTPException(404, "Пользователь не найден")
    if u.id == ctx.user.id:
        raise HTTPException(400, "Нельзя изменить собственную роль")

    new_role = Role.from_string(body.role)
    old_role = Role(u.role)
    u.role = int(new_role)
    u.faculty_id = body.faculty_id
    u.department_id = body.department_id
    if body.group_id is not None:
        u.group_id = body.group_id

    write_audit(db, action="role_changed", user=ctx.user, target_type="user",
                target_id=u.id, target_name=u.display_name or u.login,
                detail=f"{old_role.slug} → {new_role.slug}", ip=get_client_ip(request))
    db.commit()

    # Права изменились — прежние токены больше не отражают действительность
    revoked = revoke_all_sessions(db, user_id=u.id, reason="role_changed")
    return {"ok": True, "role": new_role.slug, "role_title": new_role.title,
            "revoked_sessions": revoked}


@router.post("/admin/users/{user_id}/deactivate", summary="Отключить учётную запись")
def deactivate_user(user_id: int, request: Request,
                    ctx: AuthContext = Depends(require_superadmin),
                    db: Session = Depends(get_db)):
    u = db.query(User).filter(User.id == user_id).first()
    if not u:
        raise HTTPException(404, "Пользователь не найден")
    if u.id == ctx.user.id:
        raise HTTPException(400, "Нельзя отключить собственную учётную запись")
    u.is_active = False
    write_audit(db, action="user_deactivated", user=ctx.user, target_type="user",
                target_id=u.id, target_name=u.display_name, ip=get_client_ip(request))
    db.commit()
    revoke_all_sessions(db, user_id=u.id, reason="deactivated")
    return {"ok": True}


# ══════════════════════════════════════════════════════════════════
#  АУДИТ И СТАТИСТИКА
# ══════════════════════════════════════════════════════════════════

@router.get("/admin/audit", response_model=list[AuditOut], summary="Журнал действий")
def audit_log(action: str | None = None, user_id: int | None = None,
              limit: int = Query(100, ge=1, le=1000), offset: int = Query(0, ge=0),
              ctx: AuthContext = Depends(require_faculty_admin),
              db: Session = Depends(get_db)):
    q = db.query(AuditLog)
    if action:
        q = q.filter(AuditLog.action == action)
    if user_id:
        q = q.filter(AuditLog.user_id == user_id)
    rows = q.order_by(AuditLog.created_at.desc()).offset(offset).limit(limit).all()
    return [
        AuditOut(id=r.id, actor_name=r.actor_name, action=r.action,
                 target_type=r.target_type, target_name=r.target_name,
                 detail=r.detail, ip_address=r.ip_address, status=r.status,
                 created_at=r.created_at)
        for r in rows
    ]


@router.get("/admin/stats", summary="Сводная статистика")
def stats(ctx: AuthContext = Depends(require_dept_admin), db: Session = Depends(get_db)):
    from datetime import date as _date

    today = _date.today()
    return {
        "groups": {
            "total": db.query(Group).count(),
            "active": db.query(Group).filter(Group.subscription_active == True).count(),  # noqa: E712
            "with_password": db.query(Group).filter(Group.password_hash.isnot(None)).count(),
        },
        "users": {
            "total": db.query(User).filter(User.is_anonymized == False).count(),  # noqa: E712
            "active": db.query(User).filter(User.is_active == True).count(),  # noqa: E712
        },
        "homeworks": {
            "total": db.query(Homework).filter(Homework.is_deleted == False).count(),  # noqa: E712
            "upcoming": db.query(Homework).filter(
                Homework.is_deleted == False, Homework.due_date >= today).count(),  # noqa: E712
        },
        "materials": db.query(StudyMaterial).filter(
            StudyMaterial.is_deleted == False).count(),  # noqa: E712
        "structure": {
            "faculties": db.query(Faculty).count(),
            "departments": db.query(Department).count(),
            "branches": db.query(Branch).count(),
        },
    }


@router.post("/admin/broadcast", summary="Рассылка сообщения")
def broadcast(body: BroadcastCreate, request: Request,
              ctx: AuthContext = Depends(require_faculty_admin),
              db: Session = Depends(get_db)):
    """
    Ставит сообщение в очередь. Отправкой занимается фоновый процесс,
    поэтому запрос не блокируется на время рассылки, а сообщение
    не теряется при перезапуске сервиса.
    """
    import json

    q = db.query(User).filter(User.is_active == True,  # noqa: E712
                              User.is_anonymized == False)  # noqa: E712
    if body.group_id:
        q = q.filter(User.group_id == body.group_id)

    channels = ["telegram", "max"] if body.channel == "all" else [body.channel]
    queued = 0
    for user in q.all():
        for channel in channels:
            recipient = user.telegram_id if channel == "telegram" else user.max_id
            if not recipient:
                continue
            db.add(OutboxMessage(
                channel=channel, recipient_id=recipient, group_id=user.group_id,
                payload=json.dumps({"text": body.text}, ensure_ascii=False),
            ))
            queued += 1

    write_audit(db, action="broadcast_queued", user=ctx.user,
                detail=f"{queued} сообщений: {body.text[:120]}",
                ip=get_client_ip(request))
    db.commit()
    log.info("Рассылка поставлена в очередь", queued=queued, by=ctx.user.id)
    return {"ok": True, "queued": queued,
            "detail": "Сообщения будут отправлены фоновым процессом"}


# ══════════════════════════════════════════════════════════════════
#  НАПОЛНЕНИЕ ИЗ РАСПИСАНИЯ
# ══════════════════════════════════════════════════════════════════

@router.post("/admin/sync/ruz", summary="Загрузить группы из расписания")
async def sync_from_schedule(
    request: Request,
    with_teachers: bool = Query(True, description="Завести преподавателей"),
    reissue: bool = Query(False, description="Перевыпустить пароли существующим"),
    limit: int | None = Query(None, ge=1, le=3000, description="Ограничение для пробы"),
    ctx: AuthContext = Depends(require_superadmin),
    db: Session = Depends(get_db),
):
    """
    Забирает учебные группы из системы ruz.fa.ru, заводит их,
    выпускает пары паролей и определяет факультет по коду группы.

    Возвращает сводку. Пароли доступны только через выгрузку —
    вызовите /admin/sync/export сразу после синхронизации.
    """
    from app.services.sync_service import build_workbook, sync_from_ruz

    result = await sync_from_ruz(
        db, with_teachers=with_teachers, reissue_passwords=reissue, limit=limit,
    )

    if result.group_rows or result.teacher_rows:
        # Пароли в базе не остаются, поэтому сразу готовим файл
        _LAST_SYNC["workbook"] = build_workbook(result)
        _LAST_SYNC["at"] = utcnow()
        _LAST_SYNC["by"] = ctx.user.id

    write_audit(db, action="ruz_sync", user=ctx.user,
                detail=str(result.summary()), ip=get_client_ip(request))
    db.commit()

    return {
        "ok": not result.errors or result.total > 0,
        **result.summary(),
        "export_ready": bool(_LAST_SYNC.get("workbook")),
        "detail": (
            f"Создано групп: {result.groups_created}, "
            f"преподавателей: {result.teachers_created}. "
            f"Скачайте таблицу с паролями — иначе узнать их будет невозможно."
        ),
    }


# Результат последней синхронизации хранится в памяти процесса:
# пароли не должны попадать ни в базу, ни на диск
_LAST_SYNC: dict = {}


def _latest_scheduled_export() -> tuple[bytes, float] | None:
    """
    Самая свежая выгрузка недельной синхронизации.

    Планировщик живёт в отдельном процессе (`python -m app.workers`),
    поэтому его результат физически не может попасть в _LAST_SYNC этого
    процесса. Единственный канал между ними — файл на диске, который
    планировщик обязан записать перед обращением к расписанию.
    """
    directory = Path(settings.RUZ_SYNC_EXPORT_DIR)
    try:
        files = sorted(directory.glob("*.xlsx"),
                       key=lambda p: p.stat().st_mtime, reverse=True)
    except OSError:
        return None
    for path in files:
        try:
            return path.read_bytes(), path.stat().st_mtime
        except OSError:
            continue
    return None


@router.get("/admin/sync/export", summary="Скачать таблицу с паролями")
def download_sync_export(ctx: AuthContext = Depends(require_superadmin)):
    """
    Отдаёт таблицу с паролями.

    Сначала — результат синхронизации, запущенной вручную в этом же
    процессе. Если её не было, отдаётся последняя выгрузка недельной
    автоматической синхронизации: её делает отдельный процесс, и до
    файла на диске никакой другой способ не дотягивается.
    """
    from fastapi.responses import StreamingResponse

    workbook = _LAST_SYNC.get("workbook")
    if workbook:
        stamp = _LAST_SYNC["at"].strftime("%Y%m%d_%H%M")
    else:
        found = _latest_scheduled_export()
        if not found:
            raise HTTPException(
                404,
                "Таблица недоступна. Она создаётся при синхронизации: вручную "
                "через /admin/sync/ruz либо недельной задачей планировщика. "
                "Результат ручной синхронизации хранится до перезапуска "
                "сервиса, автоматической — в каталоге выгрузки.",
            )
        workbook, mtime = found
        stamp = datetime.fromtimestamp(mtime, tz=timezone.utc).strftime("%Y%m%d_%H%M")

    return StreamingResponse(
        io.BytesIO(workbook),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition":
                 f'attachment; filename="fa_passwords_{stamp}.xlsx"'},
    )


class GroupNamesIn(BaseModel):
    names: list[str] = Field(..., min_length=1, max_length=3000)
    reissue: bool = False


@router.post("/admin/sync/groups", summary="Завести группы по списку названий")
def sync_group_list(body: GroupNamesIn, request: Request,
                    ctx: AuthContext = Depends(require_superadmin),
                    db: Session = Depends(get_db)):
    """
    Заводит группы по готовому списку — когда расписание недоступно
    или перечень получен в деканате.
    """
    from app.services.sync_service import build_workbook, sync_group_names

    result = sync_group_names(db, body.names, reissue_passwords=body.reissue)
    if result.group_rows:
        _LAST_SYNC["workbook"] = build_workbook(result)
        _LAST_SYNC["at"] = utcnow()

    write_audit(db, action="groups_created_bulk", user=ctx.user,
                detail=f"{result.groups_created} групп", ip=get_client_ip(request))
    db.commit()
    return {"ok": True, **result.summary(), "export_ready": bool(result.group_rows)}
