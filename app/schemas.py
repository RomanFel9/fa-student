"""
app/schemas.py — схемы запросов и ответов.

Валидация на входе защищает от некорректных данных и инъекций,
а явные схемы ответов гарантируют, что во внешний мир не утекут
служебные поля вроде password_hash.
"""

from __future__ import annotations

from datetime import date, datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator


class ORMModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)


# ══════════════════════════════════════════════════════════════════
#  СТРУКТУРА
# ══════════════════════════════════════════════════════════════════

class BranchOut(ORMModel):
    id: int
    code: str
    name: str
    city: str | None = None
    kind: str


class DepartmentOut(ORMModel):
    id: int
    name: str
    short_name: str | None = None
    email: str | None = None
    is_base: bool = False
    faculty_id: int | None = None


class FacultyOut(ORMModel):
    id: int
    code: str | None = None
    name: str
    short_name: str | None = None
    email: str | None = None
    address: str | None = None


class GroupOut(ORMModel):
    id: int
    name: str
    subscription_active: bool = True
    faculty_id: int | None = None
    department_id: int | None = None
    education_level: str = "bachelor"
    education_form: str = "full_time"
    admission_year: int | None = None
    course: int | None = None


class GroupDetailOut(GroupOut):
    faculty_name: str | None = None
    faculty_short: str | None = None
    department_name: str | None = None
    branch_name: str | None = None
    level_name: str | None = None
    form_name: str | None = None
    homeworks_count: int = 0
    materials_count: int = 0
    has_password: bool = False


