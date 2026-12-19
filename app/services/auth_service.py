"""
app/services/auth_service.py — бизнес-логика аутентификации.

Что здесь решено:
  • Блокировка после N неудачных попыток — защита от подбора пароля
    конкретной учётной записи (rate limit по IP от этого не спасает,
    если атака идёт с ботнета).
  • Прозрачная миграция паролей: при первом успешном входе старый
    SHA-256 автоматически заменяется на Argon2id.
  • Ротация refresh-токенов: при обновлении старый отзывается.
    Если отозванный токен используют повторно — это признак кражи,
    и все сессии пользователя аннулируются.
"""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy.orm import Session, joinedload

from app.core.compat import UTC
from app.core.config import settings
from app.core.logging_config import get_logger
from app.core.observability import record_auth
from app.core.security import (
    Role,
    create_access_token,
    create_refresh_token,
    decode_token,
    hash_password,
    hash_token,
    is_legacy_sha256,
    needs_rehash,
    verify_legacy_sha256,
    verify_password,
)
from app.models import AuditLog, Group, User, UserSession, utcnow

log = get_logger("auth_service")


class AuthError(Exception):
    """Ошибка аутентификации с сообщением, пригодным для показа пользователю."""

    def __init__(self, message: str, status_code: int = 401):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


def write_audit(
    db: Session, *, action: str, user: User | None = None,
    target_type: str = "", target_id: int | None = None,
    target_name: str = "", detail: str = "", ip: str = "",
    user_agent: str = "", request_id: str = "", status: str = "success",
) -> None:
    """Запись в журнал аудита. Не должна ломать основную операцию."""
    try:
        db.add(AuditLog(
            user_id=user.id if user else None,
            actor_name=(user.display_name or user.login) if user else "система",
            action=action, target_type=target_type or None, target_id=target_id,
            target_name=target_name[:300] or None, detail=detail[:2000] or None,
            ip_address=ip[:45] or None, user_agent=user_agent[:300] or None,
            request_id=request_id[:64] or None, status=status,
        ))
    except Exception as exc:
        log.warning("Не удалось записать аудит", action=action, error=str(exc))


# ══════════════════════════════════════════════════════════════════
#  БЛОКИРОВКА ПОСЛЕ НЕУДАЧНЫХ ПОПЫТОК
# ══════════════════════════════════════════════════════════════════

def _is_locked(user: User) -> tuple[bool, int]:
    if not user.locked_until:
        return False, 0
    locked = user.locked_until
    if locked.tzinfo is None:
        locked = locked.replace(tzinfo=UTC)
    if locked > utcnow():
        minutes = int((locked - utcnow()).total_seconds() / 60) + 1
        return True, minutes
    return False, 0


def _register_failure(db: Session, user: User) -> None:
    user.failed_login_count = (user.failed_login_count or 0) + 1
    if user.failed_login_count >= settings.LOGIN_MAX_FAILURES:
        user.locked_until = utcnow() + timedelta(minutes=settings.LOGIN_LOCKOUT_MINUTES)
        log.warning(
            "Учётная запись заблокирована после неудачных попыток",
            user_id=user.id, attempts=user.failed_login_count,
        )
        record_auth("account_locked")
    db.commit()


def _register_success(db: Session, user: User) -> None:
    user.failed_login_count = 0
    user.locked_until = None
    user.last_login_at = utcnow()
    db.commit()


# ══════════════════════════════════════════════════════════════════
#  ВЫДАЧА ТОКЕНОВ
# ══════════════════════════════════════════════════════════════════

