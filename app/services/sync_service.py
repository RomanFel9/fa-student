"""
app/services/sync_service.py — наполнение системы из расписания университета.

Заводить сотни учебных групп вручную нереально, поэтому они забираются
из системы ruz.fa.ru: для каждой найденной группы создаётся запись,
выпускается пара паролей и определяется факультет по коду группы.
Преподаватели заводятся так же — по данным их расписания.

Пароли выдаются один раз и в базе хранятся только в виде хешей,
поэтому результат синхронизации сразу выгружается в таблицу Excel:
другой возможности узнать их уже не будет.
"""

from __future__ import annotations

import asyncio
import io
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

import httpx
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from sqlalchemy.orm import Session

from app import fa_structure as FA
from app.core.config import settings
from app.core.logging_config import get_logger
from app.core.security import Role, generate_password, hash_password
from app.core.tls import ssl_context
from app.models import Branch, Department, Faculty, Group, User, utcnow
from app.services import teacher_links as TL

log = get_logger("sync")

# Оформление таблицы в цветах университета
HEAD_FILL = PatternFill("solid", fgColor="07323E")
HEAD_FONT = Font(bold=True, color="FFFFFF", size=11)
ROW_FILL = PatternFill("solid", fgColor="EFF8F9")
PASS_FONT = Font(name="Consolas", size=11, bold=True, color="07323E")
THIN = Side(style="thin", color="CCD9DC")
BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)


@dataclass
class SyncResult:
    """Итог синхронизации: что создано и какие пароли выданы."""
    groups_created: int = 0
    groups_updated: int = 0
    teachers_created: int = 0
    teachers_updated: int = 0
    skipped: int = 0
    errors: list[str] = field(default_factory=list)
    # Пароли в открытом виде — только для немедленной выгрузки
    group_rows: list[dict] = field(default_factory=list)
    teacher_rows: list[dict] = field(default_factory=list)

    @property
    def total(self) -> int:
        return (self.groups_created + self.groups_updated
                + self.teachers_created + self.teachers_updated)

    def summary(self) -> dict:
        return {
            "groups_created": self.groups_created,
            "groups_updated": self.groups_updated,
            "teachers_created": self.teachers_created,
            "teachers_updated": self.teachers_updated,
            "skipped": self.skipped,
            "errors": self.errors[:20],
        }


# ══════════════════════════════════════════════════════════════════
#  ОБРАЩЕНИЕ К СИСТЕМЕ РАСПИСАНИЯ
# ══════════════════════════════════════════════════════════════════

RUZ_HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"),
    "Accept": "application/json, text/plain, */*",
    "Referer": "https://ruz.fa.ru/ruz/schedule/",
}


# Сколько раз повторять запрос при сетевом сбое и сколько ждать между
# попытками. Три попытки с нарастающей паузой — обычного мигания сети
# хватает, а долбить чужой сервис без остановки нельзя
RUZ_ATTEMPTS = 3
RUZ_RETRY_DELAYS = (1.0, 3.0)

# Коды, при которых повтор осмыслен: сервис жив, но сейчас не может
RETRY_STATUS = {429, 500, 502, 503, 504}

# Неудавшиеся запросы этого прохода. Пустой ответ из-за сбоя сети
# неотличим от «ничего не найдено», и без учёта потеря проходит молча
failed_terms: dict[str, str] = {}

# То же самое, но для фазы преподавателей: группа, чьё расписание
# не удалось получить даже после повторов. Раньше у этого запроса
# повторов не было вовсе — один ReadTimeout молча оставлял группу
# без единого преподавателя, неотличимо от группы, у которой в
# ближайший месяц действительно нет занятий
failed_teacher_groups: dict[str, str] = {}


class RuzSearchError(Exception):
    """Запрос не удался даже после повторов."""


async def _ruz_search_once(term: str, kind: str) -> list[dict]:
    async with httpx.AsyncClient(timeout=settings.RUZ_TIMEOUT_SECONDS,
                                 follow_redirects=True,
                                 verify=ssl_context()) as client:
        response = await client.get(
            f"{settings.RUZ_BASE_URL}/api/search",
            params={"term": term, "type": kind},
            headers=RUZ_HEADERS,
        )
    if response.status_code in RETRY_STATUS:
        raise RuzSearchError(f"HTTP {response.status_code}")
    if response.status_code != 200:
        log.warning("Поиск в расписании не удался",
                    term=term, status=response.status_code)
        return []
    data = response.json()
    if not isinstance(data, list):
        return []
    return [item for item in data if isinstance(item, dict)]


async def ruz_search(term: str, kind: str = "group") -> list[dict]:
    """
    Ищет группы или преподавателей в системе расписания.

    При сбое запрос повторяется. Это не перестраховка: один
    ReadTimeout на запросе «21-1» тихо уносил весь набор 2021 года —
    пустой ответ из-за оборванной сети выглядит ровно так же, как
    «ничего не найдено», и разницу видно только по журналу.

    Если не помогли и повторы, термин записывается в failed_terms,
    чтобы о неполноте можно было сказать вслух, а не догадываться.
    """
    last_reason = ""
    for attempt in range(RUZ_ATTEMPTS):
        try:
            found = await _ruz_search_once(term, kind)
        except Exception as exc:
            # У части исключений httpx текст пустой (ReadTimeout,
            # ConnectError), и в журнале оставалось «error=» без причины
            last_reason = str(exc).strip() or exc.__class__.__name__
            if attempt + 1 < RUZ_ATTEMPTS:
                await asyncio.sleep(RUZ_RETRY_DELAYS[attempt])
                continue
        else:
            failed_terms.pop(term, None)
            return found

    failed_terms[term] = last_reason[:150]
    log.warning("Расписание недоступно даже после повторов",
                term=term, error=last_reason[:150], attempts=RUZ_ATTEMPTS)
    return []


# Буквенные коды направлений — подсказка, а не полный список.
# Их в университете заметно больше, и любой не попавший сюда код
# раньше означал, что все его группы просто не находились.
KNOWN_PREFIXES = [
    "БАиА", "ФР", "ЭБ", "ГМУ", "ПИ", "ЮФ", "МЭ", "СОЦ", "ПОЛ", "ПСИ",
    "КФ", "ЛОГ", "ТУР", "НА", "АУ", "БИ", "ИБ", "ИТ", "ИИ", "МН", "МАР",
    "МБ", "УП", "ЖУР", "РСО", "ЭК", "ФК", "БД", "ОФ", "СТР", "ФТ", "МОД",
]

# Сколько наборов назад искать: бакалавриат идёт 4 года, специалитет 5,
# плюс магистратура и запас на восстановившихся
YEARS_BACK = 7


