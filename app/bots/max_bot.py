"""
app/bots/max_bot.py — бот для мессенджера MAX.

Использует тот же сервисный слой, что и Telegram-бот, поэтому
поведение в обоих мессенджерах совпадает.

В MAX нет готового SDK и встроенного механизма состояний, поэтому
здесь реализованы собственный HTTP-клиент и хранилище диалогов.
"""

from __future__ import annotations

import asyncio
import re
import ssl
from collections import deque
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

import httpx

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
from app.core.tls import ssl_context, trust_hint
from app.services.ruz_client import RuzUnavailableError

log = get_logger("max_bot")

CHANNEL = "max"
# Домен задан в настройках: он нужен ещё и очереди напоминаний,
# а MAX уже один раз перевёл ботов на новый адрес.
API_BASE = settings.MAX_API_BASE
MAX_MESSAGE_LEN = 3800


# ══════════════════════════════════════════════════════════════════
#  КЛИЕНТ API
# ══════════════════════════════════════════════════════════════════

def _is_certificate_error(exc: BaseException) -> bool:
    """
    Отличает ошибку проверки сертификата от прочих сбоев сети.

    httpx оборачивает исключения ssl в ConnectError, поэтому смотрим
    и на всю цепочку причин, и на текст: формулировка у OpenSSL
    устойчивая, а типы по пути теряются.
    """
    seen = 0
    current: BaseException | None = exc
    while current is not None and seen < 5:
        if isinstance(current, ssl.SSLCertVerificationError):
            return True
        seen += 1
        current = current.__cause__ or current.__context__

    text = str(exc).upper()
    return "CERTIFICATE_VERIFY_FAILED" in text or "CERTIFICATE VERIFY FAILED" in text


class MaxAPI:
    def __init__(self, token: str):
        self._token = token
        self._client: httpx.AsyncClient | None = None
        # Причина последнего сбоя: "tls", "network" или "" (ошибок не было).
        # Нужна, чтобы при неудачном старте не сваливать всё на токен —
        # ошибка проверки сертификата к токену отношения не имеет.
        self.last_failure: str = ""

    async def _get_client(self) -> httpx.AsyncClient:
        # Одно соединение на весь жизненный цикл: keep-alive
        # экономит время на TLS-рукопожатии при каждом запросе
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                base_url=API_BASE,
                headers={"Authorization": self._token, "Content-Type": "application/json"},
                timeout=httpx.Timeout(40.0, connect=10.0),
                limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
                # MAX подписан сертификатом Минцифры, которого нет в certifi
                verify=ssl_context(),
            )
        return self._client

    async def close(self) -> None:
        if self._client and not self._client.is_closed:
            await self._client.aclose()

    async def request(self, method: str, path: str, **kwargs) -> dict:
        client = await self._get_client()
        for attempt in range(3):
            try:
                r = await client.request(method, path, **kwargs)
                self.last_failure = ""
                if r.status_code == 429:
                    wait = int(r.headers.get("Retry-After", 2))
                    log.warning("MAX API: превышен лимит", wait=wait)
                    await asyncio.sleep(wait)
                    continue
                if r.status_code >= 500 and attempt < 2:
                    await asyncio.sleep(1 + attempt)
                    continue
                if r.status_code >= 400:
                    log.warning("MAX API вернул ошибку",
                                status=r.status_code, body=r.text[:200], path=path)
                    return {}
                return r.json() if r.content else {}
            except httpx.TimeoutException:
                self.last_failure = "network"
                if attempt < 2:
                    continue
                log.warning("MAX API: таймаут", path=path)
            except Exception as exc:
                # Ошибку проверки сертификата отделяем от прочих сбоев:
                # лечится она совсем иначе, а спутать её с неверным
                # токеном стоит часов бесплодной проверки токена.
                if _is_certificate_error(exc):
                    self.last_failure = "tls"
                    log.warning("MAX API: сертификат не подтверждён",
                                path=path, error=str(exc)[:200])
                else:
                    self.last_failure = "network"
                    log.warning("MAX API: сбой запроса", path=path, error=str(exc))
                break
        return {}

    async def send_message(self, user_id: int | None, text: str,
                           buttons: list | None = None, *,
                           chat_id: int | None = None) -> dict:
        """
        Длинный текст отправляется частями, кнопки — только с последней.

        Получателя MAX ждёт в query-параметрах: ?user_id= для личного
        диалога, ?chat_id= для группы. В теле запроса поля recipient
        нет вовсе — там только NewMessageBody (text, attachments,
        format, notify, link).

        Прежний код слал {"recipient": {"chat_id": ...}} прямо в теле
        и подставлял туда идентификатор пользователя, то есть выдавал
        его за идентификатор чата. MAX отвечал 400 «Unknown recipient»
        на каждое сообщение — бот получал команды, но не мог ответить.
        """
        if chat_id is None and user_id is None:
            log.warning("Отправка без получателя — сообщение пропущено")
            return {}

        params = ({"chat_id": chat_id} if chat_id is not None
                  else {"user_id": user_id})

        parts = _chunk(text or " ")
        result: dict = {}
        last = len(parts) - 1
        for i, part in enumerate(parts):
            body: dict[str, Any] = {"text": part}
            if buttons and i == last:
                body["attachments"] = [
                    {"type": "inline_keyboard", "payload": {"buttons": buttons}}
                ]
            result = await self.request("POST", "/messages",
                                        params=params, json=body)
        return result

    async def answer_callback(self, callback_id: str) -> dict:
        """
        Подтверждает нажатие кнопки.

        callback_id идёт в query-параметре. В теле допустим только
        объект message, и он ЗАМЕНЯЕТ исходное сообщение, поэтому
        короткий статус сюда не передаётся: им затёрло бы карточку
        задания. Статус отправляется отдельным сообщением.
        """
        return await self.request("POST", "/answers",
                                  params={"callback_id": callback_id}, json={})

    async def get_updates(self, marker: int | None = None,
                          timeout: int = 30) -> dict | None:
        """
        Возвращает ответ сервера либо None, если запрос не удался.
        Отличать сбой от пустого ответа необходимо: иначе цикл опроса
        не поймёт, что нужно сделать паузу, и начнёт молотить API.
        """
        params: dict[str, Any] = {"timeout": timeout, "limit": 50}
        if marker is not None:
            params["marker"] = marker
        result = await self.request("GET", "/updates", params=params)
        return result if result else None

    async def set_commands(self) -> bool:
        """
        Объявляет команды мессенджеру — по нажатию «/» появится список.
        Команды и раньше работали, но нигде не объявлялись, поэтому
        узнать о них можно было только из справки.
        """
        result = await self.request("PATCH", "/me/commands",
                                    json=CMD.as_max_payload())
        return bool(result)

    async def get_me(self) -> dict:
        return await self.request("GET", "/me")


api = MaxAPI(settings.MAX_BOT_TOKEN or "")


# ══════════════════════════════════════════════════════════════════
#  ХРАНИЛИЩЕ ДИАЛОГОВ
# ══════════════════════════════════════════════════════════════════

@dataclass
class Dialog:
    state: str = ""
    data: dict = field(default_factory=dict)
    updated_at: datetime = field(default_factory=datetime.utcnow)


class DialogStore:
    """
    Состояния диалогов в памяти процесса.
    Диалоги живут не дольше получаса: это защищает от роста памяти
    при большом числе брошенных сценариев.
    """

    TTL = timedelta(minutes=30)

    def __init__(self) -> None:
        self._items: dict[int, Dialog] = {}

    def get(self, user_id: int) -> Dialog:
        dialog = self._items.get(user_id)
        if dialog and datetime.utcnow() - dialog.updated_at > self.TTL:
            self._items.pop(user_id, None)
            dialog = None
        return dialog or Dialog()

    def set(self, user_id: int, state: str, **data) -> None:
        dialog = self.get(user_id)
        dialog.state = state
        dialog.data.update(data)
        dialog.updated_at = datetime.utcnow()
        self._items[user_id] = dialog

    def clear(self, user_id: int) -> None:
        self._items.pop(user_id, None)

    def cleanup(self) -> int:
        now = datetime.utcnow()
        stale = [uid for uid, d in self._items.items() if now - d.updated_at > self.TTL]
        for uid in stale:
            self._items.pop(uid, None)
        return len(stale)


dialogs = DialogStore()

# Названия состояний
ST_PASSWORD = "password"
ST_HW_GROUPS = "hw_groups"
ST_HW_SUBJECT = "hw_subject"
ST_HW_TITLE = "hw_title"
ST_HW_DESC = "hw_description"
ST_HW_DUE = "hw_due_date"
ST_SCH_GROUP = "sch_group"
ST_SCH_TEACHER = "sch_teacher"
ST_SCH_DATE = "sch_date"
ST_TEACHERS_IMPORT = "teachers_import"
ST_LOGIN = "login"
ST_GROUP_PASSWORD = "group_password"
ST_TEACHER_PASSWORD = "teacher_password"


# ══════════════════════════════════════════════════════════════════
#  ОФОРМЛЕНИЕ
# ══════════════════════════════════════════════════════════════════

def _chunk(text: str) -> list[str]:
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


