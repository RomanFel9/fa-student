"""
app/bots/service.py — общая логика для Telegram- и MAX-бота.

Оба бота решают одинаковые задачи и отличаются только транспортом,
поэтому вся работа с данными вынесена сюда. Это исключает
расхождение поведения между мессенджерами и упрощает тестирование:
логику можно проверить, не поднимая ни одного бота.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Literal

from sqlalchemy.orm import Session, joinedload

from app.core.config import settings
from app.core.logging_config import get_logger
from app.core.security import Role, hash_password
from app.models import (
    Attachment,
    Group,
    Homework,
    HomeworkCompletion,
    StudyMaterial,
    Subject,
    User,
    utcnow,
)
from app.services.auth_service import write_audit

log = get_logger("bot_service")

Channel = Literal["telegram", "max"]


# ══════════════════════════════════════════════════════════════════
#  РЕЗУЛЬТАТЫ ОПЕРАЦИЙ
# ══════════════════════════════════════════════════════════════════

@dataclass
class Result:
    """
    Единый результат операции.
    Боты не разбирают исключения, а показывают message пользователю.
    """
    ok: bool
    message: str
    data: dict = field(default_factory=dict)

    @classmethod
    def success(cls, message: str, **data) -> Result:
        return cls(True, message, data)

    @classmethod
    def failure(cls, message: str, **data) -> Result:
        return cls(False, message, data)


# ══════════════════════════════════════════════════════════════════
#  ПОЛЬЗОВАТЕЛИ
# ══════════════════════════════════════════════════════════════════

def _id_column(channel: Channel):
    return User.telegram_id if channel == "telegram" else User.max_id


def get_user(db: Session, *, channel: Channel, external_id: int) -> User | None:
    """Находит пользователя по идентификатору в мессенджере."""
    return (
        db.query(User)
        .options(joinedload(User.group), joinedload(User.faculty))
        .filter(_id_column(channel) == external_id,
                User.is_anonymized == False)  # noqa: E712
        .first()
    )


def register_open(db: Session, *, channel: Channel, external_id: int,
                  display_name: str = "") -> User:
    """
    Заводит учётную запись обучающегося без пароля.

    Пароль группы раздавался старостой в общий чат и оттуда уходил
    куда угодно, так что защищал он немногое, а стоил каждому
    новому человеку отдельного разговора. Личность в мессенджере
    подтверждает сам мессенджер, а группу человек выбирает сам —
    тем, что открывает её расписание.

    Права он этим не получает: заводить задания по-прежнему может
    только тот, кто ввёл пароль старосты.
    """
    user = get_user(db, channel=channel, external_id=external_id)
    if user is None:
        user = _upsert_user(db, channel=channel, external_id=external_id,
                            display_name=display_name, role=Role.STUDENT)
        write_audit(db, action="bot_signup", user=user,
                    detail=f"{channel}: вход без пароля")
        db.commit()
    return user


def set_group_by_ruz(db: Session, *, user: User, ruz_id: str,
                     title: str = "", subtitle: str = "") -> Result:
    """
    Делает выбранную группу учебной группой пользователя.

    Одновременно она добавляется в список расписаний: бот и
    мини-приложение должны показывать одно и то же, а два
    независимых представления о «моей группе» разъехались бы
    на первой же правке.
    """
    from app.services import watch_service as WS

    group = (
        db.query(Group)
        .filter(Group.ruz_id == str(ruz_id), Group.is_active == True)  # noqa: E712
        .first()
    )

    watch = WS.add_watch(db, user, kind="group", ruz_id=str(ruz_id),
                         title=title or (group.name if group else "Группа"),
                         subtitle=subtitle or (group.ruz_description if group else ""))
    WS.set_primary(db, user.id, watch.id)

    if group is None:
        # Расписание такой группы показать можно, а задания — нет:
        # в нашей базе её нет, и заводить её по одному упоминанию
        # в чужой системе нельзя
        return Result.success(
            f"Расписание «{title or ruz_id}» добавлено. "
            f"Заданий у этой группы в системе пока нет.",
            watch_id=watch.id,
        )

    if Role(user.role) <= Role.STUDENT:
        user.group_id = group.id
        user.faculty_id = group.faculty_id
        user.department_id = group.department_id
        db.commit()

    return Result.success(f"Ваша группа: {group.name}",
                          group_name=group.name, watch_id=watch.id)


def pending_comments(db: Session, *, user: User, limit: int = 30) -> list[dict]:
    """
    Вопросы, ждущие проверки, — для того, кто их разбирает.

    Права те же, что и на редактирование заданий: отдельного списка
    «кому можно проверять» не заводим, иначе появилось бы второе
    представление о том, кто отвечает за группу.
    """
    from app.core.deps import AuthContext
    from app.services import comment_service as CS

    ctx = AuthContext(user, db=db)
    rows = CS.pending_for_user(db, ctx=ctx, limit=limit)
    return [
        {
            "id": row.id,
            "text": row.text,
            "author_name": row.author_name,
            "homework_id": row.homework_id,
            "homework_title": row.homework.title if row.homework else "Задание",
            "group_name": (row.homework.group.name
                           if row.homework and row.homework.group else ""),
        }
        for row in rows
    ]


def decide_comment(db: Session, *, user: User, comment_id: int,
                   approve: bool, reason: str = "") -> Result:
    from app.core.deps import AuthContext
    from app.models import HomeworkComment
    from app.services import comment_service as CS

    comment = (
        db.query(HomeworkComment)
        .filter(HomeworkComment.id == comment_id,
                HomeworkComment.is_deleted == False)  # noqa: E712
        .first()
    )
    if comment is None:
        return Result.failure("Вопрос не найден")

    try:
        CS.decide(db, ctx=AuthContext(user, db=db), comment=comment,
                  approve=approve, reason=reason)
    except CS.CommentError as exc:
        return Result.failure(exc.message)

    return Result.success("Опубликовано" if approve else "Отклонено")


def set_comment_notify(db: Session, *, user: User, enabled: bool) -> Result:
    from app.services import comment_service as CS

    CS.set_notify(db, user=user, enabled=enabled)
    return Result.success(
        "Уведомления о новых вопросах включены" if enabled
        else "Уведомления о новых вопросах отключены. "
             "Очередь остаётся доступной по /questions"
    )


def list_watches(db: Session, *, user: User) -> list[dict]:
    """Расписания, за которыми следит пользователь."""
    from app.services import watch_service as WS

    return [WS.as_dict(x) for x in WS.list_watches(db, user.id)]


def drop_watch(db: Session, *, user: User, watch_id: int) -> Result:
    from app.services import watch_service as WS

    try:
        WS.remove_watch(db, user.id, watch_id)
    except WS.WatchError as exc:
        return Result.failure(exc.message)
    return Result.success("Расписание убрано из списка")


def login_by_group_password(
    db: Session, *, channel: Channel, external_id: int,
    password: str, display_name: str = "", as_editor: bool = False,
) -> Result:
    """
    Вход по паролю группы.

    Название группы вводить не нужно: пароль сверяется со всеми группами.
    Роль определяется тем, какой пароль введён — старосты или обучающегося.
    Параметр as_editor оставлен для совместимости и на права не влияет.
    """
    password = (password or "").strip()
    if not password:
        return Result.failure("Введите пароль")

    # Пароль администратора даёт полные права
    if settings.BOOTSTRAP_ADMIN_PASSWORD and password == settings.BOOTSTRAP_ADMIN_PASSWORD:
        user = _upsert_user(db, channel=channel, external_id=external_id,
                            display_name=display_name, role=Role.SUPERADMIN)
        db.commit()
        return Result.success("Вы вошли как администратор системы", user_id=user.id)

    from app.services.auth_service import resolve_group_password

    candidates = (
        db.query(Group)
        .filter(Group.is_active == True)  # noqa: E712
        .filter(
            (Group.editor_password_hash.isnot(None))
            | (Group.student_password_hash.isnot(None))
            | (Group.password_hash.isnot(None))
        )
        .all()
    )

    matched, role = None, None
    for group in candidates:
        found = resolve_group_password(db, group, password)
        if found is not None:
            matched, role = group, found
            break

    if not matched:
        write_audit(db, action="bot_login_failed",
                    detail=f"{channel}:{external_id}", status="failure")
        db.commit()
        return Result.failure("Пароль не подошёл. Уточните его у старосты группы.")

    if not matched.subscription_active:
        return Result.failure(
            f"Доступ для группы {matched.name} приостановлен. Обратитесь в деканат."
        )

    user = _upsert_user(
        db, channel=channel, external_id=external_id,
        display_name=display_name, role=role, group=matched,
    )
    # Расписание группы должно появиться в списке само: староста
    # ввёл пароль своей группы, и спрашивать его отдельно, чьё
    # расписание показывать, было бы переспрашиванием
    from app.services import watch_service as WS

    WS.ensure_default(db, user)
    write_audit(db, action="bot_login", user=user, target_type="group",
                target_id=matched.id, target_name=matched.name,
                detail=f"{channel}:{role.slug}")
    db.commit()

    note = " с правами старосты" if role >= Role.EDITOR else ""
    return Result.success(
        f"Добро пожаловать! Ваша группа: {matched.name}{note}",
        group_name=matched.name, user_id=user.id, role=role.slug,
    )


def _upsert_user(
    db: Session, *, channel: Channel, external_id: int, display_name: str,
    role: Role, group: Group | None = None,
) -> User:
    user = get_user(db, channel=channel, external_id=external_id)
    if not user:
        user = User(display_name=display_name[:200] or "Пользователь", role=int(role))
        setattr(user, "telegram_id" if channel == "telegram" else "max_id", external_id)
        db.add(user)
        db.flush()
    else:
        if display_name:
            user.display_name = display_name[:200]
        # Права не понижаем: администратор, вошедший по паролю группы,
        # не должен потерять свою роль
        if role > Role(user.role):
            user.role = int(role)

    if group:
        user.group_id = group.id
        user.faculty_id = group.faculty_id
        user.department_id = group.department_id
    user.last_login_at = utcnow()
    return user


def login_by_credentials(
    db: Session, *, channel: Channel, external_id: int,
    login: str, password: str, display_name: str = "",
) -> Result:
    """
    Вход личным логином и паролем — для сотрудников, заведённых на
    сайте (manage.py create-admin), а не через пароль группы.

    В отличие от /editor (пароль группы или общий пароль
    администратора — один на всех), здесь у каждого свой логин и
    пароль: в журнале видно, кто именно выпустил пароли или завёл
    группы, а не «кто-то знал общий пароль».
    """
    from app.services.auth_service import AuthError, verify_login_credentials

    login = (login or "").strip()
    if not login or not password:
        return Result.failure("Введите логин и пароль через пробел")

    try:
        target = verify_login_credentials(db, login=login, password=password)
    except AuthError as exc:
        db.commit()  # неудачная попытка тоже фиксируется в базе
        return Result.failure(str(exc))

    # Этот чат мог уже быть заведён раньше — например, автоматически
    # при первом /start, как обучающийся без роли и без группы. Такую
    # пустую заглушку трогать можно: отказ здесь означал бы, что
    # личным логином нельзя войти именно тому, для кого чат и
    # существует. А вот учётную запись с собственным логином, ролью
    # старосты и выше или уже выбранной группой — нельзя: за ней
    # может стоять реальное использование (сданные задания, история),
    # и её нельзя тихо отвязать по одному лишь совпадению чата
    other = db.query(User).filter(
        _id_column(channel) == external_id, User.id != target.id
    ).first()
    if other is not None:
        if other.login or other.group_id is not None or Role(other.role) >= Role.EDITOR:
            return Result.failure(
                "Этот чат уже привязан к другой учётной записи. "
                "Обратитесь к администратору."
            )
        setattr(other, "telegram_id" if channel == "telegram" else "max_id", None)

    setattr(target, "telegram_id" if channel == "telegram" else "max_id", external_id)
    if display_name and not target.display_name:
        target.display_name = display_name[:200]
    target.last_login_at = utcnow()
    write_audit(db, action="bot_login_credentials", user=target,
                detail=f"{channel}:{Role(target.role).slug}")
    db.commit()

    return Result.success(
        f"Добро пожаловать, {target.display_name}!",
        user_id=target.id, role=Role(target.role).slug,
    )


def link_account(db: Session, *, user: User, channel: Channel, external_id: int) -> Result:
    """Привязывает второй мессенджер к существующей учётной записи."""
    column = "telegram_id" if channel == "telegram" else "max_id"
    occupied = db.query(User).filter(
        _id_column(channel) == external_id, User.id != user.id
    ).first()
    if occupied:
        return Result.failure("Этот аккаунт уже привязан к другому пользователю")
    setattr(user, column, external_id)
    db.commit()
    return Result.success("Аккаунт привязан")


def erase_user_data(db: Session, *, user: User) -> Result:
    """Обезличивание по требованию субъекта персональных данных (152-ФЗ)."""
    if Role(user.role) >= Role.SUPERADMIN:
        return Result.failure("Учётную запись администратора нельзя удалить через бота")

    write_audit(db, action="data_erasure_requested", user=user,
                detail="запрос через бота")
    user.display_name = "Удалённый пользователь"
    user.login = f"deleted_{user.id}"
    user.username = None
    user.telegram_id = None
    user.max_id = None
    user.group_id = None
    user.faculty_id = None
    user.department_id = None
    user.role = int(Role.STUDENT)
    user.is_active = False
    user.is_anonymized = True
    db.commit()
    return Result.success(
        "Ваши персональные данные удалены.\n"
        "Учебные материалы сохранены без привязки к вам.\n"
        "Для повторной регистрации отправьте /start"
    )


# ══════════════════════════════════════════════════════════════════
#  ДОМАШНИЕ ЗАДАНИЯ
# ══════════════════════════════════════════════════════════════════

def list_homeworks(
    db: Session, *, user: User, only_active: bool = True, limit: int = 25,
) -> list[Homework]:
    """
    Задания, доступные пользователю.
    Преподаватель видит выданные им самим, остальные — свою группу.
    """
    q = (
        db.query(Homework)
        .options(joinedload(Homework.subject), joinedload(Homework.group))
        .filter(Homework.is_deleted == False)  # noqa: E712
    )

    role = Role(user.role)
    if role == Role.TEACHER:
        q = q.filter(Homework.created_by == user.id)
    elif role >= Role.FACULTY_ADMIN and user.faculty_id:
        sub = db.query(Group.id).filter(Group.faculty_id == user.faculty_id).subquery()
        q = q.filter(Homework.group_id.in_(sub))
    elif role >= Role.DEPT_ADMIN and user.department_id:
        sub = db.query(Group.id).filter(Group.department_id == user.department_id).subquery()
        q = q.filter(Homework.group_id.in_(sub))
    else:
        if not user.group_id:
            return []
        q = q.filter(Homework.group_id == user.group_id)

    if only_active:
        q = q.filter(Homework.due_date >= date.today())

    return q.order_by(Homework.due_date.asc()).limit(limit).all()


def create_homework(
    db: Session, *, user: User, group_names: list[str], subject_name: str,
    title: str, description: str, due_date: date,
) -> Result:
    """
    Создаёт задание сразу для нескольких групп.
    Преподаватели ведут одну пару у нескольких потоков, поэтому
    задание должно выдаваться одним действием.
    """
    role = Role(user.role)
    if role < Role.EDITOR:
        return Result.failure("Недостаточно прав для добавления заданий")

    title = (title or "").strip()
    subject_name = (subject_name or "").strip()
    if not title:
        return Result.failure("Название задания не может быть пустым")
    if not subject_name:
        return Result.failure("Укажите предмет")
    if due_date < date.today():
        return Result.failure("Срок сдачи не может быть в прошлом")
    if due_date > date.today() + timedelta(days=730):
        return Result.failure("Срок сдачи слишком далеко в будущем")

    names = [n.strip() for n in group_names if n and n.strip()]
    if not names:
        return Result.failure("Не выбрано ни одной группы")

    created, skipped = [], []
    for name in names:
        group = db.query(Group).filter(Group.name == name).first()
        if not group:
            skipped.append(f"{name} (не найдена)")
            continue
        if not _can_manage(user, group, db):
            skipped.append(f"{name} (нет прав)")
            continue

        subject = db.query(Subject).filter(
            Subject.name == subject_name, Subject.group_id == group.id
        ).first()
        if not subject:
            subject = Subject(name=subject_name, group_id=group.id)
            db.add(subject)
            db.flush()

        hw = Homework(
            title=title[:300], description=(description or "").strip(),
            due_date=due_date, group_id=group.id, subject_id=subject.id,
            created_by=user.id, author_name=user.display_name,
        )
        db.add(hw)
        db.flush()
        created.append({"id": hw.id, "group": group.name})

    if not created:
        db.rollback()
        return Result.failure("Задание не создано: " + "; ".join(skipped))

    write_audit(db, action="bot_homework_created", user=user, target_type="homework",
                target_name=title, detail=f"групп: {len(created)}")
    db.commit()

    message = f"Задание добавлено для {len(created)} групп" if len(created) > 1 \
        else f"Задание добавлено для группы {created[0]['group']}"
    if skipped:
        message += "\n\nПропущено: " + "; ".join(skipped)
    return Result.success(message, created=created, skipped=skipped)


def _can_manage(user: User, group: Group, db: Session | None = None) -> bool:
    """
    Может ли пользователь править материалы группы.

    Для преподавателя проверяется закрепление за группой. Прежде здесь
    стояло безусловное True: любой преподаватель мог добавить или
    удалить задание в любой группе университета. Пока таких учётных
    записей были единицы, это не проявлялось, но автозаведение из
    расписания создаёт их сотнями.
    """
    role = Role(user.role)
    if role >= Role.SUPERADMIN:
        return True
    if role >= Role.FACULTY_ADMIN and user.faculty_id:
        return group.faculty_id == user.faculty_id
    if role >= Role.DEPT_ADMIN and user.department_id:
        return group.department_id == user.department_id
    if role == Role.TEACHER:
        if db is None:
            return False      # без сессии проверить нечем — отказываем
        from app.services.teacher_links import group_ids_for
        return group.id in group_ids_for(db, user.id)
    if role == Role.EDITOR:
        return group.id == user.group_id
    return False


def delete_homework(db: Session, *, user: User, homework_id: int) -> Result:
    hw = (
        db.query(Homework).options(joinedload(Homework.group))
        .filter(Homework.id == homework_id, Homework.is_deleted == False)  # noqa: E712
        .first()
    )
    if not hw:
        return Result.failure("Задание не найдено")
    if hw.group and not _can_manage(user, hw.group, db):
        return Result.failure("Недостаточно прав для удаления этого задания")

    hw.is_deleted = True
    write_audit(db, action="bot_homework_deleted", user=user, target_type="homework",
                target_id=hw.id, target_name=hw.title)
    db.commit()
    return Result.success(f"Задание «{hw.title}» удалено")


def toggle_completion(db: Session, *, user: User, homework_id: int) -> Result:
    hw = db.query(Homework).filter(
        Homework.id == homework_id, Homework.is_deleted == False  # noqa: E712
    ).first()
    if not hw:
        return Result.failure("Задание не найдено")

    existing = db.query(HomeworkCompletion).filter(
        HomeworkCompletion.homework_id == homework_id,
        HomeworkCompletion.user_id == user.id,
    ).first()

    if existing:
        db.delete(existing)
        db.commit()
        return Result.success("Отметка о выполнении снята", completed=False)

    db.add(HomeworkCompletion(homework_id=homework_id, user_id=user.id))
    db.commit()
    return Result.success("Отмечено как выполненное", completed=True)


def list_materials(db: Session, *, user: User, limit: int = 25) -> list[StudyMaterial]:
    if not user.group_id and Role(user.role) < Role.DEPT_ADMIN:
        return []
    q = (
        db.query(StudyMaterial)
        .options(joinedload(StudyMaterial.subject), joinedload(StudyMaterial.group))
        .filter(StudyMaterial.is_deleted == False)  # noqa: E712
    )
    if Role(user.role) < Role.DEPT_ADMIN:
        q = q.filter(StudyMaterial.group_id == user.group_id)
    return q.order_by(StudyMaterial.created_at.desc()).limit(limit).all()


def get_attachments(db: Session, *, parent_type: str, parent_id: int) -> list[Attachment]:
    return (
        db.query(Attachment)
        .filter(Attachment.parent_type == parent_type, Attachment.parent_id == parent_id)
        .all()
    )


# ══════════════════════════════════════════════════════════════════
#  СПРАВОЧНАЯ ИНФОРМАЦИЯ
# ══════════════════════════════════════════════════════════════════

def user_profile(db: Session, *, user: User) -> dict:
    from app import fa_structure as FA

    role = Role(user.role)
    group = user.group
    profile = {
        "display_name": user.display_name,
        "role": role.slug,
        "role_title": role.title,
        "group_name": group.name if group else None,
        "faculty_name": user.faculty.name if user.faculty else None,
        "level_name": None,
        "form_name": None,
        "course": None,
    }
    if group:
        profile["level_name"] = FA.LEVEL_BY_CODE.get(
            group.education_level or "bachelor", {}).get("name")
        profile["form_name"] = FA.FORM_BY_CODE.get(
            group.education_form or "full_time", {}).get("name")
        profile["course"] = group.course
    return profile


def set_morning_digest(db: Session, *, user: User, enabled: bool) -> Result:
    """Включает или отключает утреннюю рассылку расписания."""
    user.morning_digest = enabled
    db.commit()
    return Result(True,
                  "Утренняя рассылка расписания включена" if enabled
                  else "Утренняя рассылка отключена. Включить снова — /digest_on")


def teacher_groups(db: Session, *, user: User) -> list[Group]:
    """
    Группы, закреплённые за преподавателем.

    Прежняя версия возвращала группы, которым преподаватель уже выдавал
    задания, — замкнутый круг: у нового преподавателя список пуст,
    а чтобы он появился, надо выдать задание, но выдавать некуда.
    Теперь закрепление хранится явно и наполняется из расписания.
    """
    from app.services.teacher_links import groups_for
    return groups_for(db, user)


def search_groups(db: Session, *, query: str, limit: int = 10) -> list[Group]:
    q = (query or "").strip()
    if len(q) < 2:
        return []
    return (
        db.query(Group)
        .filter(Group.name.ilike(f"%{q}%"), Group.is_active == True)  # noqa: E712
        .order_by(Group.name).limit(limit).all()
    )


def set_group_password(db: Session, *, user: User, group_name: str,
                       password: str | None = None, create: bool = False) -> Result:
    """
    Устанавливает пароль группы. Доступно кафедре и выше.

    Без create=True группа должна уже существовать. Раньше опечатка
    в названии молча заводила новую запись — ни подтверждения, ни
    предупреждения, а в списке появлялась группа, которой нет на
    ruz.fa.ru. Команда для CLI (manage.py set-group-password) и пункт
    меню run.py уже требуют явного согласия на создание — здесь было
    единственное расхождение.
    """
    from app.core.security import generate_password

    if Role(user.role) < Role.DEPT_ADMIN:
        return Result.failure("Недостаточно прав")

    name = group_name.strip()
    group = db.query(Group).filter(Group.name == name).first()
    if not group:
        if not create:
            return Result.failure(
                f"Группа «{name}» не найдена. Проверьте написание — "
                f"например, БАиА25-1. Если это новая группа, "
                f"которой действительно ещё нет в системе, "
                f"допишите --create в конце команды."
            )
        group = Group(name=name, subscription_active=True)
        db.add(group)
        db.flush()

    new_password = password or generate_password(12)
    # Пароль старосты: именно он даёт право заводить задания.
    # Прежде здесь заполнялось поле общего пароля — того самого,
    # который отменён, и выданный через бота пароль не подходил
    # ни к чему
    group.editor_password_hash = hash_password(new_password)
    group.password_hash = None
    group.password_set_at = utcnow()
    write_audit(db, action="bot_group_password_set", user=user,
                target_type="group", target_id=group.id, target_name=group.name)
    db.commit()

    # Копия в таблицу — тем же действием, что и выпуск
    from app.services import password_book as book

    saved = book.record(
        db, reason=f"группа {group.name}",
        groups=[book.group_row(group, editor_password=new_password)],
    )

    return Result.success(
        f"Пароль старосты для группы {group.name} установлен",
        group_name=group.name, password=new_password,
        saved_to=str(saved) if saved else "",
    )


def set_teacher_password(db: Session, *, user: User, name_or_login: str,
                         create: bool = False) -> Result:
    """
    Перевыпускает пароль одному преподавателю — по логину или ФИО.
    Доступно кафедре и выше. Аналог set_group_password, но для одного
    преподавателя вместо группы: тот же принцип — без create=True
    новый человек молча не заводится, только уже существующий.

    Пароль нельзя посмотреть — в базе только необратимый отпечаток
    (см. password_book.py). «Показать пароль» здесь и в боте вообще
    означает «выпустить новый и показать его сейчас»; прежний при
    этом перестаёт работать.
    """
    if Role(user.role) < Role.DEPT_ADMIN:
        return Result.failure("Недостаточно прав")

    query = (name_or_login or "").strip()
    if not query:
        return Result.failure("Укажите логин или ФИО преподавателя")

    teacher = db.query(User).filter(
        User.role >= int(Role.TEACHER),
        (User.login == query) | (User.display_name == query),
    ).first()

    if not teacher and not create:
        return Result.failure(
            f"Преподаватель «{query}» не найден. Проверьте написание "
            f"(логин или полное ФИО). Если это новый преподаватель, "
            f"которого ещё нет в системе, допишите --create в конце "
            f"команды и укажите полное ФИО."
        )

    from app.services.sync_service import upsert_teacher

    result_teacher, row = upsert_teacher(
        db, {"name": teacher.display_name if teacher else query},
        reissue_passwords=True,
    )
    if result_teacher is None:
        return Result.failure("Слишком короткое имя — укажите полное ФИО")
    db.commit()

    write_audit(db, action="bot_teacher_password_set", user=user,
                target_type="user", target_id=result_teacher.id,
                target_name=result_teacher.display_name)

    from app.services import password_book as book

    saved = book.record(
        db, reason=f"преподаватель {result_teacher.display_name}",
        teachers=[row],
    )

    return Result.success(
        f"Пароль преподавателя {result_teacher.display_name} установлен",
        teacher_name=result_teacher.display_name, login=result_teacher.login,
        password=row["password"], saved_to=str(saved) if saved else "",
    )


def _scoped_group_names(db: Session, user: User) -> list[str]:
    """
    Группы, чьи пароли пользователю можно перевыпустить разом.

    Та же иерархия, что и в проверке прав на редактирование
    (app/core/deps.py, can_manage_group): кафедре — своя кафедра,
    факультету — свой факультет, суперадминистратору — все активные.
    Без этого «перевыпустить всем» у заведующего одной кафедрой
    означало бы пароли всего университета одним нажатием.
    """
    q = db.query(Group).filter(Group.is_active == True)  # noqa: E712
    if Role(user.role) >= Role.SUPERADMIN:
        pass
    elif Role(user.role) >= Role.FACULTY_ADMIN and user.faculty_id:
        q = q.filter(Group.faculty_id == user.faculty_id)
    elif Role(user.role) >= Role.DEPT_ADMIN and user.department_id:
        q = q.filter(Group.department_id == user.department_id)
    else:
        return []
    return [g.name for g in q.order_by(Group.name).all()]


def _scoped_teachers_for_export(db: Session, user: User) -> list[User]:
    """
    Преподаватели той же области ответственности, чей пароль ещё не
    менялся вручную (см. sync_service.teachers_without_known_password) —
    тронуть пароль, который человек уже сменил сам, нельзя: он им
    уже пользуется, и это не «выданный системой», а личный.
    """
    from app.services.sync_service import teachers_without_known_password

    teachers = teachers_without_known_password(db)
    if Role(user.role) >= Role.SUPERADMIN:
        return teachers
    if Role(user.role) >= Role.FACULTY_ADMIN and user.faculty_id:
        return [t for t in teachers if t.faculty_id == user.faculty_id]
    if Role(user.role) >= Role.DEPT_ADMIN and user.department_id:
        return [t for t in teachers if t.department_id == user.department_id]
    return []


def preview_group_passwords_export(db: Session, *, user: User) -> Result:
    """Сколько групп затронет export_group_passwords — для подтверждения."""
    if Role(user.role) < Role.DEPT_ADMIN:
        return Result.failure("Недостаточно прав")
    names = _scoped_group_names(db, user)
    if not names:
        return Result.failure("Нет групп в вашей области ответственности")
    return Result.success(f"Групп к перевыпуску: {len(names)}", count=len(names))


def export_group_passwords(db: Session, *, user: User) -> Result:
    """
    Перевыпускает пароли всем группам в области ответственности и
    собирает их в таблицу. «Показать действующие пароли» технически
    невозможно — в базе только необратимый отпечаток (см.
    password_book.py); единственный способ получить рабочий пароль —
    выпустить новый прямо сейчас, для всех разом.
    """
    if Role(user.role) < Role.DEPT_ADMIN:
        return Result.failure("Недостаточно прав")

    names = _scoped_group_names(db, user)
    if not names:
        return Result.failure("Нет групп в вашей области ответственности")

    from app.services.sync_service import build_workbook, sync_group_names

    result = sync_group_names(db, names, reissue_passwords=True)
    write_audit(db, action="bot_export_group_passwords", user=user,
                detail=f"групп: {len(result.group_rows)}")
    db.commit()

    from app.services import password_book as book

    saved = book.record(db, reason="перевыпуск всех групп (бот)",
                        groups=result.group_rows)

    return Result.success(
        f"Пароли перевыпущены: {len(result.group_rows)} групп",
        count=len(result.group_rows),
        workbook=build_workbook(result) if result.group_rows else None,
        saved_to=saved.name if saved else "",
        rows=result.group_rows,
    )


def preview_teacher_passwords_export(db: Session, *, user: User) -> Result:
    """Сколько преподавателей затронет export_teacher_passwords."""
    if Role(user.role) < Role.DEPT_ADMIN:
        return Result.failure("Недостаточно прав")
    teachers = _scoped_teachers_for_export(db, user)
    if not teachers:
        return Result.failure(
            "Нет преподавателей с ещё не сменённым вручную паролем "
            "в вашей области ответственности"
        )
    return Result.success(f"Преподавателей к перевыпуску: {len(teachers)}",
                          count=len(teachers))


def export_teacher_passwords(db: Session, *, user: User) -> Result:
    """Перевыпускает пароли преподавателям в области ответственности."""
    if Role(user.role) < Role.DEPT_ADMIN:
        return Result.failure("Недостаточно прав")

    teachers = _scoped_teachers_for_export(db, user)
    if not teachers:
        return Result.failure(
            "Нет преподавателей с ещё не сменённым вручную паролем "
            "в вашей области ответственности"
        )

    from app.services.sync_service import build_workbook, reissue_teacher_passwords

    result = reissue_teacher_passwords(db, teachers)
    write_audit(db, action="bot_export_teacher_passwords", user=user,
                detail=f"преподавателей: {len(result.teacher_rows)}")
    db.commit()

    from app.services import password_book as book

    saved = book.record(db, reason="перевыпуск преподавателей (бот)",
                        teachers=result.teacher_rows)

    return Result.success(
        f"Пароли перевыпущены: {len(result.teacher_rows)} преподавателей",
        count=len(result.teacher_rows),
        workbook=build_workbook(result) if result.teacher_rows else None,
        saved_to=saved.name if saved else "",
        rows=result.teacher_rows,
    )


def format_homework_line(hw: Homework, index: int = 0) -> str:
    """Единое оформление задания для обоих ботов."""
    days = (hw.due_date - date.today()).days
    if days < 0:
        marker, note = "🔴", "просрочено"
    elif days == 0:
        marker, note = "🟡", "сегодня"
    elif days == 1:
        marker, note = "🟡", "завтра"
    else:
        marker, note = "🟢", f"через {days} дн."

    subject = hw.subject.name if hw.subject else "Без предмета"
    prefix = f"{index}. " if index else ""
    line = f"{marker} {prefix}{hw.title}\n   {subject} · {hw.due_date.strftime('%d.%m.%Y')} ({note})"
    if hw.group:
        line += f"\n   Группа: {hw.group.name}"
    return line