def prefixes_from_database() -> list[str]:
    """
    Коды направлений, взятые из уже заведённых групп.

    Список в KNOWN_PREFIXES писался руками и неизбежно отстаёт: в базе
    сейчас встречаются серии, которых в нём нет вовсе — «МЭиТ», «БАНиА»,
    «МиУБ», «ЛОГ». Каждая такая серия — это направление, чьи группы
    находились только случайно, если попадали в выдачу по хвосту
    названия.

    Поэтому перебор дополняется тем, что уже известно системе: однажды
    найденное направление в следующий раз ищется прицельно. Список
    получается самоподдерживающимся и не требует правки кода при
    появлении нового факультета.
    """
    import re as _re

    from app.core.database import SessionLocal
    from app.models import Group

    found: set[str] = set()
    try:
        with SessionLocal() as db:
            for (name,) in db.query(Group.name).all():
                match = _re.match(r"^[А-Яа-яЁёA-Za-z&\-]{2,12}", (name or "").strip())
                if match:
                    found.add(match.group(0))
    except Exception as exc:
        # Не повод останавливать синхронизацию: перебор просто
        # останется на встроенном списке
        log.warning("Не удалось прочитать коды направлений из базы",
                    error=str(exc)[:150])
    return sorted(found)


def default_search_terms(today: date | None = None,
                         extra_prefixes: Iterable[str] | None = None) -> list[str]:
    """
    Термины для перебора групп.

    Система расписания ищет по частичному совпадению, и прежде сюда
    был вписан список из 32 буквенных кодов. Группы направлений,
    в него не попавших, не находились вообще — а заметить это нельзя:
    синхронизация отрабатывала без ошибок, просто групп приходило мало.

    Теперь основа перебора — не коды, а хвост названия. Группы
    называются по образцу «БАиА25-1»: год набора и номер потока.
    Сочетание «25-1» встречается в названии любой группы этого набора
    независимо от направления, поэтому перебор года и потока покрывает
    всё, чего не покрывает список кодов.
    """
    today = today or date.today()
    academic_year = today.year if today.month >= 9 else today.year - 1

    terms: list[str] = []
    for year in range(academic_year - YEARS_BACK + 1, academic_year + 1):
        # Однозначные номера потока покрывают и двузначные: «25-1»
        # входит в «МЕН25-12» как часть строки
        for stream in range(1, 10):
            terms.append(f"{year % 100:02d}-{stream}")

    seen = set(terms)
    for prefix in list(KNOWN_PREFIXES) + list(extra_prefixes or []):
        if prefix and prefix not in seen:
            seen.add(prefix)
            terms.append(prefix)
    return terms


# Оставлено ради обратной совместимости: на имя мог кто-то ссылаться
SEARCH_TERMS_GROUPS = KNOWN_PREFIXES


# Если запрос вернул ровно столько, ответ, вероятно, обрезан
# и часть групп осталась за краем.
#
# Список — только подсказка на случай, когда судить не по чему.
# Полагаться на него нельзя: он перечисляет круглые числа, которые
# кто-то счёл вероятными, а сервис вправе отдавать хоть 30, хоть 200.
# Не угаданный предел означает, что дробление не запустится и часть
# групп молча потеряется — поэтому предел ещё и измеряется по ответам
# (см. detect_result_cap).
SUSPICIOUS_RESULT_SIZES = {10, 20, 25, 50, 100}

# Сколько запросов должны вернуть одинаковое максимальное число
# совпадений, чтобы счесть это пределом выдачи, а не совпадением
CAP_EVIDENCE = 3

# Предел ниже этого — не предел, а просто редкий запрос. Сервис,
# отдающий по одной записи, не существует; зато если счесть единицу
# пределом, «обрезанным» окажется каждый ответ, и на ровном месте
# уйдут сотни лишних уточняющих запросов
MIN_PLAUSIBLE_CAP = 5


# Заведомо широкие запросы для измерения предела. Годятся любые,
# лишь бы совпадений по ним заведомо больше, чем сервис отдаёт:
# цифра года есть в названии каждой группы
CAP_PROBES = ("2", "1", "-")


async def probe_result_cap() -> int | None:
    """
    Измеряет предел выдачи прямой пробой.

    Судить по статистике прохода можно не всегда: если запросов мало,
    повторяющегося максимума не наберётся, и обрезка останется
    незамеченной. А широкий запрос упирается в предел заведомо —
    совпадений по одной цифре в университете тысячи.

    Два разных широких запроса, вернувших одинаковое число, — это
    и есть предел: совпасть случайно они не могли.
    """
    sizes: list[int] = []
    for probe in CAP_PROBES:
        found = await ruz_search(probe, "group")
        sizes.append(len(found))

    counts: dict[int, int] = {}
    for size in sizes:
        if size > 0:
            counts[size] = counts.get(size, 0) + 1

    for size, times in sorted(counts.items(), reverse=True):
        if times >= 2 and size >= MIN_PLAUSIBLE_CAP:
            return size
    return None


def detect_result_cap(sizes: Iterable[int]) -> int | None:
    """
    Определяет предел выдачи по самим ответам.

    Если сервис обрезает выдачу, у множества разных запросов ответ
    получается одинаковой длины — и это самое большое, что он вообще
    отдаёт. Совпасть случайно такое не может: запросы разные, групп
    в них разное количество.

    Возвращает найденный предел или None, если признаков обрезки нет.
    """
    counts: dict[int, int] = {}
    for size in sizes:
        if size > 0:
            counts[size] = counts.get(size, 0) + 1
    if not counts:
        return None

    largest = max(counts)
    if largest < MIN_PLAUSIBLE_CAP:
        return None
    if counts[largest] >= CAP_EVIDENCE:
        return largest
    return largest if largest in SUSPICIOUS_RESULT_SIZES else None

# Русский алфавит для дробления запросов. Коды направлений
# записаны кириллицей, и буква перед годом набора есть у любого
RU_LETTERS = "абвгдежзийклмнопрстуфхцчшщэюя"

# Сколько запросов к расписанию идут одновременно. Больше десятка
# чужому сервису уже неприятно, меньше пяти — обход растягивается
# на часы: обрезанных терминов бывает полсотни, и у каждого
# по двадцать девять уточнений
RUZ_CONCURRENCY = 6

# Потолок на весь обход. Второй уровень дробления в худшем случае
# требует сорока тысяч запросов — столько не выдержит ни чужой
# сервис, ни терпение. Упереться в потолок не страшно, страшно
# упереться молча, поэтому об этом сообщается
MAX_REQUESTS = 4000

# Как часто сообщать о ходе работы. Без этого долгий обход выглядит
# зависанием, и его прерывают на середине
PROGRESS_EVERY = 50