def btn(text: str, payload: str) -> dict:
    return {"type": "callback", "text": text, "payload": payload}


def main_menu(role: Role) -> list[list[dict]]:
    """
    Сотруднику деканата/кафедры (DEPT_ADMIN и выше), вошедшему личным
    логином через /login, задания, расписание и материалы студента
    не принадлежат — у него нет ни своей группы, ни курса. Панель
    для такой роли — только управление, без кнопок в никуда.
    """
    if role >= Role.DEPT_ADMIN:
        return [[btn("⚙️ Управление", "admin")],
                [btn("👤 Профиль", "profile")],
                [btn("ℹ️ Справка", "help")]]

    rows = [
        [btn("📚 Актуальные задания", "hw:active"), btn("📋 Все задания", "hw:all")],
        [btn("📅 Расписание", "schedule"), btn("📎 Материалы", "materials")],
        [btn("👤 Профиль", "profile")],
    ]
    if role >= Role.EDITOR:
        rows.append([btn("➕ Добавить задание", "hw:new"),
                     btn("💬 Вопросы", "questions")])
    rows.append([btn("ℹ️ Справка", "help")])
    return rows


def admin_menu() -> list[list[dict]]:
    """
    Кнопки панели управления — те же действия, что и текстовыми
    командами. Импорта групп из Excel тут нет: MAX не умеет
    принимать файлы (см. app/bots/commands.py).
    """
    return [
        [btn("📥 Импорт/пароли преподавателей", "admin:import_teachers")],
        [btn("🔑 Пароль группы", "admin:group_password"),
         btn("🔑 Пароль преподавателя", "admin:teacher_password")],
        [btn("📋 Список групп", "admin:groups_list")],
        [btn("🔄 Пароли всех групп", "admin:export_group_passwords"),
         btn("🔄 Пароли всех преподов", "admin:export_teacher_passwords")],
        [btn("◀️ В меню", "menu")],
    ]


def menu_only() -> list[list[dict]]:
    """Экран закончился — единственное осмысленное действие вернуться."""
    return [[btn("← Меню", "menu")]]


def cancel_only() -> list[list[dict]]:
    """Шаг диалога: выход есть, но это отмена, а не возврат в меню."""
    return [[btn("Отмена", "menu")]]


def back_menu() -> list[list[dict]]:
    return [[btn("◀️ В меню", "menu")]]


def _parse_date(text: str) -> date | None:
    for fmt in ("%d.%m.%Y", "%d.%m.%y", "%d/%m/%Y", "%Y-%m-%d", "%d-%m-%Y"):
        try:
            return datetime.strptime(text.strip(), fmt).date()
        except ValueError:
            continue
    return None


# ══════════════════════════════════════════════════════════════════
#  ОБРАБОТЧИКИ
# ══════════════════════════════════════════════════════════════════

async def handle_start(user_id: int, name: str) -> None:
    """
    Вход без пароля — так же, как в Telegram.

    Расхождение здесь было бы хуже любой недоделки: один и тот же
    бот в двух мессенджерах требовал бы разного, и объяснить это
    пользователю невозможно.
    """
    dialogs.clear(user_id)
    with session_scope() as db:
        user = S.get_user(db, channel=CHANNEL, external_id=user_id)
        first_time = user is None
        if first_time:
            user = S.register_open(db, channel=CHANNEL, external_id=user_id,
                                   display_name=name)
        profile = S.user_profile(db, user=user)
        role = Role(user.role)
        has_group = bool(user.group_id)

    if first_time:
        await api.send_message(user_id, D.welcome_screen(html=False))

    if not has_group:
        await api.send_message(
            user_id,
            "Чтобы показывать расписание и задания, нужно знать вашу группу.\n"
            "Отправьте /schedule и найдите её — пароль не нужен.",
            main_menu(role),
        )
        return

    await api.send_message(
        user_id,
        f"👋 {'Здравствуйте' if first_time else 'С возвращением'}, "
        f"{profile['display_name']}\n"
        f"{D.RULE}\n"
        + D.field("Группа", profile["group_name"] or "не выбрана", html=False) + "\n"
        + D.field("Роль", profile["role_title"], html=False),
        main_menu(role),
    )


async def handle_editor(user_id: int) -> None:
    """Права старосты — единственное, что осталось за паролем."""
    dialogs.set(user_id, ST_PASSWORD)
    await api.send_message(
        user_id,
        "Введите пароль старосты — его выдаёт деканат.\nОтмена — /cancel",
    )


async def handle_password(user_id: int, text: str, name: str) -> None:
    with session_scope() as db:
        result = S.login_by_group_password(
            db, channel=CHANNEL, external_id=user_id,
            password=text, display_name=name,
        )
        role = Role.STUDENT
        if result.ok:
            fresh = S.get_user(db, channel=CHANNEL, external_id=user_id)
            role = Role(fresh.role)

    if not result.ok:
        await api.send_message(user_id, f"❌ {result.message}")
        return
    dialogs.clear(user_id)
    await api.send_message(user_id, f"✅ {result.message}", main_menu(role))


async def handle_login_start(user_id: int) -> None:
    """
    Личный вход — для сотрудников, заведённых на сайте
    (manage.py create-admin): завкафедрой, администратора,
    преподавателя с отдельной ролью. Пароль группы тут не подходит —
    тот даёт права старосты, а не роль сотрудника.
    """
    dialogs.set(user_id, ST_LOGIN)
    await api.send_message(
        user_id,
        "Отправьте логин и пароль через пробел — те же, что и на сайте.\n"
        "Например: ivanov mypassword123\n\nОтмена — /cancel",
    )


async def handle_login_input(user_id: int, text: str, name: str) -> None:
    parts = (text or "").split(maxsplit=1)
    if len(parts) != 2:
        await api.send_message(user_id, "❌ Отправьте логин и пароль через пробел")
        return

    login, password = parts
    with session_scope() as db:
        result = S.login_by_credentials(
            db, channel=CHANNEL, external_id=user_id,
            login=login, password=password, display_name=name,
        )
        role = Role.STUDENT
        if result.ok:
            fresh = S.get_user(db, channel=CHANNEL, external_id=user_id)
            role = Role(fresh.role)

    if not result.ok:
        await api.send_message(user_id, f"❌ {result.message}")
        return
    dialogs.clear(user_id)
    await api.send_message(
        user_id, f"✅ {result.message}\n\n(удалите предыдущее сообщение с паролем)",
        main_menu(role),
    )


async def handle_homeworks(user_id: int, only_active: bool = True) -> None:
    with session_scope() as db:
        user = S.get_user(db, channel=CHANNEL, external_id=user_id)
        if not user:
            await api.send_message(user_id, "Отправьте /start для входа")
            return
        rows = S.list_homeworks(db, user=user, only_active=only_active)
        show_group = Role(user.role) >= Role.TEACHER
        group_name = user.group.name if user.group else None
        cards = [
            D.homework_card(
                index=i, title=hw.title,
                subject=hw.subject.name if hw.subject else None,
                due=hw.due_date,
                group=hw.group.name if hw.group else None,
                show_group=show_group, html=False,
            )
            for i, hw in enumerate(rows, 1)
        ]
        ids = [(hw.id, hw.title) for hw in rows]

    if not rows:
        text = (
            D.header("Актуальные задания", icon=D.ICONS["homework"], html=False)
            + D.empty_state(
                "Сейчас нет заданий с приближающимся сроком.",
                "Задания появятся, когда их добавит староста или преподаватель.",
            )
            if only_active else
            D.header("Все задания", icon=D.ICONS["homework"], html=False)
            + D.empty_state("Заданий пока не добавлено.")
        )
        await api.send_message(user_id, text, back_menu())
        return

    title = "Актуальные задания" if only_active else "Все задания"
    subtitle = f"Группа {group_name}" if group_name and not show_group else ""
    body = (D.header(title, subtitle, D.ICONS["homework"], html=False)
            + "\n\n" + "\n\n".join(cards))
    buttons = [[btn(f"{i}. {t[:30]}", f"hwv:{hid}")]
               for i, (hid, t) in enumerate(ids[:10], 1)]
    buttons.append([btn("◀️ В меню", "menu")])
    await api.send_message(user_id, body, buttons)


async def handle_view_homework(user_id: int, hw_id: int) -> None:
    from sqlalchemy.orm import joinedload

    from app.models import Homework

    with session_scope() as db:
        user = S.get_user(db, channel=CHANNEL, external_id=user_id)
        if not user:
            return
        hw = (
            db.query(Homework)
            .options(joinedload(Homework.subject), joinedload(Homework.group))
            .filter(Homework.id == hw_id, Homework.is_deleted == False)  # noqa: E712
            .first()
        )
        if not hw:
            await api.send_message(user_id, "Задание не найдено", menu_only())
            return
        role = Role(user.role)
        files = len(S.get_attachments(db, parent_type="homework", parent_id=hw.id))
        from app.models import HomeworkCompletion
        done_total = db.query(HomeworkCompletion).filter(
            HomeworkCompletion.homework_id == hw.id).count()
        mine = db.query(HomeworkCompletion).filter(
            HomeworkCompletion.homework_id == hw.id,
            HomeworkCompletion.user_id == user.id).count() > 0
        text = D.homework_detail(
            title=hw.title,
            subject=hw.subject.name if hw.subject else None,
            group=hw.group.name if hw.group else None,
            due=hw.due_date,
            description=hw.description or "",
            author=hw.author_name or "",
            files=files,
            completed_count=done_total if role >= Role.EDITOR else 0,
            is_completed=mine, html=False,
        )
        if files:
            text += f"\n\n{D.ICONS['file']} Файлы доступны на сайте системы."

    mark_label = "◻️ Снять отметку" if mine else "✅ Отметить выполненным"
    buttons = [[btn(mark_label, f"hwdone:{hw_id}")]]
    if role >= Role.EDITOR:
        buttons.append([btn("🗑 Удалить задание", f"hwdel:{hw_id}")])
    buttons.append([btn("◀️ В меню", "menu")])
    await api.send_message(user_id, text, buttons)


