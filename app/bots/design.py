"""
app/bots/design.py — единая система оформления сообщений.

Финансовый университет — государственное учреждение, поэтому
оформление сдержанное: минимум украшений, чёткая структура,
крупные заголовки разделов. Значки используются только там,
где они несут смысл (состояние срока, тип раздела), а не для
украшения.

Оба бота импортируют эти функции, поэтому интерфейс в Telegram
и MAX выглядит одинаково.
"""

from __future__ import annotations

from datetime import date

# ══════════════════════════════════════════════════════════════════
#  ЭЛЕМЕНТЫ ОФОРМЛЕНИЯ
# ══════════════════════════════════════════════════════════════════

RULE = "━━━━━━━━━━━━━━━━━━━━━━━"      # разделитель под заголовком раздела
THIN = "───────────────────────"      # разделитель между блоками
BULLET = "▪"                          # маркер элемента списка
ARROW = "→"

# Значки разделов
ICONS = {
    "homework":  "📘",
    "materials": "📗",
    "profile":   "👤",
    "admin":     "⚙️",
    "help":      "❓",
    "structure": "🏛",
    "add":       "✚",
    "calendar":  "📅",
    "file":      "📎",
    "group":     "👥",
    "done":      "✓",
    "warning":   "⚠️",
    "success":   "✓",
    "error":     "✕",
    "info":      "ℹ️",
    "lock":      "🔒",
}

# Состояния срока сдачи: цвет отражает срочность
STATUS = {
    "overdue":  ("🔴", "просрочено"),
    "today":    ("🟠", "сегодня"),
    "tomorrow": ("🟡", "завтра"),
    "soon":     ("🟡", None),
    "normal":   ("🟢", None),
    "done":     ("⚪️", "выполнено"),
}

MONTHS_GENITIVE = [
    "января", "февраля", "марта", "апреля", "мая", "июня",
    "июля", "августа", "сентября", "октября", "ноября", "декабря",
]


# ══════════════════════════════════════════════════════════════════
#  БАЗОВЫЕ БЛОКИ
# ══════════════════════════════════════════════════════════════════

def header(title: str, subtitle: str = "", icon: str = "", *, html: bool = True) -> str:
    """
    Заголовок раздела.

        📘 АКТУАЛЬНЫЕ ЗАДАНИЯ
        ━━━━━━━━━━━━━━━━━━━━━━━
        Группа БАиА25-1
    """
    prefix = f"{icon} " if icon else ""
    caption = title.upper()
    line = f"<b>{prefix}{caption}</b>" if html else f"{prefix}{caption}"
    block = f"{line}\n{RULE}"
    if subtitle:
        block += f"\n{subtitle}"
    return block


def field(label: str, value, *, html: bool = True) -> str:
    """Строка «подпись — значение» с выделенным значением."""
    if value in (None, "", []):
        value = "—"
    return f"{label}: <b>{value}</b>" if html else f"{label}: {value}"


def section(title: str, *, html: bool = True) -> str:
    """Подзаголовок внутри сообщения."""
    return f"\n<b>{title}</b>" if html else f"\n{title}"


def notice(text: str, kind: str = "info", *, html: bool = True) -> str:
    """Выделенное уведомление: успех, ошибка, предупреждение."""
    icon = ICONS.get(kind, ICONS["info"])
    return f"{icon} {text}"


def format_date(value: date) -> str:
    """15 июня 2026"""
    return f"{value.day} {MONTHS_GENITIVE[value.month - 1]} {value.year}"


def format_date_short(value: date) -> str:
    """15 июня"""
    return f"{value.day} {MONTHS_GENITIVE[value.month - 1]}"


def deadline_status(due: date, *, completed: bool = False) -> tuple[str, str]:
    """Возвращает (значок, пояснение) для срока сдачи."""
    if completed:
        return STATUS["done"]

    days = (due - date.today()).days
    if days < 0:
        icon, _ = STATUS["overdue"]
        plural = _plural(abs(days), "день", "дня", "дней")
        return icon, f"просрочено на {abs(days)} {plural}"
    if days == 0:
        return STATUS["today"]
    if days == 1:
        return STATUS["tomorrow"]
    if days <= 3:
        icon, _ = STATUS["soon"]
        return icon, f"через {days} {_plural(days, 'день', 'дня', 'дней')}"
    icon, _ = STATUS["normal"]
    return icon, f"через {days} {_plural(days, 'день', 'дня', 'дней')}"