# До какой глубины дробить. Каждый уровень приписывает ещё одну
# букву слева и умножает число запросов на длину алфавита, поэтому
# третий уровень (двадцать пять тысяч запросов) — уже перебор,
# а двух хватает: «а» + «25-1» отбирает единицы совпадений
MAX_DRILL_DEPTH = 2

# Длиннее настоящих названий групп не бывает: «БАиА25-1» — восемь
# знаков, самые многословные укладываются в тридцать
MAX_GROUP_NAME_LEN = 40


# Название настоящей группы: код направления, две цифры года, дефис,
# номер, иногда буква формы обучения. «БАиА25-1», «ПИ23-4в», «PR26-2м»
GROUP_NAME_RE = re.compile(
    r"^[А-Яа-яЁёA-Za-z&\-]{1,12}\d{2}-\d{1,2}[А-Яа-яЁёA-Za-z]{0,3}$"
)


def looks_like_group(name: str) -> bool:
    """
    Похоже ли это на учебную группу.

    Поиск в ruz.fa.ru отвечает не только группами. В выдачу попадают
    дисциплины и модули:

        002637_4 Модуль "Психология бизнеса" - 1
        006073_2 Иностранный язык (КАЯиПК)-10 СОЦ25-6_7

    Заводить их как группы бессмысленно — войти в них некому,
    а в списке они мешают. Ограничения по длине не хватило: система
    расписания обрезает названия, и «002637_4 Модуль "Психология
    бизнеса" - 1» укладывается ровно в сорок знаков.

    Поэтому проверяется не длина, а строение названия.
    """
    name = (name or "").strip()
    if not name:
        return False
    # Ведущие пометки расписания: «*ДЮГП20-2в», «!Ф25-2»
    name = name.lstrip("*!# ").strip()
    if len(name) > MAX_GROUP_NAME_LEN:
        return False
    return bool(GROUP_NAME_RE.match(name))


def split_group_names(label: str) -> list[str]:
    """
    Разбирает запись расписания на названия групп.

    В ruz.fa.ru поток записан одной строкой: «ТД22-1; ТД22-2». Заводить
    такую запись как группу нельзя — это не группа, и войти в неё
    некому. Но и выбрасывать нельзя: расписание у потока общее,
    а значит, оно и есть расписание каждой из его групп.

    Поэтому строка разбирается, а идентификатор потока достаётся
    всем полученным группам: по нему приходит то же расписание.
    """
    label = (label or "").strip()
    if not label:
        return []
    parts = label.split(";") if ";" in label else [label]
    return [p.strip() for p in parts if looks_like_group(p)]


def drill_terms(term: str) -> list[str]:
    """
    Уточняющие запросы для термина, упёршегося в предел выдачи.

    Сервис отдаёт не больше определённого числа совпадений, и если
    их оказалось ровно столько — остальные не пришли. Запрос дробится
    приписыванием буквы слева: у названия «МЕН26-9» перед хвостом
    «26-9» стоит буква кода, поэтому перебор букв покрывает всё,
    но каждая выборка получается во много раз меньше предела.
    """
    return [f"{letter}{term}" for letter in RU_LETTERS]


