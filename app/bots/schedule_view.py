"""
app/bots/schedule_view.py — показ расписания в ботах.

Разбор дат и вёрстка вынесены из обработчиков: экраны одинаковы
в Telegram и MAX, различается только разметка (html или обычный
текст), поэтому все функции принимают признак html.

Занятия приходят из ruz_client уже приведёнными к общему виду,
но время и дата в них — строки, и разбирать их приходится терпимо
к формату: университетская система пишет дату то через точку,
то через дефис.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta

from app.bots import design as D

WEEKDAYS = [
    "Понедельник", "Вторник", "Среда", "Четверг",
    "Пятница", "Суббота", "Воскресенье",
]
WEEKDAYS_SHORT = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"]

# Названия видов занятий в системе расписания длинные,
# в сообщении они занимают строку целиком
KIND_SHORT = {
    "лекция": "Лекция",
    "практическое занятие": "Практика",
    "практика": "Практика",
    "семинар": "Семинар",
    "лабораторная работа": "Лабораторная",
    "консультация": "Консультация",
    "экзамен": "Экзамен",
    "зачет": "Зачёт",
    "зачёт": "Зачёт",
    "курсовое проектирование": "Курсовая",
}


# ══════════════════════════════════════════════════════════════════
#  РАЗБОР
# ══════════════════════════════════════════════════════════════════

def parse_date(value: str | None) -> date | None:
    """Дата занятия. Формат зависит от раздела системы расписания."""
    if not value:
        return None
    text = str(value).strip()[:10]
    for fmt in ("%Y.%m.%d", "%Y-%m-%d", "%d.%m.%Y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def parse_time(value: str | None) -> time | None:
    if not value:
        return None
    text = str(value).strip()
    for fmt in ("%H:%M", "%H:%M:%S", "%H.%M"):
        try:
            return datetime.strptime(text, fmt).time()
        except ValueError:
            continue
    return None


MONTHS = {
    "янв": 1, "фев": 2, "мар": 3, "апр": 4, "мая": 5, "май": 5,
    "июн": 6, "июл": 7, "авг": 8, "сен": 9, "окт": 10, "ноя": 11, "дек": 12,
}

RELATIVE = {
    "сегодня": 0, "завтра": 1, "послезавтра": 2, "вчера": -1,
    "позавчера": -2,
}

WEEKDAY_WORDS = {
    "понедельник": 0, "пн": 0, "вторник": 1, "вт": 1,
    "среда": 2, "среду": 2, "ср": 2, "четверг": 3, "чт": 3,
    "пятница": 4, "пятницу": 4, "пт": 4,
    "суббота": 5, "субботу": 5, "сб": 5,
    "воскресенье": 6, "вс": 6,
}


def parse_user_date(text: str, today: date | None = None) -> date | None:
    """
    Дата, введённая человеком.

    Люди пишут дату как придётся: «12.05», «12 мая», «в пятницу»,
    «послезавтра». Требовать один формат — значит заставлять
    подстраиваться под программу, поэтому принимаются все ходовые.

    Год у формы «12.05» не спрашивается, а достраивается: берётся
    ближайшее вхождение этого числа — иначе в декабре запрос «10.01»
    уводил бы на десять месяцев назад.
    """
    if not text:
        return None
    today = today or date.today()
    raw = str(text).strip().lower().replace("ё", "е")
    raw = raw.lstrip("/").strip()
    for prefix in ("в ", "на ", "во "):
        if raw.startswith(prefix):
            raw = raw[len(prefix):].strip()

    if raw in RELATIVE:
        return today + timedelta(days=RELATIVE[raw])

    if raw in WEEKDAY_WORDS:
        # «в пятницу» — ближайшая будущая, включая сегодняшний день
        ahead = (WEEKDAY_WORDS[raw] - today.weekday()) % 7
        return today + timedelta(days=ahead)

    # Сдвиг в днях: «+3», «-1»
    if raw and raw[0] in "+-" and raw[1:].isdigit():
        try:
            return today + timedelta(days=int(raw))
        except OverflowError:
            return None

    normalized = raw.replace("/", ".").replace("-", ".").replace(" ", ".")
    parts = [p for p in normalized.split(".") if p]

    # «12 мая» и «12 мая 2026»
    if len(parts) in (2, 3) and parts[0].isdigit() and not parts[1].isdigit():
        month = None
        for stem, number in MONTHS.items():
            if parts[1].startswith(stem):
                month = number
                break
        if month is None:
            return None
        year = None
        if len(parts) == 3:
            # Хвост после месяца обязан быть годом. Иначе «12.мая.чепуха»
            # молча превращалось бы в 12 мая, и человек получил бы
            # расписание, которого не просил
            if not parts[2].isdigit():
                return None
            year = int(parts[2])
            if year < 100:
                year += 2000
        return _assemble(int(parts[0]), month, year, today)

    if not all(p.isdigit() for p in parts):
        return None

    if len(parts) == 2:
        return _assemble(int(parts[0]), int(parts[1]), None, today)
    if len(parts) == 3:
        day, month, year = int(parts[0]), int(parts[1]), int(parts[2])
        # ISO-запись «2026.05.12» — год стоит первым
        if len(str(parts[0])) == 4:
            day, month, year = int(parts[2]), int(parts[1]), int(parts[0])
        if year < 100:
            year += 2000
        return _assemble(day, month, year, today)
    return None


def _assemble(day: int, month: int, year: int | None,
              today: date) -> date | None:
    """Собирает дату, достраивая год ближайшим по смыслу."""
    if not 1 <= month <= 12 or not 1 <= day <= 31:
        return None
    if year is not None:
        try:
            return date(year, month, day)
        except ValueError:
            return None

    candidates = []
    for candidate_year in (today.year - 1, today.year, today.year + 1):
        try:
            candidates.append(date(candidate_year, month, day))
        except ValueError:
            continue          # 29 февраля бывает не каждый год
    if not candidates:
        return None
    # Ближайшая по расстоянию, при равенстве — будущая
    return min(candidates, key=lambda d: (abs((d - today).days), d < today))


def by_day(lessons: list[dict]) -> dict[date, list[dict]]:
    """Группирует занятия по датам, сохраняя порядок по времени."""
    days: dict[date, list[dict]] = {}
    for lesson in lessons:
        day = parse_date(lesson.get("date"))
        if day is None:
            continue
        days.setdefault(day, []).append(lesson)
    for items in days.values():
        items.sort(key=lambda x: (parse_time(x.get("start")) or time(0, 0)))
    return dict(sorted(days.items()))


def on_day(lessons: list[dict], day: date) -> list[dict]:
    return by_day(lessons).get(day, [])


# ══════════════════════════════════════════════════════════════════
#  ВЁРСТКА
# ══════════════════════════════════════════════════════════════════

def _kind(lesson: dict) -> str:
    raw = (lesson.get("kind") or "").strip()
    return KIND_SHORT.get(raw.lower(), raw)


def _room(lesson: dict) -> str:
    """
    Аудитория.

    «ауд.» дописывается только к номеру: для «спортзал» или «онлайн»
    такая приставка выглядит нелепо.
    """
    room = (lesson.get("auditorium") or "").strip()
    if not room:
        return ""
    if room.lower().startswith("ауд") or not any(c.isdigit() for c in room):
        return room
    return f"ауд. {room}"


def _place(lesson: dict, *, with_building: bool = True) -> str:
    """
    Аудитория и корпус одной строкой, без пустых хвостов.

    В обзоре недели корпус не нужен: он повторялся бы в каждой из
    десятка строк, а меняется редко.
    """
    parts = []
    room = _room(lesson)
    if room:
        parts.append(room)
    building = (lesson.get("building") or "").strip()
    if with_building and building and building.lower() not in room.lower():
        parts.append(building)
    return ", ".join(parts)


def lesson_block(lesson: dict, *, html: bool = True) -> str:
    """
    Одно занятие.

        09:00 – 10:30   Лекция
        Математический анализ
        ауд. 305 · Иванов И. И.
    """
    start = (lesson.get("start") or "").strip()
    end = (lesson.get("end") or "").strip()
    span = f"{start} – {end}" if start and end else (start or "время не указано")

    kind = _kind(lesson)
    head = f"{span}   {kind}" if kind else span
    lines = [f"<b>{head}</b>" if html else head]

    subject = (lesson.get("subject") or "Занятие").strip()
    lines.append(subject)

    tail = [p for p in (_place(lesson), (lesson.get("teacher") or "").strip()) if p]
    if tail:
        lines.append(" · ".join(tail))

    note = (lesson.get("note") or "").strip()
    if note:
        lines.append(note)
    return "\n".join(lines)


def day_screen(lessons: list[dict], day: date, *, subtitle: str = "",
               html: bool = True) -> str:
    """Расписание на один день."""
    items = on_day(lessons, day)
    caption = f"{WEEKDAYS[day.weekday()]}, {D.format_date_short(day)}"
    lines = [D.header("Расписание", caption, D.ICONS["calendar"], html=html)]
    if subtitle:
        lines.append(subtitle)
    lines.append("")

    if not items:
        lines.append(D.empty_state(
            "Занятий нет",
            "Либо выходной, либо расписание на этот день ещё не выложили.",
        ))
        return "\n".join(lines)

    blocks = [lesson_block(item, html=html) for item in items]
    lines.append(f"\n{D.THIN}\n".join(blocks))
    lines.append("")
    lines.append(f"Всего: {len(items)} {D.plural(len(items), 'пара', 'пары', 'пар')}")
    return "\n".join(lines)


def week_screen(lessons: list[dict], monday: date, *, subtitle: str = "",
                html: bool = True) -> str:
    """
    Неделя целиком, кратко.

    Полные карточки заняли бы несколько сообщений, поэтому здесь
    только время, предмет и аудитория — по строке на занятие.
    """
    days = by_day(lessons)
    sunday = monday + timedelta(days=6)
    caption = f"{D.format_date_short(monday)} — {D.format_date_short(sunday)}"
    lines = [D.header("Расписание на неделю", caption,
                      D.ICONS["calendar"], html=html)]
    if subtitle:
        lines.append(subtitle)

    total = 0
    for offset in range(7):
        day = monday + timedelta(days=offset)
        items = days.get(day, [])
        if not items:
            continue
        total += len(items)
        title = f"{WEEKDAYS[day.weekday()]}, {D.format_date_short(day)}"
        lines.append(D.section(title, html=html))
        for item in items:
            start = (item.get("start") or "").strip() or "—"
            subject = (item.get("subject") or "Занятие").strip()
            place = _place(item, with_building=False)
            row = f"{start}  {subject}"
            if place:
                row += f"  ({place})"
            lines.append(f"{D.BULLET} {row}")

    if not total:
        lines.append("")
        lines.append(D.empty_state(
            "На этой неделе занятий нет",
            "Возможно, каникулы или расписание ещё не выложили.",
        ))
        return "\n".join(lines)

    lines.append("")
    lines.append(f"Всего за неделю: {total} "
                 f"{D.plural(total, 'пара', 'пары', 'пар')}")
    return "\n".join(lines)


def _humanize(delta: timedelta) -> str:
    """«через 1 ч 20 мин» — без секунд, они здесь только мешают."""
    minutes = int(delta.total_seconds() // 60)
    if minutes < 1:
        return "меньше минуты"
    hours, minutes = divmod(minutes, 60)
    if hours and minutes:
        return f"{hours} ч {minutes} мин"
    if hours:
        return f"{hours} {D.plural(hours, 'час', 'часа', 'часов')}"
    return f"{minutes} {D.plural(minutes, 'минута', 'минуты', 'минут')}"


def now_next_screen(lessons: list[dict], moment: datetime, *,
                    subtitle: str = "", html: bool = True) -> str:
    """
    Что идёт сейчас и что дальше.

    Смотрим не только на сегодня: вечером полезнее увидеть первую
    пару завтрашнего дня, чем сообщение «на сегодня всё».
    """
    today = moment.date()
    lines = [D.header("Сейчас и дальше", D.format_date(today),
                      D.ICONS["calendar"], html=html)]
    if subtitle:
        lines.append(subtitle)
    # Пустой строки здесь нет намеренно: D.section добавляет её сам,
    # иначе между заголовком и первым блоком зияет двойной отступ.

    days = by_day(lessons)
    current = None
    upcoming = None

    for day in sorted(days):
        if day < today:
            continue
        for item in days[day]:
            start_t = parse_time(item.get("start"))
            end_t = parse_time(item.get("end"))
            if start_t is None:
                continue
            starts = datetime.combine(day, start_t)
            ends = datetime.combine(day, end_t) if end_t else starts
            if starts <= moment <= ends and current is None:
                current = (item, ends)
            elif starts > moment and upcoming is None:
                upcoming = (item, starts)
        if current or upcoming:
            break

    if current:
        item, ends = current
        lines.append(D.section("Идёт сейчас", html=html))
        lines.append(lesson_block(item, html=html))
        lines.append(f"До конца: {_humanize(ends - moment)}")

    if upcoming:
        item, starts = upcoming
        when = "сегодня" if starts.date() == today else (
            "завтра" if starts.date() == today + timedelta(days=1)
            else WEEKDAYS[starts.weekday()].lower() + ", "
                 + D.format_date_short(starts.date())
        )
        lines.append(D.section(f"Дальше — {when}", html=html))
        lines.append(lesson_block(item, html=html))
        lines.append(f"Начало через {_humanize(starts - moment)}")

    if not current and not upcoming:
        lines.append(D.empty_state(
            "Ближайших занятий нет",
            "В загруженном периоде занятий больше не осталось.",
        ))
    return "\n".join(lines)


# ══════════════════════════════════════════════════════════════════
#  СВЁРНУТЫЕ ПАРЫ
# ══════════════════════════════════════════════════════════════════
#
# Всё выше работает со строками, как их отдаёт университетская
# система: у пары с тремя подгруппами получается три блока подряд
# с одинаковым названием и разными аудиториями. В приложении это
# уже свёрнуто в одну карточку (app/services/schedule_data.py),
# и бот должен показывать то же самое — иначе одно и то же
# расписание в чате и в окне выглядит по-разному.

def _slot_block(lesson, *, html: bool = True) -> str:
    """
    Одна пара со всеми подгруппами.

        2 пара · 10:10 – 11:40 · Практика
        Иностранный язык
        ВМ · 345 — Емельянова Э.Л.
        ВМ · 333 — Логина М.В.
    """
    span = f"{lesson.start:%H:%M} – {lesson.end:%H:%M}" if lesson.start and lesson.end \
        else (f"{lesson.start:%H:%M}" if lesson.start else "время не указано")

    head = " · ".join(p for p in (
        f"{lesson.number} пара" if lesson.number else "",
        span,
        lesson.kind,
    ) if p)

    lines = [f"<b>{head}</b>" if html else head, lesson.subject]
    for place in lesson.places:
        room = place.as_dict()["room"]
        tail = " — ".join(p for p in (room, place.teacher) if p)
        if tail:
            lines.append(tail)
    if lesson.note:
        lines.append(lesson.note)
    return "\n".join(lines)


def day_from_lessons(lessons, day: date, *, subtitle: str = "",
                     html: bool = True) -> str:
    """
    День по свёрнутым парам. Окна показываются между блоками:
    в расписании их не видно, а планируют день именно по ним.
    """
    from app.services import schedule_data as sd

    items = [x for x in lessons if x.date == day]
    caption = f"{WEEKDAYS[day.weekday()]}, {D.format_date_short(day)}"
    lines = [D.header("Расписание", caption, D.ICONS["calendar"], html=html)]
    if subtitle:
        lines.append(subtitle)
    lines.append("")

    if not items:
        lines.append(D.empty_state(
            "Занятий нет",
            "Либо выходной, либо расписание на этот день ещё не выложили.",
        ))
        return "\n".join(lines)

    gaps = {g["after_end"]: g for g in sd.gaps(items)}
    blocks: list[str] = []
    for item in items:
        blocks.append(_slot_block(item, html=html))
        end = item.end.strftime("%H:%M") if item.end else ""
        if end in gaps:
            blocks.append(f"{D.BULLET} Окно {gaps[end]['title']}")

    lines.append(f"\n{D.THIN}\n".join(blocks))
    lines.append("")
    lines.append(f"Всего: {len(items)} {D.plural(len(items), 'пара', 'пары', 'пар')}")
    return "\n".join(lines)


def week_from_lessons(lessons, monday: date, *, subtitle: str = "",
                      html: bool = True) -> str:
    """Неделя строкой на пару, с чётностью в заголовке."""
    from app.services import schedule_data as sd

    sunday = monday + timedelta(days=6)
    caption = (f"{sd.parity_title(sd.week_parity(monday))} · "
               f"{D.format_date_short(monday)} — {D.format_date_short(sunday)}")
    lines = [D.header("Расписание на неделю", caption,
                      D.ICONS["calendar"], html=html)]
    if subtitle:
        lines.append(subtitle)

    total = 0
    for offset in range(7):
        day = monday + timedelta(days=offset)
        items = [x for x in lessons if x.date == day]
        if not items:
            continue
        total += len(items)
        lines.append(D.section(
            f"{WEEKDAYS[day.weekday()]}, {D.format_date_short(day)}", html=html))
        for item in items:
            start = item.start.strftime("%H:%M") if item.start else "—"
            rooms = ", ".join(
                filter(None, (p.as_dict()["room"] for p in item.places)))
            row = f"{start}  {item.subject}"
            if rooms:
                row += f"  ({rooms})"
            lines.append(f"{D.BULLET} {row}")

    if not total:
        lines.append("")
        lines.append(D.empty_state(
            "На этой неделе занятий нет",
            "Возможно, каникулы или расписание ещё не выложили.",
        ))
        return "\n".join(lines)

    lines.append("")
    lines.append(f"Всего за неделю: {total} "
                 f"{D.plural(total, 'пара', 'пары', 'пар')}")
    return "\n".join(lines)


def exams_screen(items: list[dict], *, subtitle: str = "",
                 html: bool = True) -> str:
    """Сессия: экзамены, зачёты и консультации ближайших недель."""
    lines = [D.header("Сессия", "", D.ICONS["calendar"], html=html)]
    if subtitle:
        lines.append(subtitle)
    lines.append("")

    if not items:
        lines.append(D.empty_state(
            "Ближайших экзаменов нет",
            "Расписание сессии появится здесь после публикации.",
        ))
        return "\n".join(lines)

    for item in items:
        left = ("сегодня" if item["days_left"] <= 0
                else f"через {item['days_left']} "
                     f"{D.plural(item['days_left'], 'день', 'дня', 'дней')}")
        head = f"{item['date_title']}, {item['start']} · {item['kind']}"
        lines.append(f"<b>{head}</b>" if html else head)
        lines.append(item["subject"])
        room = (item["places"][0]["room"] if item["places"] else "")
        lines.append(" · ".join(p for p in (room, left) if p))
        lines.append("")
    return "\n".join(lines).rstrip()


def unavailable_screen(reason: str, *, html: bool = True) -> str:
    """Сообщение, когда система расписания не ответила."""
    lines = [
        D.header("Расписание недоступно", "", D.ICONS["warning"], html=html),
        "",
        "Система ruz.fa.ru сейчас не отвечает, а сохранённой копии нет.",
        "Попробуйте через несколько минут.",
    ]
    if reason:
        lines.append("")
        lines.append(f"Причина: {reason}")
    return "\n".join(lines)