def issue_tokens(
    db: Session, user: User, *, ip: str = "", user_agent: str = "",
) -> dict:
    """Создаёт пару токенов и записывает сессию."""
    access, _, access_exp = create_access_token(
        user_id=user.id,
        role=Role(user.role),
        group_id=user.group_id,
        faculty_id=user.faculty_id,
        department_id=user.department_id,
    )
    refresh, refresh_jti, refresh_exp = create_refresh_token(user_id=user.id)

    db.add(UserSession(
        user_id=user.id,
        refresh_jti=refresh_jti,
        token_hash=hash_token(refresh),
        user_agent=user_agent[:300] or None,
        ip_address=ip[:45] or None,
        expires_at=refresh_exp,
    ))
    db.commit()

    role = Role(user.role)
    return {
        "access_token": access,
        "refresh_token": refresh,
        "token_type": "bearer",
        "expires_in": settings.ACCESS_TOKEN_TTL_MINUTES * 60,
        "user": {
            "id": user.id,
            "display_name": user.display_name,
            "role": role.slug,
            "role_title": role.title,
            "role_level": int(role),
            "group_id": user.group_id,
            "group_name": user.group.name if user.group else None,
            "faculty_id": user.faculty_id,
            "department_id": user.department_id,
            "policy_accepted": bool(user.policy_accepted_at),
        },
    }


# ══════════════════════════════════════════════════════════════════
#  ВХОД
# ══════════════════════════════════════════════════════════════════

def verify_group_editor_password(db: Session, group: Group, password: str) -> bool:
    """
    Сверяет пароль старосты с хешем группы, с апгрейдом устаревшего
    формата — та же проверка, что при входе (resolve_group_password),
    но без определения роли: нужна там, где роль уже известна и
    остаётся только подтвердить действующий пароль перед сменой
    (см. app/api/auth.py, change_password — у старосты личного
    пароля нет, он общий на группу).
    """
    return _verify_and_upgrade(db, group, password, field="editor_password_hash")


def resolve_group_password(db: Session, group: Group, password: str) -> Role | None:
    """
    Определяет роль по введённому паролю.

    У группы два пароля: старосты и обучающегося. Роль задаётся тем,
    какой из них введён, а не отметкой в форме — иначе права старосты
    мог получить любой, кто знает общий пароль.

    Возвращает роль или None, если пароль не подошёл.
    """
    # Пароль старосты проверяем первым: он даёт больше прав
    if group.editor_password_hash and _verify_and_upgrade(
        db, group, password, field="editor_password_hash"
    ):
        return Role.EDITOR

    # Пароль обучающегося отменён: вход в группу происходит без него.
    # Прежние пароли остаются в базе, но больше ничего не открывают —
    # иначе у группы было бы два входа, один из которых считается
    # несуществующим и потому никем не отзывается
    return None