async def handle_toggle_completion(user_id: int, hw_id: int, callback_id: str) -> None:
    with session_scope() as db:
        user = S.get_user(db, channel=CHANNEL, external_id=user_id)
        if not user:
            return
        result = S.toggle_completion(db, user=user, homework_id=hw_id)
    await api.answer_callback(callback_id)
    await api.send_message(user_id, result.message, menu_only())


async def handle_delete_homework(user_id: int, hw_id: int, callback_id: str) -> None:
    with session_scope() as db:
        user = S.get_user(db, channel=CHANNEL, external_id=user_id)
        if not user:
            return
        result = S.delete_homework(db, user=user, homework_id=hw_id)
    await api.answer_callback(callback_id)
    await api.send_message(user_id, result.message, menu_only())


# ── Создание задания ─────────────────────────────────────────────

async def handle_new_homework(user_id: int) -> None:
    with session_scope() as db:
        user = S.get_user(db, channel=CHANNEL, external_id=user_id)
        if not user or Role(user.role) < Role.EDITOR:
            await api.send_message(user_id, "Недостаточно прав для добавления заданий",
                                   menu_only())
            return
        role = Role(user.role)
        if role == Role.EDITOR:
            suggested = [user.group.name] if user.group else []
        else:
            suggested = [g.name for g in S.teacher_groups(db, user=user)]

    dialogs.set(user_id, ST_HW_GROUPS, suggested=suggested)
    if suggested:
        await api.send_message(
            user_id,
            D.progress(1, 5, "Группы", html=False) + "\n\n"
            "👥 Для каких групп задание?\n\n"
            f"Ваши группы: {', '.join(suggested[:8])}\n\n"
            "Отправьте названия через запятую или нажмите кнопку.",
            [[btn(f"Все мои группы ({len(suggested)})", "hwg:all")],
             [btn("◀️ Отмена", "menu")]],
        )
    else:
        await api.send_message(
            user_id, D.progress(1, 5, "Группы", html=False)
            + "\n\n👥 Укажите группы через запятую.\nНапример: БАиА25-1, БАиА25-2"
        )


async def handle_groups_input(user_id: int, text: str) -> None:
    from app.models import Group

    names = [n.strip() for n in text.split(",") if n.strip()]
    if not names:
        await api.send_message(user_id, "Укажите хотя бы одну группу", cancel_only())
        return

    with session_scope() as db:
        found = {g.name for g in db.query(Group).filter(Group.name.in_(names)).all()}
    missing = [n for n in names if n not in found]

    if not found:
        await api.send_message(
            user_id, "❌ Ни одна группа не найдена. Проверьте написание, например: БАиА25-1",
            cancel_only(),
        )
        return

    dialogs.set(user_id, ST_HW_SUBJECT, groups=sorted(found))
    msg = f"✅ Групп выбрано: {len(found)}"
    if missing:
        msg += f"\n⚠️ Не найдены: {', '.join(missing)}"
    await api.send_message(user_id, msg + "\n\n"
                           + D.progress(2, 5, "Предмет", html=False)
                           + "\n\n📖 Введите название предмета:")


async def handle_use_all_groups(user_id: int) -> None:
    dialog = dialogs.get(user_id)
    groups = dialog.data.get("suggested", [])
    if not groups:
        await api.send_message(user_id, "Группы не определены", cancel_only())
        return
    dialogs.set(user_id, ST_HW_SUBJECT, groups=groups)
    await api.send_message(
        user_id,
        D.notice(f"Групп выбрано: {len(groups)}", "success") + "\n\n"
        + D.progress(2, 5, "Предмет", html=False)
        + "\n\n📖 Введите название предмета:"
    )


async def handle_subject_input(user_id: int, text: str) -> None:
    dialogs.set(user_id, ST_HW_TITLE, subject=text.strip()[:200])
    await api.send_message(user_id, D.progress(3, 5, "Название", html=False)
                           + "\n\n📝 Введите название задания:", cancel_only())


async def handle_title_input(user_id: int, text: str) -> None:
    if not text.strip():
        await api.send_message(user_id, "Название не может быть пустым", cancel_only())
        return
    dialogs.set(user_id, ST_HW_DESC, title=text.strip()[:300])
    await api.send_message(
        user_id, D.progress(4, 5, "Описание", html=False)
        + "\n\n📄 Введите описание задания.\nЕсли описание не нужно — отправьте -"
    )


async def handle_description_input(user_id: int, text: str) -> None:
    value = "" if text.strip() == "-" else text.strip()[:10000]
    dialogs.set(user_id, ST_HW_DUE, description=value)
    week = date.today() + timedelta(days=7)
    await api.send_message(
        user_id,
        D.progress(5, 5, "Срок сдачи", html=False)
        + f"\n\n📅 Укажите срок сдачи в формате ДД.ММ.ГГГГ\n"
          f"Например: {week.strftime('%d.%m.%Y')}",
        [[btn("Завтра", f"hwd:{(date.today() + timedelta(days=1)).isoformat()}"),
          btn("Через неделю", f"hwd:{week.isoformat()}")]],
    )


async def finish_homework(user_id: int, due: date) -> None:
    dialog = dialogs.get(user_id)
    with session_scope() as db:
        user = S.get_user(db, channel=CHANNEL, external_id=user_id)
        if not user:
            return
        result = S.create_homework(
            db, user=user,
            group_names=dialog.data.get("groups", []),
            subject_name=dialog.data.get("subject", ""),
            title=dialog.data.get("title", ""),
            description=dialog.data.get("description", ""),
            due_date=due,
        )
        role = Role(user.role)

    dialogs.clear(user_id)
    await api.send_message(user_id, ("✅ " if result.ok else "❌ ") + result.message,
                           main_menu(role))


async def handle_due_date_input(user_id: int, text: str) -> None:
    due = _parse_date(text)
    if not due:
        await api.send_message(
            user_id,
            "❌ Не удалось разобрать дату.\nИспользуйте формат ДД.ММ.ГГГГ, например 25.06.2026",
            cancel_only(),
        )
        return
    await finish_homework(user_id, due)


# ── Прочее ───────────────────────────────────────────────────────

async def handle_materials(user_id: int) -> None:
    with session_scope() as db:
        user = S.get_user(db, channel=CHANNEL, external_id=user_id)
        if not user:
            return
        rows = S.list_materials(db, user=user)
        items = [(m.title, m.material_type, m.subject.name if m.subject else None)
                 for m in rows]

    if not items:
        await api.send_message(
            user_id,
            D.header("Учебные материалы", icon=D.ICONS["materials"], html=False)
            + D.empty_state(
                "Материалы пока не добавлены.",
                "Здесь появятся конспекты, методички и файлы к зачётам.",
            ),
            back_menu(),
        )
        return
    cards = [D.material_card(index=i, title=t, kind=k, subject=sub, html=False)
             for i, (t, k, sub) in enumerate(items, 1)]
    body = (D.header("Учебные материалы", icon=D.ICONS["materials"], html=False)
            + "\n\n" + "\n\n".join(cards)
            + f"\n\n{D.THIN}\n\nФайлы доступны на сайте системы.")
    await api.send_message(user_id, body, back_menu())


async def handle_profile(user_id: int) -> None:
    with session_scope() as db:
        user = S.get_user(db, channel=CHANNEL, external_id=user_id)
        if not user:
            await api.send_message(user_id, "Отправьте /start для входа")
            return
        p = S.user_profile(db, user=user)

    await api.send_message(user_id, D.profile_screen(p, html=False), back_menu())


async def handle_help(user_id: int) -> None:
    await api.send_message(
        user_id,
        D.help_screen(settings.VAPID_CONTACT_EMAIL, html=False),
        back_menu(),
    )


async def handle_menu(user_id: int) -> None:
    dialogs.clear(user_id)
    with session_scope() as db:
        user = S.get_user(db, channel=CHANNEL, external_id=user_id)
        if not user:
            await api.send_message(user_id, "Отправьте /start для входа")
            return
        role = Role(user.role)
    await api.send_message(user_id, "Главное меню", main_menu(role))


# ══════════════════════════════════════════════════════════════════
#  РАСПИСАНИЕ
# ══════════════════════════════════════════════════════════════════