async def fetch_all_groups(
    terms: Iterable[str] | None = None,
    report: dict | None = None,
    on_progress: Callable[[int, str], None] | None = None,
) -> list[dict]:
    """
    Собирает список групп, отбрасывая повторы.

    В report, если он передан, складывается статистика по каждому
    запросу. Без неё неполнота проходит незамеченной: синхронизация
    отрабатывает без ошибок, просто групп приходит меньше, чем есть,
    и понять это по журналу невозможно.

    Про число запросов. Предел выдачи у ruz.fa.ru — пятнадцать
    совпадений, и в предел упирается больше половины запросов: групп
    одного года набора в университете сотни. Уточнение каждого даёт
    ещё двадцать девять запросов, а уточнение уточнений — восемьсот.
    Последовательно это часы молчания, которые выглядят как зависание.

    Поэтому здесь три вещи: запросы идут пачками, о ходе работы
    сообщается наружу, а общее их число ограничено бюджетом. Упереться
    в бюджет не страшно — страшно молча не найти половину групп,
    поэтому о достижении предела говорится вслух.
    """
    seen: dict[str, dict] = {}
    # Имена, чей ruz_id пока известен только из записи потока
    # («ТД22-1; ТД22-2» — одна запись на несколько групп). Такой id
    # не всегда указывает на настоящее расписание группы: у части
    # потоков собственный запрос по нему отдаёт пусто, хотя у каждой
    # группы в потоке занятия идут своим чередом. Как только та же
    # группа находится отдельной записью — её ruz_id надёжнее и
    # заменяет собой id потока; обратной подмены быть не должно
    from_stream: set[str] = set()
    stats: list[dict] = []
    # Запросы идут не по одному: обрезанных терминов бывает полсотни,
    # и последовательный перебор их уточнений — это полторы тысячи
    # обращений подряд, то есть полчаса тишины
    gate = asyncio.Semaphore(RUZ_CONCURRENCY)
    done = 0

    async def run_term(term: str, *, depth: int = 0) -> int:
        """Выполняет один запрос, копит группы. Возвращает размер ответа."""
        nonlocal done
        async with gate:
            found = await ruz_search(term, "group")

        done += 1
        if on_progress is not None and done % PROGRESS_EVERY == 0:
            on_progress(done, term)

        before = len(seen)
        for item in found:
            ruz_id = str(item.get("id") or "")
            description = (item.get("description") or "").strip()
            # Одна запись расписания может описывать несколько групп
            names = split_group_names(item.get("label") or item.get("name"))
            is_stream = len(names) > 1
            for name in names:
                if name in seen and name not in from_stream:
                    continue  # уже есть надёжная запись — своя, не потоковая
                seen[name] = {
                    "name": name,
                    "ruz_id": ruz_id,
                    "description": description,
                }
                if is_stream:
                    from_stream.add(name)
                else:
                    from_stream.discard(name)
        # Пишется сразу, а не только в конце функции: report — тот же
        # словарь, что читает вызывающий во время работы (см. on_progress
        # в manage.py). Раньше total появлялся в нём последней строкой
        # fetch_all_groups, и индикатор хода работы всю дорогу показывал
        # «найдено 0», пока обход не закончится целиком
        if report is not None:
            report["total"] = len(seen)
        stats.append({
            "term": term,
            "returned": len(found),
            "new": len(seen) - before,
            "depth": depth,
            "drilled": depth > 0,
            # Заполняется ниже, когда станет известен настоящий предел
            "possibly_truncated": len(found) in SUSPICIOUS_RESULT_SIZES,
        })
        return len(found)

    # Отсчёт неудач ведётся с начала прохода, иначе к ним примешались
    # бы сбои прошлого запуска
    failed_terms.clear()

    # Без явного списка перебор дополняется кодами направлений,
    # уже известных системе: однажды найденное направление в
    # следующий раз ищется прицельно, а не по счастливой случайности
    base_terms = list(terms) if terms is not None else default_search_terms(
        extra_prefixes=prefixes_from_database())

    async def run_batch(items: list[str], depth: int = 0) -> None:
        """Пачка запросов разом. Порядок ответов не важен — важен состав."""
        await asyncio.gather(*(run_term(t, depth=depth) for t in items))

    await run_batch(base_terms)

    # Предел выдачи измеряется, а не угадывается заранее. Пока он был
    # списком круглых чисел, сервис с пределом, скажем, в 30 совпадений
    # обрезал бы каждый ответ, а дробление ни разу не запустилось бы:
    # молчаливая потеря групп.
    #
    # Сначала смотрим на сам проход: если запросов много, обрезка
    # видна по повторяющемуся максимуму и лишних обращений не нужно.
    # Если не видна — спрашиваем прямо, широким запросом
    cap = detect_result_cap(s["returned"] for s in stats)
    if cap is None:
        # Пробы стоят обращений по сети, поэтому нужны не всегда:
        # если самый богатый ответ и близко не подошёл к возможному
        # пределу, обрезать было нечего
        biggest = max((s["returned"] for s in stats), default=0)
        if biggest >= MIN_PLAUSIBLE_CAP:
            cap = await probe_result_cap()
    if cap:
        log.info("Предел выдачи расписания определён", cap=cap)
        for s in stats:
            s["possibly_truncated"] = s["returned"] >= cap

    # Дробление. Запрос, упёршийся в предел, вернул не всё, и просто
    # сообщить об этом мало: недостающие группы так и не появятся.
    # Дробим до тех пор, пока уточнённые запросы продолжают упираться:
    # одного прохода мало, если направлений с этим годом много
    for depth in range(1, MAX_DRILL_DEPTH + 1):
        capped = [s["term"] for s in stats
                  if s["possibly_truncated"] and s["depth"] == depth - 1]
        if not capped:
            break

        narrowed = [n for term in capped for n in drill_terms(term)]

        # Бюджет. Каждый уровень умножает число запросов на длину
        # алфавита: полсотни обрезанных терминов — это полторы тысячи
        # уточнений, а на втором уровне сорок тысяч. Столько чужой
        # сервис не выдержит, да и ждать столько никто не станет
        room = MAX_REQUESTS - len(stats)
        if room <= 0:
            log.warning("Бюджет запросов исчерпан — дробление прекращено",
                        made=len(stats), limit=MAX_REQUESTS)
            break
        if len(narrowed) > room:
            log.warning("Уточнений больше, чем позволяет бюджет запросов — "
                        "часть групп может не найтись",
                        needed=len(narrowed), room=room, depth=depth)
            narrowed = narrowed[:room]

        log.info("Дробление запросов, упёршихся в предел выдачи",
                 terms=capped[:10], count=len(capped), depth=depth,
                 requests=len(narrowed))
        before_drill = len(seen)
        before_count = len(stats)

        await run_batch(narrowed, depth=depth)

        # Отметку об обрезке проставляем после пачки: внутри неё
        # ответы приходят вперемешку, и «последняя запись» уже
        # не та, что нужно
        if cap:
            for s in stats[before_count:]:
                s["possibly_truncated"] = s["returned"] >= cap

        log.info("Дробление завершено", depth=depth,
                 added=len(seen) - before_drill, total=len(seen))

    # Если и на последнем уровне запросы упираются в предел, дробить
    # дальше мы не станем — об этом нужно сказать, а не молчать
    still_capped = [s["term"] for s in stats
                    if s["possibly_truncated"] and s["depth"] == MAX_DRILL_DEPTH]
    if still_capped:
        log.warning(
            "Часть уточнённых запросов всё ещё обрезана по пределу выдачи — "
            "какие-то группы могли не попасть в список",
            terms=still_capped[:10], count=len(still_capped),
        )

    if failed_terms:
        # Сказать об этом обязательно. Оборванный запрос возвращает
        # пустой список — ровно то же, что «ничего не найдено», и без
        # предупреждения недостача выглядела бы как отсутствие групп
        log.warning(
            "Часть запросов не выполнена — найдены не все группы",
            terms=sorted(failed_terms)[:10], count=len(failed_terms),
        )

    log.info("Найдено групп в расписании",
             count=len(seen), terms=len(stats),
             empty_terms=sum(1 for s in stats if not s["returned"]),
             failed_terms=len(failed_terms))

    if report is not None:
        report["terms"] = stats
        report["total"] = len(seen)
        report["failed"] = dict(failed_terms)

    return list(seen.values())


async def _fetch_teachers_of_group_once(ruz_group_id: str, start: str,
                                        finish: str) -> list:
    async with httpx.AsyncClient(timeout=settings.RUZ_TIMEOUT_SECONDS,
                                 follow_redirects=True,
                                 verify=ssl_context()) as client:
        response = await client.get(
            f"{settings.RUZ_BASE_URL}/api/schedule/group/{ruz_group_id}",
            params={"start": start, "finish": finish, "lng": 1},
            headers=RUZ_HEADERS,
        )
    if response.status_code in RETRY_STATUS:
        raise RuzSearchError(f"HTTP {response.status_code}")
    if response.status_code != 200:
        return []
    lessons = response.json()
    return lessons if isinstance(lessons, list) else []


async def fetch_teachers_of_group(ruz_group_id: str) -> list[dict]:
    """
    Возвращает преподавателей, ведущих занятия у группы.

    Отдельного списка преподавателей система не предоставляет,
    поэтому имена берутся из расписания за ближайший месяц.

    При сбое запрос повторяется — так же, как при поиске групп.
    Раньше повторов здесь не было: одиночный ReadTimeout на одной
    группе из полутора тысяч отдавал пустой список молча, и он
    выглядел ровно как «у группы правда нет занятий», хотя случай
    другой — сеть моргнула, и попытка не повторилась.
    """
    start = date.today().strftime("%Y.%m.%d")
    finish = (date.today() + timedelta(days=30)).strftime("%Y.%m.%d")

    last_reason = ""
    lessons: list = []
    for attempt in range(RUZ_ATTEMPTS):
        try:
            lessons = await _fetch_teachers_of_group_once(ruz_group_id, start, finish)
        except Exception as exc:
            last_reason = str(exc).strip() or exc.__class__.__name__
            if attempt + 1 < RUZ_ATTEMPTS:
                await asyncio.sleep(RUZ_RETRY_DELAYS[attempt])
                continue
        else:
            failed_teacher_groups.pop(ruz_group_id, None)
            break
    else:
        failed_teacher_groups[ruz_group_id] = last_reason[:150]
        log.warning("Преподаватели группы недоступны даже после повторов",
                    group=ruz_group_id, error=last_reason[:150])
        return []

    found: dict[str, dict] = {}
    for lesson in lessons:
        if not isinstance(lesson, dict):
            continue
        name = (lesson.get("lecturer") or lesson.get("Lecturer") or "").strip()
        if not name or len(name) < 5:
            continue
        found.setdefault(name, {
            "name": name,
            "ruz_id": str(lesson.get("lecturerOid") or lesson.get("lecturer_id") or ""),
            "department": (lesson.get("kafedra") or lesson.get("subGroup") or "").strip(),
        })
    return list(found.values())