def _plural(n: int, one: str, few: str, many: str) -> str:
    """Склонение числительных: 1 день, 2 дня, 5 дней."""
    n = abs(n) % 100
    if 11 <= n <= 19:
        return many
    n %= 10
    if n == 1:
        return one
    if 2 <= n <= 4:
        return few
    return many


def plural(n: int, one: str, few: str, many: str) -> str:
    """Публичная обёртка склонения — используется в текстах ботов."""
    return _plural(n, one, few, many)


# ══════════════════════════════════════════════════════════════════
#  КАРТОЧКИ
# ══════════════════════════════════════════════════════════════════

def homework_card(
    *, index: int, title: str, subject: str | None, due: date,
    group: str | None = None, completed: bool = False,
    files: int = 0, comments: int = 0, show_group: bool = False,
    html: bool = True,
) -> str:
    """
    Компактная карточка задания для списка.

        🟢 1. Задачи 3.4–3.12
             Математический анализ
             до 15 июня · через 5 дней
    """
    icon, note = deadline_status(due, completed=completed)
    name = f"<b>{title}</b>" if html else title
    lines = [f"{icon} {index}. {name}"]

    detail = subject or "Без предмета"
    if show_group and group:
        detail += f" · {group}"
    lines.append(f"     {detail}")

    when = f"до {format_date_short(due)}"
    if note:
        when += f" · {note}"
    lines.append(f"     {when}")

    marks = []
    if files:
        marks.append(f"{ICONS['file']} {files}")
    if comments:
        marks.append(f"💬 {comments}")
    if marks:
        lines.append("     " + "  ".join(marks))

    return "\n".join(lines)


def homework_detail(
    *, title: str, subject: str | None, group: str | None, due: date,
    description: str = "", author: str = "", files: int = 0,
    completed_count: int = 0, is_completed: bool = False, html: bool = True,
) -> str:
    """Развёрнутая карточка одного задания."""
    icon, note = deadline_status(due, completed=is_completed)
    name = f"<b>{title}</b>" if html else title

    lines = [f"{icon} {name}", RULE, ""]
    lines.append(field("Предмет", subject or "—", html=html))
    lines.append(field("Группа", group or "—", html=html))

    deadline = format_date(due)
    if note:
        deadline += f" ({note})"
    lines.append(field("Срок сдачи", deadline, html=html))

    if description:
        lines += ["", THIN, "", description.strip()]

    footer = []
    if author:
        footer.append(f"Добавил: {author}")
    if files:
        footer.append(f"{ICONS['file']} файлов: {files}")
    if completed_count:
        word = plural(completed_count, "человек", "человека", "человек")
        footer.append(f"{ICONS['done']} выполнили: {completed_count} {word}")
    if footer:
        lines += ["", THIN, ""] + footer

    if is_completed:
        lines += ["", notice("Вы отметили это задание выполненным", "success")]

    return "\n".join(lines)


def material_card(
    *, index: int, title: str, kind: str | None = None,
    subject: str | None = None, files: int = 0, html: bool = True,
) -> str:
    """Карточка учебного материала."""
    name = f"<b>{title}</b>" if html else title
    lines = [f"{BULLET} {index}. {name}"]

    details = [d for d in (kind, subject) if d]
    if details:
        lines.append(f"     {' · '.join(details)}")
    if files:
        word = plural(files, "файл", "файла", "файлов")
        lines.append(f"     {ICONS['file']} {files} {word}")
    return "\n".join(lines)


def empty_state(message: str, hint: str = "") -> str:
    """Сообщение при отсутствии данных — без упрёка, с подсказкой."""
    block = f"\n{message}"
    if hint:
        block += f"\n\n{hint}"
    return block


def progress(step: int, total: int, label: str, *, html: bool = True) -> str:
    """
    Индикатор шага в многошаговом сценарии.

        Шаг 2 из 5 · Предмет
        ●●○○○
    """
    filled = "●" * step + "○" * (total - step)
    line = f"Шаг {step} из {total} · {label}"
    return f"<i>{line}</i>\n{filled}" if html else f"{line}\n{filled}"


# ══════════════════════════════════════════════════════════════════
#  ЭКРАНЫ
# ══════════════════════════════════════════════════════════════════