def schedule_menu() -> list[list[dict]]:
    return [
        [btn("Сегодня", "sch:today"), btn("Завтра", "sch:tomorrow")],
        [btn("Неделя", "sch:week"), btn("Сейчас и дальше", "sch:now")],
        [btn("📆 Другой день", "sch:pick"), btn("🎓 Сессия", "sch:exams")],
        [btn("🔍 Другая группа", "sch:findg"),
         btn("🔍 Преподаватель", "sch:findt")],
        [btn("⭐ Мои расписания", "watches")],
        [btn("← Назад", "menu")],
    ]


def schedule_back() -> list[list[dict]]:
    """Из любого экрана расписания — обратно к его меню и в главное."""
    return [[btn("← К расписанию", "schedule"), btn("Меню", "menu")]]


async def _my_target(user_id: int):
    """
    Определяет, чьё расписание показывать, и сам отвечает при неудаче.
    Возвращает Target либо None, если ответ уже отправлен.
    """
    with session_scope() as db:
        user = S.get_user(db, channel=CHANNEL, external_id=user_id)
        if not user:
            await api.send_message(user_id, "Отправьте /start для входа")
            return None
        outcome = SCH.target_for_user(user, db)

    if isinstance(outcome, SCH.Problem):
        await api.send_message(
            user_id,
            D.empty_state(outcome.message, outcome.hint),
            [[btn("Меню", "menu")]],
        )
        return None
    return outcome


async def handle_schedule_menu(user_id: int) -> None:
    target = await _my_target(user_id)
    if target is None:
        return
    await api.send_message(
        user_id,
        D.header("Расписание", target.title, D.ICONS["calendar"], html=False)
        + "\n\nВыберите период.",
        schedule_menu(),
    )


def day_nav(day: date) -> list[list[dict]]:
    """
    Стрелки листания дней.

    Без них посмотреть послезавтра можно было только набрав дату
    руками, хотя это самое частое продолжение просмотра.
    """
    today = clock.local_today()
    rows = [[btn("‹ Пред.", f"schd:{day - timedelta(days=1)}"),
             btn("След. ›", f"schd:{day + timedelta(days=1)}")]]
    row = [btn("📆 Дата", "sch:pick")]
    if day != today:
        row.insert(0, btn("Сегодня", "sch:today"))
    rows.append(row)
    rows.append([btn("← К расписанию", "schedule"), btn("Меню", "menu")])
    return rows


async def _send_day(user_id: int, target, day: date) -> None:
    try:
        lessons = await SCH.lessons_for_day(target, day)
    except RuzUnavailableError as exc:
        await api.send_message(user_id, SV.unavailable_screen(exc.reason, html=False),
                               schedule_back())
        return
    # Пары сворачиваются из строк подгрупп — так же, как в Telegram
    # и в мини-приложении: одно расписание должно выглядеть одинаково
    from app.services import schedule_data as SD

    await api.send_message(
        user_id,
        SV.day_from_lessons(SD.collapse(lessons), day,
                            subtitle=target.title, html=False),
        day_nav(day),
    )


async def handle_schedule_date(user_id: int, day: date) -> None:
    target = await _my_target(user_id)
    if target is None:
        return
    await _send_day(user_id, target, day)


async def handle_schedule_date_prompt(user_id: int) -> None:
    dialogs.set(user_id, ST_SCH_DATE)
    await api.send_message(
        user_id,
        "На какой день показать расписание?\n\n"
        f"{D.BULLET} 12.05 или 12.05.2026\n"
        f"{D.BULLET} 12 мая\n"
        f"{D.BULLET} в пятницу\n"
        f"{D.BULLET} послезавтра\n\nОтмена — /cancel",
        [[btn("← Назад", "schedule")]],
    )


async def handle_schedule_date_input(user_id: int, text: str) -> None:
    day = SV.parse_user_date(text, clock.local_today())
    if day is None:
        await api.send_message(
            user_id,
            "Не понял дату. Примеры: 12.05, 12 мая, в пятницу, послезавтра.\n"
            "Отмена — /cancel",
            cancel_only())
        return
    dialogs.clear(user_id)
    await handle_schedule_date(user_id, day)


async def handle_schedule_day_command(user_id: int, text: str) -> None:
    """/day 12.05 — сразу, /day — с вопросом о дате."""
    argument = (text or "").partition(" ")[2].strip()
    if not argument:
        await handle_schedule_date_prompt(user_id)
        return
    day = SV.parse_user_date(argument, clock.local_today())
    if day is None:
        await api.send_message(
            user_id,
            "Не понял дату. Примеры: /day 12.05, /day 12 мая, /day в пятницу")
        return
    await handle_schedule_date(user_id, day)


async def handle_schedule_day(user_id: int, offset: int) -> None:
    target = await _my_target(user_id)
    if target is None:
        return
    await _send_day(user_id, target, clock.local_today() + timedelta(days=offset))


async def handle_schedule_week(user_id: int) -> None:
    target = await _my_target(user_id)
    if target is None:
        return
    try:
        monday, lessons = await SCH.lessons_for_week(target, clock.local_today())
    except RuzUnavailableError as exc:
        await api.send_message(user_id, SV.unavailable_screen(exc.reason, html=False),
                               schedule_back())
        return
    from app.services import schedule_data as SD

    await api.send_message(
        user_id,
        SV.week_from_lessons(SD.collapse(lessons), monday,
                             subtitle=target.title, html=False),
        schedule_back(),
    )


async def handle_exams(user_id: int) -> None:
    """Сессия: экзамены, зачёты и консультации ближайших недель."""
    from app.services import watch_service as WS

    target = await _my_target(user_id)
    if target is None:
        return
    try:
        items = await WS.exams_for(target.kind, target.ruz_id)
    except RuzUnavailableError as exc:
        await api.send_message(user_id, SV.unavailable_screen(exc.reason, html=False),
                               schedule_back())
        return
    await api.send_message(
        user_id,
        SV.exams_screen(items, subtitle=target.title, html=False),
        schedule_back(),
    )


async def handle_watches(user_id: int) -> None:
    """
    Расписания, за которыми следит человек, и отписка от них.

    Отписка живёт здесь, а не под каждым утренним сообщением:
    кнопка «отписаться» в каждой рассылке делает полезное
    навязчивым.
    """
    with session_scope() as db:
        user = S.get_user(db, channel=CHANNEL, external_id=user_id)
        if not user:
            await api.send_message(user_id, "Отправьте /start")
            return
        items = S.list_watches(db, user=user)

    if not items:
        await api.send_message(
            user_id,
            D.empty_state("Расписаний пока нет",
                          "Найдите свою группу — она появится в списке."),
            schedule_menu(),
        )
        return

    lines = [D.header("Мои расписания", "", D.ICONS["calendar"], html=False), ""]
    rows = []
    for item in items:
        mark = "⭐ " if item["is_primary"] else ""
        bell = "🔔" if item["notify"] else "🔕"
        lines.append(f"{mark}{item['title']} {bell}")
        if item["subtitle"]:
            lines.append(f"   {item['subtitle']}")
        rows.append([btn(f"{bell} {item['title'][:18]}", f"wbell:{item['id']}"),
                     btn("✕", f"wdrop:{item['id']}")])
    rows.append([btn("➕ Добавить", "sch:findg")])
    rows.append([btn("Меню", "menu")])

    await api.send_message(user_id, "\n".join(lines), rows)


async def handle_watch_drop(user_id: int, watch_id: int) -> None:
    with session_scope() as db:
        user = S.get_user(db, channel=CHANNEL, external_id=user_id)
        result = (S.drop_watch(db, user=user, watch_id=watch_id) if user
                  else S.Result.failure("Отправьте /start"))
    await api.send_message(user_id, ("✅ " if result.ok else "❌ ") + result.message)
    if result.ok:
        await handle_watches(user_id)


async def handle_watch_notify(user_id: int, watch_id: int) -> None:
    from app.services import watch_service as WS

    with session_scope() as db:
        user = S.get_user(db, channel=CHANNEL, external_id=user_id)
        if not user:
            await api.send_message(user_id, "Отправьте /start")
            return
        current = next((x for x in WS.list_watches(db, user.id)
                        if x.id == watch_id), None)
        if current is None:
            await api.send_message(user_id, "Расписание не найдено")
            return
        try:
            WS.set_notify(db, user.id, watch_id, not current.notify)
        except WS.WatchError as exc:
            await api.send_message(user_id, f"❌ {exc.message}")
            return
    await handle_watches(user_id)


async def handle_schedule_now(user_id: int) -> None:
    target = await _my_target(user_id)
    if target is None:
        return
    moment = clock.naive_local_now()
    try:
        lessons = await SCH.lessons_ahead(target, moment.date())
    except RuzUnavailableError as exc:
        await api.send_message(user_id, SV.unavailable_screen(exc.reason, html=False),
                               schedule_back())
        return
    await api.send_message(
        user_id,
        SV.now_next_screen(lessons, moment, subtitle=target.title, html=False),
        schedule_back(),
    )