def login_from_telegram_webapp(
    db: Session, *, init_data: str,
    ip: str = "", user_agent: str = "", request_id: str = "",
) -> dict:
    """
    Вход в мини-приложение Telegram по подписанной строке.

    Незнакомому аккаунту заводится учётная запись обучающегося.
    Пароль группы для этого больше не нужен, и это осознанная
    перемена: пароль защищал список домашних заданий, но платили
    за него все — человек не мог открыть приложение, пока не найдёт
    старосту. Староста при этом раздавал пароль в общий чат, откуда
    он расходился дальше, так что защита была условной и до первого
    пересланного сообщения.

    Что осталось за паролем: право заводить задания всей группе
    (староста) и учётные записи сотрудников. Там пароль защищает
    не чтение, а запись, и разница существенная.

    Учебную группу человек выбирает сам — тем, что добавляет её
    расписание. Отдельного шага «укажите группу» нет: он совпадает
    с первым, ради которого приложение и открывают.
    """
    from app.services.telegram_webapp import InitDataError, verify_init_data

    try:
        who = verify_init_data(init_data, settings.TELEGRAM_BOT_TOKEN)
    except InitDataError as exc:
        record_auth("telegram_webapp_bad_signature")
        write_audit(db, action="login_failed", detail=f"мини-приложение: {exc.reason}",
                    ip=ip, request_id=request_id, status="failure")
        db.commit()

        # Причина не уходит наружу: она подсказывала бы подбирающему,
        # насколько он близок. Но в журнале она нужна — без неё
        # «не удалось подтвердить» невозможно отличить от чужого
        # токена бота, разъехавшихся часов и открытия не из Telegram
        log.warning("Подпись мини-приложения не принята",
                    reason=exc.reason, request_id=request_id, ip=ip,
                    token_set=bool(settings.TELEGRAM_BOT_TOKEN),
                    bot_id=(settings.TELEGRAM_BOT_TOKEN or ":").split(":")[0])

        message = "Не удалось подтвердить, что окно открыто из Telegram"
        # На своей машине скрывать причину не от кого, а разбираться
        # без неё невозможно
        if not settings.is_production:
            message += f" ({exc.reason})"
        raise AuthError(message) from None

    user = (
        db.query(User)
        .filter(User.telegram_id == who.telegram_id,
                User.is_anonymized == False)  # noqa: E712
        .first()
    )
    if user is None:
        # Аккаунт мог быть удалён по 152-ФЗ. Запись при этом остаётся
        # с тем же идентификатором в мессенджере, и создание новой
        # упёрлось бы в ограничение уникальности — а главное,
        # удалённые данные не должны воскресать сами собой
        erased = (
            db.query(User)
            .filter(User.telegram_id == who.telegram_id,
                    User.is_anonymized == True)  # noqa: E712
            .first()
        )
        if erased is not None:
            record_auth("telegram_webapp_erased_account")
            raise AuthError(
                "Данные этого аккаунта были удалены по вашему запросу. "
                "Чтобы начать заново, напишите боту — он заведёт "
                "учётную запись с нуля.",
                status_code=403,
            )

        record_auth("telegram_webapp_signup")
        user = User(
            telegram_id=who.telegram_id,
            display_name=who.display_name[:200],
            username=(who.username or "")[:120] or None,
            role=int(Role.STUDENT),
            is_active=True,
        )
        db.add(user)
        db.flush()
        write_audit(db, user=user, action="register",
                    detail="самостоятельный вход из мини-приложения Telegram",
                    ip=ip, request_id=request_id)
    if not user.is_active:
        record_auth("telegram_webapp_inactive")
        raise AuthError("Учётная запись отключена", status_code=403)

    user.last_login_at = utcnow()
    write_audit(db, user=user, action="login", detail="мини-приложение Telegram",
                ip=ip, request_id=request_id)
    record_auth("telegram_webapp_success")
    return issue_tokens(db, user, ip=ip, user_agent=user_agent)


def login_as_student(
    db: Session, *, group_name: str, display_name: str = "",
    ip: str = "", user_agent: str = "", request_id: str = "",
) -> dict:
    """
    Вход обучающегося без пароля — из браузера, а не из Telegram.

    Пароль обучающегося отменён, но в мини-приложении личность
    подтверждает мессенджер, а в браузере подтверждать нечем. Здесь
    и не подтверждается: человек называет свою группу и получает
    то же, что видит любой её студент, — задания и материалы.

    Это осознанный размен. Пароль всё равно расходился по чатам,
    а список домашних заданий — не тайна: он висит на доске
    в аудитории. Что за паролем осталось, так это право
    *записывать*: заводить задания всей группе может только тот,
    кто ввёл пароль старосты.

    Отдельной учётной записи на человека здесь не заводится: без
    подтверждённой личности она была бы фикцией, а база наполнялась
    бы пустыми «гостями» с каждого захода. Вход общий на группу,
    как читательский билет.
    """
    group = (
        db.query(Group)
        .filter(Group.name == group_name.strip(), Group.is_active == True)  # noqa: E712
        .first()
    )
    if not group:
        record_auth("login_failed_no_group")
        write_audit(db, action="login_failed", target_name=group_name,
                    detail="группа не найдена (вход без пароля)",
                    ip=ip, request_id=request_id, status="failure")
        db.commit()
        raise AuthError(
            f"Группа «{group_name.strip()}» не найдена. "
            f"Проверьте написание — например, БАиА25-1."
        )

    if not group.subscription_active:
        raise AuthError("Доступ для этой группы приостановлен. "
                        "Обратитесь в деканат.", 403)

    login_key = f"grp:{group.id}:student"
    user = db.query(User).filter(User.login == login_key).first()
    if not user:
        user = User(
            login=login_key,
            display_name=f"Обучающийся {group.name}",
            role=int(Role.STUDENT),
            group_id=group.id,
            faculty_id=group.faculty_id,
            department_id=group.department_id,
            is_active=True,
        )
        db.add(user)
        db.flush()
    elif not user.is_active:
        raise AuthError("Учётная запись отключена", status_code=403)

    user.last_login_at = utcnow()
    write_audit(db, user=user, action="login", target_type="group",
                target_id=group.id, target_name=group.name,
                detail="вход без пароля", ip=ip, request_id=request_id)
    record_auth("login_student_no_password")
    db.commit()
    return issue_tokens(db, user, ip=ip, user_agent=user_agent)


