"""
app/bots/telegram_bot.py — Telegram-бот.

Работает с теми же моделями и той же логикой, что и веб-интерфейс:
вся работа с данными вынесена в app/bots/service.py, здесь остаётся
только взаимодействие с пользователем.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import re
from datetime import date, datetime, timedelta

from aiogram import Bot, Dispatcher, F
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import Command, CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    BotCommand,
    BufferedInputFile,
    CallbackQuery,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    MenuButtonWebApp,
    Message,
    WebAppInfo,
)

from app.bots import commands as CMD
from app.bots import design as D
from app.bots import schedule_service as SCH
from app.bots import schedule_view as SV
from app.bots import service as S
from app.core import clock
from app.core.config import settings
from app.core.database import session_scope
from app.core.logging_config import get_logger
from app.core.security import Role
from app.services.ruz_client import RuzUnavailableError

log = get_logger("telegram_bot")

CHANNEL = "telegram"
MAX_MESSAGE_LEN = 3800     # запас до лимита Telegram в 4096


# ══════════════════════════════════════════════════════════════════
#  СОСТОЯНИЯ ДИАЛОГА
# ══════════════════════════════════════════════════════════════════

class Flow(StatesGroup):
    password = State()
    hw_groups = State()
    hw_subject = State()
    hw_title = State()
    hw_description = State()
    hw_due_date = State()
    sch_group = State()
    sch_teacher = State()
    sch_date = State()
    groups_upload = State()
    teachers_import = State()
    login = State()
    group_password = State()
    teacher_password = State()


# ══════════════════════════════════════════════════════════════════
#  КНОПКИ
# ══════════════════════════════════════════════════════════════════

def _cb(prefix: str, value: str) -> str:
    """
    Формирует callback_data.
    Telegram ограничивает поле 64 байтами, а кириллица занимает
    два байта на символ, поэтому произвольные значения заменяем
    коротким хешем — он всегда укладывается в лимит.
    """
    raw = f"{prefix}:{value}"
    if len(raw.encode()) <= 64:
        return raw
    # MD5 используется как короткий идентификатор, не для защиты данных
    digest = hashlib.md5(value.encode(), usedforsecurity=False).hexdigest()[:10]
    return f"{prefix}:#{digest}"


def miniapp_url() -> str:
    """
    Адрес мини-приложения — или пусто, если открыть его нельзя.

    Telegram принимает только https и не пускает на localhost:
    кнопка с таким адресом просто не отправится, и вместо неё
    придёт ошибка на всё сообщение. Поэтому проверяем заранее.
    """
    url = (settings.PUBLIC_BASE_URL or "").strip().rstrip("/")
    if not url.startswith("https://"):
        return ""
    host = url[len("https://"):].split("/")[0].lower()
    if host.startswith(("localhost", "127.", "0.0.0.0")):  # noqa: S104
        return ""
    return url


def webapp_button(text: str = "📱 Открыть приложение") -> InlineKeyboardButton | None:
    url = miniapp_url()
    if not url:
        return None
    return InlineKeyboardButton(text=text, web_app=WebAppInfo(url=url))


def main_menu(role: Role) -> InlineKeyboardMarkup:
    """
    Сотруднику деканата/кафедры (DEPT_ADMIN и выше), вошедшему личным
    логином через /login, задания, расписание и материалы студента
    не принадлежат — у него нет ни своей группы, ни курса. Показывать
    их означало бы кнопки, которые ведут в пустоту или требуют вручную
    вводить чужую группу. Панель для такой роли — только управление.
    """
    if role >= Role.DEPT_ADMIN:
        rows = [[InlineKeyboardButton(text="⚙️ Управление", callback_data="admin")],
                [InlineKeyboardButton(text="👤 Профиль", callback_data="profile")]]
        rows.append([InlineKeyboardButton(text="ℹ️ Справка", callback_data="help")])
        return InlineKeyboardMarkup(inline_keyboard=rows)

    rows = [
        [InlineKeyboardButton(text="📚 Актуальные задания", callback_data="hw:active"),
         InlineKeyboardButton(text="📋 Все задания", callback_data="hw:all")],
        [InlineKeyboardButton(text="📅 Расписание", callback_data="schedule"),
         InlineKeyboardButton(text="📎 Материалы", callback_data="materials")],
        [InlineKeyboardButton(text="👤 Профиль", callback_data="profile")],
    ]
    if role >= Role.EDITOR:
        rows.append([InlineKeyboardButton(text="➕ Добавить задание", callback_data="hw:new"),
                     InlineKeyboardButton(text="💬 Вопросы", callback_data="questions")])
    app_button = webapp_button()
    if app_button:
        rows.append([app_button])
    rows.append([InlineKeyboardButton(text="ℹ️ Справка", callback_data="help")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def admin_menu() -> InlineKeyboardMarkup:
    """Кнопки панели управления — те же действия, что и текстовыми командами."""
    rows = [
        [InlineKeyboardButton(text="📥 Импорт групп (Excel)",
                              callback_data="admin:import_groups")],
        [InlineKeyboardButton(text="📥 Импорт/пароли преподавателей",
                              callback_data="admin:import_teachers")],
        [InlineKeyboardButton(text="🔑 Пароль группы",
                              callback_data="admin:group_password"),
         InlineKeyboardButton(text="🔑 Пароль преподавателя",
                              callback_data="admin:teacher_password")],
        [InlineKeyboardButton(text="📋 Список групп", callback_data="admin:groups_list")],
        [InlineKeyboardButton(text="🔄 Пароли всех групп",
                              callback_data="admin:export_group_passwords"),
         InlineKeyboardButton(text="🔄 Пароли всех преподов",
                              callback_data="admin:export_teacher_passwords")],
        [InlineKeyboardButton(text="◀️ В меню", callback_data="menu")],
    ]
    return InlineKeyboardMarkup(inline_keyboard=rows)


def cancel_button() -> InlineKeyboardMarkup:
    """Шаг диалога: выход есть, но это отмена, а не возврат в меню."""
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="Отмена", callback_data="menu")]
    ])


def back_button() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="◀️ В меню", callback_data="menu")]
    ])


# ══════════════════════════════════════════════════════════════════
#  ИНИЦИАЛИЗАЦИЯ
# ══════════════════════════════════════════════════════════════════

# Токен проверяется при запуске, а не при импорте: модуль должен
# импортироваться в тестах и служебных скриптах без настроенного бота.
_PLACEHOLDER_TOKEN = "0:placeholder"

bot = Bot(
    token=settings.TELEGRAM_BOT_TOKEN or _PLACEHOLDER_TOKEN,
    default=DefaultBotProperties(parse_mode=ParseMode.HTML),
)
dp = Dispatcher(storage=MemoryStorage())


def _current_user(external_id: int):
    """Возвращает пользователя или None. Сессия закрывается сразу."""
    with session_scope() as db:
        user = S.get_user(db, channel=CHANNEL, external_id=external_id)
        if user:
            db.expunge(user)
        return user


async def _require_user(event: Message | CallbackQuery) -> object | None:
    uid = event.from_user.id
    user = _current_user(uid)
    if user:
        return user
    text = "Для работы с системой отправьте /start — пароль не нужен."
    if isinstance(event, CallbackQuery):
        await event.answer(text, show_alert=True)
    else:
        await event.answer(text)
    return None


def _chunk(text: str) -> list[str]:
    """Разбивает длинный текст на части, не разрывая строки."""
    if len(text) <= MAX_MESSAGE_LEN:
        return [text]
    parts, current = [], ""
    for line in text.split("\n"):
        if len(current) + len(line) + 1 > MAX_MESSAGE_LEN:
            parts.append(current)
            current = line
        else:
            current = f"{current}\n{line}" if current else line
    if current:
        parts.append(current)
    return parts


async def _reply(target: Message, text: str, markup=None) -> None:
    parts = _chunk(text)
    for i, part in enumerate(parts):
        await target.answer(part, reply_markup=markup if i == len(parts) - 1 else None)


# ══════════════════════════════════════════════════════════════════
#  ВХОД
# ══════════════════════════════════════════════════════════════════

@dp.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext):
    """
    Вход без пароля.

    Прежде первым, что видел человек, было требование пароля
    группы — и на этом заканчивалось знакомство с ботом у всех,
    кому не у кого было спросить. Теперь учётная запись заводится
    сразу, а группа выбирается там же, где её и ищут: в расписании.

    Пароль никуда не делся, но переехал туда, где он что-то значит:
    им староста подтверждает право заводить задания (/editor).
    """
    await state.clear()
    name = message.from_user.full_name or message.from_user.username or "Пользователь"

    with session_scope() as db:
        user = S.get_user(db, channel=CHANNEL, external_id=message.from_user.id)
        first_time = user is None
        if first_time:
            user = S.register_open(db, channel=CHANNEL,
                                   external_id=message.from_user.id,
                                   display_name=name)
        profile = S.user_profile(db, user=user)
        role = Role(user.role)
        has_group = bool(user.group_id)

    if first_time:
        await message.answer(D.welcome_screen())

    if not has_group:
        await message.answer(
            "Чтобы показывать расписание и задания, нужно знать вашу группу.\n"
            "Найдите её — это займёт полминуты.",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="🔍 Найти свою группу",
                                      callback_data="sch:findg")],
                [InlineKeyboardButton(text="👨‍🏫 Я преподаватель",
                                      callback_data="sch:findt")],
                [InlineKeyboardButton(text="Меню", callback_data="menu")],
            ]),
        )
        return

    text = (
        f"👋 <b>{'Здравствуйте' if first_time else 'С возвращением'}, "
        f"{profile['display_name']}</b>\n"
        f"{D.RULE}\n"
        + D.field("Группа", profile["group_name"] or "не выбрана") + "\n"
        + D.field("Роль", profile["role_title"])
    )
    await message.answer(text, reply_markup=main_menu(role))


@dp.message(Command("editor"))
async def cmd_editor(message: Message, state: FSMContext):
    """
    Права старосты — по паролю.

    Единственное место, где пароль остался обязательным: он даёт
    право заводить задания всей группе, и это уже не чтение
    открытых сведений, а запись, которую увидят все.
    """
    await state.set_state(Flow.password)
    await message.answer(
        D.header("Права старосты", "", D.ICONS["lock"])
        + "\n\nВведите пароль старосты — его выдаёт деканат.\n"
        "Отмена — /cancel",
        reply_markup=cancel_button(),
    )


@dp.message(Command("login"))
async def cmd_login(message: Message, state: FSMContext):
    """
    Вход личным логином и паролем — для сотрудников, заведённых на
    сайте (manage.py create-admin): завкафедрой, администратора,
    преподавателя с отдельной ролью. Пароль группы для этого не
    подходит — тот выдаёт права старосты, а не роль сотрудника.
    """
    await state.set_state(Flow.login)
    await message.answer(
        D.header("Личный вход", "", D.ICONS["lock"])
        + "\n\nОтправьте логин и пароль через пробел — те же, что и на сайте.\n"
        "Например: ivanov mypassword123\n\nОтмена — /cancel",
        reply_markup=cancel_button(),
    )


@dp.message(StateFilter(Flow.login), F.text)
async def process_login(message: Message, state: FSMContext):
    name = message.from_user.full_name or message.from_user.username or "Пользователь"
    parts = (message.text or "").split(maxsplit=1)
    login, password = (parts[0], parts[1]) if len(parts) == 2 else ("", "")

    role = Role.STUDENT
    if login and password:
        with session_scope() as db:
            result = S.login_by_credentials(
                db, channel=CHANNEL, external_id=message.from_user.id,
                login=login, password=password, display_name=name,
            )
            if result.ok:
                fresh = S.get_user(db, channel=CHANNEL, external_id=message.from_user.id)
                role = Role(fresh.role)
    else:
        result = S.Result.failure("Отправьте логин и пароль через пробел")

    # Пароль не должен оставаться в истории переписки
    with contextlib.suppress(Exception):
        await message.delete()

    if not result.ok:
        await message.answer(f"❌ {result.message}", reply_markup=cancel_button())
        return

    await state.clear()
    await message.answer(f"✅ {result.message}", reply_markup=main_menu(role))


@dp.message(StateFilter(Flow.password), F.text)
async def process_password(message: Message, state: FSMContext):
    name = message.from_user.full_name or message.from_user.username or "Пользователь"
    with session_scope() as db:
        result = S.login_by_group_password(
            db, channel=CHANNEL, external_id=message.from_user.id,
            password=message.text, display_name=name,
        )
        role = Role.STUDENT
        if result.ok:
            fresh = S.get_user(db, channel=CHANNEL, external_id=message.from_user.id)
            role = Role(fresh.role)

    # Пароль не должен оставаться в истории переписки
    with contextlib.suppress(Exception):
        await message.delete()

    if not result.ok:
        await message.answer(f"❌ {result.message}")
        return

    await state.clear()
    await message.answer(f"✅ {result.message}", reply_markup=main_menu(role))


# ══════════════════════════════════════════════════════════════════
#  ПРОСМОТР ЗАДАНИЙ
# ══════════════════════════════════════════════════════════════════

@dp.callback_query(F.data.in_({"hw:active", "hw:all"}))
@dp.message(Command("homework"))
async def show_homeworks(callback: CallbackQuery):
    user = await _require_user(callback)
    if not user:
        return
    only_active = callback.data == "hw:active"

    with session_scope() as db:
        fresh = S.get_user(db, channel=CHANNEL, external_id=callback.from_user.id)
        rows = S.list_homeworks(db, user=fresh, only_active=only_active)
        show_group = Role(fresh.role) >= Role.TEACHER
        group_name = fresh.group.name if fresh.group else None
        cards = [
            D.homework_card(
                index=i, title=hw.title,
                subject=hw.subject.name if hw.subject else None,
                due=hw.due_date,
                group=hw.group.name if hw.group else None,
                show_group=show_group,
            )
            for i, hw in enumerate(rows, 1)
        ]
        ids = [(hw.id, hw.title) for hw in rows]

    if not rows:
        text = (
            D.header("Актуальные задания", icon=D.ICONS["homework"])
            + D.empty_state(
                "Сейчас нет заданий с приближающимся сроком.",
                "Задания появятся, когда их добавит староста или преподаватель.",
            )
            if only_active else
            D.header("Все задания", icon=D.ICONS["homework"])
            + D.empty_state("Заданий пока не добавлено.")
        )
        await callback.message.answer(text, reply_markup=back_button())
        await callback.answer()
        return

    title = "Актуальные задания" if only_active else "Все задания"
    subtitle = f"Группа {group_name}" if group_name and not show_group else ""
    body = D.header(title, subtitle, D.ICONS["homework"]) + "\n\n" + "\n\n".join(cards)

    buttons = [
        [InlineKeyboardButton(text=f"{i}. {title[:30]}", callback_data=f"hwv:{hid}")]
        for i, (hid, title) in enumerate(ids[:10], 1)
    ]
    if len(ids) > 10:
        buttons.append([InlineKeyboardButton(
            text=f"…и ещё {len(ids) - 10}", callback_data="noop")])
    buttons.append([InlineKeyboardButton(text="◀️ В меню", callback_data="menu")])

    await _reply(callback.message, body, InlineKeyboardMarkup(inline_keyboard=buttons))
    await callback.answer()


@dp.callback_query(F.data.startswith("hwv:"))
async def view_homework(callback: CallbackQuery):
    user = await _require_user(callback)
    if not user:
        return
    hw_id = int(callback.data.split(":")[1])

    with session_scope() as db:
        from sqlalchemy.orm import joinedload

        from app.models import Homework

        hw = (
            db.query(Homework)
            .options(joinedload(Homework.subject), joinedload(Homework.group))
            .filter(Homework.id == hw_id, Homework.is_deleted == False)  # noqa: E712
            .first()
        )
        if not hw:
            await callback.answer("Задание не найдено", show_alert=True)
            return

        fresh = S.get_user(db, channel=CHANNEL, external_id=callback.from_user.id)
        role = Role(fresh.role)
        attachments = [(a.id, a.original_name, a.file_path)
                       for a in S.get_attachments(db, parent_type="homework", parent_id=hw.id)]
        from app.models import HomeworkCompletion
        done_total = db.query(HomeworkCompletion).filter(
            HomeworkCompletion.homework_id == hw.id).count()
        mine = db.query(HomeworkCompletion).filter(
            HomeworkCompletion.homework_id == hw.id,
            HomeworkCompletion.user_id == fresh.id).count() > 0
        text = D.homework_detail(
            title=hw.title,
            subject=hw.subject.name if hw.subject else None,
            group=hw.group.name if hw.group else None,
            due=hw.due_date,
            description=hw.description or "",
            author=hw.author_name or "",
            files=len(attachments),
            completed_count=done_total if role >= Role.EDITOR else 0,
            is_completed=mine,
        )

    mark_label = "◻️ Снять отметку" if mine else "✅ Отметить выполненным"
    buttons = [[InlineKeyboardButton(text=mark_label, callback_data=f"hwdone:{hw_id}")]]
    if attachments:
        word = D.plural(len(attachments), "файл", "файла", "файлов")
        buttons.append([InlineKeyboardButton(
            text=f"{D.ICONS['file']} Получить {len(attachments)} {word}",
            callback_data=f"hwfiles:{hw_id}")])
    if role >= Role.EDITOR:
        buttons.append([InlineKeyboardButton(text="🗑 Удалить задание",
                                             callback_data=f"hwdel:{hw_id}")])
    buttons.append([InlineKeyboardButton(text="◀️ В меню", callback_data="menu")])

    await callback.message.answer(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons))
    await callback.answer()


@dp.callback_query(F.data.startswith("hwdone:"))
async def mark_done(callback: CallbackQuery):
    user = await _require_user(callback)
    if not user:
        return
    hw_id = int(callback.data.split(":")[1])
    with session_scope() as db:
        fresh = S.get_user(db, channel=CHANNEL, external_id=callback.from_user.id)
        result = S.toggle_completion(db, user=fresh, homework_id=hw_id)
    await callback.answer(result.message, show_alert=False)


@dp.callback_query(F.data.startswith("hwfiles:"))
async def send_files(callback: CallbackQuery):
    user = await _require_user(callback)
    if not user:
        return
    hw_id = int(callback.data.split(":")[1])

    with session_scope() as db:
        attachments = [(a.original_name, a.file_path)
                       for a in S.get_attachments(db, parent_type="homework", parent_id=hw_id)]

    if not attachments:
        await callback.answer("Файлов нет", show_alert=True)
        return

    await callback.answer("Отправляю файлы…")
    from pathlib import Path
    for name, path in attachments:
        try:
            if Path(path).exists():
                await callback.message.answer_document(FSInputFile(path, filename=name))
            else:
                await callback.message.answer(f"⚠️ Файл «{name}» недоступен")
        except Exception as exc:
            log.warning("Не удалось отправить файл", path=path, error=str(exc))
            await callback.message.answer(f"⚠️ Не удалось отправить «{name}»")


@dp.callback_query(F.data.startswith("hwdel:"))
async def delete_hw(callback: CallbackQuery):
    user = await _require_user(callback)
    if not user:
        return
    hw_id = int(callback.data.split(":")[1])
    with session_scope() as db:
        fresh = S.get_user(db, channel=CHANNEL, external_id=callback.from_user.id)
        result = S.delete_homework(db, user=fresh, homework_id=hw_id)
    await callback.answer(result.message, show_alert=True)


# ══════════════════════════════════════════════════════════════════
#  ДОБАВЛЕНИЕ ЗАДАНИЯ
# ══════════════════════════════════════════════════════════════════

@dp.callback_query(F.data == "hw:new")
async def new_homework(callback: CallbackQuery, state: FSMContext):
    user = await _require_user(callback)
    if not user:
        return

    with session_scope() as db:
        fresh = S.get_user(db, channel=CHANNEL, external_id=callback.from_user.id)
        role = Role(fresh.role)
        if role < Role.EDITOR:
            await callback.answer("Недостаточно прав", show_alert=True)
            return
        if role == Role.EDITOR:
            suggested = [fresh.group.name] if fresh.group else []
        else:
            suggested = [g.name for g in S.teacher_groups(db, user=fresh)]

    await state.set_state(Flow.hw_groups)
    if suggested:
        await state.update_data(suggested=suggested)
        hint = ", ".join(suggested[:8])
        await callback.message.answer(
            D.progress(1, 5, "Группы") + "\n\n"
            "👥 Для каких групп задание?\n\n"
            f"Ваши группы: <b>{hint}</b>\n\n"
            "Отправьте названия через запятую или нажмите кнопку ниже.",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text=f"Все мои группы ({len(suggested)})",
                                      callback_data="hwg:all")],
                [InlineKeyboardButton(text="◀️ Отмена", callback_data="menu")],
            ]),
        )
    else:
        await callback.message.answer(
            D.progress(1, 5, "Группы") + "\n\n"
            "👥 Укажите группы через запятую.\n"
            "Например: <code>БАиА25-1, БАиА25-2</code>"
        )
    await callback.answer()


@dp.callback_query(F.data == "hwg:all", StateFilter(Flow.hw_groups))
async def use_all_groups(callback: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    groups = data.get("suggested", [])
    if not groups:
        await callback.answer("Группы не определены", show_alert=True)
        return
    await state.update_data(groups=groups)
    await state.set_state(Flow.hw_subject)
    await callback.message.answer(
        D.notice(f"Групп выбрано: {len(groups)}", "success") + "\n\n"
        + D.progress(2, 5, "Предмет") + "\n\n📖 Введите название предмета:"
    )
    await callback.answer()


@dp.message(StateFilter(Flow.hw_groups), F.text)
async def input_groups(message: Message, state: FSMContext):
    names = [n.strip() for n in message.text.split(",") if n.strip()]
    if not names:
        await message.answer("Укажите хотя бы одну группу", reply_markup=cancel_button())
        return

    with session_scope() as db:
        from app.models import Group
        found = {g.name for g in db.query(Group).filter(Group.name.in_(names)).all()}
    missing = [n for n in names if n not in found]

    if not found:
        await message.answer(
            "❌ Ни одна группа не найдена. Проверьте написание, например: <code>БАиА25-1</code>",
            reply_markup=cancel_button(),
        )
        return

    await state.update_data(groups=sorted(found))
    await state.set_state(Flow.hw_subject)

    text = f"✅ Групп выбрано: {len(found)}"
    if missing:
        text += f"\n⚠️ Не найдены: {', '.join(missing)}"
    await message.answer(text + "\n\n" + D.progress(2, 5, "Предмет")
                         + "\n\n📖 Введите название предмета:")


@dp.message(StateFilter(Flow.hw_subject), F.text)
async def input_subject(message: Message, state: FSMContext):
    await state.update_data(subject=message.text.strip()[:200])
    await state.set_state(Flow.hw_title)
    await message.answer(D.progress(3, 5, "Название") + "\n\n📝 Введите название задания:",
                         reply_markup=cancel_button())


@dp.message(StateFilter(Flow.hw_title), F.text)
async def input_title(message: Message, state: FSMContext):
    title = message.text.strip()
    if not title:
        await message.answer("Название не может быть пустым", reply_markup=cancel_button())
        return
    await state.update_data(title=title[:300])
    await state.set_state(Flow.hw_description)
    await message.answer(
        D.progress(4, 5, "Описание") + "\n\n"
        "📄 Введите описание задания.\n"
        "Если описание не нужно — отправьте <code>-</code>"
    )


@dp.message(StateFilter(Flow.hw_description), F.text)
async def input_description(message: Message, state: FSMContext):
    text = message.text.strip()
    await state.update_data(description="" if text == "-" else text[:10000])
    await state.set_state(Flow.hw_due_date)

    tomorrow = date.today() + timedelta(days=1)
    week = date.today() + timedelta(days=7)
    await message.answer(
        D.progress(5, 5, "Срок сдачи") + "\n\n"
        "📅 Укажите срок сдачи в формате ДД.ММ.ГГГГ\n"
        f"Например: <code>{week.strftime('%d.%m.%Y')}</code>",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="Завтра", callback_data=f"hwd:{tomorrow.isoformat()}"),
            InlineKeyboardButton(text="Через неделю", callback_data=f"hwd:{week.isoformat()}"),
        ]]),
    )


def _parse_date(text: str) -> date | None:
    for fmt in ("%d.%m.%Y", "%d.%m.%y", "%d/%m/%Y", "%Y-%m-%d", "%d-%m-%Y"):
        try:
            return datetime.strptime(text.strip(), fmt).date()
        except ValueError:
            continue
    return None


async def _finish_homework(target: Message, state: FSMContext, external_id: int,
                           due: date) -> None:
    data = await state.get_data()
    with session_scope() as db:
        fresh = S.get_user(db, channel=CHANNEL, external_id=external_id)
        result = S.create_homework(
            db, user=fresh, group_names=data.get("groups", []),
            subject_name=data.get("subject", ""), title=data.get("title", ""),
            description=data.get("description", ""), due_date=due,
        )
        role = Role(fresh.role)

    await state.clear()
    icon = "✅" if result.ok else "❌"
    await target.answer(f"{icon} {result.message}", reply_markup=main_menu(role))


@dp.callback_query(F.data.startswith("hwd:"), StateFilter(Flow.hw_due_date))
async def quick_date(callback: CallbackQuery, state: FSMContext):
    due = date.fromisoformat(callback.data.split(":", 1)[1])
    await _finish_homework(callback.message, state, callback.from_user.id, due)
    await callback.answer()


@dp.message(StateFilter(Flow.hw_due_date), F.text)
async def input_due_date(message: Message, state: FSMContext):
    due = _parse_date(message.text)
    if not due:
        await message.answer(
            "❌ Не удалось разобрать дату.\n"
            "Используйте формат ДД.ММ.ГГГГ, например <code>25.06.2026</code>"
        )
        return
    await _finish_homework(message, state, message.from_user.id, due)


# ══════════════════════════════════════════════════════════════════
#  МАТЕРИАЛЫ, ПРОФИЛЬ, СПРАВКА
# ══════════════════════════════════════════════════════════════════

@dp.callback_query(F.data == "materials")
@dp.message(Command("materials"))
async def show_materials(callback: CallbackQuery):
    user = await _require_user(callback)
    if not user:
        return
    with session_scope() as db:
        fresh = S.get_user(db, channel=CHANNEL, external_id=callback.from_user.id)
        rows = S.list_materials(db, user=fresh)
        group_name = fresh.group.name if fresh.group else None
        items = [
            (m.title, m.material_type,
             m.subject.name if m.subject else None,
             len(S.get_attachments(db, parent_type="material", parent_id=m.id)))
            for m in rows
        ]

    if not items:
        await callback.message.answer(
            D.header("Учебные материалы", icon=D.ICONS["materials"])
            + D.empty_state(
                "Материалы пока не добавлены.",
                "Здесь появятся конспекты, методички и файлы к зачётам.",
            ),
            reply_markup=back_button(),
        )
        await callback.answer()
        return

    cards = [
        D.material_card(index=i, title=title, kind=mtype, subject=subject, files=files)
        for i, (title, mtype, subject, files) in enumerate(items, 1)
    ]
    body = D.header("Учебные материалы",
                    f"Группа {group_name}" if group_name else "",
                    D.ICONS["materials"]) + "\n\n" + "\n\n".join(cards)
    body += f"\n\n{D.THIN}\n\nФайлы доступны на сайте системы."
    await _reply(callback.message, body, back_button())
    await callback.answer()


@dp.callback_query(F.data == "profile")
@dp.message(Command("whoami"))
async def show_profile(event: Message | CallbackQuery):
    user = await _require_user(event)
    if not user:
        return
    target = event.message if isinstance(event, CallbackQuery) else event

    with session_scope() as db:
        fresh = S.get_user(db, channel=CHANNEL, external_id=event.from_user.id)
        p = S.user_profile(db, user=fresh)

    await target.answer(D.profile_screen(p), reply_markup=back_button())
    if isinstance(event, CallbackQuery):
        await event.answer()


@dp.callback_query(F.data == "help")
@dp.message(Command("help"))
async def show_help(event: Message | CallbackQuery):
    target = event.message if isinstance(event, CallbackQuery) else event
    await target.answer(D.help_screen(settings.VAPID_CONTACT_EMAIL),
                        reply_markup=back_button())
    if isinstance(event, CallbackQuery):
        await event.answer()


@dp.callback_query(F.data == "menu")
@dp.message(Command("menu"))
async def show_menu(event: Message | CallbackQuery, state: FSMContext):
    await state.clear()
    user = await _require_user(event)
    if not user:
        return
    target = event.message if isinstance(event, CallbackQuery) else event
    with session_scope() as db:
        fresh = S.get_user(db, channel=CHANNEL, external_id=event.from_user.id)
        role = Role(fresh.role)
    await target.answer("Главное меню", reply_markup=main_menu(role))
    if isinstance(event, CallbackQuery):
        await event.answer()


# ══════════════════════════════════════════════════════════════════
#  РАСПИСАНИЕ
# ══════════════════════════════════════════════════════════════════

def schedule_menu() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="Сегодня", callback_data="sch:today"),
         InlineKeyboardButton(text="Завтра", callback_data="sch:tomorrow")],
        [InlineKeyboardButton(text="Неделя", callback_data="sch:week"),
         InlineKeyboardButton(text="Сейчас и дальше", callback_data="sch:now")],
        [InlineKeyboardButton(text="📆 Другой день", callback_data="sch:pick"),
         InlineKeyboardButton(text="🎓 Сессия", callback_data="sch:exams")],
        [InlineKeyboardButton(text="🔍 Другая группа", callback_data="sch:findg"),
         InlineKeyboardButton(text="🔍 Преподаватель", callback_data="sch:findt")],
        [InlineKeyboardButton(text="⭐ Мои расписания", callback_data="watches")],
        [InlineKeyboardButton(text="◀️ В меню", callback_data="menu")],
    ])


def schedule_back() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="◀️ К расписанию", callback_data="schedule"),
         InlineKeyboardButton(text="Меню", callback_data="menu")],
    ])


async def _schedule_target(event: Message | CallbackQuery):
    """
    Чьё расписание показывать. При невозможности сам отвечает
    пользователю и возвращает None.
    """
    target = event.message if isinstance(event, CallbackQuery) else event
    with session_scope() as db:
        user = S.get_user(db, channel=CHANNEL, external_id=event.from_user.id)
        if not user:
            await target.answer("Отправьте /start для входа")
            return None
        outcome = SCH.target_for_user(user, db)

    if isinstance(outcome, SCH.Problem):
        await target.answer(D.empty_state(outcome.message, outcome.hint),
                            reply_markup=back_button())
        return None
    return outcome


async def _schedule_reply(event: Message | CallbackQuery, text: str) -> None:
    target = event.message if isinstance(event, CallbackQuery) else event
    await _reply(target, text, schedule_back())
    if isinstance(event, CallbackQuery):
        await event.answer()


@dp.callback_query(F.data == "schedule")
@dp.message(Command("schedule"))
async def show_schedule_menu(event: Message | CallbackQuery):
    target = await _schedule_target(event)
    if target is None:
        return
    where = event.message if isinstance(event, CallbackQuery) else event
    await where.answer(
        D.header("Расписание", target.title, D.ICONS["calendar"])
        + "\n\nВыберите период.",
        reply_markup=schedule_menu(),
    )
    if isinstance(event, CallbackQuery):
        await event.answer()


def day_nav(day: date) -> InlineKeyboardMarkup:
    """
    Стрелки листания дней.

    Без них посмотреть послезавтра можно было только набрав дату
    руками, хотя это самое частое продолжение просмотра.
    """
    today = clock.local_today()
    rows = [[
        InlineKeyboardButton(text="‹ Пред.",
                             callback_data=f"schd:{day - timedelta(days=1)}"),
        InlineKeyboardButton(text="След. ›",
                             callback_data=f"schd:{day + timedelta(days=1)}"),
    ]]
    row = [InlineKeyboardButton(text="📆 Дата", callback_data="sch:pick")]
    if day != today:
        row.insert(0, InlineKeyboardButton(text="Сегодня",
                                           callback_data="sch:today"))
    rows.append(row)
    rows.append([InlineKeyboardButton(text="◀️ К расписанию",
                                      callback_data="schedule"),
                 InlineKeyboardButton(text="Меню", callback_data="menu")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def _show_date(event: Message | CallbackQuery, day: date) -> None:
    target = await _schedule_target(event)
    if target is None:
        return
    try:
        lessons = await SCH.lessons_for_day(target, day)
    except RuzUnavailableError as exc:
        await _schedule_reply(event, SV.unavailable_screen(exc.reason))
        return
    where = event.message if isinstance(event, CallbackQuery) else event
    # Строки университетской системы сворачиваются в пары: у одного
    # занятия бывает три подгруппы, и тремя блоками подряд оно
    # выглядит как три разные пары
    from app.services import schedule_data as SD

    await _reply(where,
                 SV.day_from_lessons(SD.collapse(lessons), day,
                                     subtitle=target.title),
                 day_nav(day))
    if isinstance(event, CallbackQuery):
        await event.answer()


async def _show_day(event: Message | CallbackQuery, offset: int) -> None:
    await _show_date(event, clock.local_today() + timedelta(days=offset))


@dp.callback_query(F.data.startswith("schd:"))
async def show_day_by_callback(callback: CallbackQuery):
    day = SV.parse_user_date(callback.data.split(":", 1)[1],
                             clock.local_today())
    if day is None:
        await callback.answer("Не удалось разобрать дату")
        return
    await _show_date(callback, day)


@dp.callback_query(F.data == "sch:pick")
async def ask_schedule_date(callback: CallbackQuery, state: FSMContext):
    await state.set_state(Flow.sch_date)
    await callback.message.answer(
        D.header("Расписание на дату", "", D.ICONS["calendar"])
        + "\n\nНапишите день — как удобно:\n"
        f"{D.BULLET} 12.05 или 12.05.2026\n"
        f"{D.BULLET} 12 мая\n"
        f"{D.BULLET} в пятницу\n"
        f"{D.BULLET} послезавтра\n\nОтмена — /cancel",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="◀️ Назад", callback_data="schedule")]]),
    )
    await callback.answer()


@dp.message(Flow.sch_date)
async def receive_schedule_date(message: Message, state: FSMContext):
    day = SV.parse_user_date(message.text or "", clock.local_today())
    if day is None:
        await message.answer(
            "Не понял дату. Примеры: 12.05, 12 мая, в пятницу, послезавтра.\n"
            "Отмена — /cancel")
        return
    await state.clear()
    await _show_date(message, day)


@dp.message(Command("app"))
async def show_miniapp(message: Message):
    """Ссылка на мини-приложение отдельной командой."""
    button = webapp_button()
    if not button:
        await message.answer(
            "Мини-приложение пока не подключено: для него нужен адрес "
            "по https. Задайте PUBLIC_BASE_URL в файле .env.")
        return
    await message.answer(
        D.header("Приложение", "Всё то же, но удобнее", D.ICONS["calendar"])
        + "\n\nЗадания, расписание и материалы — в одном окне, "
          "без ввода пароля.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [button],
            [InlineKeyboardButton(text="◀️ В меню", callback_data="menu")]]),
    )


@dp.message(Command("day"))
async def show_day_command(message: Message, state: FSMContext):
    """
    /day 12.05 — сразу, /day — с вопросом о дате.
    """
    argument = (message.text or "").partition(" ")[2].strip()
    if not argument:
        await state.set_state(Flow.sch_date)
        await message.answer(
            "На какой день показать расписание?\n"
            "Например: 12.05, 12 мая, в пятницу, послезавтра.\n\n"
            "Отмена — /cancel")
        return
    day = SV.parse_user_date(argument, clock.local_today())
    if day is None:
        await message.answer(
            "Не понял дату. Примеры: /day 12.05, /day 12 мая, /day в пятницу")
        return
    await _show_date(message, day)


@dp.callback_query(F.data == "sch:today")
@dp.message(Command("today"))
async def show_today(event: Message | CallbackQuery):
    await _show_day(event, 0)


@dp.callback_query(F.data == "sch:tomorrow")
@dp.message(Command("tomorrow"))
async def show_tomorrow(event: Message | CallbackQuery):
    await _show_day(event, 1)


@dp.callback_query(F.data == "sch:week")
@dp.message(Command("week"))
async def show_week(event: Message | CallbackQuery):
    target = await _schedule_target(event)
    if target is None:
        return
    try:
        monday, lessons = await SCH.lessons_for_week(target, clock.local_today())
    except RuzUnavailableError as exc:
        await _schedule_reply(event, SV.unavailable_screen(exc.reason))
        return
    from app.services import schedule_data as SD

    await _schedule_reply(
        event, SV.week_from_lessons(SD.collapse(lessons), monday,
                                    subtitle=target.title))


@dp.callback_query(F.data == "sch:now")
@dp.message(Command("now"))
async def show_now(event: Message | CallbackQuery):
    target = await _schedule_target(event)
    if target is None:
        return
    moment = clock.naive_local_now()
    try:
        lessons = await SCH.lessons_ahead(target, moment.date())
    except RuzUnavailableError as exc:
        await _schedule_reply(event, SV.unavailable_screen(exc.reason))
        return
    await _schedule_reply(
        event, SV.now_next_screen(lessons, moment, subtitle=target.title))


@dp.callback_query(F.data == "sch:exams")
@dp.message(Command("exams"))
async def show_exams(event: Message | CallbackQuery):
    """
    Сессия.

    Экзамены приходят тем же потоком, что и пары, — отличаются
    только видом занятия. Отдельным экраном они нужны потому, что
    ищут их иначе: не «что сегодня», а «сколько осталось».
    """
    target = await _schedule_target(event)
    if target is None:
        return
    from app.services import watch_service as WS

    try:
        items = await WS.exams_for(target.kind, target.ruz_id)
    except RuzUnavailableError as exc:
        await _schedule_reply(event, SV.unavailable_screen(exc.reason))
        return
    await _schedule_reply(event, SV.exams_screen(items, subtitle=target.title))


@dp.callback_query(F.data.in_({"sch:findg", "sch:findt"}))
async def ask_schedule_query(callback: CallbackQuery, state: FSMContext):
    looking_for_group = callback.data == "sch:findg"
    await state.set_state(Flow.sch_group if looking_for_group else Flow.sch_teacher)
    prompt = ("Введите название группы, например БАиА25-1.\nДостаточно части названия."
              if looking_for_group else "Введите фамилию преподавателя.")
    await callback.message.answer(
        prompt + "\n\nОтмена — /cancel",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="◀️ Назад", callback_data="schedule")]]),
    )
    await callback.answer()


async def _search_and_offer(message: Message, state: FSMContext, kind: str) -> None:
    query = (message.text or "").strip()
    if len(query) < 2:
        await message.answer("Слишком короткий запрос, нужно хотя бы два символа",
                             reply_markup=cancel_button())
        return
    await state.clear()

    try:
        found = (await SCH.search_groups(query) if kind == "group"
                 else await SCH.search_teachers(query))
    except RuzUnavailableError as exc:
        await _reply(message, SV.unavailable_screen(exc.reason), schedule_back())
        return

    if not found:
        await message.answer(
            D.empty_state("Ничего не нашлось",
                          "Проверьте написание или введите часть названия."),
            reply_markup=schedule_back(),
        )
        return

    prefix = "schg" if kind == "group" else "scht"
    rows = [[InlineKeyboardButton(text=item["name"][:60],
                                  callback_data=f"{prefix}:{item['id']}")]
            for item in found if item.get("id") and item.get("name")]
    rows.append([InlineKeyboardButton(text="◀️ К расписанию",
                                      callback_data="schedule")])
    await message.answer("Выберите из найденного:",
                         reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))


@dp.message(StateFilter(Flow.sch_group), F.text)
async def input_schedule_group(message: Message, state: FSMContext):
    await _search_and_offer(message, state, "group")


@dp.message(StateFilter(Flow.sch_teacher), F.text)
async def input_schedule_teacher(message: Message, state: FSMContext):
    await _search_and_offer(message, state, "person")


@dp.callback_query(F.data.startswith(("schg:", "scht:")))
async def show_found_schedule(callback: CallbackQuery):
    prefix, _, ruz_id = callback.data.partition(":")
    kind = "group" if prefix == "schg" else "teacher"
    target = SCH.Target(kind, ruz_id, "")
    try:
        monday, lessons = await SCH.lessons_for_week(target, clock.local_today())
    except RuzUnavailableError as exc:
        await _reply(callback.message, SV.unavailable_screen(exc.reason),
                     schedule_back())
        await callback.answer()
        return

    # Название доезжает сюда только идентификатором — берём из занятий
    title = ""
    for item in lessons:
        title = (item.get("group") if kind == "group" else item.get("teacher")) or ""
        if title:
            break

    # Найденное расписание почти всегда хотят не посмотреть один раз,
    # а оставить у себя: своя группа, поток военной подготовки,
    # соседняя группа перед сессией
    keep = InlineKeyboardButton(
        text=("⭐ Это моя группа" if kind == "group" else "⭐ Следить за расписанием"),
        callback_data=f"schkeep:{kind}:{ruz_id}",
    )
    markup = InlineKeyboardMarkup(inline_keyboard=[
        [keep],
        [InlineKeyboardButton(text="◀️ К расписанию", callback_data="schedule"),
         InlineKeyboardButton(text="Меню", callback_data="menu")],
    ])

    await _reply(callback.message, SV.week_screen(lessons, monday, subtitle=title),
                 markup)
    await callback.answer()


@dp.callback_query(F.data.startswith("schkeep:"))
async def keep_schedule(callback: CallbackQuery):
    """Добавляет найденное расписание в список и делает его основным."""
    _, kind, ruz_id = callback.data.split(":", 2)
    name = callback.from_user.full_name or "Пользователь"

    with session_scope() as db:
        user = S.get_user(db, channel=CHANNEL, external_id=callback.from_user.id)
        if user is None:
            user = S.register_open(db, channel=CHANNEL,
                                   external_id=callback.from_user.id,
                                   display_name=name)
        if kind == "group":
            result = S.set_group_by_ruz(db, user=user, ruz_id=ruz_id)
        else:
            from app.services import watch_service as WS
            try:
                watch = WS.add_watch(db, user, kind="teacher", ruz_id=ruz_id,
                                     title=user.display_name or "Преподаватель")
                WS.set_primary(db, user.id, watch.id)
                result = S.Result.success("Расписание добавлено")
            except WS.WatchError as exc:
                result = S.Result.failure(exc.message)
        role = Role(user.role)

    if not result.ok:
        await callback.answer(result.message, show_alert=True)
        return

    await callback.answer("Готово")
    await callback.message.answer(f"✅ {result.message}", reply_markup=main_menu(role))


@dp.callback_query(F.data == "watches")
@dp.message(Command("watches"))
async def show_watches(event: Message | CallbackQuery):
    """
    Список расписаний, за которыми следит человек.

    Отписка живёт здесь, а не под каждым сообщением рассылки:
    кнопка «отписаться» в каждом утреннем сообщении превращает
    полезную рассылку в назойливую.
    """
    where = event.message if isinstance(event, CallbackQuery) else event
    with session_scope() as db:
        user = S.get_user(db, channel=CHANNEL, external_id=event.from_user.id)
        if user is None:
            await where.answer("Отправьте /start")
            return
        items = S.list_watches(db, user=user)

    if not items:
        await where.answer(
            D.empty_state("Расписаний пока нет",
                          "Найдите свою группу — она появится в списке."),
            reply_markup=schedule_menu())
        if isinstance(event, CallbackQuery):
            await event.answer()
        return

    lines = [D.header("Мои расписания", "", D.ICONS["calendar"]), ""]
    rows = []
    for item in items:
        mark = "⭐ " if item["is_primary"] else ""
        bell = "🔔" if item["notify"] else "🔕"
        lines.append(f"{mark}{item['title']} {bell}")
        if item["subtitle"]:
            lines.append(f"   {item['subtitle']}")
        rows.append([
            InlineKeyboardButton(text=f"{bell} {item['title'][:20]}",
                                 callback_data=f"wbell:{item['id']}"),
            InlineKeyboardButton(text="✕", callback_data=f"wdrop:{item['id']}"),
        ])
    rows.append([InlineKeyboardButton(text="➕ Добавить", callback_data="sch:findg")])
    rows.append([InlineKeyboardButton(text="Меню", callback_data="menu")])

    await _reply(where, "\n".join(lines),
                 InlineKeyboardMarkup(inline_keyboard=rows))
    if isinstance(event, CallbackQuery):
        await event.answer()


@dp.callback_query(F.data.startswith("wdrop:"))
async def drop_watch(callback: CallbackQuery):
    watch_id = int(callback.data.split(":", 1)[1])
    with session_scope() as db:
        user = S.get_user(db, channel=CHANNEL, external_id=callback.from_user.id)
        result = S.drop_watch(db, user=user, watch_id=watch_id) if user \
            else S.Result.failure("Отправьте /start")
    await callback.answer(result.message, show_alert=not result.ok)
    if result.ok:
        await show_watches(callback)


@dp.callback_query(F.data.startswith("wbell:"))
async def switch_watch_notify(callback: CallbackQuery):
    """Утренняя рассылка и сообщения о переносах — по каждой цели отдельно."""
    from app.services import watch_service as WS

    watch_id = int(callback.data.split(":", 1)[1])
    with session_scope() as db:
        user = S.get_user(db, channel=CHANNEL, external_id=callback.from_user.id)
        if user is None:
            await callback.answer("Отправьте /start", show_alert=True)
            return
        current = next((x for x in WS.list_watches(db, user.id)
                        if x.id == watch_id), None)
        if current is None:
            await callback.answer("Расписание не найдено", show_alert=True)
            return
        try:
            updated = WS.set_notify(db, user.id, watch_id, not current.notify)
        except WS.WatchError as exc:
            await callback.answer(exc.message, show_alert=True)
            return
        enabled = updated.notify

    await callback.answer("Уведомления включены" if enabled
                          else "Уведомления выключены")
    await show_watches(callback)


@dp.message(Command("digest_on"))
async def cmd_digest_on(message: Message):
    await _set_digest(message, True)


@dp.message(Command("digest_off"))
async def cmd_digest_off(message: Message):
    await _set_digest(message, False)


async def _set_digest(message: Message, enabled: bool) -> None:
    """Подписка на утреннюю рассылку расписания."""
    with session_scope() as db:
        user = S.get_user(db, channel=CHANNEL, external_id=message.from_user.id)
        if not user:
            await message.answer("Отправьте /start для входа")
            return
        result = S.set_morning_digest(db, user=user, enabled=enabled)
    await message.answer(f"✅ {result.message}", reply_markup=back_button())


# ══════════════════════════════════════════════════════════════════
#  ВОПРОСЫ К ЗАДАНИЯМ
# ══════════════════════════════════════════════════════════════════

@dp.callback_query(F.data == "questions")
@dp.message(Command("questions"))
async def show_questions(event: Message | CallbackQuery):
    """
    Очередь проверки: вопросы, которые группа ещё не видит.

    Открывается старосте и преподавателю — тем, кто на вопросы
    и отвечает. Остальным показывать нечего, и это не ошибка.
    """
    where = event.message if isinstance(event, CallbackQuery) else event
    with session_scope() as db:
        user = S.get_user(db, channel=CHANNEL, external_id=event.from_user.id)
        if not user:
            await where.answer("Отправьте /start")
            return
        items = S.pending_comments(db, user=user)

    if not items:
        await where.answer(
            D.header("Вопросы к заданиям", "", D.ICONS["homework"])
            + "\n\n" + D.empty_state(
                "Непроверенных вопросов нет",
                "Новые появятся здесь, как только их зададут."),
            reply_markup=back_button())
        if isinstance(event, CallbackQuery):
            await event.answer()
        return

    for item in items[:10]:
        text = (
            f"<b>{item['homework_title']}</b>\n"
            f"{item['group_name'] or ''}\n\n"
            f"{item['author_name'] or 'Обучающийся'}:\n{item['text']}"
        )
        await where.answer(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="✅ Опубликовать",
                                 callback_data=f"cok:{item['id']}"),
            InlineKeyboardButton(text="✕ Отклонить",
                                 callback_data=f"cno:{item['id']}"),
        ]]))

    if len(items) > 10:
        await where.answer(f"…и ещё {len(items) - 10}. "
                           f"Остальные — в приложении.")
    if isinstance(event, CallbackQuery):
        await event.answer()


@dp.callback_query(F.data.startswith(("cok:", "cno:")))
async def decide_question(callback: CallbackQuery):
    approve = callback.data.startswith("cok:")
    comment_id = int(callback.data.split(":", 1)[1])

    with session_scope() as db:
        user = S.get_user(db, channel=CHANNEL, external_id=callback.from_user.id)
        result = (S.decide_comment(db, user=user, comment_id=comment_id,
                                   approve=approve)
                  if user else S.Result.failure("Отправьте /start"))

    await callback.answer(result.message, show_alert=not result.ok)
    if result.ok:
        # Разобранный вопрос убираем с глаз: кнопки под ним больше
        # ничего не значат, а сообщение остаётся в переписке
        with contextlib.suppress(Exception):
            await callback.message.edit_reply_markup(reply_markup=None)
        with contextlib.suppress(Exception):
            await callback.message.edit_text(
                callback.message.html_text
                + ("\n\n✅ Опубликовано" if approve else "\n\n✕ Отклонено"))


@dp.message(Command("questions_on"))
async def cmd_questions_on(message: Message):
    await _set_question_notify(message, True)


@dp.message(Command("questions_off"))
async def cmd_questions_off(message: Message):
    await _set_question_notify(message, False)


async def _set_question_notify(message: Message, enabled: bool) -> None:
    """
    Уведомления о новых вопросах.

    Выключатель обязателен: у старосты активной группы это десяток
    сообщений в день, и без него он отключит бота целиком.
    """
    with session_scope() as db:
        user = S.get_user(db, channel=CHANNEL, external_id=message.from_user.id)
        if not user:
            await message.answer("Отправьте /start для входа")
            return
        result = S.set_comment_notify(db, user=user, enabled=enabled)
    await message.answer(f"✅ {result.message}", reply_markup=back_button())


@dp.message(Command("cancel"))
async def cmd_cancel(message: Message, state: FSMContext):
    if await state.get_state():
        await state.clear()
        await message.answer("Действие отменено", reply_markup=back_button())
    else:
        await message.answer("Нечего отменять", reply_markup=back_button())


@dp.message(Command("delete_my_data"))
async def cmd_delete_data(message: Message, state: FSMContext):
    await state.clear()
    user = await _require_user(message)
    if not user:
        return
    await message.answer(
        "⚠️ <b>Удаление персональных данных</b>\n\n"
        "Будут удалены: имя, идентификатор, привязка к группе.\n"
        "Учебные материалы сохранятся без привязки к вам.\n\n"
        "Действие необратимо. Подтверждаете?",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="Да, удалить", callback_data="erase:confirm")],
            [InlineKeyboardButton(text="Отмена", callback_data="menu")],
        ]),
    )


@dp.callback_query(F.data == "erase:confirm")
async def confirm_erase(callback: CallbackQuery):
    with session_scope() as db:
        fresh = S.get_user(db, channel=CHANNEL, external_id=callback.from_user.id)
        if not fresh:
            await callback.answer("Данные уже удалены", show_alert=True)
            return
        result = S.erase_user_data(db, user=fresh)
    await callback.message.answer(("✅ " if result.ok else "❌ ") + result.message)
    await callback.answer()


# ══════════════════════════════════════════════════════════════════
#  СТРУКТУРА УНИВЕРСИТЕТА
# ══════════════════════════════════════════════════════════════════

@dp.message(Command("structure"))
async def cmd_structure(message: Message):
    from app import fa_structure as FA

    st = FA.stats()
    lines = [
        f"🏛 <b>{FA.UNIVERSITY['short_name']}</b>",
        f"<i>Основан в {FA.UNIVERSITY['founded']} году</i>", "",
        f"📍 {FA.UNIVERSITY['address']}", "",
        f"Факультетов: <b>{st['faculties']}</b>",
        f"Кафедр: <b>{st['departments']}</b>",
        f"Филиалов: <b>{st['branches']}</b>",
        f"Колледжей: <b>{st['colleges']}</b>", "",
        "<b>Факультеты</b>",
    ]
    for f in FA.FACULTIES:
        lines.append(f"<code>{f['code']}</code> — {f['name']}")
    lines += ["", "Подробнее: /faculty КОД, например <code>/faculty ff</code>"]
    await _reply(message, "\n".join(lines))


@dp.message(Command("faculty"))
async def cmd_faculty(message: Message):
    from app import fa_structure as FA

    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2:
        codes = ", ".join(f["code"] for f in FA.FACULTIES)
        await message.answer(f"Укажите код факультета.\nДоступные: <code>{codes}</code>",
                         reply_markup=back_button())
        return

    fac = FA.FACULTY_BY_CODE.get(parts[1].strip().lower())
    if not fac:
        await message.answer("Факультет не найден. Список: /structure",
                         reply_markup=back_button())
        return

    lines = [f"🏛 <b>{fac['name']}</b>", f"<i>{fac['short']}</i>", ""]
    if fac.get("address"):
        lines.append(f"📍 {fac['address']}")
    if fac.get("email"):
        lines.append(f"✉️ {fac['email']}")
    lines += ["", f"<b>Кафедры ({len(fac['departments'])})</b>"]
    for d in fac["departments"]:
        lines.append(f"{'🤝' if d.get('base') else '•'} {d['name']}")
    lines += ["", "🤝 — базовая кафедра с компанией-партнёром"]
    await _reply(message, "\n".join(lines))


# ══════════════════════════════════════════════════════════════════
#  АДМИНИСТРИРОВАНИЕ
# ══════════════════════════════════════════════════════════════════

@dp.callback_query(F.data == "admin")
async def admin_panel(callback: CallbackQuery):
    user = await _require_user(callback)
    if not user:
        return
    with session_scope() as db:
        fresh = S.get_user(db, channel=CHANNEL, external_id=callback.from_user.id)
        if Role(fresh.role) < Role.DEPT_ADMIN:
            await callback.answer("Недостаточно прав", show_alert=True)
            return

        from app.models import Group, Homework
        from app.models import User as UserModel
        stats_text = D.admin_screen({
            "groups": db.query(Group).count(),
            "users": db.query(UserModel).filter(
                UserModel.is_anonymized == False).count(),  # noqa: E712
            "homeworks": db.query(Homework).filter(
                Homework.is_deleted == False).count(),  # noqa: E712
        })
    await callback.message.answer(stats_text, reply_markup=admin_menu())
    await callback.answer()


def _parse_name_create(text: str) -> tuple[str, bool]:
    """«НАЗВАНИЕ --create» → (название, нужно ли заводить новую запись)."""
    name = (text or "").strip()
    create = False
    if name.lower().endswith("--create"):
        create = True
        name = name[:-len("--create")].strip()
    return name, create


@dp.message(Command("set_password"))
async def cmd_set_password(message: Message):
    user = await _require_user(message)
    if not user:
        return
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2:
        await message.answer(
            "Использование: <code>/set_password БАиА25-1</code>\n"
            "Для новой группы, которой ещё нет в системе: "
            "<code>/set_password БАиА25-1 --create</code>",
            reply_markup=back_button())
        return

    group_name, create = _parse_name_create(parts[1])

    with session_scope() as db:
        fresh = S.get_user(db, channel=CHANNEL, external_id=message.from_user.id)
        result = S.set_group_password(db, user=fresh, group_name=group_name,
                                      create=create)

    if not result.ok:
        await message.answer(f"❌ {result.message}")
        return
    await message.answer(
        f"✅ {result.message}\n\n"
        f"Группа: <b>{result.data['group_name']}</b>\n"
        f"Пароль: <code>{result.data['password']}</code>\n\n"
        "Передайте пароль старосте. Сообщение стоит удалить после передачи."
    )


@dp.callback_query(F.data == "admin:group_password")
async def btn_group_password(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    await state.set_state(Flow.group_password)
    await callback.message.answer(
        "🔑 Введите название группы.\n\n"
        "Пароль старосты выпускается заново — прежний перестанет "
        "работать. Для новой группы допишите через пробел --create.",
        reply_markup=cancel_button(),
    )


@dp.message(StateFilter(Flow.group_password), F.text)
async def process_group_password(message: Message, state: FSMContext):
    name, create = _parse_name_create(message.text or "")
    with session_scope() as db:
        fresh = S.get_user(db, channel=CHANNEL, external_id=message.from_user.id)
        result = S.set_group_password(db, user=fresh, group_name=name, create=create)

    if not result.ok:
        await message.answer(f"❌ {result.message}", reply_markup=cancel_button())
        return
    await state.clear()
    await message.answer(
        f"✅ {result.message}\n\n"
        f"Группа: <b>{result.data['group_name']}</b>\n"
        f"Пароль: <code>{result.data['password']}</code>\n\n"
        "Передайте пароль старосте. Сообщение стоит удалить после передачи.",
        reply_markup=admin_menu(),
    )


@dp.message(Command("set_teacher_password"))
async def cmd_set_teacher_password(message: Message):
    user = await _require_user(message)
    if not user:
        return
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2:
        await message.answer(
            "Использование: <code>/set_teacher_password ivanov</code> "
            "(логин или полное ФИО)\n"
            "Для нового преподавателя: "
            "<code>/set_teacher_password Иванов Иван Иванович --create</code>",
            reply_markup=back_button())
        return

    name_or_login, create = _parse_name_create(parts[1])

    with session_scope() as db:
        fresh = S.get_user(db, channel=CHANNEL, external_id=message.from_user.id)
        result = S.set_teacher_password(db, user=fresh, name_or_login=name_or_login,
                                        create=create)

    if not result.ok:
        await message.answer(f"❌ {result.message}")
        return
    await message.answer(
        f"✅ {result.message}\n\n"
        f"Преподаватель: <b>{result.data['teacher_name']}</b>\n"
        f"Логин: <code>{result.data['login']}</code>\n"
        f"Пароль: <code>{result.data['password']}</code>\n\n"
        "Передайте пароль преподавателю. Сообщение стоит удалить после передачи."
    )


@dp.callback_query(F.data == "admin:teacher_password")
async def btn_teacher_password(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    await state.set_state(Flow.teacher_password)
    await callback.message.answer(
        "🔑 Введите логин или полное ФИО преподавателя.\n\n"
        "Пароль выпускается заново — прежний перестанет работать. "
        "Для нового преподавателя допишите через пробел --create "
        "(тогда нужно полное ФИО).",
        reply_markup=cancel_button(),
    )


@dp.message(StateFilter(Flow.teacher_password), F.text)
async def process_teacher_password(message: Message, state: FSMContext):
    name_or_login, create = _parse_name_create(message.text or "")
    with session_scope() as db:
        fresh = S.get_user(db, channel=CHANNEL, external_id=message.from_user.id)
        result = S.set_teacher_password(db, user=fresh, name_or_login=name_or_login,
                                        create=create)

    if not result.ok:
        await message.answer(f"❌ {result.message}", reply_markup=cancel_button())
        return
    await state.clear()
    await message.answer(
        f"✅ {result.message}\n\n"
        f"Преподаватель: <b>{result.data['teacher_name']}</b>\n"
        f"Логин: <code>{result.data['login']}</code>\n"
        f"Пароль: <code>{result.data['password']}</code>\n\n"
        "Передайте пароль преподавателю. Сообщение стоит удалить после передачи.",
        reply_markup=admin_menu(),
    )


@dp.message(Command("groups"))
async def cmd_groups(message: Message):
    user = await _require_user(message)
    if not user:
        return
    parts = (message.text or "").split(maxsplit=1)
    query = parts[1] if len(parts) > 1 else ""

    with session_scope() as db:
        fresh = S.get_user(db, channel=CHANNEL, external_id=message.from_user.id)
        if Role(fresh.role) < Role.DEPT_ADMIN:
            await message.answer("Недостаточно прав", reply_markup=back_button())
            return
        if query:
            rows = S.search_groups(db, query=query, limit=30)
        else:
            from app.models import Group
            rows = db.query(Group).order_by(Group.name).limit(30).all()
        items = [(g.name, bool(g.editor_password_hash), g.subscription_active) for g in rows]

    if not items:
        await message.answer("Группы не найдены", reply_markup=back_button())
        return
    lines = [f"👥 <b>Группы ({len(items)})</b>", ""]
    for name, has_pwd, active in items:
        lines.append(f"{'✅' if active else '⛔️'} {name}{'' if has_pwd else ' ⚠️ без пароля'}")
    await _reply(message, "\n".join(lines))


@dp.callback_query(F.data == "admin:groups_list")
async def btn_groups_list(callback: CallbackQuery):
    await callback.answer()
    with session_scope() as db:
        fresh = S.get_user(db, channel=CHANNEL, external_id=callback.from_user.id)
        if not fresh or Role(fresh.role) < Role.DEPT_ADMIN:
            await callback.message.answer("Недостаточно прав", reply_markup=back_button())
            return
        from app.models import Group
        rows = db.query(Group).order_by(Group.name).limit(30).all()
        items = [(g.name, bool(g.editor_password_hash), g.subscription_active) for g in rows]

    if not items:
        await callback.message.answer("Группы не найдены", reply_markup=admin_menu())
        return
    lines = [f"👥 <b>Группы ({len(items)})</b>", ""]
    for name, has_pwd, active in items:
        lines.append(f"{'✅' if active else '⛔️'} {name}{'' if has_pwd else ' ⚠️ без пароля'}")
    await callback.message.answer("\n".join(lines), reply_markup=admin_menu())


# ══════════════════════════════════════════════════════════════════
#  ИМПОРТ ГРУПП И ПРЕПОДАВАТЕЛЕЙ ИЗ EXCEL
# ══════════════════════════════════════════════════════════════════
#
# Для деканата: список групп факультета — не из автосинхронизации
# с ruz.fa.ru (та иногда путает похожие/переименованные направления),
# а из собственного, заведомо точного списка. Столбец A — названия,
# остальное не читается. Файлом — только в Telegram: MAX не умеет
# ни принимать, ни отправлять файлы (см. app/bots/commands.py), там
# у преподавателей остаётся только текстовый список.

def _read_column_a_names(content: bytes, header_words: set[str]) -> list[str]:
    """
    Достаёт значения из столбца A первого листа книги.

    Первая ячейка пропускается, если похожа на заголовок таблицы
    (слово из header_words), а не на само значение — так не нужно
    заранее знать, есть ли в файле шапка. Пустые ячейки и повторы
    отбрасываются, порядок не важен — дальше значения всё равно
    сортируются в отчёте.
    """
    import io

    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    ws = wb.worksheets[0]

    names: list[str] = []
    seen: set[str] = set()
    for row_index, row in enumerate(ws.iter_rows(min_col=1, max_col=1, values_only=True)):
        value = row[0]
        if value is None:
            continue
        name = str(value).strip()
        if not name:
            continue
        if row_index == 0 and name.lower() in header_words:
            continue
        if name not in seen:
            seen.add(name)
            names.append(name)
    return names


def _read_group_names_from_xlsx(content: bytes) -> list[str]:
    """Достаёт названия групп из столбца A."""
    return _read_column_a_names(content, {"группа", "группы", "название", "name", "group"})


def _read_teacher_names_from_xlsx(content: bytes) -> list[str]:
    """Достаёт ФИО преподавателей из столбца A."""
    return _read_column_a_names(content, {
        "фио", "преподаватель", "преподаватели", "имя", "название", "name", "teacher",
    })


async def _start_groups_import(state: FSMContext, external_id: int, answer) -> None:
    with session_scope() as db:
        fresh = S.get_user(db, channel=CHANNEL, external_id=external_id)
        if not fresh or Role(fresh.role) < Role.DEPT_ADMIN:
            await answer("Недостаточно прав", reply_markup=back_button())
            return

    await state.set_state(Flow.groups_upload)
    await answer(
        "📥 <b>Импорт групп из Excel</b>\n\n"
        "Пришлите файл .xlsx со списком групп в столбце A — "
        "по одному названию в строке. Остальные столбцы не читаются.\n\n"
        "Каждой группе из списка будет выпущен новый пароль старосты — "
        "в том числе тем, у кого он уже есть (прежний перестанет "
        "работать). Группы, которых ещё нет в системе, будут заведены.",
        reply_markup=cancel_button(),
    )


@dp.message(Command("import_groups"))
async def cmd_import_groups(message: Message, state: FSMContext):
    user = await _require_user(message)
    if not user:
        return
    await _start_groups_import(state, message.from_user.id, message.answer)


@dp.callback_query(F.data == "admin:import_groups")
async def btn_import_groups(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    await _start_groups_import(state, callback.from_user.id, callback.message.answer)


@dp.message(StateFilter(Flow.groups_upload), F.document)
async def receive_groups_file(message: Message, state: FSMContext):
    doc = message.document
    filename = doc.file_name or ""
    if not filename.lower().endswith(".xlsx"):
        await message.answer(
            "Нужен файл в формате .xlsx (Excel). Пришлите таблицу с "
            "названиями групп в столбце A.",
            reply_markup=cancel_button(),
        )
        return

    file = await bot.get_file(doc.file_id)
    buffer = await bot.download_file(file.file_path)
    try:
        names = _read_group_names_from_xlsx(buffer.read())
    except Exception as exc:
        log.warning("Не удалось прочитать файл импорта групп",
                    error=str(exc)[:200], user_id=message.from_user.id)
        await message.answer(
            "❌ Не удалось прочитать файл. Убедитесь, что это настоящий "
            ".xlsx (а не переименованный .xls или .csv), и попробуйте снова.",
            reply_markup=cancel_button(),
        )
        return

    if not names:
        await message.answer(
            "В столбце A не нашлось ни одного названия. Проверьте файл "
            "и пришлите заново.",
            reply_markup=cancel_button(),
        )
        return

    await state.update_data(names=names)
    preview = ", ".join(names[:15])
    more = f" и ещё {len(names) - 15}" if len(names) > 15 else ""
    await message.answer(
        f"Найдено названий: <b>{len(names)}</b>\n{preview}{more}\n\n"
        "⚠️ Прежние пароли старост всех перечисленных групп перестанут "
        "работать сразу — вместо них будут выданы новые. Продолжить?",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="✅ Выдать пароли", callback_data="gimp:confirm"),
            InlineKeyboardButton(text="Отмена", callback_data="gimp:cancel"),
        ]]),
    )


@dp.callback_query(F.data == "gimp:cancel", StateFilter(Flow.groups_upload))
async def cancel_groups_import(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    await callback.message.answer("Отменено", reply_markup=back_button())
    await callback.answer()


@dp.callback_query(F.data == "gimp:confirm", StateFilter(Flow.groups_upload))
async def confirm_groups_import(callback: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    names: list[str] = data.get("names", [])
    await state.clear()
    if not names:
        await callback.answer("Список потерян, начните заново: /import_groups",
                              show_alert=True)
        return

    await callback.answer()
    await callback.message.answer(f"⏳ Обрабатываю {len(names)} групп...")

    from app.services.sync_service import build_workbook, sync_group_names

    with session_scope() as db:
        fresh = S.get_user(db, channel=CHANNEL, external_id=callback.from_user.id)
        if Role(fresh.role) < Role.DEPT_ADMIN:
            await callback.message.answer("Недостаточно прав")
            return
        result = sync_group_names(db, names, reissue_passwords=True)
        S.write_audit(
            db, action="bot_groups_import", user=fresh,
            detail=f"групп в списке: {len(names)}, "
                   f"создано: {result.groups_created}, "
                   f"обновлено: {result.groups_updated}",
        )
        db.commit()
        workbook_bytes = build_workbook(result) if result.group_rows else None

    lines = [
        "✅ <b>Импорт завершён</b>",
        f"Создано: {result.groups_created}",
        f"Обновлено: {result.groups_updated}",
    ]
    if result.skipped:
        lines.append(f"⚠️ Пропущено из-за ошибок: {result.skipped}")
    if result.errors:
        lines.append("")
        lines.extend(result.errors[:5])
    await _reply(callback.message, "\n".join(lines))

    if workbook_bytes:
        await callback.message.answer_document(
            BufferedInputFile(workbook_bytes, filename="пароли_групп.xlsx"),
            caption="Пароли старост. Файл нигде больше не хранится в открытом "
                    "виде — сохраните его в надёжном месте.",
        )


# ══════════════════════════════════════════════════════════════════
#  ИМПОРТ ПРЕПОДАВАТЕЛЕЙ ПО СПИСКУ ФИО
# ══════════════════════════════════════════════════════════════════
#
# Список ФИО от деканата — не автосинхронизация с ruz.fa.ru (та заводит
# препода, только когда он встретился в чьём-то расписании, и не трогает
# пароль существующего). Текстовый ввод остаётся основным — он нужен
# и в MAX, а там нет ни приёма, ни отправки файлов (см. app/bots/
# max_bot.py, app/bots/commands.py). В Telegram к нему добавлен файл
# .xlsx — тот же сценарий, что и у /import_groups, для тех же таблиц
# из деканата, только с ФИО вместо названий групп.

def _parse_teacher_names(text: str) -> list[str]:
    names: list[str] = []
    seen: set[str] = set()
    for piece in re.split(r"[,\n]+", text):
        name = piece.strip()
        if not name or name in seen:
            continue
        seen.add(name)
        names.append(name)
    return names


async def _start_teachers_import(state: FSMContext, external_id: int, answer) -> None:
    with session_scope() as db:
        fresh = S.get_user(db, channel=CHANNEL, external_id=external_id)
        if not fresh or Role(fresh.role) < Role.DEPT_ADMIN:
            await answer("Недостаточно прав", reply_markup=back_button())
            return

    await state.set_state(Flow.teachers_import)
    await answer(
        "📥 <b>Импорт преподавателей</b>\n\n"
        "Пришлите список ФИО — по одному в строке или через запятую. "
        "Или файлом .xlsx со списком в столбце A — как для групп.\n\n"
        "Каждому будет выпущен новый пароль — в том числе тем, у кого он "
        "уже есть (прежний перестанет работать). Кого ещё нет в системе — "
        "заведём.",
        reply_markup=cancel_button(),
    )


@dp.message(Command("import_teachers"))
async def cmd_import_teachers(message: Message, state: FSMContext):
    user = await _require_user(message)
    if not user:
        return
    await _start_teachers_import(state, message.from_user.id, message.answer)


@dp.callback_query(F.data == "admin:import_teachers")
async def btn_import_teachers(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    await _start_teachers_import(state, callback.from_user.id, callback.message.answer)


async def _preview_teachers_import(message: Message, state: FSMContext,
                                   names: list[str]) -> None:
    """Общий хвост для текстового ввода и файла: показ списка и подтверждение."""
    await state.update_data(names=names)
    preview = ", ".join(names[:15])
    more = f" и ещё {len(names) - 15}" if len(names) > 15 else ""
    await message.answer(
        f"Найдено имён: <b>{len(names)}</b>\n{preview}{more}\n\n"
        "⚠️ Прежние пароли всех перечисленных преподавателей перестанут "
        "работать сразу — вместо них будут выданы новые. Продолжить?",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="✅ Выдать пароли", callback_data="timp:confirm"),
            InlineKeyboardButton(text="Отмена", callback_data="timp:cancel"),
        ]]),
    )


@dp.message(StateFilter(Flow.teachers_import), F.text)
async def receive_teachers_list(message: Message, state: FSMContext):
    names = _parse_teacher_names(message.text or "")
    if not names:
        await message.answer(
            "Не нашлось ни одного имени. Пришлите список заново.",
            reply_markup=cancel_button(),
        )
        return
    await _preview_teachers_import(message, state, names)


@dp.message(StateFilter(Flow.teachers_import), F.document)
async def receive_teachers_file(message: Message, state: FSMContext):
    doc = message.document
    filename = doc.file_name or ""
    if not filename.lower().endswith(".xlsx"):
        await message.answer(
            "Нужен файл в формате .xlsx (Excel) — или пришлите список ФИО "
            "обычным текстом.",
            reply_markup=cancel_button(),
        )
        return

    file = await bot.get_file(doc.file_id)
    buffer = await bot.download_file(file.file_path)
    try:
        names = _read_teacher_names_from_xlsx(buffer.read())
    except Exception as exc:
        log.warning("Не удалось прочитать файл импорта преподавателей",
                    error=str(exc)[:200], user_id=message.from_user.id)
        await message.answer(
            "❌ Не удалось прочитать файл. Убедитесь, что это настоящий "
            ".xlsx (а не переименованный .xls или .csv), и попробуйте снова.",
            reply_markup=cancel_button(),
        )
        return

    if not names:
        await message.answer(
            "В столбце A не нашлось ни одного имени. Проверьте файл "
            "и пришлите заново.",
            reply_markup=cancel_button(),
        )
        return

    await _preview_teachers_import(message, state, names)


@dp.callback_query(F.data == "timp:cancel", StateFilter(Flow.teachers_import))
async def cancel_teachers_import(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    await callback.message.answer("Отменено", reply_markup=back_button())
    await callback.answer()


@dp.callback_query(F.data == "timp:confirm", StateFilter(Flow.teachers_import))
async def confirm_teachers_import(callback: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    names: list[str] = data.get("names", [])
    await state.clear()
    if not names:
        await callback.answer("Список потерян, начните заново: /import_teachers",
                              show_alert=True)
        return

    await callback.answer()
    await callback.message.answer(f"⏳ Обрабатываю {len(names)} преподавателей...")

    from app.services import password_book
    from app.services.sync_service import build_workbook, import_teachers_by_name

    with session_scope() as db:
        fresh = S.get_user(db, channel=CHANNEL, external_id=callback.from_user.id)
        if Role(fresh.role) < Role.DEPT_ADMIN:
            await callback.message.answer("Недостаточно прав")
            return
        result = import_teachers_by_name(db, names)
        S.write_audit(
            db, action="bot_teachers_import", user=fresh,
            detail=f"имён в списке: {len(names)}, "
                   f"создано: {result.teachers_created}, "
                   f"обновлено: {result.teachers_updated}",
        )
        db.commit()
        if result.teacher_rows:
            password_book.record(db, reason="импорт преподавателей (Telegram)",
                                 teachers=result.teacher_rows)
        workbook_bytes = build_workbook(result) if result.teacher_rows else None

    lines = [
        "✅ <b>Импорт завершён</b>",
        f"Создано: {result.teachers_created}",
        f"Обновлено: {result.teachers_updated}",
    ]
    if result.skipped:
        lines.append(f"⚠️ Пропущено из-за ошибок: {result.skipped}")
    if result.errors:
        lines.append("")
        lines.extend(result.errors[:5])
    await _reply(callback.message, "\n".join(lines))

    if workbook_bytes:
        await callback.message.answer_document(
            BufferedInputFile(workbook_bytes, filename="пароли_преподавателей.xlsx"),
            caption="Пароли преподавателей. Файл нигде больше не хранится в "
                    "открытом виде — сохраните его в надёжном месте.",
        )


# ══════════════════════════════════════════════════════════════════
#  МАССОВЫЙ ПЕРЕВЫПУСК ПАРОЛЕЙ
# ══════════════════════════════════════════════════════════════════
# Показать «действующие» пароли нельзя — в базе только необратимый
# отпечаток. Единственный способ — выпустить новые прямо сейчас и
# отдать таблицу. Групп и преподавателей — два отдельных запроса,
# область действия та же, что и у остальных прав пользователя
# (своя кафедра/факультет, суперадминистратору — всё).

@dp.message(Command("export_group_passwords"))
async def cmd_export_group_passwords(message: Message, state: FSMContext):
    user = await _require_user(message)
    if not user:
        return
    await _offer_group_passwords_export(message.from_user.id, message.answer)


@dp.callback_query(F.data == "admin:export_group_passwords")
async def btn_export_group_passwords(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    await _offer_group_passwords_export(callback.from_user.id, callback.message.answer)


async def _offer_group_passwords_export(user_id: int, reply) -> None:
    with session_scope() as db:
        user = S.get_user(db, channel=CHANNEL, external_id=user_id)
        if not user or Role(user.role) < Role.DEPT_ADMIN:
            await reply("Недостаточно прав")
            return
        preview = S.preview_group_passwords_export(db, user=user)
    if not preview.ok:
        await reply(preview.message)
        return
    await reply(
        f"{preview.message}.\n\n"
        "⚠️ Прежние пароли всех этих групп перестанут работать сразу — "
        "вместо них будут выданы новые. Продолжить?",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="✅ Выдать пароли", callback_data="gpwd:confirm"),
            InlineKeyboardButton(text="Отмена", callback_data="menu"),
        ]]),
    )


@dp.callback_query(F.data == "gpwd:confirm")
async def confirm_export_group_passwords(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    await callback.message.answer("⏳ Перевыпускаю пароли групп...")

    with session_scope() as db:
        user = S.get_user(db, channel=CHANNEL, external_id=callback.from_user.id)
        if not user or Role(user.role) < Role.DEPT_ADMIN:
            await callback.message.answer("Недостаточно прав")
            return
        result = S.export_group_passwords(db, user=user)
        workbook_bytes = result.data.get("workbook") if result.ok else None

    if not result.ok:
        await callback.message.answer(result.message)
        return

    await _reply(callback.message, f"✅ {result.message}")
    if workbook_bytes:
        await callback.message.answer_document(
            BufferedInputFile(workbook_bytes, filename="пароли_групп.xlsx"),
            caption="Пароли групп. Файл нигде больше не хранится в открытом "
                    "виде — сохраните его в надёжном месте.",
        )


@dp.message(Command("export_teacher_passwords"))
async def cmd_export_teacher_passwords(message: Message, state: FSMContext):
    user = await _require_user(message)
    if not user:
        return
    await _offer_teacher_passwords_export(message.from_user.id, message.answer)


@dp.callback_query(F.data == "admin:export_teacher_passwords")
async def btn_export_teacher_passwords(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    await _offer_teacher_passwords_export(callback.from_user.id, callback.message.answer)


async def _offer_teacher_passwords_export(user_id: int, reply) -> None:
    with session_scope() as db:
        user = S.get_user(db, channel=CHANNEL, external_id=user_id)
        if not user or Role(user.role) < Role.DEPT_ADMIN:
            await reply("Недостаточно прав")
            return
        preview = S.preview_teacher_passwords_export(db, user=user)
    if not preview.ok:
        await reply(preview.message)
        return
    await reply(
        f"{preview.message}.\n\n"
        "⚠️ Пароли преподавателей, которые ещё не меняли пароль сами, "
        "будут перевыпущены. Тех, кто уже сменил пароль лично, это не "
        "коснётся. Продолжить?",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="✅ Выдать пароли", callback_data="tpwd:confirm"),
            InlineKeyboardButton(text="Отмена", callback_data="menu"),
        ]]),
    )


@dp.callback_query(F.data == "tpwd:confirm")
async def confirm_export_teacher_passwords(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    await callback.message.answer("⏳ Перевыпускаю пароли преподавателей...")

    with session_scope() as db:
        user = S.get_user(db, channel=CHANNEL, external_id=callback.from_user.id)
        if not user or Role(user.role) < Role.DEPT_ADMIN:
            await callback.message.answer("Недостаточно прав")
            return
        result = S.export_teacher_passwords(db, user=user)
        workbook_bytes = result.data.get("workbook") if result.ok else None

    if not result.ok:
        await callback.message.answer(result.message)
        return

    await _reply(callback.message, f"✅ {result.message}")
    if workbook_bytes:
        await callback.message.answer_document(
            BufferedInputFile(workbook_bytes, filename="пароли_преподавателей.xlsx"),
            caption="Пароли преподавателей. Файл нигде больше не хранится в "
                    "открытом виде — сохраните его в надёжном месте.",
        )


# ══════════════════════════════════════════════════════════════════
#  ЗАПАСНОЙ ОБРАБОТЧИК
# ══════════════════════════════════════════════════════════════════

@dp.message(F.text)
async def fallback(message: Message, state: FSMContext):
    if await state.get_state():
        return
    user = _current_user(message.from_user.id)
    if user:
        await message.answer("Не понимаю команду. Откройте меню: /menu",
                             reply_markup=back_button())
    else:
        await message.answer("Для начала работы отправьте /start")


# ══════════════════════════════════════════════════════════════════
#  ЗАПУСК
# ══════════════════════════════════════════════════════════════════

async def run() -> None:
    """
    Запускает бота. Сетевая сессия закрывается в любом случае,
    иначе при сбое остаётся незакрытое соединение.
    """
    if not settings.TELEGRAM_BOT_TOKEN:
        raise RuntimeError(
            "TELEGRAM_BOT_TOKEN не задан.\n"
            "Получите токен у @BotFather и добавьте строку "
            "TELEGRAM_BOT_TOKEN=... в файл .env"
        )

    try:
        me = await bot.get_me()
    except Exception as exc:
        await bot.session.close()
        raise RuntimeError(_startup_hint(exc)) from None

    log.info("Telegram-бот запущен", username=me.username, bot_id=me.id)

    # Подсказки в меню «/». Сбой регистрации не мешает работе бота.
    try:
        await bot.set_my_commands([
            BotCommand(command=name, description=description)
            for name, description in CMD.all_commands("telegram")
        ])
        log.info("Команды объявлены мессенджеру", count=len(CMD.all_commands("telegram")))
    except Exception as exc:
        log.warning("Не удалось объявить команды", error=str(exc)[:200])

    # Кнопка слева от поля ввода. Без неё мини-приложение пришлось бы
    # искать в меню каждый раз заново
    url = miniapp_url()
    if url:
        try:
            await bot.set_chat_menu_button(
                menu_button=MenuButtonWebApp(text="Приложение",
                                             web_app=WebAppInfo(url=url)))
            log.info("Кнопка мини-приложения установлена", url=url)
        except Exception as exc:
            log.warning("Не удалось установить кнопку приложения",
                        error=str(exc)[:200])
    else:
        log.info("Мини-приложение не подключено: нужен адрес по https",
                 public_base_url=settings.PUBLIC_BASE_URL)
    try:
        await dp.start_polling(bot, allowed_updates=["message", "callback_query"])
    finally:
        await bot.session.close()
        log.info("Telegram-бот остановлен")


def _startup_hint(exc: Exception) -> str:
    """Превращает ошибку подключения в понятное указание, что делать."""
    text = str(exc)
    if "Unauthorized" in text or "token is invalid" in text.lower():
        return ("Telegram отклонил токен. Проверьте TELEGRAM_BOT_TOKEN в .env — "
                "он должен выглядеть как 1234567890:AAF... Получить новый: @BotFather")
    if "CERTIFICATE_VERIFY_FAILED" in text:
        return ("Не удалось проверить сертификат api.telegram.org. "
                "На сервере отсутствуют или устарели корневые сертификаты: "
                "выполните «apt install ca-certificates && update-ca-certificates».")
    if "Cannot connect" in text or "Network" in text:
        return ("Нет доступа к api.telegram.org. Проверьте подключение к сети "
                "и правила исходящего трафика на сервере.")
    return f"Не удалось запустить Telegram-бота: {text[:300]}"


if __name__ == "__main__":
    import sys

    from app.core.database import ensure_schema
    from app.core.logging_config import configure_logging

    configure_logging()
    # Столбцы, добавленные в модели после обновления программы, иначе
    # уронят бота на первом же обращении к таблице — посреди работы
    ensure_schema()
    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        log.info("Остановлено пользователем")
    except RuntimeError as exc:
        # Понятное сообщение вместо трассировки: контейнер иначе
        # перезапускался бы по кругу без объяснения причины
        log.error("Бот не запущен", reason=str(exc))
        print(f"\nОШИБКА: {exc}\n", file=sys.stderr)
        sys.exit(1)