# ══════════════════════════════════════════════════════════════════
#  СОЗДАНИЕ ЗАПИСЕЙ
# ══════════════════════════════════════════════════════════════════

def _classify(db: Session, group: Group) -> None:
    """Определяет факультет, уровень, форму обучения и курс по коду группы."""
    parsed = FA.parse_group_name(group.name)
    if not parsed["valid"]:
        return
    group.education_level = parsed["level"]
    group.education_form = parsed["form"]
    group.admission_year = parsed["year"]
    group.course = parsed["course"]

    # Номер из расписания вернее кода в названии: источник знает
    # принадлежность группы точно, а список кодов приходится вести
    # вручную, и он никогда не бывает полным
    code = FA.faculty_from_ruz(group.ruz_description) or FA.guess_faculty(group.name)
    if code and not group.faculty_id:
        faculty = db.query(Faculty).filter(Faculty.code == code).first()
        if faculty:
            group.faculty_id = faculty.id
    if not group.branch_id:
        moscow = db.query(Branch).filter(Branch.code == "moscow").first()
        if moscow:
            group.branch_id = moscow.id


def upsert_group(db: Session, item: dict, *, reissue_passwords: bool = False,
                 result: SyncResult | None = None) -> tuple[Group, dict]:
    """
    Создаёт или обновляет группу и при необходимости выпускает пароли.
    Возвращает группу и строку для выгрузки (пустую, если пароли не менялись).
    """
    name = item["name"].strip()
    group = db.query(Group).filter(Group.name == name).first()
    is_new = group is None

    if is_new:
        group = Group(name=name, subscription_active=True, is_active=True)
        db.add(group)
        db.flush()

    group.ruz_id = item.get("ruz_id") or group.ruz_id
    group.ruz_description = item.get("description") or group.ruz_description
    group.ruz_synced_at = utcnow()
    _classify(db, group)

    row: dict = {}
    needs_passwords = is_new or reissue_passwords or not group.editor_password_hash
    if needs_passwords:
        # Пароль выпускается один — для старосты. Обучающемуся
        # пароль не нужен: он входит из Telegram и выбирает группу
        # сам, а список заданий и без того не тайна
        editor_password = generate_password(12)
        group.editor_password_hash = hash_password(editor_password)
        group.student_password_hash = None
        group.password_hash = None
        group.password_set_at = utcnow()

        faculty = db.query(Faculty).filter(Faculty.id == group.faculty_id).first() \
            if group.faculty_id else None
        level = FA.LEVEL_BY_CODE.get(group.education_level or "bachelor", {})
        form = FA.FORM_BY_CODE.get(group.education_form or "full_time", {})
        row = {
            "group": group.name,
            "faculty": faculty.short_name if faculty else "—",
            "course": group.course or "—",
            "level": level.get("short", "—"),
            "form": form.get("short", "—"),
            "editor_password": editor_password,
        }

    if result is not None:
        if is_new:
            result.groups_created += 1
        else:
            result.groups_updated += 1
        if row:
            result.group_rows.append(row)

    return group, row


def upsert_teacher(db: Session, item: dict, *, reissue_passwords: bool = False,
                   result: SyncResult | None = None) -> tuple[User | None, dict]:
    """
    Заводит или обновляет учётную запись преподавателя.

    Логин строится из фамилии и инициалов транслитерацией: преподаватель
    должен получить понятный ему логин, а не набор цифр.

    reissue_passwords=False (по умолчанию, автосинхронизация с ruz.fa.ru):
    существующего преподавателя не трогаем — пароль он уже мог сменить.
    reissue_passwords=True (ручной список из деканата): пароль выпускается
    заново и существующим тоже — деканат должен получить рабочий пароль
    на каждого из списка, а не только на тех, кого завели впервые.
    """
    full_name = item["name"].strip()
    if len(full_name) < 5:
        return None, {}

    ruz_id = item.get("ruz_id") or ""
    existing = None
    if ruz_id:
        existing = db.query(User).filter(User.ruz_teacher_id == ruz_id).first()
    if not existing:
        existing = db.query(User).filter(
            User.display_name == full_name,
            User.role >= int(Role.TEACHER),
        ).first()
    if not existing:
        # Запасной шаг без учёта регистра — только если точное совпадение
        # не нашлось. Через SQL LOWER() это было бы неверно: в SQLite он
        # понимает только ASCII и молча не лowercase-ит кириллицу, из-за
        # чего «Иванов» и «иванов» не совпали бы и завёлся бы дубликат.
        # Сравнение в Python корректно, но требует прогнать таблицу —
        # поэтому это только запасной путь, а не основной поиск
        existing = next(
            (u for u in db.query(User).filter(User.role >= int(Role.TEACHER))
             if u.display_name and u.display_name.lower() == full_name.lower()),
            None,
        )

    is_new = existing is None
    if is_new:
        login = _make_login(db, full_name)
        user = User(
            login=login,
            display_name=full_name,
            role=int(Role.TEACHER),
            ruz_teacher_id=ruz_id or None,
        )
        if item.get("department"):
            department = db.query(Department).filter(
                Department.name.ilike(f"%{item['department']}%")
            ).first()
            if department:
                user.department_id = department.id
                user.faculty_id = department.faculty_id
        db.add(user)
        db.flush()
    else:
        user = existing
        if ruz_id and not user.ruz_teacher_id:
            user.ruz_teacher_id = ruz_id

    row: dict = {}
    if is_new or reissue_passwords:
        password = generate_password(12)
        user.password_hash = hash_password(password)
        # Пароль сгенерирован системой, попадёт в выгрузку — до
        # первой смены считаем его известным посторонним
        user.password_is_temporary = True
        department = (
            db.query(Department).filter(Department.id == user.department_id).first()
            if user.department_id else None
        )
        row = {
            "name": user.display_name,
            "login": user.login,
            "password": password,
            "department": (department.short_name or department.name)
                          if department else (item.get("department") or "—"),
        }

    if result is not None:
        if is_new:
            result.teachers_created += 1
        elif row:
            result.teachers_updated += 1
        if row:
            result.teacher_rows.append(row)
    return user, row