def login_with_group_password(
    db: Session, *, group_name: str, password: str,
    as_editor: bool = False, display_name: str = "",
    ip: str = "", user_agent: str = "", request_id: str = "",
) -> dict:
    """
    Вход по паролю учебной группы.

    Роль определяется введённым паролем. Параметр as_editor сохранён
    для совместимости с прежними версиями приложения и на выдаваемые
    права не влияет.
    """
    group = (
        db.query(Group)
        .filter(Group.name == group_name.strip(), Group.is_active == True)  # noqa: E712
        .first()
    )
    has_any_password = bool(
        group and (group.editor_password_hash or group.student_password_hash
                   or group.password_hash)
    )
    if not group or not has_any_password:
        record_auth("login_failed_no_group")
        write_audit(db, action="login_failed", target_name=group_name,
                    detail="группа не найдена или пароль не задан",
                    ip=ip, request_id=request_id, status="failure")
        db.commit()
        raise AuthError("Неверное название группы или пароль")

    role = resolve_group_password(db, group, password)
    if role is None:
        record_auth("login_failed_password")
        write_audit(db, action="login_failed", target_type="group", target_id=group.id,
                    target_name=group.name, detail="неверный пароль",
                    ip=ip, request_id=request_id, status="failure")
        db.commit()
        raise AuthError("Неверное название группы или пароль")

    if not group.subscription_active:
        raise AuthError("Доступ для этой группы приостановлен. Обратитесь в деканат.", 403)

    is_editor = role >= Role.EDITOR
    login_key = f"grp:{group.id}:{'editor' if is_editor else 'student'}"
    user = db.query(User).filter(User.login == login_key).first()
    if not user:
        user = User(
            login=login_key,
            display_name=display_name[:200] or (
                f"Староста {group.name}" if is_editor else f"Обучающийся {group.name}"
            ),
            role=int(role),
            group_id=group.id,
            faculty_id=group.faculty_id,
            department_id=group.department_id,
        )
        db.add(user)
        db.commit()
        db.refresh(user)
    else:
        user.group_id = group.id
        user.faculty_id = group.faculty_id
        user.department_id = group.department_id
        # Права могли измениться, если пароли перевыпустили
        if int(role) > user.role:
            user.role = int(role)
        if display_name:
            user.display_name = display_name[:200]
        db.commit()

    locked, minutes = _is_locked(user)
    if locked:
        raise AuthError(f"Вход временно заблокирован. Повторите через {minutes} мин.", 423)

    _register_success(db, user)
    record_auth("login_success")
    write_audit(db, action="login", user=user, target_type="group",
                target_id=group.id, target_name=group.name,
                detail=role.slug, ip=ip, user_agent=user_agent, request_id=request_id)
    db.commit()

    db.refresh(user)
    user = (
        db.query(User).options(joinedload(User.group)).filter(User.id == user.id).first()
    )
    return issue_tokens(db, user, ip=ip, user_agent=user_agent)