def welcome_screen(*, html: bool = True) -> str:
    """Приветствие для нового пользователя."""
    return (
        f"{header('ФА Студент', 'Финансовый университет при Правительстве РФ', '🎓', html=html)}\n"
        "\n"
        "Система домашних заданий и учебных материалов.\n"
        "\n"
        f"{section('Что здесь есть', html=html)}\n"
        f"{BULLET} Расписание — своё, чужой группы, преподавателя\n"
        f"{BULLET} Задания вашей группы и сроки сдачи\n"
        f"{BULLET} Учебные материалы и файлы\n"
        f"{BULLET} Напоминания за день до срока\n"
        f"{BULLET} Сообщения о переносах пар\n"
        "\n"
        f"{section('Обработка данных', html=html)}\n"
        "Хранятся имя, идентификатор в мессенджере и учебная группа.\n"
        "Используются только для показа заданий.\n"
        "Удалить в любой момент: /delete_my_data\n"
        "\n"
        f"{THIN}\n"
        "\n"
        "Пароль не нужен: просто выберите свою группу.\n"
        f"{ICONS['lock']} Пароль понадобится только старосте — "
        "чтобы добавлять задания (/editor)."
    )


def profile_screen(profile: dict, *, html: bool = True) -> str:
    """Карточка профиля пользователя."""
    lines = [header("Профиль", icon=ICONS["profile"], html=html), ""]
    lines.append(field("Имя", profile.get("display_name"), html=html))
    lines.append(field("Роль", profile.get("role_title"), html=html))
    lines.append(field("Группа", profile.get("group_name"), html=html))

    academic = [
        ("Факультет", profile.get("faculty_name")),
        ("Уровень", profile.get("level_name")),
        ("Форма обучения", profile.get("form_name")),
        ("Курс", profile.get("course")),
    ]
    present = [(label, value) for label, value in academic if value]
    if present:
        lines.append("")
        lines += [field(label, value, html=html) for label, value in present]

    lines += ["", THIN, "", "Удалить свои данные: /delete_my_data"]
    return "\n".join(lines)


def help_screen(support_email: str = "academy@fa.ru", *, html: bool = True) -> str:
    """Справка по возможностям и командам."""
    code = (lambda s: f"<code>{s}</code>") if html else (lambda s: s)
    return "\n".join([
        header("Справка", icon=ICONS["help"], html=html),
        "",
        section("Основные команды", html=html),
        f"{code('/start')} {ARROW} вход и главное меню",
        f"{code('/menu')} {ARROW} главное меню",
        f"{code('/whoami')} {ARROW} сведения о профиле",
        f"{code('/cancel')} {ARROW} отменить текущее действие",
        "",
        section("Университет", html=html),
        f"{code('/structure')} {ARROW} факультеты и кафедры",
        f"{code('/faculty ff')} {ARROW} сведения о факультете",
        "",
        section("Персональные данные", html=html),
        f"{code('/delete_my_data')} {ARROW} удалить данные о себе",
        "",
        THIN,
        "",
        section("Как это работает", html=html),
        f"{BULLET} Задания появляются, когда их добавит староста",
        f"{BULLET} За день до срока приходит напоминание",
        f"{BULLET} Отметка о выполнении видна только вам и старосте",
        "",
        f"Поддержка: {support_email}",
    ])


def admin_screen(stats: dict, *, html: bool = True) -> str:
    """Панель управления для кафедр и деканатов."""
    return "\n".join([
        header("Управление", icon=ICONS["admin"], html=html),
        "",
        section("Сводка", html=html),
        field("Групп", stats.get("groups", 0), html=html),
        field("Пользователей", stats.get("users", 0), html=html),
        field("Заданий", stats.get("homeworks", 0), html=html),
        "",
        THIN,
        "",
        "Действия — кнопками ниже. Пароль нельзя посмотреть повторно — "
        "только выпустить новый; прежний тут же перестаёт работать.",
    ])