_TRANSLIT = {
    "а":"a","б":"b","в":"v","г":"g","д":"d","е":"e","ё":"e","ж":"zh","з":"z",
    "и":"i","й":"i","к":"k","л":"l","м":"m","н":"n","о":"o","п":"p","р":"r",
    "с":"s","т":"t","у":"u","ф":"f","х":"h","ц":"c","ч":"ch","ш":"sh","щ":"sch",
    "ъ":"","ы":"y","ь":"","э":"e","ю":"yu","я":"ya",
}


def _make_login(db: Session, full_name: str) -> str:
    """Строит незанятый логин вида «ivanov.ii»."""
    parts = full_name.replace(".", " ").split()
    surname = parts[0] if parts else "teacher"
    initials = "".join(p[0] for p in parts[1:3] if p)

    base = "".join(_TRANSLIT.get(ch.lower(), ch.lower() if ch.isalnum() else "")
                   for ch in surname)
    suffix = "".join(_TRANSLIT.get(ch.lower(), ch.lower() if ch.isalnum() else "")
                     for ch in initials)
    login = f"{base}.{suffix}" if suffix else base
    login = login[:40] or "teacher"

    candidate, counter = login, 2
    while db.query(User).filter(User.login == candidate).first():
        candidate = f"{login}{counter}"
        counter += 1
    return candidate


# ══════════════════════════════════════════════════════════════════
#  ВЫГРУЗКА В EXCEL
# ══════════════════════════════════════════════════════════════════

def build_workbook(result: SyncResult) -> bytes:
    """
    Собирает таблицу с паролями.

    Пароли нигде больше не сохраняются, поэтому этот файл —
    единственный способ их узнать.
    """
    wb = Workbook()

    # ── Лист групп ───────────────────────────────────────────────
    ws = wb.active
    ws.title = "Группы"
    _write_sheet(
        ws,
        title=f"Учебные группы · выдано {utcnow().strftime('%d.%m.%Y %H:%M')}",
        headers=["№", "Группа", "Факультет", "Курс", "Уровень", "Форма",
                 "Пароль старосты"],
        widths=[5, 18, 14, 7, 15, 14, 22],
        rows=[
            [i, r["group"], r["faculty"], r["course"], r["level"], r["form"],
             r["editor_password"]]
            for i, r in enumerate(result.group_rows, 1)
        ],
        password_columns=[7],
    )

    # ── Лист преподавателей ──────────────────────────────────────
    if result.teacher_rows:
        ws2 = wb.create_sheet("Преподаватели")
        _write_sheet(
            ws2,
            title=f"Преподаватели · выдано {utcnow().strftime('%d.%m.%Y %H:%M')}",
            headers=["№", "Преподаватель", "Кафедра", "Логин", "Пароль"],
            widths=[5, 34, 30, 20, 20],
            rows=[
                [i, r["name"], r["department"], r["login"], r["password"]]
                for i, r in enumerate(result.teacher_rows, 1)
            ],
            password_columns=[5],
        )

    # ── Лист с пояснениями ───────────────────────────────────────
    ws3 = wb.create_sheet("Как раздавать")
    notes = [
        ("Что в этом файле", ""),
        ("", "Пароли доступа к системе «ФА Студент». В базе они хранятся"),
        ("", "только в зашифрованном виде, поэтому узнать их иначе нельзя."),
        ("", ""),
        ("Пароль обучающихся", "Раздаётся всей группе. Даёт просмотр заданий,"),
        ("", "расписания и материалов, отметки о выполнении."),
        ("", ""),
        ("Пароль старосты", "Передаётся лично старосте. Дополнительно позволяет"),
        ("", "добавлять и удалять задания и материалы группы."),
        ("", ""),
        ("Преподаватели", "Входят по логину и паролю через ссылку"),
        ("", "«Вход для сотрудников» на странице входа."),
        ("", ""),
        ("Как хранить", "Файл содержит пароли в открытом виде. Храните его"),
        ("", "как документ ограниченного доступа и удалите после раздачи."),
        ("", ""),
        ("Если пароль потерян", "Выпустите новый: команда /set_password в боте"),
        ("", "или раздел управления в приложении. Прежний перестанет работать."),
    ]
    ws3.column_dimensions["A"].width = 26
    ws3.column_dimensions["B"].width = 74
    for i, (label, text) in enumerate(notes, 1):
        cell_a = ws3.cell(row=i, column=1, value=label)
        cell_b = ws3.cell(row=i, column=2, value=text)
        if label:
            cell_a.font = Font(bold=True, color="07323E", size=11)
        cell_b.font = Font(size=11)
        cell_b.alignment = Alignment(wrap_text=False, vertical="center")

    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


def _write_sheet(ws, *, title: str, headers: list[str], widths: list[int],
                 rows: list[list[Any]], password_columns: list[int]) -> None:
    """Заполняет лист с заголовком, шапкой и чередованием строк."""
    last_column = get_column_letter(len(headers))

    ws.merge_cells(f"A1:{last_column}1")
    header_cell = ws["A1"]
    header_cell.value = title
    header_cell.font = Font(bold=True, size=13, color="FFFFFF")
    header_cell.fill = HEAD_FILL
    header_cell.alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[1].height = 26

    for index, (name, width) in enumerate(zip(headers, widths, strict=True), 1):
        cell = ws.cell(row=2, column=index, value=name)
        cell.fill = PatternFill("solid", fgColor="1A5060")
        cell.font = HEAD_FONT
        cell.alignment = Alignment(horizontal="center", vertical="center")
        cell.border = BORDER
        ws.column_dimensions[get_column_letter(index)].width = width
    ws.row_dimensions[2].height = 20
    ws.freeze_panes = "A3"

    for row_index, values in enumerate(rows, 3):
        striped = row_index % 2 == 1
        for column_index, value in enumerate(values, 1):
            cell = ws.cell(row=row_index, column=column_index, value=value)
            cell.border = BORDER
            if striped:
                cell.fill = ROW_FILL
            if column_index in password_columns:
                cell.font = PASS_FONT
                cell.alignment = Alignment(horizontal="center")
            elif column_index == 1:
                cell.alignment = Alignment(horizontal="center")

    if rows:
        ws.auto_filter.ref = f"A2:{last_column}{len(rows) + 2}"


# ══════════════════════════════════════════════════════════════════
#  ПОЛНАЯ СИНХРОНИЗАЦИЯ
# ══════════════════════════════════════════════════════════════════