def verify_login_credentials(db: Session, *, login: str, password: str) -> User:
    """
    Проверяет личный логин и пароль сотрудника без выпуска веб-токенов.

    Та же проверка, что и на сайте (login_with_credentials) — пароль,
    блокировка после неудачных попыток — но без issue_tokens(): нужна
    там, где вход подтверждает не веб-сессию, а привязку мессенджера
    к учётной записи (см. app/bots/service.py, login_by_credentials).
    """
    user = (
        db.query(User)
        .filter(User.login == login.strip().lower(), User.is_active == True)  # noqa: E712
        .first()
    )
    if not user or not user.password_hash:
        record_auth("login_failed_no_user")
        raise AuthError("Неверный логин или пароль")

    locked, minutes = _is_locked(user)
    if locked:
        raise AuthError(f"Вход заблокирован. Повторите через {minutes} мин.", 423)

    if not _verify_and_upgrade(db, user, password):
        _register_failure(db, user)
        record_auth("login_failed_password")
        write_audit(db, action="login_failed", user=user, detail="неверный пароль (бот)",
                    status="failure")
        db.commit()
        remaining = max(0, settings.LOGIN_MAX_FAILURES - (user.failed_login_count or 0))
        raise AuthError(
            f"Неверный логин или пароль. Осталось попыток: {remaining}"
            if remaining else "Учётная запись заблокирована"
        )

    _register_success(db, user)
    record_auth("login_success")
    return user


def login_with_credentials(
    db: Session, *, login: str, password: str,
    ip: str = "", user_agent: str = "", request_id: str = "",
) -> dict:
    """Вход администраторов и преподавателей по логину и паролю."""
    user = (
        db.query(User)
        .options(joinedload(User.group))
        .filter(User.login == login.strip().lower(), User.is_active == True)  # noqa: E712
        .first()
    )
    if not user or not user.password_hash:
        record_auth("login_failed_no_user")
        raise AuthError("Неверный логин или пароль")

    locked, minutes = _is_locked(user)
    if locked:
        raise AuthError(f"Вход заблокирован. Повторите через {minutes} мин.", 423)

    if not _verify_and_upgrade(db, user, password):
        _register_failure(db, user)
        record_auth("login_failed_password")
        write_audit(db, action="login_failed", user=user, detail="неверный пароль",
                    ip=ip, request_id=request_id, status="failure")
        db.commit()
        remaining = max(0, settings.LOGIN_MAX_FAILURES - (user.failed_login_count or 0))
        raise AuthError(
            f"Неверный логин или пароль. Осталось попыток: {remaining}"
            if remaining else "Учётная запись заблокирована"
        )

    _register_success(db, user)
    record_auth("login_success")
    write_audit(db, action="login", user=user, ip=ip,
                user_agent=user_agent, request_id=request_id)
    db.commit()
    return issue_tokens(db, user, ip=ip, user_agent=user_agent)


def _verify_and_upgrade(db: Session, obj, password: str,
                        field: str = "password_hash") -> bool:
    """
    Проверяет пароль и при необходимости обновляет формат хеша.
    Работает с User и Group; поле указывается явно, поскольку
    у группы паролей несколько.
    """
    stored = getattr(obj, field, None)
    if not stored:
        return False

    if is_legacy_sha256(stored):
        if verify_legacy_sha256(password, stored):
            setattr(obj, field, hash_password(password))
            if hasattr(obj, "password_set_at"):
                obj.password_set_at = utcnow()
            db.commit()
            log.info("Пароль переведён на Argon2id", object_id=obj.id,
                     object_type=type(obj).__name__)
            record_auth("password_upgraded")
            return True
        return False

    if verify_password(password, stored):
        if needs_rehash(stored):
            setattr(obj, field, hash_password(password))
            db.commit()
        return True
    return False


