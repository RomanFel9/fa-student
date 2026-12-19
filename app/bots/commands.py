"""
app/bots/commands.py — команды, которые бот объявляет мессенджеру.

Список общий для Telegram и MAX: расхождение означало бы, что
в одном мессенджере подсказка есть, а в другом нет — при том что
обрабатываются команды одинаково.

Раньше команды только обрабатывались, но нигде не объявлялись,
поэтому в интерфейсе по нажатию «/» не показывалось ничего,
и узнать о них можно было лишь из справки.
"""

from __future__ import annotations

# (имя без косой черты, описание, только для сотрудников)
# Ограничения: MAX принимает до 32 команд, Telegram — до 100.
# Описание короткое: в списке оно показывается одной строкой.
COMMANDS: tuple[tuple[str, str, bool], ...] = (
    ("start",          "Начать работу с ботом", False),
    ("menu",           "Главное меню", False),
    ("app",            "Открыть приложение", False),
    ("today",          "Расписание на сегодня", False),
    ("tomorrow",       "Расписание на завтра", False),
    ("week",           "Расписание на неделю", False),
    ("now",            "Что сейчас и что дальше", False),
    ("day",            "Расписание на любую дату", False),
    ("schedule",       "Расписание: выбор периода", False),
    ("watches",        "Мои расписания и подписки", False),
    ("exams",          "Сессия: ближайшие экзамены", False),
    ("homework",       "Актуальные задания", False),
    ("materials",      "Учебные материалы", False),
    ("whoami",         "Мой профиль", False),
    ("structure",      "Структура университета", False),
    ("faculty",        "Сведения о факультете по коду", False),
    ("editor",         "Права старосты по паролю", False),
    ("login",          "Личный вход по логину и паролю (для сотрудников)", False),
    ("questions",      "Вопросы к заданиям на проверке", False),
    ("questions_on",   "Включить уведомления о вопросах", False),
    ("questions_off",  "Отключить уведомления о вопросах", False),
    ("digest_on",      "Включить утреннюю рассылку расписания", False),
    ("digest_off",     "Отключить утреннюю рассылку", False),
    ("help",           "Справка", False),
    ("cancel",         "Отменить текущее действие", False),
    ("delete_my_data", "Удалить мои данные", False),
    ("groups",         "Список групп (для сотрудников)", True),
    ("set_password",   "Пароль группы (для сотрудников)", True),
    ("set_teacher_password", "Пароль преподавателя (для сотрудников)", True),
    ("import_groups",  "Импорт групп из Excel (для сотрудников)", True),
    ("import_teachers", "Импорт преподавателей по списку ФИО (для сотрудников)", True),
    ("export_group_passwords", "Перевыпустить пароли всех групп (для сотрудников)", True),
    ("export_teacher_passwords", "Перевыпустить пароли всех преподавателей (для сотрудников)", True),
)


# Мини-приложений в MAX нет, и объявлять там /app значило бы
# показывать в подсказках команду, которая ничего не откроет.
# Файлов в MAX тоже нет — ни принять вложение, ни отправить его
# API платформы не умеет (см. app/bots/max_bot.py), поэтому импорт
# из Excel возможен только в Telegram
TELEGRAM_ONLY = frozenset({"app", "import_groups"})


def _fits(name: str, channel: str) -> bool:
    return channel != "max" or name not in TELEGRAM_ONLY


def public_commands(channel: str = "all") -> list[tuple[str, str]]:
    """Команды для обычного пользователя — без служебных."""
    return [(name, description) for name, description, staff in COMMANDS
            if not staff and _fits(name, channel)]


def all_commands(channel: str = "all") -> list[tuple[str, str]]:
    """
    Объявляемые команды.

    Списки мессенджеров расходятся ровно на то, чего в мессенджере
    нет. Общая основа при этом остаётся одна: разные списки означали бы,
    что подсказка в одном есть, а в другом нет при одинаковой обработке.
    """
    return [(name, description) for name, description, _ in COMMANDS
            if _fits(name, channel)]


def as_max_payload() -> dict:
    """Тело запроса PATCH /me/commands."""
    return {"commands": [{"name": name, "description": description}
                         for name, description in all_commands("max")]}


def help_lines(channel: str = "all") -> list[str]:
    """Строки для экрана справки — тот же список, чтобы не разошёлся."""
    return [f"/{name} — {description}"
            for name, description in all_commands(channel)]