async def sync_from_ruz(
    db: Session, *,
    with_teachers: bool = True,
    reissue_passwords: bool = False,
    limit: int | None = None,
    terms: Iterable[str] | None = None,
    on_groups_ready: Callable[[SyncResult], None] | None = None,
    on_teacher_progress: Callable[[int, int], None] | None = None,
    on_search_progress: Callable[[int, str], None] | None = None,
    search_report: dict | None = None,
) -> SyncResult:
    """
    Забирает группы из расписания, заводит их и выпускает пароли.

    with_teachers — дополнительно завести преподавателей по их расписанию.
    reissue_passwords — перевыпустить пароли и уже существующим группам.
    limit — ограничение числа групп, удобно для пробного запуска.
    on_groups_ready — вызывается сразу после того, как группы записаны
    в базу, и до долгой фазы преподавателей. Через него пароли попадают
    на диск, пока они ещё существуют: в базе лежат только хеши.
    on_teacher_progress — показ хода этой фазы: она делает по запросу
    на группу и без вестей выглядит зависанием.
    on_search_progress — то же для поиска групп: запросов там тысячи,
    и молчание в течение получаса неотличимо от зависшей программы.
    search_report — если передан, в него вживую пишется число уже
    найденных групп (ключ total), пока идёт поиск, а не только после
    его завершения. Без этого on_search_progress мог показывать только
    номер запроса, а число найденного — нет, и долгий обход выглядел
    как зависание даже при исправно растущем списке групп.
    """
    result = SyncResult()

    if search_report is None:
        search_report = {}
    items = await fetch_all_groups(terms, report=search_report,
                                   on_progress=on_search_progress)
    if search_report.get("failed"):
        # Не ошибка синхронизации, а честное предупреждение: часть
        # групп могла не приехать, и знать об этом нужно до того,
        # как кто-то удивится их отсутствию
        result.errors.append(
            f"Не выполнено запросов к расписанию: "
            f"{len(search_report['failed'])} "
            f"({', '.join(sorted(search_report['failed'])[:5])}). "
            f"Часть групп могла не найтись — повторите позже."
        )
    if not items:
        result.errors.append(
            "Система расписания ruz.fa.ru не вернула ни одной группы. "
            "Проверьте доступность сервиса и подключение к сети."
        )
        return result

    if limit:
        items = items[:limit]

    for item in items:
        try:
            upsert_group(db, item, reissue_passwords=reissue_passwords, result=result)
        except Exception as exc:
            result.skipped += 1
            result.errors.append(f"{item.get('name')}: {str(exc)[:120]}")
    db.commit()
    log.info("Группы синхронизированы",
             created=result.groups_created, updated=result.groups_updated)

    # Пароли сохраняются здесь, а не в конце работы.
    #
    # В базе от них остаются только хеши, поэтому открытый текст
    # существует ровно в этом объекте и больше нигде. Дальше идёт
    # перебор преподавателей — сотни запросов к расписанию на много
    # минут, и любой обрыв на этом отрезке означал бы: группы заведены,
    # а войти в них некому и починить нельзя, только перевыпускать.
    if on_groups_ready is not None and result.group_rows:
        try:
            on_groups_ready(result)
        except Exception as exc:
            # Сообщить об этом надо громко: дальше пароли только в памяти
            log.error("Не удалось сохранить пароли групп сразу после выпуска",
                      error=str(exc)[:200], rows=len(result.group_rows))
            result.errors.append(f"Ранняя выгрузка паролей не удалась: {str(exc)[:120]}")

    if with_teachers:
        # Учётная запись заводится один раз, а закрепление за группой —
        # для каждой группы, где преподаватель ведёт занятия. Раньше
        # повторно встреченный преподаватель пропускался целиком,
        # поэтому связь с остальными его группами не возникала.
        known: dict[str, User] = {}
        groups_with_id = [i for i in items if i.get("ruz_id")]

        if on_teacher_progress is not None:
            on_teacher_progress(0, len(groups_with_id))

        # Записываем порциями, а не одним коммитом в конце.
        #
        # Раньше первая же связь открывала транзакцию записи, и она
        # висела всю фазу — сотни запросов к расписанию, минуты. Всё
        # это время база была заперта для других процессов: попытка
        # перевыпустить пароли в соседнем окне падала с «database is
        # locked», потратив минуту на вычисление хешей впустую.
        commit_every = 25

        # Запросы к расписанию идут пачками, а не по одному — так же,
        # как при поиске групп. Последовательный опрос полутора тысяч
        # групп растягивался на десятки минут, и чем дольше идёт обход,
        # тем больше шанс поймать необработанный обрыв на какой-то
        # группе. Запись в базу при этом остаётся строго по одной —
        # объекты SQLAlchemy делит только эта корутина.
        failed_teacher_groups.clear()
        gate = asyncio.Semaphore(RUZ_CONCURRENCY)

        async def fetch_for(item: dict) -> tuple[dict, list[dict]]:
            async with gate:
                teachers = await fetch_teachers_of_group(item["ruz_id"])
            return item, teachers

        tasks = [asyncio.ensure_future(fetch_for(item)) for item in groups_with_id]

        done = 0
        try:
            for coro in asyncio.as_completed(tasks):
                item, teachers = await coro
                group = db.query(Group).filter(Group.name == item["name"]).first()
                for teacher in teachers:
                    key = teacher["ruz_id"] or teacher["name"]
                    try:
                        if key in known:
                            person = known[key]
                        else:
                            person, _ = upsert_teacher(db, teacher, result=result)
                            if person is None:
                                continue
                            known[key] = person
                        if group is not None:
                            TL.link(db, user_id=person.id, group_id=group.id,
                                    source=TL.SOURCE_SCHEDULE)
                    except Exception as exc:
                        result.errors.append(f"{teacher.get('name')}: {str(exc)[:120]}")
                done += 1
                if done % commit_every == 0:
                    db.commit()
                if on_teacher_progress is not None:
                    on_teacher_progress(done, len(groups_with_id))
        except BaseException:
            # Прерывание (Ctrl+C) не должно оставлять недособранные
            # запросы висеть в фоне до конца процесса
            for task in tasks:
                task.cancel()
            raise
        db.commit()

        if failed_teacher_groups:
            # Не ошибка синхронизации, а честное предупреждение: пустой
            # список от расписания неотличим от «занятий правда нет»,
            # и без этого недостача проходила бы так же тихо, как раньше
            # проходила потеря групп при обрыве поиска
            result.errors.append(
                f"Не опрошено групп на преподавателей: "
                f"{len(failed_teacher_groups)}. Их преподаватели могли "
                f"не попасть в базу — повторите синхронизацию позже."
            )
            log.warning("Часть групп не удалось опросить на преподавателей",
                        count=len(failed_teacher_groups),
                        groups=sorted(failed_teacher_groups)[:10])

        log.info("Преподаватели синхронизированы",
                 created=result.teachers_created, **TL.stats(db))

    return result


