"""
app/models.py — модели данных.

Отличия от прежней версии:
  • Индексы на всех полях, по которым идёт фильтрация и сортировка.
    Без них запрос «ДЗ группы за месяц» на 100 000 записей делает
    полный перебор таблицы.
  • Уникальные ограничения на уровне БД, а не только в коде.
  • Таблица сессий: refresh-токены можно отозвать.
  • Пароль группы — колонка в БД, а не строка в текстовом файле.
  • CASCADE и SET NULL прописаны явно.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    false,
    true,
)
from sqlalchemy.orm import relationship

from app.core.compat import UTC
from app.core.database import Base


def utcnow() -> datetime:
    return datetime.now(UTC)


class TimestampMixin:
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False, index=True)
    updated_at = Column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)


# ══════════════════════════════════════════════════════════════════
#  СТРУКТУРА УНИВЕРСИТЕТА
# ══════════════════════════════════════════════════════════════════

class Branch(Base, TimestampMixin):
    """Головной вуз, филиал или колледж."""
    __tablename__ = "branches"

    id        = Column(Integer, primary_key=True)
    code      = Column(String(50), unique=True, nullable=False, index=True)
    name      = Column(String(250), nullable=False)
    city      = Column(String(100), index=True)
    url       = Column(String(250))
    kind      = Column(String(20), default="branch", nullable=False, index=True)  # main|branch|college
    is_active = Column(Boolean, default=True, nullable=False, index=True)

    faculties = relationship("Faculty", back_populates="branch")


class Faculty(Base, TimestampMixin):
    __tablename__ = "faculties"

    id         = Column(Integer, primary_key=True)
    code       = Column(String(50), unique=True, index=True)
    name       = Column(String(250), nullable=False, unique=True)
    short_name = Column(String(50), index=True)
    url        = Column(String(250))
    email      = Column(String(120))
    address    = Column(String(250))
    phone      = Column(String(80))
    branch_id  = Column(Integer, ForeignKey("branches.id", ondelete="SET NULL"), index=True)
    is_active  = Column(Boolean, default=True, nullable=False)

    branch      = relationship("Branch", back_populates="faculties")
    departments = relationship("Department", back_populates="faculty", cascade="all, delete-orphan")


class Department(Base, TimestampMixin):
    __tablename__ = "departments"
    __table_args__ = (
        UniqueConstraint("faculty_id", "name", name="uq_department_faculty_name"),
    )

    id         = Column(Integer, primary_key=True)
    name       = Column(String(250), nullable=False)
    short_name = Column(String(50))
    email      = Column(String(120))
    is_base    = Column(Boolean, default=False, nullable=False)
    is_active  = Column(Boolean, default=True, nullable=False)
    faculty_id = Column(Integer, ForeignKey("faculties.id", ondelete="CASCADE"), index=True)

    faculty = relationship("Faculty", back_populates="departments")
    groups  = relationship("Group", back_populates="department")


class Group(Base, TimestampMixin):
    __tablename__ = "groups"
    __table_args__ = (
        Index("ix_group_faculty_course", "faculty_id", "course"),
        Index("ix_group_level_form", "education_level", "education_form"),
    )

    id          = Column(Integer, primary_key=True)
    name        = Column(String(100), unique=True, nullable=False, index=True)
    description = Column(Text)

    # Пароли группы хранятся здесь, а не в текстовом файле:
    # файл невозможно ни включить в резервную копию транзакционно,
    # ни раздать репликам базы.
    #
    # Паролей два, и роль определяется тем, какой введён:
    # староста получает право добавлять задания, обучающийся — только просмотр.
    # Это надёжнее галочки «войти как староста»: её мог отметить кто угодно.
    student_password_hash = Column(String(255))
    editor_password_hash  = Column(String(255))
    password_hash         = Column(String(255))   # прежний формат, для переноса
    password_set_at       = Column(DateTime(timezone=True))
    # Когда открытый пароль в последний раз попал в таблицу выгрузки.
    # Если пусто или раньше password_set_at — пароль выпущен, но
    # никому не достался: в базе от него остался только хеш
    passwords_exported_at = Column(DateTime(timezone=True))

    # Сведения из системы расписания ruz.fa.ru
    ruz_synced_at   = Column(DateTime(timezone=True))
    ruz_description = Column(String(300))

    is_active           = Column(Boolean, default=True, nullable=False, index=True)
    subscription_active = Column(Boolean, default=True, nullable=False, index=True)

    department_id = Column(Integer, ForeignKey("departments.id", ondelete="SET NULL"), index=True)
    faculty_id    = Column(Integer, ForeignKey("faculties.id",   ondelete="SET NULL"), index=True)
    branch_id     = Column(Integer, ForeignKey("branches.id",    ondelete="SET NULL"), index=True)

    education_level = Column(String(20), default="bachelor",  nullable=False, index=True)
    education_form  = Column(String(20), default="full_time", nullable=False, index=True)
    admission_year  = Column(Integer, index=True)
    course          = Column(Integer, index=True)
    ruz_id          = Column(String(50), index=True)   # идентификатор в ruz.fa.ru

    department = relationship("Department", back_populates="groups")
    faculty    = relationship("Faculty")
    branch     = relationship("Branch")
    subjects   = relationship("Subject",       back_populates="group", cascade="all, delete-orphan")
    homeworks  = relationship("Homework",      back_populates="group", passive_deletes=True)
    materials  = relationship("StudyMaterial", back_populates="group", passive_deletes=True)


# ══════════════════════════════════════════════════════════════════
#  ПОЛЬЗОВАТЕЛИ И СЕССИИ
# ══════════════════════════════════════════════════════════════════

class User(Base, TimestampMixin):
    __tablename__ = "users"
    __table_args__ = (
        Index("ix_user_role_active", "role", "is_active"),
    )

    id            = Column(Integer, primary_key=True)
    # Внутренний логин (для веб-входа администраторов и преподавателей)
    login         = Column(String(120), unique=True, index=True)
    password_hash = Column(String(255))

    # Идентификаторы в мессенджерах
    telegram_id   = Column(BigInteger, unique=True, index=True)
    max_id        = Column(BigInteger, unique=True, index=True)

    display_name  = Column(String(200))
    username      = Column(String(120))

    role          = Column(Integer, default=10, nullable=False, index=True)  # см. security.Role

    group_id      = Column(Integer, ForeignKey("groups.id",      ondelete="SET NULL"), index=True)
    faculty_id    = Column(Integer, ForeignKey("faculties.id",   ondelete="SET NULL"), index=True)
    department_id = Column(Integer, ForeignKey("departments.id", ondelete="SET NULL"), index=True)

    ruz_teacher_id = Column(String(50), index=True)
    # Учётные записи преподавателей создаются автоматически из расписания.
    # Пароль показывается один раз при выгрузке и в базе не хранится.
    is_auto_created = Column(Boolean, default=False, nullable=False)
    ruz_synced_at   = Column(DateTime(timezone=True))
    position        = Column(String(200))   # должность из расписания

    is_active     = Column(Boolean, default=True,  nullable=False, index=True)
    is_anonymized = Column(Boolean, default=False, nullable=False)

    # Пароль выдан системой и ещё не менялся владельцем. Такой пароль
    # проходит через таблицу выгрузки и переписку с кафедрой, поэтому
    # его стоит считать известным посторонним и предлагать смену.
    password_is_temporary = Column(Boolean, default=False, nullable=False,
                                   server_default=false())
    password_changed_at   = Column(DateTime(timezone=True))

    # Утренняя рассылка расписания. server_default обязателен:
    # столбец добавляется в уже существующие базы, и без значения
    # по умолчанию строки, заведённые раньше, остались бы с NULL.
    morning_digest = Column(Boolean, default=True, nullable=False,
                            server_default=true())
    # Уведомления о новых вопросах под заданиями — для тех, кто их
    # разбирает: старосты, преподавателя, деканата. Отключаемо:
    # у старосты активной группы это десяток сообщений в день,
    # и без выключателя он молча отключит бота целиком
    comment_notify = Column(Boolean, default=True, nullable=False,
                            server_default=true())
    policy_accepted_at = Column(DateTime(timezone=True))

    failed_login_count = Column(Integer, default=0, nullable=False)
    locked_until       = Column(DateTime(timezone=True))
    last_login_at      = Column(DateTime(timezone=True))

    group      = relationship("Group")
    faculty    = relationship("Faculty")
    department = relationship("Department")
    sessions   = relationship("UserSession", back_populates="user", cascade="all, delete-orphan")


class TeacherGroup(Base):
    """
    Закрепление преподавателя за учебной группой.

    Права на задания и материалы проверяются по этой таблице, а не
    запросом в ruz.fa.ru: проверка прав выполняется на каждой операции
    и не должна зависеть от доступности чужого сервиса. Связи
    наполняются при синхронизации, когда расписание всё равно читается.

    `source` различает происхождение: «schedule» пересоздаётся при
    синхронизации, «manual» ставится вручную и синхронизацией
    не трогается — замены и совместные курсы в расписании не видны.
    """
    __tablename__ = "teacher_groups"
    __table_args__ = (
        UniqueConstraint("user_id", "group_id", name="uq_teacher_group"),
        Index("ix_teacher_group_user", "user_id", "group_id"),
    )

    id       = Column(Integer, primary_key=True)
    user_id  = Column(Integer, ForeignKey("users.id",  ondelete="CASCADE"),
                      nullable=False, index=True)
    group_id = Column(Integer, ForeignKey("groups.id", ondelete="CASCADE"),
                      nullable=False, index=True)
    source   = Column(String(20), default="schedule", nullable=False,
                      server_default="schedule")
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)

    user  = relationship("User")
    group = relationship("Group")


class UserSession(Base):
    """
    Активная сессия (refresh-токен).
    Наличие этой таблицы — принципиальное отличие от прежней схемы:
    сессию можно отозвать, посмотреть список устройств, ограничить срок.
    """
    __tablename__ = "user_sessions"
    __table_args__ = (
        Index("ix_session_user_active", "user_id", "revoked_at"),
    )

    id             = Column(Integer, primary_key=True)
    user_id        = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    refresh_jti    = Column(String(64), unique=True, nullable=False, index=True)
    token_hash     = Column(String(64), nullable=False)
    user_agent     = Column(String(300))
    ip_address     = Column(String(45))
    created_at     = Column(DateTime(timezone=True), default=utcnow, nullable=False)
    expires_at     = Column(DateTime(timezone=True), nullable=False, index=True)
    last_used_at   = Column(DateTime(timezone=True), default=utcnow)
    revoked_at     = Column(DateTime(timezone=True), index=True)
    revoked_reason = Column(String(100))

    user = relationship("User", back_populates="sessions")

    @property
    def is_valid(self) -> bool:
        if self.revoked_at:
            return False
        exp = self.expires_at
        if exp and exp.tzinfo is None:
            exp = exp.replace(tzinfo=UTC)
        return bool(exp and exp > utcnow())


# ══════════════════════════════════════════════════════════════════
#  УЧЕБНЫЙ КОНТЕНТ
# ══════════════════════════════════════════════════════════════════

class Subject(Base, TimestampMixin):
    __tablename__ = "subjects"
    __table_args__ = (
        UniqueConstraint("group_id", "name", name="uq_subject_group_name"),
    )

    id       = Column(Integer, primary_key=True)
    name     = Column(String(200), nullable=False, index=True)
    group_id = Column(Integer, ForeignKey("groups.id", ondelete="CASCADE"), index=True)

    group     = relationship("Group", back_populates="subjects")
    homeworks = relationship("Homework",      back_populates="subject")
    materials = relationship("StudyMaterial", back_populates="subject")


class Homework(Base, TimestampMixin):
    __tablename__ = "homeworks"
    __table_args__ = (
        # Главный рабочий индекс: «активные ДЗ группы по сроку»
        Index("ix_hw_group_due", "group_id", "due_date"),
        Index("ix_hw_author_created", "created_by", "created_at"),
    )

    id          = Column(Integer, primary_key=True)
    title       = Column(String(300), nullable=False)
    description = Column(Text)
    due_date    = Column(Date, nullable=False, index=True)

    group_id   = Column(Integer, ForeignKey("groups.id",   ondelete="CASCADE"), index=True)
    subject_id = Column(Integer, ForeignKey("subjects.id", ondelete="SET NULL"), index=True)
    created_by = Column(Integer, ForeignKey("users.id",    ondelete="SET NULL"), index=True)

    author_name   = Column(String(200))   # сохраняем на случай удаления автора
    is_deleted    = Column(Boolean, default=False, nullable=False, index=True)
    reminder_sent = Column(Boolean, default=False, nullable=False, index=True)

    group       = relationship("Group",   back_populates="homeworks")
    subject     = relationship("Subject", back_populates="homeworks")
    author      = relationship("User")
    attachments = relationship(
        "Attachment",
        primaryjoin="and_(Attachment.parent_type=='homework', "
                    "foreign(Attachment.parent_id)==Homework.id)",
        cascade="all, delete-orphan",
        overlaps="attachments",
    )
    completions = relationship("HomeworkCompletion", back_populates="homework",
                               cascade="all, delete-orphan")
    comments    = relationship("HomeworkComment", back_populates="homework",
                               cascade="all, delete-orphan")


class StudyMaterial(Base, TimestampMixin):
    __tablename__ = "study_materials"
    __table_args__ = (
        Index("ix_mat_group_created", "group_id", "created_at"),
    )

    id            = Column(Integer, primary_key=True)
    title         = Column(String(300), nullable=False)
    description   = Column(Text)
    material_type = Column(String(50), default="Другое", index=True)

    group_id   = Column(Integer, ForeignKey("groups.id",   ondelete="CASCADE"), index=True)
    subject_id = Column(Integer, ForeignKey("subjects.id", ondelete="SET NULL"), index=True)
    created_by = Column(Integer, ForeignKey("users.id",    ondelete="SET NULL"), index=True)

    author_name = Column(String(200))
    is_deleted  = Column(Boolean, default=False, nullable=False, index=True)

    group       = relationship("Group",   back_populates="materials")
    subject     = relationship("Subject", back_populates="materials")
    attachments = relationship(
        "Attachment",
        primaryjoin="and_(Attachment.parent_type=='material', "
                    "foreign(Attachment.parent_id)==StudyMaterial.id)",
        cascade="all, delete-orphan",
        overlaps="attachments",
    )


class Attachment(Base):
    """
    Единая таблица вложений вместо двух почти одинаковых.
    Хранится sha256 файла — позволяет находить дубликаты и
    проверять целостность при восстановлении из резервной копии.
    """
    __tablename__ = "attachments"
    __table_args__ = (
        Index("ix_attach_parent", "parent_type", "parent_id"),
    )

    id            = Column(Integer, primary_key=True)
    parent_type   = Column(String(20), nullable=False, index=True)  # homework | material
    parent_id     = Column(Integer, nullable=False, index=True)
    file_path     = Column(String(500), nullable=False)
    original_name = Column(String(300))
    content_type  = Column(String(120))
    size_bytes    = Column(Integer)
    sha256        = Column(String(64), index=True)
    uploaded_by   = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"))
    created_at    = Column(DateTime(timezone=True), default=utcnow, nullable=False)


class HomeworkCompletion(Base):
    __tablename__ = "homework_completions"
    __table_args__ = (
        UniqueConstraint("homework_id", "user_id", name="uq_completion_hw_user"),
    )

    id           = Column(Integer, primary_key=True)
    homework_id  = Column(Integer, ForeignKey("homeworks.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id      = Column(Integer, ForeignKey("users.id",     ondelete="CASCADE"), nullable=False, index=True)
    completed_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)
    note         = Column(Text)

    homework = relationship("Homework", back_populates="completions")
    user     = relationship("User")


class HomeworkComment(Base, TimestampMixin):
    """
    Вопрос к заданию и ответ на него.

    Комментарии проходят проверку. Причина не в цензуре: обсуждение
    видит вся группа, а пишут в него не только по делу — и разбирать
    потом чужую перебранку под заданием приходится тому же старосте.
    Проверка сдвигает эту работу на минуту вперёд и делает её
    осознанной.

    Проверяет тот, кто отвечает за задание: староста своей группы,
    преподаватель, деканат. Их собственные комментарии проверки
    не требуют — они и есть проверяющие.
    """
    __tablename__ = "homework_comments"
    __table_args__ = (
        Index("ix_comment_status", "status", "created_at"),
    )

    # published — видно всем, кто видит задание
    # pending    — видно только автору и проверяющим
    # rejected   — видно только автору, с причиной
    STATUS_PUBLISHED = "published"
    STATUS_PENDING = "pending"
    STATUS_REJECTED = "rejected"

    id          = Column(Integer, primary_key=True)
    homework_id = Column(Integer, ForeignKey("homeworks.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id     = Column(Integer, ForeignKey("users.id",     ondelete="SET NULL"), index=True)
    author_name = Column(String(200))
    text        = Column(Text, nullable=False)
    is_deleted  = Column(Boolean, default=False, nullable=False, index=True)

    status       = Column(String(12), default=STATUS_PENDING, nullable=False,
                          server_default=STATUS_PENDING, index=True)
    # Кто и когда решил. Храним, чтобы на вопрос «кто это пропустил»
    # был ответ: без него проверка превращается в анонимную
    moderated_by = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"))
    moderated_at = Column(DateTime(timezone=True))
    reject_reason = Column(String(300))

    homework  = relationship("Homework", back_populates="comments")
    user      = relationship("User", foreign_keys=[user_id])
    moderator = relationship("User", foreign_keys=[moderated_by])


# ══════════════════════════════════════════════════════════════════
#  ДОСТУП, АУДИТ, УВЕДОМЛЕНИЯ
# ══════════════════════════════════════════════════════════════════

class GroupInvite(Base):
    __tablename__ = "group_invites"

    id         = Column(Integer, primary_key=True)
    code       = Column(String(64), unique=True, nullable=False, index=True)
    group_id   = Column(Integer, ForeignKey("groups.id", ondelete="CASCADE"), nullable=False, index=True)
    created_by = Column(Integer, ForeignKey("users.id",  ondelete="SET NULL"))
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)
    expires_at = Column(DateTime(timezone=True), index=True)
    max_uses   = Column(Integer)
    used_count = Column(Integer, default=0, nullable=False)
    is_active  = Column(Boolean, default=True, nullable=False, index=True)

    group = relationship("Group")

    @property
    def is_valid(self) -> bool:
        if not self.is_active:
            return False
        if self.max_uses and self.used_count >= self.max_uses:
            return False
        if self.expires_at:
            exp = self.expires_at
            if exp.tzinfo is None:
                exp = exp.replace(tzinfo=UTC)
            if exp < utcnow():
                return False
        return True


class AuditLog(Base):
    """
    Журнал значимых действий.
    Требование 152-ФЗ: оператор обязан фиксировать факты доступа
    к персональным данным и действия с ними.
    """
    __tablename__ = "audit_log"
    __table_args__ = (
        Index("ix_audit_action_created", "action", "created_at"),
        Index("ix_audit_user_created", "user_id", "created_at"),
    )

    id          = Column(Integer, primary_key=True)
    user_id     = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), index=True)
    actor_name  = Column(String(200))
    action      = Column(String(100), nullable=False, index=True)
    target_type = Column(String(50),  index=True)
    target_id   = Column(Integer)
    target_name = Column(String(300))
    detail      = Column(Text)
    ip_address  = Column(String(45))
    user_agent  = Column(String(300))
    request_id  = Column(String(64), index=True)
    status      = Column(String(20), default="success", index=True)
    created_at  = Column(DateTime(timezone=True), default=utcnow, nullable=False, index=True)

    user = relationship("User")


class Notification(Base):
    """
    Уведомление в личном кабинете.

    Рассылка в мессенджер решает не всё: её отключают, сообщение
    тонет в общем потоке, а преподаватель, который заходит в систему
    раз в неделю, узнаёт о вопросе к своему заданию только там.
    Поэтому уведомление живёт ещё и внутри — в списке со счётчиком,
    который видно с любого экрана.

    Хранится ссылка на предмет разговора (задание, комментарий),
    а не готовый текст со всеми подробностями: текст можно
    переписать, а связь останется.
    """
    __tablename__ = "notifications"
    __table_args__ = (
        Index("ix_notification_user_unread", "user_id", "is_read", "created_at"),
    )

    # Виды. Разделены не ради порядка: у каждого своя иконка и своё
    # место, куда ведёт нажатие
    KIND_COMMENT = "comment"            # вопрос к заданию опубликован
    KIND_COMMENT_PENDING = "moderation"  # вопрос ждёт проверки
    KIND_HOMEWORK = "homework"          # новое задание группе
    KIND_SCHEDULE = "schedule"          # изменение в расписании

    id      = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"),
                     nullable=False, index=True)

    kind    = Column(String(20), nullable=False, index=True)
    title   = Column(String(200), nullable=False)
    body    = Column(Text)

    # Куда ведёт нажатие: задание, к которому относится уведомление
    homework_id = Column(Integer, ForeignKey("homeworks.id", ondelete="CASCADE"),
                         index=True)
    comment_id  = Column(Integer, ForeignKey("homework_comments.id",
                                             ondelete="CASCADE"))

    is_read    = Column(Boolean, default=False, nullable=False,
                        server_default=false(), index=True)
    read_at    = Column(DateTime(timezone=True))
    created_at = Column(DateTime(timezone=True), default=utcnow,
                        nullable=False, index=True)

    user     = relationship("User")
    homework = relationship("Homework")


class ScheduleWatch(Base):
    """
    Расписание, за которым следит пользователь: своя группа, чужая
    группа, преподаватель.

    Прежде расписание было одно и определялось полем `users.group_id`.
    Так его видит деканат, но не тот, кто им пользуется: студент ходит
    на военную подготовку с другим потоком, староста сверяет свою
    группу с соседней, преподаватель смотрит и себя, и группы, которым
    читает. Одно поле в карточке пользователя такого не выражает.

    Цель хранится идентификатором ruz.fa.ru, а не ссылкой на нашу
    таблицу групп: следить можно и за тем, чего у нас нет — чужим
    факультетом, филиалом, преподавателем. Название дублируется
    строкой, чтобы список открывался мгновенно и без похода в чужую
    систему, которая к тому же может лежать.
    """
    __tablename__ = "schedule_watches"
    __table_args__ = (
        UniqueConstraint("user_id", "kind", "ruz_id", name="uq_watch_target"),
        Index("ix_watch_user_position", "user_id", "position"),
    )

    # Больше десятка целей — это уже не «мои расписания», а справочник:
    # чипсы перестают помещаться, а каждая цель стоит запроса в ruz
    MAX_PER_USER = 8

    id       = Column(Integer, primary_key=True)
    user_id  = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"),
                      nullable=False, index=True)

    kind     = Column(String(10), nullable=False)          # group | teacher
    ruz_id   = Column(String(50), nullable=False)          # идентификатор в ruz.fa.ru
    title    = Column(String(200), nullable=False)         # «БАиА25-1», «Иванов И.И.»
    subtitle = Column(String(300))                         # факультет или должность

    # Порядок чипсов на экране: пользователь их перетаскивает,
    # и порядок должен пережить перезагрузку
    position = Column(Integer, default=0, nullable=False)
    # Цель, открываемая при запуске. Ровно одна на пользователя —
    # следит за этим сервисный слой, а не ограничение БД: при
    # переключении пришлось бы снимать признак и ставить его двумя
    # запросами внутри одной транзакции
    is_primary = Column(Boolean, default=False, nullable=False,
                        server_default=false())
    # Утренняя рассылка и уведомления об изменениях — по каждой цели
    # отдельно: чужую группу смотрят, но будить из-за неё не просят
    notify   = Column(Boolean, default=True, nullable=False,
                      server_default=true())

    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)

    user = relationship("User")


class ScheduleSnapshot(Base):
    """
    Слепок недели расписания — чтобы заметить изменение.

    Университетская система не сообщает, что пара переехала: она
    просто отдаёт другой ответ. Сравнивать не с чем, если предыдущий
    ответ нигде не сохранён, поэтому здесь лежит отпечаток недели и
    её содержимое на момент последней проверки.

    Хранится по цели, а не по пользователю: за одной группой следят
    сотни человек, а неделя у них общая.
    """
    __tablename__ = "schedule_snapshots"
    __table_args__ = (
        UniqueConstraint("kind", "ruz_id", "week_start", name="uq_snapshot_week"),
        Index("ix_snapshot_checked", "checked_at"),
    )

    id         = Column(Integer, primary_key=True)
    kind       = Column(String(10), nullable=False)
    ruz_id     = Column(String(50), nullable=False)
    week_start = Column(Date, nullable=False)

    # sha256 приведённого к тексту расписания: сравнение одной строкой
    fingerprint = Column(String(64), nullable=False)
    payload     = Column(Text, nullable=False)   # json занятий на момент слепка

    checked_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)


class PushSubscription(Base):
    __tablename__ = "push_subscriptions"

    id         = Column(Integer, primary_key=True)
    user_id    = Column(Integer, ForeignKey("users.id",  ondelete="CASCADE"), index=True)
    group_id   = Column(Integer, ForeignKey("groups.id", ondelete="CASCADE"), index=True)
    endpoint   = Column(Text, nullable=False)
    endpoint_hash = Column(String(64), unique=True, nullable=False, index=True)
    p256dh     = Column(Text, nullable=False)
    auth       = Column(Text, nullable=False)
    user_agent = Column(String(300))
    is_active  = Column(Boolean, default=True, nullable=False, index=True)
    fail_count = Column(Integer, default=0, nullable=False)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)

    user  = relationship("User")
    group = relationship("Group")


class OutboxMessage(Base):
    """
    Очередь исходящих сообщений (рассылки, уведомления).
    Паттерн Transactional Outbox: сообщение сохраняется в той же
    транзакции, что и изменение данных, а отправляется отдельным
    процессом. Гарантирует, что уведомление не потеряется при
    падении сервиса и не отправится дважды.
    """
    __tablename__ = "outbox_messages"
    __table_args__ = (
        Index("ix_outbox_status_created", "status", "created_at"),
    )

    id            = Column(Integer, primary_key=True)
    channel       = Column(String(20), nullable=False, index=True)  # telegram | max | push
    recipient_id  = Column(BigInteger, index=True)
    group_id      = Column(Integer, ForeignKey("groups.id", ondelete="CASCADE"), index=True)
    payload       = Column(Text, nullable=False)
    status        = Column(String(20), default="pending", nullable=False, index=True)
    attempts      = Column(Integer, default=0, nullable=False)
    last_error    = Column(Text)
    created_at    = Column(DateTime(timezone=True), default=utcnow, nullable=False, index=True)
    processed_at  = Column(DateTime(timezone=True))