# ══════════════════════════════════════════════════════════════════
#  ОБНОВЛЕНИЕ И ОТЗЫВ
# ══════════════════════════════════════════════════════════════════

def refresh_tokens(
    db: Session, *, refresh_token: str, ip: str = "", user_agent: str = "",
) -> dict:
    """
    Обновляет пару токенов с ротацией.
    Повторное использование отозванного токена трактуется как компрометация:
    все сессии пользователя аннулируются.
    """
    from app.core.security import TokenError

    try:
        payload = decode_token(refresh_token, expected_type="refresh")
    except TokenError as exc:
        raise AuthError(str(exc)) from None

    session = (
        db.query(UserSession)
        .filter(UserSession.refresh_jti == payload["jti"])
        .first()
    )
    if not session:
        raise AuthError("Сессия не найдена. Войдите заново.")

    if session.revoked_at:
        # Токен уже был использован и отозван — вероятна кража
        revoke_all_sessions(db, user_id=session.user_id, reason="reuse_detected")
        log.warning("Повторное использование отозванного токена",
                    user_id=session.user_id, jti=payload["jti"])
        record_auth("refresh_reuse_detected")
        raise AuthError("Обнаружено повторное использование токена. Все сессии завершены.")

    if not session.is_valid:
        raise AuthError("Срок действия сессии истёк. Войдите заново.")

    if session.token_hash != hash_token(refresh_token):
        revoke_all_sessions(db, user_id=session.user_id, reason="hash_mismatch")
        raise AuthError("Токен не прошёл проверку. Все сессии завершены.")

    user = (
        db.query(User).options(joinedload(User.group))
        .filter(User.id == session.user_id, User.is_active == True)  # noqa: E712
        .first()
    )
    if not user:
        raise AuthError("Пользователь не найден или деактивирован")

    session.revoked_at = utcnow()
    session.revoked_reason = "rotated"
    db.commit()

    record_auth("refresh_success")
    return issue_tokens(db, user, ip=ip, user_agent=user_agent)


def revoke_session(db: Session, *, refresh_jti: str, reason: str = "logout") -> bool:
    session = db.query(UserSession).filter(UserSession.refresh_jti == refresh_jti).first()
    if not session or session.revoked_at:
        return False
    session.revoked_at = utcnow()
    session.revoked_reason = reason
    db.commit()
    record_auth("logout")
    return True


def revoke_all_sessions(db: Session, *, user_id: int, reason: str = "logout_all") -> int:
    count = (
        db.query(UserSession)
        .filter(UserSession.user_id == user_id, UserSession.revoked_at.is_(None))
        .update({"revoked_at": utcnow(), "revoked_reason": reason}, synchronize_session=False)
    )
    db.commit()
    return count


def list_sessions(db: Session, *, user_id: int) -> list[dict]:
    sessions = (
        db.query(UserSession)
        .filter(UserSession.user_id == user_id, UserSession.revoked_at.is_(None))
        .order_by(UserSession.last_used_at.desc())
        .limit(50)
        .all()
    )
    return [
        {
            "id": s.id,
            "user_agent": s.user_agent,
            "ip_address": s.ip_address,
            "created_at": s.created_at.isoformat() if s.created_at else None,
            "expires_at": s.expires_at.isoformat() if s.expires_at else None,
            "is_valid": s.is_valid,
        }
        for s in sessions
    ]


def cleanup_expired_sessions(db: Session) -> int:
    """Удаляет сессии, истёкшие более 7 дней назад. Вызывается по расписанию."""
    threshold = utcnow() - timedelta(days=7)
    count = (
        db.query(UserSession)
        .filter(UserSession.expires_at < threshold)
        .delete(synchronize_session=False)
    )
    db.commit()
    if count:
        log.info("Удалены истёкшие сессии", count=count)
    return count