def mark_passwords_exported(db: Session, result: SyncResult) -> int:
    """
    Отмечает группы, чьи пароли попали в файл.

    Без этой отметки нельзя отличить группу, пароль которой раздан,
    от группы, пароль которой выпущен и потерян вместе с прерванным
    процессом. А различать надо: первую трогать нельзя (люди уже вошли),
    вторую нужно перевыпускать.
    """
    names = [row["group"] for row in result.group_rows if row.get("group")]
    if not names:
        return 0
    moment = utcnow()
    updated = 0
    # Порциями: у SQLite предел на число параметров в запросе
    for start in range(0, len(names), 400):
        chunk = names[start:start + 400]
        updated += (
            db.query(Group)
            .filter(Group.name.in_(chunk))
            .update({Group.passwords_exported_at: moment},
                    synchronize_session=False)
        )
    db.commit()
    return updated


def groups_with_lost_passwords(db: Session, since: datetime | None = None
                               ) -> list[Group]:
    """
    Группы, чей пароль выпущен, но не выгружен.

    Такое остаётся после обрыва: записи в базе есть, хеши есть,
    а открытого текста нет ни у кого. Войти в такую группу нельзя,
    и починить это можно только перевыпуском.

    since задаёт отбор по времени выпуска пароля вместо отметок
    о выгрузке. Учёт выгрузки появился не сразу, и про то, что было
    до него, база сказать ничего не может — а человек может: он
    знает, за какой день у него нет файла.
    """
    query = db.query(Group).filter(
        Group.password_set_at.isnot(None),
        Group.editor_password_hash.isnot(None),
    )
    if since is not None:
        query = query.filter(Group.password_set_at >= since)
    else:
        query = query.filter(
            (Group.passwords_exported_at.is_(None))
            | (Group.passwords_exported_at < Group.password_set_at)
        )
    return query.order_by(Group.name).all()


def reissue_lost_passwords(
    db: Session, groups: Iterable[Group],
    on_progress: Callable[[int], None] | None = None,
) -> SyncResult:
    """
    Перевыпускает пароли указанным группам и складывает их в выгрузку.

    on_progress вызывается на каждую группу. Это не украшение: хеш
    Argon2 считается около девяноста миллисекунд, и на четырёх сотнях
    групп получается несколько минут полного молчания. Человек решает,
    что программа зависла, и прерывает её — теряя ровно те пароли,
    ради спасения которых команду и запустил.
    """
    result = SyncResult()
    for group in groups:
        upsert_group(db, {"name": group.name, "ruz_id": group.ruz_id},
                     reissue_passwords=True, result=result)
        if on_progress is not None:
            on_progress(1)
    db.commit()
    return result


def reclassify_groups(db: Session, on_progress: Callable[[int], None] | None = None
                      ) -> dict:
    """
    Заново определяет факультет, курс и форму обучения у всех групп.

    Обращений к сети не делает: номер факультета приехал вместе
    с группой и лежит в базе — раньше он просто не использовался.

    Уже проставленный факультет не перебивается: его могли назначить
    вручную, и затирать чужое решение нельзя.
    """
    groups = db.query(Group).order_by(Group.name).all()
    before = sum(1 for g in groups if g.faculty_id)

    for group in groups:
        _classify(db, group)
        if on_progress is not None:
            on_progress(1)
    db.commit()

    after = sum(1 for g in groups if g.faculty_id)
    return {"total": len(groups), "before": before, "after": after,
            "filled": after - before}


def teachers_without_known_password(db: Session) -> list[User]:
    """
    Преподаватели, чей пароль выпущен системой и не менялся.

    Пароль хранится хешем, поэтому «известен ли он кому-то» вывести
    из базы нельзя. Признак `password_is_temporary` означает: пароль
    выдан автоматически и человек его ещё не менял — такой можно
    перевыпустить, ничего не сломав.
    """
    return (
        db.query(User)
        .filter(
            User.role == int(Role.TEACHER),
            User.is_anonymized == False,  # noqa: E712
            User.password_is_temporary == True,  # noqa: E712
        )
        .order_by(User.display_name)
        .all()
    )


def reissue_teacher_passwords(
    db: Session, teachers: Iterable[User], result: SyncResult | None = None,
    on_progress: Callable[[int], None] | None = None,
) -> SyncResult:
    """Перевыпускает пароли преподавателям и складывает их в выгрузку."""
    result = result if result is not None else SyncResult()
    for teacher in teachers:
        password = generate_password(12)
        teacher.password_hash = hash_password(password)
        teacher.password_is_temporary = True
        department = (
            db.query(Department).filter(Department.id == teacher.department_id).first()
            if teacher.department_id else None
        )
        result.teacher_rows.append({
            "name": teacher.display_name,
            "login": teacher.login,
            "department": department.short_name or department.name
                          if department else "—",
            "password": password,
        })
        if on_progress is not None:
            on_progress(1)
    db.commit()
    return result


def sync_group_names(
    db: Session, names: Iterable[str], *, reissue_passwords: bool = False,
) -> SyncResult:
    """
    Заводит группы по готовому списку названий.

    Нужна, когда система расписания недоступна или группы задаются
    вручную — например, из таблицы, полученной в деканате.
    """
    result = SyncResult()
    for name in names:
        name = (name or "").strip()
        if not name:
            continue
        try:
            upsert_group(db, {"name": name}, reissue_passwords=reissue_passwords,
                         result=result)
        except Exception as exc:
            result.skipped += 1
            result.errors.append(f"{name}: {str(exc)[:120]}")
    db.commit()
    return result


def import_teachers_by_name(db: Session, names: Iterable[str]) -> SyncResult:
    """
    Заводит преподавателей по готовому списку ФИО от деканата.

    В отличие от автосинхронизации с ruz.fa.ru (та заводит преподавателя,
    только когда он встретился в чьём-то расписании, и не трогает пароль
    существующего), здесь пароль выпускается заново всем из списка —
    деканат должен получить рабочий пароль на каждого, а не только на
    тех, кого завели впервые. Сопоставление — по ФИО без учёта регистра,
    поэтому опечатка в имени заведёт нового человека вместо перевыпуска
    пароля существующему — деканату стоит сверить список перед отправкой.
    """
    result = SyncResult()
    for name in names:
        name = (name or "").strip()
        if not name:
            continue
        try:
            _, row = upsert_teacher(db, {"name": name}, reissue_passwords=True,
                                    result=result)
            if not row:
                result.skipped += 1
                result.errors.append(f"{name}: слишком короткое имя")
        except Exception as exc:
            result.skipped += 1
            result.errors.append(f"{name}: {str(exc)[:120]}")
    db.commit()
    return result