async def handle_schedule_search_prompt(user_id: int, kind: str) -> None:
    """Спрашивает название группы или фамилию преподавателя."""
    dialogs.set(user_id, ST_SCH_GROUP if kind == "group" else ST_SCH_TEACHER)
    if kind == "group":
        text = ("Введите название группы, например БАиА25-1.\n"
                "Достаточно части названия.")
    else:
        text = "Введите фамилию преподавателя."
    await api.send_message(user_id, text + "\n\nОтмена — /cancel",
                           [[btn("← Назад", "schedule")]])


async def handle_schedule_search(user_id: int, text: str, kind: str) -> None:
    query = (text or "").strip()
    if len(query) < 2:
        await api.send_message(user_id, "Слишком короткий запрос, нужно хотя бы два символа",
                               cancel_only())
        return

    dialogs.clear(user_id)
    try:
        found = (await SCH.search_groups(query) if kind == "group"
                 else await SCH.search_teachers(query))
    except RuzUnavailableError as exc:
        await api.send_message(user_id, SV.unavailable_screen(exc.reason, html=False),
                               schedule_back())
        return

    if not found:
        await api.send_message(
            user_id,
            D.empty_state("Ничего не нашлось",
                          "Проверьте написание или введите часть названия."),
            [[btn("Искать снова", "sch:findg" if kind == "group" else "sch:findt")],
             [btn("← К расписанию", "schedule")]],
        )
        return

    prefix = "schg" if kind == "group" else "scht"
    buttons = [[btn(item["name"][:60], f"{prefix}:{item['id']}")]
               for item in found if item.get("id") and item.get("name")]
    buttons.append([btn("← К расписанию", "schedule")])
    await api.send_message(user_id, "Выберите из найденного:", buttons)


async def handle_schedule_of(user_id: int, kind: str, ruz_id: str) -> None:
    """Неделя для найденной группы или преподавателя."""
    target = SCH.Target(kind, ruz_id, "")
    try:
        monday, lessons = await SCH.lessons_for_week(target, clock.local_today())
    except RuzUnavailableError as exc:
        await api.send_message(user_id, SV.unavailable_screen(exc.reason, html=False),
                               schedule_back())
        return

    # Название берём из самих занятий: в поиске оно уже было,
    # но через кнопку до сюда доезжает только идентификатор
    title = ""
    for item in lessons:
        title = (item.get("group") if kind == "group" else item.get("teacher")) or ""
        if title:
            break

    from app.services import schedule_data as SD

    # Найденное расписание чаще хотят оставить у себя, чем посмотреть
    # один раз: своя группа, поток военной подготовки, соседняя группа
    keep = btn("⭐ Это моя группа" if kind == "group" else "⭐ Следить",
               f"schkeep:{kind}:{ruz_id}")
    await api.send_message(
        user_id,
        SV.week_from_lessons(SD.collapse(lessons), monday,
                             subtitle=title, html=False),
        [[keep], [btn("← К расписанию", "schedule"), btn("Меню", "menu")]],
    )


async def handle_keep_schedule(user_id: int, kind: str, ruz_id: str) -> None:
    """Добавляет найденное расписание в список и делает его основным."""
    from app.services import watch_service as WS

    with session_scope() as db:
        user = S.get_user(db, channel=CHANNEL, external_id=user_id)
        if user is None:
            user = S.register_open(db, channel=CHANNEL, external_id=user_id,
                                   display_name=f"Пользователь {user_id}")
        if kind == "group":
            result = S.set_group_by_ruz(db, user=user, ruz_id=ruz_id)
        else:
            try:
                watch = WS.add_watch(db, user, kind="teacher", ruz_id=ruz_id,
                                     title=user.display_name or "Преподаватель")
                WS.set_primary(db, user.id, watch.id)
                result = S.Result.success("Расписание добавлено")
            except WS.WatchError as exc:
                result = S.Result.failure(exc.message)
        role = Role(user.role)

    await api.send_message(user_id,
                           ("✅ " if result.ok else "❌ ") + result.message,
                           main_menu(role))


async def handle_questions(user_id: int) -> None:
    """
    Очередь проверки вопросов — то же, что в Telegram.

    Расхождение между мессенджерами здесь недопустимо: староста
    может пользоваться любым, а вопросы группы одни и те же.
    """
    with session_scope() as db:
        user = S.get_user(db, channel=CHANNEL, external_id=user_id)
        if not user:
            await api.send_message(user_id, "Отправьте /start")
            return
        items = S.pending_comments(db, user=user)

    if not items:
        await api.send_message(
            user_id,
            D.header("Вопросы к заданиям", "", D.ICONS["homework"], html=False)
            + "\n\n" + D.empty_state(
                "Непроверенных вопросов нет",
                "Новые появятся здесь, как только их зададут."),
            menu_only())
        return

    for item in items[:10]:
        text = (f"{item['homework_title']}\n{item['group_name']}\n\n"
                f"{item['author_name'] or 'Обучающийся'}:\n{item['text']}")
        await api.send_message(user_id, text, [[
            btn("✅ Опубликовать", f"cok:{item['id']}"),
            btn("✕ Отклонить", f"cno:{item['id']}"),
        ]])
    if len(items) > 10:
        await api.send_message(user_id,
                               f"…и ещё {len(items) - 10}. Остальные — в приложении.")


async def handle_decide_comment(user_id: int, comment_id: int,
                                approve: bool) -> None:
    with session_scope() as db:
        user = S.get_user(db, channel=CHANNEL, external_id=user_id)
        result = (S.decide_comment(db, user=user, comment_id=comment_id,
                                   approve=approve)
                  if user else S.Result.failure("Отправьте /start"))
    await api.send_message(user_id, ("✅ " if result.ok else "❌ ") + result.message)


async def handle_question_notify(user_id: int, enabled: bool) -> None:
    """Уведомления о новых вопросах — выключаемые."""
    with session_scope() as db:
        user = S.get_user(db, channel=CHANNEL, external_id=user_id)
        if not user:
            await api.send_message(user_id, "Отправьте /start для входа")
            return
        result = S.set_comment_notify(db, user=user, enabled=enabled)
    await api.send_message(user_id, f"✅ {result.message}", menu_only())


async def handle_digest(user_id: int, enabled: bool) -> None:
    """Подписка на утреннюю рассылку расписания."""
    with session_scope() as db:
        user = S.get_user(db, channel=CHANNEL, external_id=user_id)
        if not user:
            await api.send_message(user_id, "Отправьте /start для входа")
            return
        result = S.set_morning_digest(db, user=user, enabled=enabled)
    await api.send_message(user_id, f"✅ {result.message}", menu_only())


async def handle_erase_request(user_id: int) -> None:
    with session_scope() as db:
        if not S.get_user(db, channel=CHANNEL, external_id=user_id):
            await api.send_message(user_id, "Вы не зарегистрированы", menu_only())
            return
    await api.send_message(
        user_id,
        D.erasure_warning(html=False),
        [[btn("Да, удалить мои данные", "erase:confirm")], [btn("Отмена", "menu")]],
    )


async def handle_erase_confirm(user_id: int) -> None:
    with session_scope() as db:
        user = S.get_user(db, channel=CHANNEL, external_id=user_id)
        if not user:
            await api.send_message(user_id, "Данные уже удалены", menu_only())
            return
        result = S.erase_user_data(db, user=user)
    await api.send_message(user_id, ("✅ " if result.ok else "❌ ") + result.message,
                           menu_only())


async def handle_structure(user_id: int) -> None:
    from app import fa_structure as FA

    await api.send_message(
        user_id,
        D.structure_screen(FA.UNIVERSITY, FA.stats(), FA.FACULTIES, html=False),
        back_menu(),
    )


async def handle_faculty(user_id: int, text: str) -> None:
    from app import fa_structure as FA

    code = text.replace("/faculty", "").strip().lower()
    if not code:
        codes = ", ".join(f["code"] for f in FA.FACULTIES)
        await api.send_message(user_id, f"Укажите код факультета.\nДоступные: {codes}",
                               menu_only())
        return
    fac = FA.FACULTY_BY_CODE.get(code)
    if not fac:
        await api.send_message(user_id, "Факультет не найден. Список: /structure",
                               menu_only())
        return

    await api.send_message(user_id, D.faculty_screen(fac, html=False), back_menu())


async def handle_admin(user_id: int) -> None:
    from app.models import Group, Homework
    from app.models import User as UserModel

    with session_scope() as db:
        user = S.get_user(db, channel=CHANNEL, external_id=user_id)
        if not user or Role(user.role) < Role.DEPT_ADMIN:
            await api.send_message(user_id, "Недостаточно прав", menu_only())
            return
        text = D.admin_screen({
            "groups": db.query(Group).count(),
            "users": db.query(UserModel).filter(
                UserModel.is_anonymized == False).count(),  # noqa: E712
            "homeworks": db.query(Homework).filter(
                Homework.is_deleted == False).count(),  # noqa: E712
        }, html=False)
    await api.send_message(user_id, text, admin_menu())


def _parse_name_create(text: str) -> tuple[str, bool]:
    """«НАЗВАНИЕ --create» → (название, нужно ли заводить новую запись)."""
    name = (text or "").strip()
    create = False
    if name.lower().endswith("--create"):
        create = True
        name = name[:-len("--create")].strip()
    return name, create