def structure_screen(university: dict, stats: dict, faculties: list,
                     *, html: bool = True) -> str:
    """Структура университета."""
    code = (lambda s: f"<code>{s}</code>") if html else (lambda s: s)
    lines = [
        header(university["short_name"], f"Основан в {university['founded']} году",
               ICONS["structure"], html=html),
        "",
        f"📍 {university['address']}",
        "",
        section("Структура", html=html),
        field("Факультетов", stats["faculties"], html=html),
        field("Кафедр", stats["departments"], html=html),
        field("Филиалов", stats["branches"], html=html),
        field("Колледжей", stats["colleges"], html=html),
        "",
        THIN,
        "",
        section("Факультеты", html=html),
    ]
    for f in faculties:
        lines.append(f"{code(f['code']):<12} {f['short']}")
        lines.append(f"     {f['name']}")
    lines += ["", f"Подробнее: {code('/faculty КОД')}, например {code('/faculty ff')}"]
    return "\n".join(lines)


def faculty_screen(faculty: dict, *, html: bool = True) -> str:
    """Карточка факультета с кафедрами."""
    lines = [
        header(faculty["short"], faculty["name"], ICONS["structure"], html=html),
        "",
    ]
    if faculty.get("address"):
        lines.append(f"📍 {faculty['address']}")
    if faculty.get("phone"):
        lines.append(f"☎️ {faculty['phone']}")
    if faculty.get("email"):
        lines.append(f"✉️ {faculty['email']}")

    departments = faculty.get("departments", [])
    lines += ["", THIN, "",
              section(f"Кафедры ({len(departments)})", html=html)]

    regular = [d for d in departments if not d.get("base")]
    base = [d for d in departments if d.get("base")]

    for d in regular:
        lines.append(f"{BULLET} {d['name']}")
    if base:
        lines.append("")
        lines.append("Базовые кафедры с компаниями-партнёрами:")
        for d in base:
            lines.append(f"🤝 {d['name']}")
    return "\n".join(lines)


def groups_screen(items: list[tuple[str, bool, bool]], *, html: bool = True) -> str:
    """
    Список групп для администратора.
    items: [(название, есть_пароль, подписка_активна)]
    """
    lines = [header(f"Группы ({len(items)})", icon=ICONS["group"], html=html), ""]
    for name, has_password, active in items:
        marker = "🟢" if active else "⚪️"
        row = f"{marker} {name}"
        if not has_password:
            row += f"   {ICONS['warning']} без пароля"
        lines.append(row)
    if any(not p for _, p, _ in items):
        lines += ["", THIN, "",
                  f"{ICONS['warning']} Группы без пароля недоступны обучающимся.",
                  "Задать пароль: /set_password НАЗВАНИЕ"]
    return "\n".join(lines)


def password_issued(group_name: str, password: str, *, html: bool = True) -> str:
    """Сообщение с выданным паролем группы."""
    code = (lambda s: f"<code>{s}</code>") if html else (lambda s: s)
    return "\n".join([
        notice(f"Пароль для группы {group_name} установлен", "success"),
        "",
        field("Группа", group_name, html=html),
        f"Пароль: {code(password)}",
        "",
        THIN,
        "",
        f"{ICONS['warning']} Передайте пароль старосте лично "
        "и удалите это сообщение из переписки.",
        "Прежний пароль группы больше не действует.",
    ])


def teacher_password_issued(teacher_name: str, login: str, password: str,
                            *, html: bool = True) -> str:
    """Сообщение с выданным паролем преподавателя."""
    code = (lambda s: f"<code>{s}</code>") if html else (lambda s: s)
    return "\n".join([
        notice(f"Пароль для {teacher_name} установлен", "success"),
        "",
        field("Преподаватель", teacher_name, html=html),
        f"Логин: {code(login)}",
        f"Пароль: {code(password)}",
        "",
        THIN,
        "",
        f"{ICONS['warning']} Передайте пароль преподавателю лично "
        "и удалите это сообщение из переписки.",
        "Прежний пароль больше не действует.",
    ])


def erasure_warning(*, html: bool = True) -> str:
    """Предупреждение перед удалением персональных данных."""
    return "\n".join([
        header("Удаление данных", icon=ICONS["warning"], html=html),
        "",
        "Будут удалены:",
        f"{BULLET} имя и идентификатор в мессенджере",
        f"{BULLET} привязка к учебной группе",
        f"{BULLET} отметки о выполнении заданий",
        "",
        "Сохранятся без привязки к вам:",
        f"{BULLET} добавленные вами задания и материалы",
        "",
        THIN,
        "",
        f"{ICONS['warning']} Действие необратимо. Подтверждаете?",
    ])
