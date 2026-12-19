"""
app/services/schedule_data.py — расписание, приведённое к виду,
пригодному для показа.

ruz_client отдаёт занятия построчно, как их хранит университетская
система. Показывать это как есть нельзя по трём причинам.

Первая: одна пара приходит несколькими строками. Если у потока три
подгруппы, «Иностранный язык» в 10:10 придёт трижды — с разными
аудиториями и преподавателями. В списке это выглядит как три пары
подряд, хотя пара одна.

Вторая: в строке нет ни номера пары, ни чётности недели, ни того,
идёт ли она сейчас. Всё это студент считает сам, глядя на время, —
и ошибается, потому что перерыв между второй и третьей парой
десять минут, а между третьей и четвёртой сорок.

Третья: между парами бывают окна, и окно — не пустота, а часть дня,
которую человек планирует. В ленте занятий его не видно.

Здесь всё это считается один раз, на сервере, и одинаково для
мини-приложения и для ботов. Раньше вёрстка расписания жила в
app/bots/schedule_view.py, и мини-приложение считало то же самое
заново на JavaScript — две реализации разошлись на второй правке.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta

from app.core.clock import local_now

# ══════════════════════════════════════════════════════════════════
#  СЕТКА ЗВОНКОВ
# ══════════════════════════════════════════════════════════════════
#
# Номер пары в расписании не приходит, а показать его нужно: им
# студенты называют время между собой («на третьей паре»). Считается
# по времени начала, потому что оно постоянно, а длительность
# у военной подготовки и физкультуры отличается.
#
# Занятие, не попавшее ни в одно окно (сдвинутая пара, консультация
# в 12:45), номера не получает — выдумывать его вреднее, чем не
# показать: студент пойдёт не в то время.

BELLS: list[tuple[int, time]] = [
    (1, time(8, 30)),
    (2, time(10, 10)),
    (3, time(11, 50)),
    (4, time(14, 0)),
    (5, time(15, 40)),
    (6, time(17, 20)),
    (7, time(19, 0)),
]

# Насколько начало занятия может отличаться от звонка и всё ещё
# считаться этой парой. Военная подготовка начинается в 08:30
# и идёт до 17:10 — это первая пара, пусть и длинная
BELL_TOLERANCE_MINUTES = 20

# Окно короче этого — обычный перерыв, показывать его незачем
MIN_GAP_MINUTES = 60

# ══════════════════════════════════════════════════════════════════
#  ВИДЫ ЗАНЯТИЙ
# ══════════════════════════════════════════════════════════════════

KIND_SHORT = {
    "лекция": "Лекция",
    "практическое занятие": "Практика",
    "практика": "Практика",
    "семинар": "Семинар",
    "лабораторная работа": "Лабораторная",
    "лабораторное занятие": "Лабораторная",
    "консультация": "Консультация",
    "экзамен": "Экзамен",
    "зачет": "Зачёт",
    "зачёт": "Зачёт",
    "дифференцированный зачет": "Зачёт с оценкой",
    "курсовое проектирование": "Курсовая",
    "защита курсовой работы": "Защита курсовой",
}

# Что считать сессией. Консультация попадает сюда же: она привязана
# к экзамену и без неё список выглядит неполным
EXAM_KINDS = {"Экзамен", "Зачёт", "Зачёт с оценкой", "Консультация",
              "Защита курсовой"}

# ══════════════════════════════════════════════════════════════════
#  ИКОНКИ ПРЕДМЕТОВ
# ══════════════════════════════════════════════════════════════════
#
# Иконка нужна, чтобы день читался взглядом, а не чтением: в ленте
# из шести пар глаз цепляется за фигуру раньше, чем за название.
# Название предмета сопоставляется по ключевым словам — точного
# справочника дисциплин у нас нет и не будет, дисциплины заводит
# каждая кафедра сама.

#
# Порядок правил — часть правила. Названия дисциплин длинные и
# упоминают многое сразу: «Цифровая математика на языке R и Excel»
# содержит и «математик», и «язык», а «Теория организации и
# управление изменениями» — и «организац», и «прав» внутри слова
# «управление» нет, но подобные совпадения возникают постоянно.
# Поэтому более узкие правила стоят выше более широких, и первое
# совпавшее выигрывает.

SUBJECT_ICONS: list[tuple[str, tuple[str, ...]]] = [
    ("military",  ("военн", "тактическ", "строевая")),
    ("sport",     ("физическая культура", "физкультура", "спорт", "плавани")),
    ("code",      ("программирован", "python", "информатик", "алгоритм",
                   "базы данных", "машинн", "данных в языке")),
    ("math",      ("математик", "алгебра", "геометр", "статистик",
                   "теория вероятн", "эконометрик", "анализ данных")),
    ("language",  ("иностранн", "английск", "немецк", "французск",
                   "китайск", "испанск", "язык делового")),
    ("chart",     ("менеджмент", "управлен", "организац", "маркетинг",
                   "логистик", "проектн")),
    ("money",     ("финанс", "экономик", "экономическ", "бухгалтер",
                   "налог", "аудит", "банк", "инвестиц", "страхован")),
    ("law",       ("право", "правов", "юридическ", "конституц", "гражданск")),
    ("globe",     ("истори", "философ", "социолог", "политолог",
                   "культур", "психолог")),
    ("flask",     ("физик", "хими", "биолог", "естествозн", "эколог")),
]

DEFAULT_ICON = "book"


def icon_for(subject: str | None) -> str:
    """Условное имя иконки. Рисует её интерфейс, здесь только выбор."""
    text = (subject or "").lower()
    for name, keywords in SUBJECT_ICONS:
        if any(word in text for word in keywords):
            return name
    return DEFAULT_ICON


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


def short_kind(value: str | None) -> str:
    raw = (value or "").strip()
    return KIND_SHORT.get(raw.lower(), raw)


def bell_number(start: time | None) -> int | None:
    """Номер пары по времени начала; None — если время нестандартное."""
    if start is None:
        return None
    minutes = start.hour * 60 + start.minute
    for number, moment in BELLS:
        expected = moment.hour * 60 + moment.minute
        if abs(minutes - expected) <= BELL_TOLERANCE_MINUTES:
            return number
    return None


# ══════════════════════════════════════════════════════════════════
#  ЧЁТНОСТЬ НЕДЕЛИ
# ══════════════════════════════════════════════════════════════════
#
# В расписании ФА неделя называется чётной или нечётной, и по этому
# признаку студенты сверяют, идти ли на пару. Считается она по
# порядковому номеру недели в году, как в ruz.fa.ru: неделя
# 7–13 сентября 2026 там нечётная, 14–20 — чётная, и номера ISO
# (37 и 38) дают ровно это.
#
# Правило вынесено в функцию, а не размазано по коду, потому что
# менять его придётся не гипотетически: университет может сдвинуть
# отсчёт на начало учебного года, и тогда правка нужна в одном месте.

def week_parity(anchor: date) -> str:
    """«odd» или «even» для недели, содержащей дату."""
    return "odd" if anchor.isocalendar()[1] % 2 else "even"


def parity_title(parity: str) -> str:
    return "Нечётная" if parity == "odd" else "Чётная"


MONTHS_GENITIVE = [
    "января", "февраля", "марта", "апреля", "мая", "июня",
    "июля", "августа", "сентября", "октября", "ноября", "декабря",
]
MONTHS_NOMINATIVE = [
    "Январь", "Февраль", "Март", "Апрель", "Май", "Июнь",
    "Июль", "Август", "Сентябрь", "Октябрь", "Ноябрь", "Декабрь",
]
WEEKDAYS = ["Понедельник", "Вторник", "Среда", "Четверг",
            "Пятница", "Суббота", "Воскресенье"]
WEEKDAYS_SHORT = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"]


def monday_of(anchor: date) -> date:
    return anchor - timedelta(days=anchor.weekday())


def week_range_title(monday: date) -> str:
    """«7 – 13 сентября» или «28 сентября – 4 октября»."""
    sunday = monday + timedelta(days=6)
    if monday.month == sunday.month:
        return f"{monday.day} – {sunday.day} {MONTHS_GENITIVE[sunday.month - 1]}"
    return (f"{monday.day} {MONTHS_GENITIVE[monday.month - 1]} – "
            f"{sunday.day} {MONTHS_GENITIVE[sunday.month - 1]}")


# ══════════════════════════════════════════════════════════════════
#  СВЁРТКА ПОДГРУПП
# ══════════════════════════════════════════════════════════════════

@dataclass
class Place:
    """Где и у кого идёт занятие у одной подгруппы."""
    auditorium: str = ""
    building: str = ""
    teacher: str = ""
    group: str = ""
    stream: str = ""

    def as_dict(self) -> dict:
        return {
            "auditorium": self.auditorium,
            "building": self.building,
            "teacher": self.teacher,
            "group": self.group,
            "stream": self.stream,
            "room": room_title(self.building, self.auditorium),
        }


def room_title(building: str | None, auditorium: str | None) -> str:
    """
    «ВМ · 345». Корпус и аудитория приходят порознь, а называют их
    вместе: без корпуса номер аудитории в университете с десятком
    зданий не значит ничего.
    """
    building = (building or "").strip()
    auditorium = (auditorium or "").strip()
    # В ответе системы корпус нередко уже подставлен в аудиторию
    if building and auditorium.lower().startswith(building.lower()):
        return auditorium
    if building and auditorium:
        return f"{short_building(building)} · {auditorium}"
    return auditorium or short_building(building)


def short_building(building: str | None) -> str:
    """
    Корпус коротко. В системе он записан адресом целиком
    («Малый Златоустинский пер., д.7, корп.1»), в ленте занятий
    такая строка вытесняет название предмета.
    """
    raw = (building or "").strip()
    if not raw:
        return ""
    # Внутреннее обозначение вида «ВМ_стр1» или «ВМ» уже короткое
    if len(raw) <= 12:
        return raw
    # От адреса остаётся только название улицы: номер дома и корпус
    # в ленте занятий не помогают, а строку удлиняют вдвое
    head = re.split(r"[,(]", raw)[0].strip()
    if len(head) <= 30:
        return head
    # Обрезаем по границе слова: «Малый Златоустински» читается
    # как опечатка, а «Малый Златоустинский…» — как сокращение
    return head[:30].rsplit(" ", 1)[0] + "…"


@dataclass
class Lesson:
    """Одна пара — уже свёрнутая из строк подгрупп."""
    date: date
    start: time | None
    end: time | None
    subject: str
    kind: str
    number: int | None
    places: list[Place] = field(default_factory=list)
    note: str = ""

    @property
    def is_exam(self) -> bool:
        return self.kind in EXAM_KINDS

    def as_dict(self) -> dict:
        return {
            "date": self.date.isoformat(),
            "start": self.start.strftime("%H:%M") if self.start else "",
            "end": self.end.strftime("%H:%M") if self.end else "",
            "subject": self.subject,
            "kind": self.kind,
            "number": self.number,
            "icon": icon_for(self.subject),
            "is_exam": self.is_exam,
            "note": self.note,
            "places": [p.as_dict() for p in self.places],
        }


def collapse(raw_lessons: list[dict]) -> list[Lesson]:
    """
    Сворачивает строки университетской системы в пары.

    Ключ свёртки — дата, время и предмет. Вид занятия в ключ не
    входит намеренно: у одной пары подгруппы иногда записаны как
    «практическое занятие» и «лабораторная работа», и разделять их
    в ленте не за чем — человек всё равно идёт в одно время.
    """
    buckets: dict[tuple, Lesson] = {}
    order: list[tuple] = []

    for row in raw_lessons or []:
        if not isinstance(row, dict):
            continue
        day = parse_date(row.get("date"))
        if day is None:
            continue
        start = parse_time(row.get("start"))
        end = parse_time(row.get("end"))
        subject = (row.get("subject") or "Занятие").strip()

        key = (day, start, end, subject.lower())
        lesson = buckets.get(key)
        if lesson is None:
            lesson = Lesson(
                date=day, start=start, end=end, subject=subject,
                kind=short_kind(row.get("kind")),
                number=bell_number(start),
                note=(row.get("note") or "").strip(),
            )
            buckets[key] = lesson
            order.append(key)

        place = Place(
            auditorium=(row.get("auditorium") or "").strip(),
            building=(row.get("building") or "").strip(),
            teacher=(row.get("teacher") or "").strip(),
            group=(row.get("group") or "").strip(),
            stream=(row.get("stream") or "").strip(),
        )
        # Одна и та же строка приходит дважды, когда пара стоит
        # и у группы, и у потока
        if place.as_dict() not in [p.as_dict() for p in lesson.places]:
            lesson.places.append(place)

    order.sort(key=lambda k: (k[0], k[1] or time(0, 0)))
    return [buckets[k] for k in order]


# ══════════════════════════════════════════════════════════════════
#  ДЕНЬ И НЕДЕЛЯ
# ══════════════════════════════════════════════════════════════════

def gaps(lessons: list[Lesson]) -> list[dict]:
    """
    Окна между парами одного дня.

    Возвращаются отдельным списком, а не вставляются в ленту:
    вставку делает интерфейс, и ему удобнее знать, после какой
    пары окно, чем разбирать разнородный список.
    """
    result: list[dict] = []
    for prev, nxt in zip(lessons, lessons[1:], strict=False):
        if not prev.end or not nxt.start:
            continue
        minutes = (
            (nxt.start.hour * 60 + nxt.start.minute)
            - (prev.end.hour * 60 + prev.end.minute)
        )
        if minutes >= MIN_GAP_MINUTES:
            result.append({
                "after_number": prev.number,
                "after_end": prev.end.strftime("%H:%M"),
                "next_start": nxt.start.strftime("%H:%M"),
                "minutes": minutes,
                "title": humanize_minutes(minutes),
            })
    return result


def humanize_minutes(minutes: int) -> str:
    """«1 ч 40 мин», «45 мин»."""
    hours, rest = divmod(int(minutes), 60)
    if hours and rest:
        return f"{hours} ч {rest} мин"
    if hours:
        return f"{hours} ч"
    return f"{rest} мин"


def day_payload(day: date, lessons: list[Lesson]) -> dict:
    todays = [x for x in lessons if x.date == day]
    return {
        "date": day.isoformat(),
        "weekday": WEEKDAYS[day.weekday()],
        "weekday_short": WEEKDAYS_SHORT[day.weekday()],
        "day": day.day,
        "lessons": [x.as_dict() for x in todays],
        "gaps": gaps(todays),
    }


def week_payload(monday: date, lessons: list[Lesson], *,
                 target: dict | None = None) -> dict:
    """
    Неделя целиком — то, что рисует экран расписания.

    Всё, что интерфейсу пришлось бы вычислять самому (чётность,
    подписи, номера пар, окна), посчитано здесь: одна реализация
    на мини-приложение, оба бота и календарь.
    """
    days = [day_payload(monday + timedelta(days=i), lessons) for i in range(7)]
    parity = week_parity(monday)
    return {
        "target": target or {},
        "start": monday.isoformat(),
        "end": (monday + timedelta(days=6)).isoformat(),
        "month": MONTHS_NOMINATIVE[monday.month - 1],
        "parity": parity,
        "parity_title": parity_title(parity),
        "range_title": week_range_title(monday),
        "days": days,
        "total": sum(len(d["lessons"]) for d in days),
    }


# ══════════════════════════════════════════════════════════════════
#  ЧТО ИДЁТ СЕЙЧАС
# ══════════════════════════════════════════════════════════════════

def now_status(lessons: list[Lesson], moment: datetime | None = None) -> dict:
    """
    Текущая и следующая пара.

    Отвечает на единственный вопрос, ради которого расписание
    открывают в коридоре: «куда идти сейчас и сколько ждать».
    """
    moment = moment or local_now()
    today = moment.date()
    now = moment.time()

    current = nxt = None
    for lesson in lessons:
        if lesson.date != today or not lesson.start:
            continue
        if lesson.end and lesson.start <= now <= lesson.end:
            current = lesson
        elif lesson.start > now and nxt is None:
            nxt = lesson

    def minutes_between(a: time, b: time) -> int:
        return (b.hour * 60 + b.minute) - (a.hour * 60 + a.minute)

    payload: dict = {"current": None, "next": None}

    if current and current.start and current.end:
        total = minutes_between(current.start, current.end) or 1
        passed = minutes_between(current.start, now)
        payload["current"] = {
            **current.as_dict(),
            "left_minutes": max(0, total - passed),
            "left_title": humanize_minutes(max(0, total - passed)),
            "progress": min(100, max(0, round(passed * 100 / total))),
        }
    if nxt and nxt.start:
        wait = minutes_between(now, nxt.start)
        payload["next"] = {
            **nxt.as_dict(),
            "in_minutes": wait,
            "in_title": humanize_minutes(wait),
        }
    return payload


# ══════════════════════════════════════════════════════════════════
#  СЕССИЯ
# ══════════════════════════════════════════════════════════════════

def exams(lessons: list[Lesson]) -> list[dict]:
    """Экзамены, зачёты и консультации — в порядке приближения."""
    picked = [x for x in lessons if x.is_exam]
    picked.sort(key=lambda x: (x.date, x.start or time(0, 0)))
    today = local_now().date()
    result = []
    for lesson in picked:
        item = lesson.as_dict()
        item["days_left"] = (lesson.date - today).days
        item["date_title"] = (
            f"{lesson.date.day} {MONTHS_GENITIVE[lesson.date.month - 1]}"
        )
        result.append(item)
    return result


# ══════════════════════════════════════════════════════════════════
#  СЛЕПОК НЕДЕЛИ
# ══════════════════════════════════════════════════════════════════

def fingerprint(lessons: list[Lesson]) -> str:
    """
    Отпечаток недели: меняется тогда и только тогда, когда меняется
    то, что видит человек. Порядок мест внутри пары сортируется —
    иначе перестановка подгрупп в ответе системы выглядела бы
    как изменение расписания и будила бы всю группу зря.
    """
    body = [
        [
            x.date.isoformat(),
            x.start.strftime("%H:%M") if x.start else "",
            x.end.strftime("%H:%M") if x.end else "",
            x.subject, x.kind,
            sorted(f"{p.teacher}|{p.auditorium}|{p.building}" for p in x.places),
        ]
        for x in lessons
    ]
    text = json.dumps(body, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(text.encode()).hexdigest()


def diff(before: list[dict], after: list[Lesson]) -> list[str]:
    """
    Человеческое описание изменений между слепками.

    Строки намеренно построены так, что название предмета стоит
    отдельно и в именительном падеже: «Вторник, 14:00 · добавили —
    Математика». Русский требовал бы «добавили Математику», но
    надёжно просклонять произвольное название дисциплины нельзя,
    а «добавили Теория организации и управление изменениями»
    читается хуже, чем двоеточие.

    Сравнение идёт по дню, времени и предмету, а не по позиции
    в списке: университетская система порядок не гарантирует.
    """
    def key(item: dict) -> tuple:
        return (item.get("date", ""), item.get("start", ""),
                item.get("subject", ""))

    old = {key(x): x for x in before or []}
    new = {key(x): x for x in (lesson.as_dict() for lesson in after)}

    messages: list[str] = []

    for k in sorted(new.keys() - old.keys()):
        messages.append(_change_line("добавили", new[k]))
    for k in sorted(old.keys() - new.keys()):
        messages.append(_change_line("отменили", old[k]))
    for k in sorted(new.keys() & old.keys()):
        was, became = old[k], new[k]
        was_rooms = [r for r in
                     sorted(p.get("room", "") for p in was.get("places", [])) if r]
        now_rooms = [r for r in
                     sorted(p.get("room", "") for p in became.get("places", [])) if r]
        if was_rooms != now_rooms:
            messages.append(
                f"{_when(became)} · {became.get('subject', 'занятие')}: "
                f"{', '.join(was_rooms) or 'без аудитории'} → "
                f"{', '.join(now_rooms) or 'без аудитории'}"
            )
    return messages


def _when(item: dict) -> str:
    """«Вторник, 10:10» — начало любой строки об изменении."""
    day = parse_date(item.get("date"))
    weekday = WEEKDAYS[day.weekday()] if day else "Дата неизвестна"
    start = item.get("start", "")
    return f"{weekday}, {start}" if start else weekday


def _change_line(verb: str, item: dict) -> str:
    return f"{_when(item)} · {verb} — {item.get('subject', 'занятие')}"