async def handle_set_password(user_id: int, text: str) -> None:
    parts = text.split(maxsplit=1)
    if len(parts) < 2:
        await api.send_message(
            user_id,
            "Использование: /set_password БАиА25-1\n"
            "Для новой группы, которой ещё нет в системе: "
            "/set_password БАиА25-1 --create",
            menu_only())
        return

    group_name, create = _parse_name_create(parts[1])

    with session_scope() as db:
        user = S.get_user(db, channel=CHANNEL, external_id=user_id)
        if not user:
            return
        result = S.set_group_password(db, user=user, group_name=group_name,
                                      create=create)
    if not result.ok:
        await api.send_message(user_id, f"❌ {result.message}", menu_only())
        return
    await api.send_message(
        user_id,
        D.password_issued(result.data["group_name"], result.data["password"],
                          html=False),
        menu_only(),
    )


async def handle_group_password_prompt(user_id: int) -> None:
    dialogs.set(user_id, ST_GROUP_PASSWORD)
    await api.send_message(
        user_id,
        "🔑 Введите название группы.\n\n"
        "Пароль старосты выпускается заново — прежний перестанет "
        "работать. Для новой группы допишите через пробел --create.",
        cancel_only(),
    )


async def handle_group_password_input(user_id: int, text: str) -> None:
    name, create = _parse_name_create(text)
    with session_scope() as db:
        user = S.get_user(db, channel=CHANNEL, external_id=user_id)
        if not user:
            return
        result = S.set_group_password(db, user=user, group_name=name, create=create)

    if not result.ok:
        await api.send_message(user_id, f"❌ {result.message}", cancel_only())
        return
    dialogs.clear(user_id)
    await api.send_message(
        user_id,
        D.password_issued(result.data["group_name"], result.data["password"],
                          html=False),
        admin_menu(),
    )


async def handle_set_teacher_password(user_id: int, text: str) -> None:
    parts = text.split(maxsplit=1)
    if len(parts) < 2:
        await api.send_message(
            user_id,
            "Использование: /set_teacher_password ivanov "
            "(логин или полное ФИО)\n"
            "Для нового преподавателя: /set_teacher_password "
            "Иванов Иван Иванович --create",
            menu_only())
        return

    name_or_login, create = _parse_name_create(parts[1])
    with session_scope() as db:
        user = S.get_user(db, channel=CHANNEL, external_id=user_id)
        if not user:
            return
        result = S.set_teacher_password(db, user=user, name_or_login=name_or_login,
                                        create=create)
    if not result.ok:
        await api.send_message(user_id, f"❌ {result.message}", menu_only())
        return
    await api.send_message(
        user_id,
        D.teacher_password_issued(result.data["teacher_name"], result.data["login"],
                                  result.data["password"], html=False),
        menu_only(),
    )


async def handle_teacher_password_prompt(user_id: int) -> None:
    dialogs.set(user_id, ST_TEACHER_PASSWORD)
    await api.send_message(
        user_id,
        "🔑 Введите логин или полное ФИО преподавателя.\n\n"
        "Пароль выпускается заново — прежний перестанет работать. "
        "Для нового преподавателя допишите через пробел --create "
        "(тогда нужно полное ФИО).",
        cancel_only(),
    )


async def handle_teacher_password_input(user_id: int, text: str) -> None:
    name_or_login, create = _parse_name_create(text)
    with session_scope() as db:
        user = S.get_user(db, channel=CHANNEL, external_id=user_id)
        if not user:
            return
        result = S.set_teacher_password(db, user=user, name_or_login=name_or_login,
                                        create=create)

    if not result.ok:
        await api.send_message(user_id, f"❌ {result.message}", cancel_only())
        return
    dialogs.clear(user_id)
    await api.send_message(
        user_id,
        D.teacher_password_issued(result.data["teacher_name"], result.data["login"],
                                  result.data["password"], html=False),
        admin_menu(),
    )


async def handle_groups_list(user_id: int, text: str) -> None:
    from app.models import Group

    parts = text.split(maxsplit=1)
    query = parts[1] if len(parts) > 1 else ""
    with session_scope() as db:
        user = S.get_user(db, channel=CHANNEL, external_id=user_id)
        if not user or Role(user.role) < Role.DEPT_ADMIN:
            await api.send_message(user_id, "Недостаточно прав", menu_only())
            return
        rows = (S.search_groups(db, query=query, limit=30) if query
                else db.query(Group).order_by(Group.name).limit(30).all())
        items = [(g.name, bool(g.editor_password_hash), g.subscription_active) for g in rows]

    if not items:
        await api.send_message(user_id, "Группы не найдены", menu_only())
        return
    await api.send_message(user_id, D.groups_screen(items, html=False), menu_only())


# ── Импорт преподавателей по списку ФИО ────────────────────────────
#
# Для деканата: список преподавателей факультета — заводится вручную,
# а не только через автосинхронизацию с ruz.fa.ru (та заводит препода,
# только когда он встретился в чьём-то расписании). MAX не умеет
# принимать файлы (см. app/bots/commands.py), поэтому список — обычным
# сообщением, по имени в строке или через запятую; итоговые пароли
# всё равно сохраняются в общую таблицу Excel на сервере, как и при
# любом другом перевыпуске (app/services/password_book.py) — файл
# отдельно можно забрать через Telegram-бота или консоль.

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


async def handle_import_teachers_start(user_id: int) -> None:
    with session_scope() as db:
        user = S.get_user(db, channel=CHANNEL, external_id=user_id)
        if not user or Role(user.role) < Role.DEPT_ADMIN:
            await api.send_message(user_id, "Недостаточно прав", menu_only())
            return

    dialogs.set(user_id, ST_TEACHERS_IMPORT)
    await api.send_message(
        user_id,
        "📥 Импорт преподавателей\n\n"
        "Пришлите список ФИО — по одному в строке или через запятую.\n\n"
        "Каждому будет выпущен новый пароль — в том числе тем, у кого "
        "он уже есть (прежний перестанет работать). Кого ещё нет в "
        "системе — заведём.",
        cancel_only(),
    )


async def handle_teachers_list_input(user_id: int, text: str) -> None:
    names = _parse_teacher_names(text)
    if not names:
        await api.send_message(
            user_id, "Не нашлось ни одного имени. Пришлите список заново.",
            cancel_only(),
        )
        return

    dialogs.set(user_id, ST_TEACHERS_IMPORT, names=names)
    preview = ", ".join(names[:15])
    more = f" и ещё {len(names) - 15}" if len(names) > 15 else ""
    await api.send_message(
        user_id,
        f"Найдено имён: {len(names)}\n{preview}{more}\n\n"
        "⚠️ Прежние пароли всех перечисленных преподавателей перестанут "
        "работать сразу — вместо них будут выданы новые. Продолжить?",
        [[btn("✅ Выдать пароли", "timp:confirm"), btn("Отмена", "menu")]],
    )


async def handle_teachers_import_confirm(user_id: int) -> None:
    dialog = dialogs.get(user_id)
    names: list[str] = dialog.data.get("names", [])
    dialogs.clear(user_id)
    if not names:
        await api.send_message(
            user_id, "Список потерян, начните заново: /import_teachers",
            menu_only(),
        )
        return

    await api.send_message(user_id, f"⏳ Обрабатываю {len(names)} преподавателей...")

    from app.services import password_book
    from app.services.sync_service import import_teachers_by_name

    with session_scope() as db:
        user = S.get_user(db, channel=CHANNEL, external_id=user_id)
        if not user or Role(user.role) < Role.DEPT_ADMIN:
            await api.send_message(user_id, "Недостаточно прав", menu_only())
            return
        result = import_teachers_by_name(db, names)
        S.write_audit(
            db, action="bot_teachers_import", user=user,
            detail=f"имён в списке: {len(names)}, "
                   f"создано: {result.teachers_created}, "
                   f"обновлено: {result.teachers_updated}",
        )
        db.commit()
        saved_path = (
            password_book.record(db, reason="импорт преподавателей (MAX)",
                                 teachers=result.teacher_rows)
            if result.teacher_rows else None
        )

    lines = [
        "✅ Импорт завершён",
        f"Создано: {result.teachers_created}",
        f"Обновлено: {result.teachers_updated}",
    ]
    if result.skipped:
        lines.append(f"⚠️ Пропущено из-за ошибок: {result.skipped}")
    if result.errors:
        lines.append("")
        lines.extend(result.errors[:5])
    await api.send_message(user_id, "\n".join(lines), menu_only())

    if result.teacher_rows:
        rows_text = "\n".join(
            f"{r['name']} · {r['login']} · {r['password']}"
            for r in result.teacher_rows[:40]
        )
        more = (f"\n… и ещё {len(result.teacher_rows) - 40}"
                if len(result.teacher_rows) > 40 else "")
        file_note = f" ({saved_path.name})" if saved_path else ""
        await api.send_message(
            user_id,
            "🔑 Логины и пароли (MAX не умеет отправлять файлы):\n\n"
            f"{rows_text}{more}\n\n"
            f"Полная таблица сохранена на сервере{file_note} — заберите "
            "через Telegram-бота или консоль.",
        )