class GroupCreate(BaseModel):
    name: str = Field(..., min_length=2, max_length=100)
    description: str | None = Field(None, max_length=2000)
    department_id: int | None = None
    faculty_id: int | None = None
    password: str | None = Field(None, min_length=8, max_length=100)

    @field_validator("name")
    @classmethod
    def _clean(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("Название группы не может быть пустым")
        return v


class GroupUpdate(BaseModel):
    description: str | None = Field(None, max_length=2000)
    department_id: int | None = None
    faculty_id: int | None = None
    subscription_active: bool | None = None
    ruz_id: str | None = Field(None, max_length=50)


class SetGroupPassword(BaseModel):
    """
    Пароли группы. Пустое значение означает, что пароль будет сгенерирован.

    Их два: по введённому паролю определяется роль — обучающийся или
    староста. Это надёжнее отметки в форме, которую мог поставить любой.
    """
    # Оставлено, чтобы прежние версии приложения не падали на
    # неизвестном поле. Значение игнорируется: пароль обучающегося
    # отменён, у группы остался один пароль — старосты
    student_password: str | None = Field(None, min_length=8, max_length=100,
                                         description="Пароль для обучающихся")
    editor_password: str | None = Field(None, min_length=8, max_length=100,
                                        description="Пароль для старосты")


# ══════════════════════════════════════════════════════════════════
#  УЧЕБНЫЙ КОНТЕНТ
# ══════════════════════════════════════════════════════════════════

class AttachmentOut(ORMModel):
    id: int
    original_name: str | None = None
    size_bytes: int | None = None
    content_type: str | None = None
    url: str | None = None


class HomeworkOut(ORMModel):
    id: int
    title: str
    description: str | None = None
    due_date: date
    group_id: int | None = None
    group_name: str | None = None
    subject_id: int | None = None
    subject_name: str | None = None
    author_name: str | None = None
    created_at: datetime | None = None
    attachments: list[AttachmentOut] = []
    completions_count: int = 0
    comments_count: int = 0
    is_completed_by_me: bool = False
    days_left: int | None = None


class HomeworkCreate(BaseModel):
    group_name: str = Field(..., min_length=1, max_length=100)
    subject_name: str = Field(..., min_length=1, max_length=200)
    title: str = Field(..., min_length=1, max_length=300)
    description: str = Field("", max_length=10_000)
    due_date: date

    @field_validator("group_name", "subject_name", "title")
    @classmethod
    def _clean(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("Поле не может быть пустым")
        return v

    @field_validator("due_date")
    @classmethod
    def _reasonable_date(cls, v: date) -> date:
        from datetime import timedelta
        today = date.today()
        if v < today - timedelta(days=365):
            raise ValueError("Дата сдачи слишком далеко в прошлом")
        if v > today + timedelta(days=730):
            raise ValueError("Дата сдачи слишком далеко в будущем")
        return v


class HomeworkUpdate(BaseModel):
    title: str | None = Field(None, min_length=1, max_length=300)
    description: str | None = Field(None, max_length=10_000)
    due_date: date | None = None
    subject_name: str | None = Field(None, max_length=200)


class MaterialOut(ORMModel):
    id: int
    title: str
    description: str | None = None
    material_type: str | None = None
    group_id: int | None = None
    group_name: str | None = None
    subject_name: str | None = None
    author_name: str | None = None
    created_at: datetime | None = None
    attachments: list[AttachmentOut] = []


class MaterialCreate(BaseModel):
    group_name: str = Field(..., min_length=1, max_length=100)
    title: str = Field(..., min_length=1, max_length=300)
    description: str = Field("", max_length=10_000)
    material_type: str = Field("Другое", max_length=50)
    subject_name: str = Field("", max_length=200)


class CommentCreate(BaseModel):
    text: str = Field(..., min_length=1, max_length=2000)

    @field_validator("text")
    @classmethod
    def _clean(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("Комментарий не может быть пустым")
        return v


class CommentOut(ORMModel):
    id: int
    text: str
    author_name: str | None = None
    user_id: int | None = None
    created_at: datetime | None = None
    is_mine: bool = False
    # «published» — видно группе, «pending» — ждёт проверки,
    # «rejected» — не опубликован. Автор видит своё состояние всегда:
    # комментарий, пропавший без объяснения, пишут второй раз
    status: str = "published"
    reject_reason: str | None = None
    can_moderate: bool = False


class CommentDecision(BaseModel):
    approve: bool
    reason: str = Field("", max_length=300)


class PendingCommentOut(CommentOut):
    """Комментарий в очереди проверки — с указанием, к чему он."""
    homework_id: int
    homework_title: str | None = None
    group_name: str | None = None


class CompletionOut(BaseModel):
    user_id: int
    user_name: str
    completed_at: datetime
    note: str | None = None


# ══════════════════════════════════════════════════════════════════
#  АДМИНИСТРИРОВАНИЕ
# ══════════════════════════════════════════════════════════════════

class UserOut(ORMModel):
    id: int
    login: str | None = None
    display_name: str | None = None
    role: int
    role_slug: str | None = None
    role_title: str | None = None
    group_id: int | None = None
    group_name: str | None = None
    faculty_id: int | None = None
    department_id: int | None = None
    is_active: bool = True
    last_login_at: datetime | None = None


class SetUserRole(BaseModel):
    role: str = Field(..., pattern="^(student|editor|teacher|dept_admin|faculty_admin|superadmin)$")
    faculty_id: int | None = None
    department_id: int | None = None
    group_id: int | None = None


class InviteOut(BaseModel):
    code: str
    url: str
    group_name: str
    expires_at: datetime | None = None
    max_uses: int | None = None
    used_count: int = 0


class InviteCreate(BaseModel):
    expires_in_days: int | None = Field(None, ge=1, le=365)
    max_uses: int | None = Field(None, ge=1, le=1000)


class AuditOut(BaseModel):
    id: int
    actor_name: str | None = None
    action: str
    target_type: str | None = None
    target_name: str | None = None
    detail: str | None = None
    ip_address: str | None = None
    status: str = "success"
    created_at: datetime


class BroadcastCreate(BaseModel):
    text: str = Field(..., min_length=1, max_length=4000)
    group_id: int | None = None
    channel: str = Field("telegram", pattern="^(telegram|max|push|all)$")


class Paginated(BaseModel):
    items: list
    total: int
    limit: int
    offset: int
