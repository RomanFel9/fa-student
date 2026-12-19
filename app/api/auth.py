"""app/api/auth.py — эндпоинты аутентификации."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import AuthContext, get_client_ip, get_current_user
from app.core.security import Role, hash_password, verify_password
from app.models import Group, utcnow
from app.services import auth_service as svc
from app.services import teacher_links

router = APIRouter(prefix="/api/v2/auth", tags=["Аутентификация"])


# ── Схемы ────────────────────────────────────────────────────────

class GroupLoginRequest(BaseModel):
    group_name: str = Field(..., min_length=1, max_length=100, description="Название учебной группы")
    password:   str = Field(..., min_length=1, max_length=200)
    as_editor:  bool = Field(False, description="Запросить права старосты")
    display_name: str = Field("", max_length=200)

    @field_validator("group_name", "display_name")
    @classmethod
    def _strip(cls, v: str) -> str:
        return (v or "").strip()


class CredentialsLoginRequest(BaseModel):
    login:    str = Field(..., min_length=2, max_length=120)
    password: str = Field(..., min_length=1, max_length=200)

    @field_validator("login")
    @classmethod
    def _norm(cls, v: str) -> str:
        return v.strip().lower()


class TelegramWebAppRequest(BaseModel):
    # Строка от Telegram: разбирается и проверяется в сервисном слое,
    # сюда попадает как есть. Предел длины — от нелепо больших тел
    init_data: str = Field(..., min_length=10, max_length=8192)


class RefreshRequest(BaseModel):
    refresh_token: str = Field(..., min_length=10)


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(..., min_length=1)
    new_password:     str = Field(..., min_length=12, max_length=200)

    @field_validator("new_password")
    @classmethod
    def _strength(cls, v: str) -> str:
        if v.lower() in {"password1234", "123456789012", "qwertyuiop12"}:
            raise ValueError("Пароль слишком простой")
        checks = [
            any(c.isupper() for c in v),
            any(c.islower() for c in v),
            any(c.isdigit() for c in v),
        ]
        if sum(checks) < 2:
            raise ValueError(
                "Пароль должен содержать как минимум два вида символов: "
                "заглавные, строчные буквы, цифры"
            )
        return v


class TokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in: int
    user: dict


# ── Эндпоинты ────────────────────────────────────────────────────

@router.post("/login/group", response_model=TokenResponse, summary="Вход по паролю группы")
def login_group(body: GroupLoginRequest, request: Request, db: Session = Depends(get_db)):
    """
    Вход обучающегося или старосты по паролю учебной группы.
    Возвращает пару токенов: access (30 мин) и refresh (30 дней).
    """
    try:
        return svc.login_with_group_password(
            db,
            group_name=body.group_name,
            password=body.password,
            as_editor=body.as_editor,
            display_name=body.display_name,
            ip=get_client_ip(request),
            user_agent=request.headers.get("User-Agent", ""),
            request_id=getattr(request.state, "request_id", ""),
        )
    except svc.AuthError as exc:
        raise HTTPException(exc.status_code, exc.message) from None


@router.post("/login", response_model=TokenResponse, summary="Вход по логину и паролю")
def login_credentials(body: CredentialsLoginRequest, request: Request, db: Session = Depends(get_db)):
    """Вход администраторов, деканата, кафедр и преподавателей."""
    try:
        return svc.login_with_credentials(
            db,
            login=body.login,
            password=body.password,
            ip=get_client_ip(request),
            user_agent=request.headers.get("User-Agent", ""),
            request_id=getattr(request.state, "request_id", ""),
        )
    except svc.AuthError as exc:
        raise HTTPException(exc.status_code, exc.message) from None


class StudentLoginRequest(BaseModel):
    group_name: str = Field(..., min_length=2, max_length=100)
    display_name: str = Field("", max_length=200)


@router.post("/login/student", response_model=TokenResponse,
             summary="Вход обучающегося без пароля")
def login_student(body: StudentLoginRequest, request: Request,
                  db: Session = Depends(get_db)):
    """
    Вход по одному названию группы.

    Пароль обучающегося отменён: он расходился по общим чатам
    и защищал список заданий, который и без того не тайна. Право
    заводить задания осталось за паролем старосты.
    """
    try:
        return svc.login_as_student(
            db,
            group_name=body.group_name,
            display_name=body.display_name,
            ip=get_client_ip(request),
            user_agent=request.headers.get("User-Agent", ""),
            request_id=getattr(request.state, "request_id", ""),
        )
    except svc.AuthError as exc:
        raise HTTPException(exc.status_code, exc.message) from None


@router.post("/telegram", response_model=TokenResponse,
             summary="Вход из мини-приложения Telegram")
def login_telegram_webapp(body: TelegramWebAppRequest, request: Request,
                          db: Session = Depends(get_db)):
    """
    Вход без пароля — по подписи Telegram.

    Пароль здесь не нужен и не принимается: личность подтверждает
    сам мессенджер. Но подтверждает он её только для аккаунта,
    уже связанного с группой через бота, — новых учётных записей
    этот путь не создаёт.
    """
    try:
        return svc.login_from_telegram_webapp(
            db,
            init_data=body.init_data,
            ip=get_client_ip(request),
            user_agent=request.headers.get("User-Agent", ""),
            request_id=getattr(request.state, "request_id", ""),
        )
    except svc.AuthError as exc:
        raise HTTPException(exc.status_code, exc.message) from None


@router.post("/refresh", response_model=TokenResponse, summary="Обновление токенов")
def refresh(body: RefreshRequest, request: Request, db: Session = Depends(get_db)):
    """
    Обменивает refresh-токен на новую пару.
    Старый токен отзывается — при повторном использовании
    все сессии пользователя будут аннулированы.
    """
    try:
        return svc.refresh_tokens(
            db,
            refresh_token=body.refresh_token,
            ip=get_client_ip(request),
            user_agent=request.headers.get("User-Agent", ""),
        )
    except svc.AuthError as exc:
        raise HTTPException(exc.status_code, exc.message) from None


@router.post("/logout", summary="Выход")
def logout(body: RefreshRequest, ctx: AuthContext = Depends(get_current_user),
           db: Session = Depends(get_db)):
    from app.core.security import TokenError, decode_token
    try:
        payload = decode_token(body.refresh_token, expected_type="refresh")
        svc.revoke_session(db, refresh_jti=payload["jti"])
    except TokenError:
        pass
    return {"ok": True, "detail": "Сессия завершена"}


@router.post("/logout-all", summary="Выход на всех устройствах")
def logout_all(ctx: AuthContext = Depends(get_current_user), db: Session = Depends(get_db)):
    count = svc.revoke_all_sessions(db, user_id=ctx.user.id, reason="logout_all")
    return {"ok": True, "revoked": count}


@router.get("/me", summary="Текущий пользователь")
def me(ctx: AuthContext = Depends(get_current_user),
       db: Session = Depends(get_db)):
    u = ctx.user
    return {
        "id": u.id,
        # Номер в мессенджере: по нему человека находят в боте
        # и в журнале, когда нужно разобраться с конкретным случаем
        "telegram_id": u.telegram_id,
        "max_id": u.max_id,
        "display_name": u.display_name,
        "login": u.login,
        "role": ctx.role.slug,
        "role_title": ctx.role.title,
        "role_level": int(ctx.role),
        "group_id": u.group_id,
        "group_name": u.group.name if u.group else None,
        "faculty_id": u.faculty_id,
        "faculty_name": u.faculty.name if u.faculty else None,
        "department_id": u.department_id,
        "department_name": u.department.name if u.department else None,
        "policy_accepted": bool(u.policy_accepted_at),
        "last_login_at": u.last_login_at.isoformat() if u.last_login_at else None,
        # Утренняя рассылка и уведомления о новых вопросах.
        # Приложение показывает их состояние в профиле: настройка,
        # которую нельзя увидеть, считается несуществующей
        "morning_digest": bool(u.morning_digest),
        "comment_notify": bool(u.comment_notify),
        # Подсказка сменить выданный пароль: он побывал в выгрузке
        # и в переписке с кафедрой, поэтому считается известным
        "password_is_temporary": bool(u.password_is_temporary),
        "password_changed_at": (u.password_changed_at.isoformat()
                                if u.password_changed_at else None),
        "teacher_groups": [
            {"id": g.id, "name": g.name}
            for g in (teacher_links.groups_for(db, u)
                      if ctx.role == Role.TEACHER else [])
        ],
    }


class NotifyFlag(BaseModel):
    enabled: bool


@router.post("/comment-notify", summary="Уведомления о новых вопросах")
def switch_comment_notify(body: NotifyFlag,
                          ctx: AuthContext = Depends(get_current_user),
                          db: Session = Depends(get_db)):
    """
    Включает и выключает уведомления о вопросах к заданиям.

    Выключатель нужен тому, у кого группа активная: иначе он молча
    отключит бота целиком, и вместе с вопросами потеряет напоминания
    о сроках. Очередь проверки при этом остаётся доступной.
    """
    from app.services import comment_service as comments

    comments.set_notify(db, user=ctx.user, enabled=body.enabled)
    return {"comment_notify": bool(ctx.user.comment_notify)}


@router.get("/sessions", summary="Активные сессии")
def sessions(ctx: AuthContext = Depends(get_current_user), db: Session = Depends(get_db)):
    """Список устройств, с которых выполнен вход."""
    return svc.list_sessions(db, user_id=ctx.user.id)


@router.delete("/sessions/{session_id}", summary="Завершить конкретную сессию")
def revoke_one(session_id: int, ctx: AuthContext = Depends(get_current_user),
               db: Session = Depends(get_db)):
    from app.models import UserSession
    s = db.query(UserSession).filter(
        UserSession.id == session_id, UserSession.user_id == ctx.user.id
    ).first()
    if not s:
        raise HTTPException(404, "Сессия не найдена")
    svc.revoke_session(db, refresh_jti=s.refresh_jti, reason="revoked_by_user")
    return {"ok": True}


@router.post("/change-password", summary="Смена пароля")
def change_password(body: ChangePasswordRequest, request: Request,
                    ctx: AuthContext = Depends(get_current_user),
                    db: Session = Depends(get_db)):
    u = ctx.user

    # У старосты личного пароля нет: он общий на группу
    # (Group.editor_password_hash), а не поле учётной записи — у
    # группы может быть несколько старост, у каждого свой аккаунт
    # бота, но пароль один. Смена идёт через ту же единственную
    # точку выгрузки, что и любой другой выпуск пароля
    # (password_book.record) — иначе новый пароль стал бы известен
    # только тому, кто его сменил, и потерялся бы для остальных.
    if ctx.role == Role.EDITOR and u.group_id:
        group = db.query(Group).filter(Group.id == u.group_id).first()
        if (not group or not group.editor_password_hash
                or not svc.verify_group_editor_password(db, group, body.current_password)):
            raise HTTPException(400, "Текущий пароль указан неверно")

        group.editor_password_hash = hash_password(body.new_password)
        group.password_hash = None
        group.password_set_at = utcnow()
        svc.write_audit(db, action="password_changed", user=u, target_type="group",
                        target_id=group.id, target_name=group.name,
                        ip=get_client_ip(request),
                        request_id=getattr(request.state, "request_id", ""))
        db.commit()

        from app.services import password_book as book
        book.record(db, reason=f"смена старостой — {group.name}",
                   groups=[book.group_row(group, editor_password=body.new_password)])

        revoked = svc.revoke_all_sessions(db, user_id=u.id, reason="password_changed")
        return {"ok": True, "detail": "Пароль изменён, сессии завершены",
                "revoked_sessions": revoked}

    if not u.password_hash or not verify_password(body.current_password, u.password_hash):
        raise HTTPException(400, "Текущий пароль указан неверно")

    u.password_hash = hash_password(body.new_password)
    # Пароль задан владельцем — подсказка о смене больше не нужна
    u.password_is_temporary = False
    u.password_changed_at = utcnow()
    svc.write_audit(db, action="password_changed", user=u,
                    ip=get_client_ip(request),
                    request_id=getattr(request.state, "request_id", ""))
    db.commit()

    # Пароль изменён — все прочие сессии завершаются
    revoked = svc.revoke_all_sessions(db, user_id=u.id, reason="password_changed")
    return {"ok": True, "detail": "Пароль изменён, сессии завершены", "revoked_sessions": revoked}


@router.post("/accept-policy", summary="Согласие на обработку персональных данных")
def accept_policy(request: Request, ctx: AuthContext = Depends(get_current_user),
                  db: Session = Depends(get_db)):
    ctx.user.policy_accepted_at = utcnow()
    svc.write_audit(db, action="policy_accepted", user=ctx.user,
                    ip=get_client_ip(request))
    db.commit()
    return {"ok": True, "accepted_at": ctx.user.policy_accepted_at.isoformat()}


@router.delete("/me", summary="Удаление персональных данных (152-ФЗ)")
def delete_my_data(request: Request, ctx: AuthContext = Depends(get_current_user),
                   db: Session = Depends(get_db)):
    """
    Обезличивает учётную запись по требованию субъекта персональных данных.
    Учебные материалы сохраняются без привязки к личности.
    """
    u = ctx.user
    if ctx.role >= Role.SUPERADMIN:
        raise HTTPException(403, "Учётную запись администратора нельзя удалить через интерфейс")

    svc.write_audit(db, action="data_erasure_requested", user=u,
                    ip=get_client_ip(request),
                    detail="Обезличивание по требованию субъекта ПД")

    u.display_name  = "Удалённый пользователь"
    u.login         = f"deleted_{u.id}"
    u.username      = None
    u.telegram_id   = None
    u.max_id        = None
    u.password_hash = None
    u.group_id      = None
    u.faculty_id    = None
    u.department_id = None
    u.ruz_teacher_id = None
    u.role          = int(Role.STUDENT)
    u.is_active     = False
    u.is_anonymized = True
    db.commit()

    svc.revoke_all_sessions(db, user_id=u.id, reason="data_erasure")
    return {
        "ok": True,
        "detail": "Персональные данные обезличены, сессии завершены. "
                  "Учебные материалы сохранены без привязки к вам.",
    }