# ── Массовый перевыпуск паролей ─────────────────────────────────────
#
# Показать «действующие» пароли нельзя — в базе только необратимый
# отпечаток, поэтому единственный способ — выпустить новые прямо
# сейчас, для всех групп или всех преподавателей области ответственности
# разом. MAX не умеет отправлять файлы, поэтому таблица выводится
# текстом (первые 40 строк), а целиком сохраняется в общий Excel на
# сервере — как и при любом другом перевыпуске (см. password_book.py).

async def handle_export_group_passwords_start(user_id: int) -> None:
    with session_scope() as db:
        user = S.get_user(db, channel=CHANNEL, external_id=user_id)
        if not user or Role(user.role) < Role.DEPT_ADMIN:
            await api.send_message(user_id, "Недостаточно прав", menu_only())
            return
        preview = S.preview_group_passwords_export(db, user=user)
    if not preview.ok:
        await api.send_message(user_id, preview.message, menu_only())
        return
    await api.send_message(
        user_id,
        f"{preview.message}.\n\n"
        "⚠️ Прежние пароли всех этих групп перестанут работать сразу — "
        "вместо них будут выданы новые. Продолжить?",
        [[btn("✅ Выдать пароли", "gpwd:confirm"), btn("Отмена", "menu")]],
    )


async def handle_export_group_passwords_confirm(user_id: int) -> None:
    await api.send_message(user_id, "⏳ Перевыпускаю пароли групп...")

    with session_scope() as db:
        user = S.get_user(db, channel=CHANNEL, external_id=user_id)
        if not user or Role(user.role) < Role.DEPT_ADMIN:
            await api.send_message(user_id, "Недостаточно прав", menu_only())
            return
        result = S.export_group_passwords(db, user=user)

    if not result.ok:
        await api.send_message(user_id, result.message, menu_only())
        return

    await api.send_message(user_id, f"✅ {result.message}", menu_only())

    rows = result.data.get("rows") or []
    if rows:
        saved_name = result.data.get("saved_to", "")
        rows_text = "\n".join(
            f"{r['group']} · {r['editor_password']}" for r in rows[:40]
        )
        more = f"\n… и ещё {len(rows) - 40}" if len(rows) > 40 else ""
        file_note = f" ({saved_name})" if saved_name else ""
        await api.send_message(
            user_id,
            "🔑 Группа и пароль старосты (MAX не умеет отправлять файлы):\n\n"
            f"{rows_text}{more}\n\n"
            f"Полная таблица сохранена на сервере{file_note} — заберите "
            "через Telegram-бота или консоль.",
        )


async def handle_export_teacher_passwords_start(user_id: int) -> None:
    with session_scope() as db:
        user = S.get_user(db, channel=CHANNEL, external_id=user_id)
        if not user or Role(user.role) < Role.DEPT_ADMIN:
            await api.send_message(user_id, "Недостаточно прав", menu_only())
            return
        preview = S.preview_teacher_passwords_export(db, user=user)
    if not preview.ok:
        await api.send_message(user_id, preview.message, menu_only())
        return
    await api.send_message(
        user_id,
        f"{preview.message}.\n\n"
        "⚠️ Пароли преподавателей, которые ещё не меняли пароль сами, "
        "будут перевыпущены. Тех, кто уже сменил пароль лично, это не "
        "коснётся. Продолжить?",
        [[btn("✅ Выдать пароли", "tpwd:confirm"), btn("Отмена", "menu")]],
    )


async def handle_export_teacher_passwords_confirm(user_id: int) -> None:
    await api.send_message(user_id, "⏳ Перевыпускаю пароли преподавателей...")

    with session_scope() as db:
        user = S.get_user(db, channel=CHANNEL, external_id=user_id)
        if not user or Role(user.role) < Role.DEPT_ADMIN:
            await api.send_message(user_id, "Недостаточно прав", menu_only())
            return
        result = S.export_teacher_passwords(db, user=user)

    if not result.ok:
        await api.send_message(user_id, result.message, menu_only())
        return

    await api.send_message(user_id, f"✅ {result.message}", menu_only())

    rows = result.data.get("rows") or []
    if rows:
        saved_name = result.data.get("saved_to", "")
        rows_text = "\n".join(
            f"{r['name']} · {r['login']} · {r['password']}" for r in rows[:40]
        )
        more = f"\n… и ещё {len(rows) - 40}" if len(rows) > 40 else ""
        file_note = f" ({saved_name})" if saved_name else ""
        await api.send_message(
            user_id,
            "🔑 Логины и пароли (MAX не умеет отправлять файлы):\n\n"
            f"{rows_text}{more}\n\n"
            f"Полная таблица сохранена на сервере{file_note} — заберите "
            "через Telegram-бота или консоль.",
        )


# ══════════════════════════════════════════════════════════════════
#  МАРШРУТИЗАЦИЯ
# ══════════════════════════════════════════════════════════════════

async def route_message(update: dict) -> None:
    message = update.get("message", {})
    user_id = sender_id(message)
    if not user_id:
        return
    text = (message.get("body", {}) or {}).get("text", "") or ""
    sender = message.get("sender") or message.get("user") or {}
    name = sender.get("name") or f"Пользователь {user_id}"

    # Команды имеют приоритет над состоянием диалога.
    # В групповых чатах клиенты дописывают к команде имя бота
    # («/menu@fa_student_bot») — суффикс отбрасываем.
    command = text.strip().lower().split()[0] if text.strip() else ""
    if "@" in command:
        command = command.split("@", 1)[0]
    commands = {
        "/start": lambda: handle_start(user_id, name),
        "/editor": lambda: handle_editor(user_id),
        "/login": lambda: handle_login_start(user_id),
        "/menu": lambda: handle_menu(user_id),
        "/help": lambda: handle_help(user_id),
        "/whoami": lambda: handle_profile(user_id),
        "/structure": lambda: handle_structure(user_id),
        "/faculty": lambda: handle_faculty(user_id, text),
        "/delete_my_data": lambda: handle_erase_request(user_id),
        "/set_password": lambda: handle_set_password(user_id, text),
        "/set_teacher_password": lambda: handle_set_teacher_password(user_id, text),
        "/groups": lambda: handle_groups_list(user_id, text),
        "/import_teachers": lambda: handle_import_teachers_start(user_id),
        "/export_group_passwords": lambda: handle_export_group_passwords_start(user_id),
        "/export_teacher_passwords": lambda: handle_export_teacher_passwords_start(user_id),
        "/schedule": lambda: handle_schedule_menu(user_id),
        "/watches": lambda: handle_watches(user_id),
        "/questions": lambda: handle_questions(user_id),
        "/questions_on": lambda: handle_question_notify(user_id, True),
        "/questions_off": lambda: handle_question_notify(user_id, False),
        "/exams": lambda: handle_exams(user_id),
        "/today": lambda: handle_schedule_day(user_id, 0),
        "/tomorrow": lambda: handle_schedule_day(user_id, 1),
        "/week": lambda: handle_schedule_week(user_id),
        "/now": lambda: handle_schedule_now(user_id),
        "/day": lambda: handle_schedule_day_command(user_id, text),
        "/homework": lambda: handle_homeworks(user_id, True),
        "/materials": lambda: handle_materials(user_id),
        "/digest_on": lambda: handle_digest(user_id, True),
        "/digest_off": lambda: handle_digest(user_id, False),
    }
    if command == "/cancel":
        dialogs.clear(user_id)
        await api.send_message(user_id, "Действие отменено")
        return
    if command in commands:
        await commands[command]()
        return

    dialog = dialogs.get(user_id)
    handlers = {
        ST_PASSWORD:   lambda: handle_password(user_id, text, name),
        ST_LOGIN:      lambda: handle_login_input(user_id, text, name),
        ST_HW_GROUPS:  lambda: handle_groups_input(user_id, text),
        ST_HW_SUBJECT: lambda: handle_subject_input(user_id, text),
        ST_HW_TITLE:   lambda: handle_title_input(user_id, text),
        ST_HW_DESC:    lambda: handle_description_input(user_id, text),
        ST_HW_DUE:     lambda: handle_due_date_input(user_id, text),
        ST_SCH_GROUP:   lambda: handle_schedule_search(user_id, text, "group"),
        ST_SCH_TEACHER: lambda: handle_schedule_search(user_id, text, "person"),
        ST_SCH_DATE:    lambda: handle_schedule_date_input(user_id, text),
        ST_TEACHERS_IMPORT: lambda: handle_teachers_list_input(user_id, text),
        ST_GROUP_PASSWORD: lambda: handle_group_password_input(user_id, text),
        ST_TEACHER_PASSWORD: lambda: handle_teacher_password_input(user_id, text),
    }
    if dialog.state in handlers:
        await handlers[dialog.state]()
        return

    with session_scope() as db:
        known = S.get_user(db, channel=CHANNEL, external_id=user_id) is not None
    await api.send_message(
        user_id,
        "Не понимаю команду. Откройте меню: /menu" if known
        else "Для начала работы отправьте /start",
    )


