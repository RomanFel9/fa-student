"""
app/core/deps.py — зависимости FastAPI: текущий пользователь, проверка прав.

Схема доступа:
    Authorization: Bearer <access_token>

Прежняя схема (`X-Admin-Token: sha256(пароль)`) поддерживается только
для обратной совместимости и помечена как устаревшая: перехваченный
заголовок давал бессрочный доступ без возможности отзыва.
"""

from __future__ import annotations

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session, joinedload

from app.core.compat import UTC
from app.core.database import get_db
from app.core.logging_config import get_logger, user_id_ctx
from app.core.security import Role, TokenError, decode_token
from app.models import Group, User, utcnow

log = get_logger("auth")

bearer_scheme = HTTPBearer(auto_error=False, description="JWT access-токен")


class AuthContext:
    """Сведения о том, кто выполняет запрос."""

    __slots__ = ("user", "role", "group_id", "faculty_id", "department_id",
                 "jti", "_teacher_group_ids", "_db")

    def __init__(self, user: User, jti: str = "", db: Session | None = None):
        self.user          = user
        self.role          = Role(user.role)
        self.group_id      = user.group_id
        self.faculty_id    = user.faculty_id
        self.department_id = user.department_id
        self.jti           = jti
        self._db           = db
        self._teacher_group_ids: set[int] | None = None

    @property
    def teacher_group_ids(self) -> set[int]:
        """
        Группы, закреплённые за преподавателем.

        Читаются лениво и один раз за запрос: у остальных ролей они
        не нужны, а лишний запрос к базе на каждой проверке прав —
        расточительство.
        """
        if self._teacher_group_ids is None:
            if self._db is None or self.role != Role.TEACHER:
                self._teacher_group_ids = set()
            else:
                from app.services.teacher_links import group_ids_for
                self._teacher_group_ids = group_ids_for(self._db, self.user.id)
        return self._teacher_group_ids

    # ── Проверки прав ────────────────────────────────────────────

    def has(self, minimum: Role) -> bool:
        return self.role >= minimum

    def can_manage_group(self, group: Group) -> bool:
        """
        Может ли пользователь редактировать материалы группы.
        Иерархия: суперадмин → деканат → кафедра → староста своей группы.
        """
        if self.role >= Role.SUPERADMIN:
            return True
        if self.role >= Role.FACULTY_ADMIN and self.faculty_id:
            return group.faculty_id == self.faculty_id
        if self.role >= Role.DEPT_ADMIN and self.department_id:
            return group.department_id == self.department_id
        if self.role == Role.TEACHER:
            # Раньше здесь стояло безусловное True с пометкой «уточняется
            # в сервисном слое» — но там была та же заглушка, и уточнение
            # не происходило нигде. Любой преподаватель мог править
            # задания в любой группе университета, а после автозаведения
            # учётных записей из расписания таких аккаунтов сотни.
            return group.id in self.teacher_group_ids
        if self.role == Role.EDITOR:
            return group.id == self.group_id
        return False

    def can_view_group(self, group: Group) -> bool:
        if self.role >= Role.DEPT_ADMIN:
            return self.can_manage_group(group)
        if self.role == Role.TEACHER:
            return group.id in self.teacher_group_ids
        return group.id == self.group_id

    def __repr__(self) -> str:
        return f"<AuthContext user={self.user.id} role={self.role.slug}>"


def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


async def get_current_user_optional(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> AuthContext | None:
    """Возвращает контекст или None. Для эндпоинтов с необязательной авторизацией."""
    token = credentials.credentials if credentials else None
    if not token:
        auth = request.headers.get("Authorization", "")
        if auth.lower().startswith("bearer "):
            token = auth[7:].strip()
    if not token:
        return None

    try:
        payload = decode_token(token, expected_type="access")
    except TokenError:
        return None

    user = (
        db.query(User)
        .options(joinedload(User.group), joinedload(User.faculty), joinedload(User.department))
        .filter(User.id == int(payload["sub"]))
        .first()
    )
    if not user or not user.is_active or user.is_anonymized:
        return None

    user_id_ctx.set(str(user.id))
    # Номер кладётся ещё и в состояние запроса. Контекстная переменная
    # для этого не годится: промежуточный слой запускает обработчик
    # отдельной задачей, и заданное внутри значение до него уже
    # не доходит — заголовок ответа оставался бы пустым
    request.state.user_id = user.id
    request.state.telegram_id = user.telegram_id

    # Сессия передаётся в контекст: по ней проверка прав преподавателя
    # достаёт закреплённые за ним группы
    return AuthContext(user, jti=payload.get("jti", ""), db=db)


async def get_current_user(
    ctx: AuthContext | None = Depends(get_current_user_optional),
) -> AuthContext:
    """Обязательная авторизация."""
    if ctx is None:
        raise _unauthorized("Требуется авторизация. Передайте заголовок Authorization: Bearer <token>")
    if ctx.user.locked_until:
        locked = ctx.user.locked_until
        if locked.tzinfo is None:
            locked = locked.replace(tzinfo=UTC)
        if locked > utcnow():
            raise HTTPException(status.HTTP_423_LOCKED, "Учётная запись временно заблокирована")
    return ctx


def require_role(minimum: Role):
    """
    Фабрика зависимостей для контроля доступа.

        @router.post("/groups", dependencies=[Depends(require_role(Role.FACULTY_ADMIN))])
    """
    async def _check(ctx: AuthContext = Depends(get_current_user)) -> AuthContext:
        if not ctx.has(minimum):
            log.warning(
                "Отказано в доступе",
                required=minimum.slug, actual=ctx.role.slug, user=ctx.user.id,
            )
            raise HTTPException(
                status.HTTP_403_FORBIDDEN,
                f"Недостаточно прав. Требуется уровень «{minimum.title}», "
                f"у вас «{ctx.role.title}»",
            )
        return ctx

    return _check


# Готовые зависимости для частых случаев
require_student       = require_role(Role.STUDENT)
require_editor        = require_role(Role.EDITOR)
require_teacher       = require_role(Role.TEACHER)
require_dept_admin    = require_role(Role.DEPT_ADMIN)
require_faculty_admin = require_role(Role.FACULTY_ADMIN)
require_superadmin    = require_role(Role.SUPERADMIN)


def get_client_ip(request: Request) -> str:
    """
    IP клиента с учётом обратного прокси.

    Берём ПОСЛЕДНИЙ адрес из X-Forwarded-For, а не первый. Nginx
    в этом проекте использует `$proxy_add_x_forwarded_for`
    (`docker/proxy_params_fa`) — он дописывает настоящий адрес клиента
    в конец уже пришедшего заголовка, а не заменяет его целиком.
    Первое значение в списке приходит от самого клиента и ничем
    не проверяется.

    Раньше брался первый адрес — и это открывало обход ограничения
    частоты входа (подбор пароля старосты) и подделку IP в журнале
    аудита одним произвольным заголовком в запросе: `RateLimitMiddleware`
    и `write_audit()` доверяли значению, которое клиент выставляет сам.
    """
    forwarded = request.headers.get("X-Forwarded-For", "")
    if forwarded:
        return forwarded.split(",")[-1].strip()[:45]
    real_ip = request.headers.get("X-Real-IP", "")
    if real_ip:
        return real_ip.strip()[:45]
    return request.client.host if request.client else "unknown"