def _update_key(update: dict, kind: str) -> str:
    """
    Ключ для отсева повторно пришедших событий.

    У нажатия кнопки ключом обязан быть callback_id. Прежний код брал
    сначала `message.body.mid`, а в событии нажатия поле `message` тоже
    есть — это сообщение бота, к которому прикреплены кнопки. Оно одно
    и то же для всех нажатий, поэтому срабатывала лишь первая кнопка,
    а каждая следующая отсеивалась как «уже обработана».
    """
    if kind in ("message_callback", "callback"):
        callback_id = update.get("callback", {}).get("callback_id")
        if callback_id:
            return str(callback_id)
    else:
        mid = update.get("message", {}).get("body", {}).get("mid")
        if mid:
            return str(mid)
    return f"{kind}:{update.get('timestamp', '')}"


def sender_id(payload: dict) -> int | None:
    """
    Идентификатор того, кто вызвал событие.

    В событии сообщения отправитель лежит в `message.sender`,
    а в событии нажатия кнопки — в `callback.user`. Поле называется
    по-разному, а код читал только «sender»: у нажатий он пустой,
    обработчик выходил в первой же строке, и кнопки молча не работали.

    Проверяем оба имени, чтобы переименование в чужом API не роняло
    кнопки снова и молча.
    """
    for key in ("user", "sender", "from"):
        holder = payload.get(key)
        if isinstance(holder, dict) and holder.get("user_id"):
            return holder["user_id"]
    return None


async def route_callback(update: dict) -> None:
    callback = update.get("callback", {})
    payload = callback.get("payload", "") or ""
    callback_id = callback.get("callback_id", "")

    user_id = sender_id(callback)
    if not user_id:
        # Запасной вариант: у некоторых событий отправитель указан
        # только в исходном сообщении
        user_id = sender_id(update.get("message", {}))
    if not user_id:
        log.warning("В событии кнопки не найден отправитель",
                    callback_keys=sorted(callback), payload=payload[:60])
        return

    if callback_id and not payload.startswith(("hwdone:", "hwdel:")):
        await api.answer_callback(callback_id)

    simple = {
        "menu": lambda: handle_menu(user_id),
        "help": lambda: handle_help(user_id),
        "profile": lambda: handle_profile(user_id),
        "materials": lambda: handle_materials(user_id),
        "admin": lambda: handle_admin(user_id),
        "hw:active": lambda: handle_homeworks(user_id, True),
        "hw:all": lambda: handle_homeworks(user_id, False),
        "hw:new": lambda: handle_new_homework(user_id),
        "hwg:all": lambda: handle_use_all_groups(user_id),
        "erase:confirm": lambda: handle_erase_confirm(user_id),
        "schedule": lambda: handle_schedule_menu(user_id),
        "sch:today": lambda: handle_schedule_day(user_id, 0),
        "sch:tomorrow": lambda: handle_schedule_day(user_id, 1),
        "sch:week": lambda: handle_schedule_week(user_id),
        "sch:now": lambda: handle_schedule_now(user_id),
        "sch:pick": lambda: handle_schedule_date_prompt(user_id),
        "sch:findg": lambda: handle_schedule_search_prompt(user_id, "group"),
        "sch:findt": lambda: handle_schedule_search_prompt(user_id, "person"),
        "sch:exams": lambda: handle_exams(user_id),
        "watches": lambda: handle_watches(user_id),
        "questions": lambda: handle_questions(user_id),
        "timp:confirm": lambda: handle_teachers_import_confirm(user_id),
        "admin:import_teachers": lambda: handle_import_teachers_start(user_id),
        "admin:group_password": lambda: handle_group_password_prompt(user_id),
        "admin:teacher_password": lambda: handle_teacher_password_prompt(user_id),
        "admin:groups_list": lambda: handle_groups_list(user_id, "/groups"),
        "admin:export_group_passwords": lambda: handle_export_group_passwords_start(user_id),
        "admin:export_teacher_passwords": lambda: handle_export_teacher_passwords_start(user_id),
        "gpwd:confirm": lambda: handle_export_group_passwords_confirm(user_id),
        "tpwd:confirm": lambda: handle_export_teacher_passwords_confirm(user_id),
    }
    if payload in simple:
        await simple[payload]()
        return

    if ":" in payload:
        prefix, _, value = payload.partition(":")
        try:
            if prefix == "hwv":
                await handle_view_homework(user_id, int(value))
            elif prefix == "hwdone":
                await handle_toggle_completion(user_id, int(value), callback_id)
            elif prefix == "hwdel":
                await handle_delete_homework(user_id, int(value), callback_id)
            elif prefix == "hwd":
                await finish_homework(user_id, date.fromisoformat(value))
            elif prefix == "schd":
                await handle_schedule_date(user_id, date.fromisoformat(value))
            elif prefix == "schg":
                await handle_schedule_of(user_id, "group", value)
            elif prefix == "scht":
                await handle_schedule_of(user_id, "teacher", value)
            elif prefix == "wdrop":
                await handle_watch_drop(user_id, int(value))
            elif prefix == "wbell":
                await handle_watch_notify(user_id, int(value))
            elif prefix == "cok":
                await handle_decide_comment(user_id, int(value), True)
            elif prefix == "cno":
                await handle_decide_comment(user_id, int(value), False)
            elif prefix == "schkeep":
                kind, _, ruz_id = value.partition(":")
                await handle_keep_schedule(user_id, kind, ruz_id)
            else:
                log.warning("Неизвестный callback", payload=payload)
        except (ValueError, TypeError) as exc:
            log.warning("Некорректный callback", payload=payload, error=str(exc))


# ══════════════════════════════════════════════════════════════════
#  ЦИКЛ ОПРОСА
# ══════════════════════════════════════════════════════════════════

async def run() -> None:
    if not settings.MAX_BOT_TOKEN:
        raise RuntimeError("MAX_BOT_TOKEN не задан")

    # Причина сбоя должна относиться к этой попытке запуска, а не
    # остаться от прошлых запросов: иначе диагноз соврёт повторно.
    api.last_failure = ""
    me = await api.get_me()
    if not me or not me.get("user_id"):
        failure = api.last_failure
        await api.close()
        if failure == "tls":
            raise RuntimeError(trust_hint())
        if failure == "network":
            raise RuntimeError(
                f"Сервер MAX недоступен: {API_BASE}\n"
                "Проверьте подключение к сети, прокси и брандмауэр."
            )
        raise RuntimeError(
            "MAX не подтвердил токен.\n"
            "Проверьте MAX_BOT_TOKEN в .env — токен выдаётся на dev.max.ru "
            f"в разделе «Чат-боты». Также убедитесь, что сервер имеет доступ "
            f"к {API_BASE}."
        )
    log.info("MAX-бот запущен", name=me.get("name"), bot_id=me.get("user_id"))

    # Сбой регистрации команд не повод не запускаться: бот полностью
    # работоспособен и без подсказок в интерфейсе.
    if await api.set_commands():
        log.info("Команды объявлены мессенджеру", count=len(CMD.all_commands("max")))
    else:
        log.warning("Не удалось объявить команды — подсказок в меню не будет")

    marker: int | None = None
    ticks = 0
    backoff = 1

    # Идентификаторы недавно обработанных событий.
    # Если сервер не вернёт новый маркер, те же события придут повторно —
    # без этой проверки пользователи получили бы дубликаты сообщений.
    seen: deque[str] = deque(maxlen=500)
    seen_set: set[str] = set()

    def remember(update_id: str) -> bool:
        """True, если событие новое."""
        if update_id in seen_set:
            return False
        if len(seen) == seen.maxlen:
            seen_set.discard(seen[0])
        seen.append(update_id)
        seen_set.add(update_id)
        return True

    try:
        while True:
            try:
                result = await api.get_updates(marker=marker, timeout=30)

                if result is None:
                    # Запрос не удался: делаем паузу с нарастанием,
                    # иначе при неверном токене цикл забьёт API
                    log.warning("Опрос не удался, пауза", seconds=backoff)
                    await asyncio.sleep(backoff)
                    backoff = min(backoff * 2, 60)
                    continue

                backoff = 1
                updates = result.get("updates", [])

                for update in updates:
                    kind = update.get("update_type", "")
                    update_id = _update_key(update, kind)
                    if not remember(update_id):
                        log.debug("Событие уже обработано, пропуск", id=update_id)
                        continue
                    try:
                        if kind == "message_created":
                            await route_message(update)
                        elif kind in ("message_callback", "callback"):
                            await route_callback(update)
                    except Exception as exc:
                        log.exception("Ошибка обработки события",
                                      update_type=kind, error=str(exc))

                new_marker = result.get("marker")
                if new_marker:
                    marker = new_marker
                elif updates:
                    log.warning("Сервер не вернул маркер при наличии событий")

                ticks += 1
                if ticks % 120 == 0:
                    removed = dialogs.cleanup()
                    if removed:
                        log.info("Очищены брошенные диалоги", count=removed)

            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.exception("Сбой цикла опроса", error=str(exc))
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 60)
    finally:
        await api.close()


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
        log.error("Бот не запущен", reason=str(exc))
        print(f"\nОШИБКА: {exc}\n", file=sys.stderr)
        sys.exit(1)
