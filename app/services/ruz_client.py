"""
app/services/ruz_client.py — обращения к системе расписания ruz.fa.ru.

Раньше эта логика жила внутри app/api/schedule.py и поднимала
HTTPException. Ботам такое исключение не подходит: у них нет
HTTP-ответа, а есть пользователь, которому нужно сказать словами,
что случилось. Поэтому загрузка вынесена сюда и сообщает о сбое
собственным исключением, а веб-слой переводит его в код 503.

Здесь же лежит разбор ответа: поля в ответах университетской системы
называются по-разному в зависимости от раздела, и приводить их к
одному виду в двух местах означало бы расхождение при первой же правке.
"""

from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Any

import httpx

from app.core.cache import cache_get, cache_set
from app.core.config import settings
from app.core.logging_config import get_logger
from app.core.observability import record_ruz
from app.core.tls import ssl_context

log = get_logger("ruz")

# Университетская система отвечает только на запросы,
# оформленные как обращение из браузера
RUZ_HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "ru-RU,ru;q=0.9",
    "Referer": "https://ruz.fa.ru/ruz/schedule/",
    "Origin": "https://ruz.fa.ru",
}

# Сколько хранить последний удачный ответ на случай недоступности
# источника. Показать расписание недельной давности лучше, чем
# не показать ничего: занятия меняются редко.
STALE_TTL_SECONDS = 7 * 24 * 3600


class RuzUnavailableError(Exception):
    """Система расписания не ответила, и запасной копии нет."""

    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(reason)


def week_bounds(anchor: date) -> tuple[str, str]:
    """Границы учебной недели, содержащей указанную дату."""
    monday = anchor - timedelta(days=anchor.weekday())
    sunday = monday + timedelta(days=6)
    return monday.strftime("%Y.%m.%d"), sunday.strftime("%Y.%m.%d")


def as_ruz_date(value: date) -> str:
    return value.strftime("%Y.%m.%d")


def normalize(lessons: Any) -> list[dict]:
    """
    Приводит занятия к единому виду.
    Поля в ответе университетской системы называются по-разному
    в зависимости от раздела, поэтому собираем значения по вариантам.
    """
    if not isinstance(lessons, list):
        return []

    def pick(item: dict, *names: str) -> str | None:
        for name in names:
            value = item.get(name)
            if value not in (None, ""):
                return str(value)
        return None

    result = []
    for item in lessons:
        if not isinstance(item, dict):
            continue
        result.append({
            "date": pick(item, "date", "Date"),
            "start": pick(item, "beginLesson", "startTime", "TimeStart"),
            "end": pick(item, "endLesson", "endTime", "TimeEnd"),
            "subject": pick(item, "discipline", "Discipline", "subject"),
            "kind": pick(item, "kindOfWork", "KindOfWork", "type"),
            "teacher": pick(item, "lecturer", "Lecturer", "teacher"),
            "auditorium": pick(item, "auditorium", "Auditorium", "room"),
            "building": pick(item, "building", "Building"),
            "group": pick(item, "group", "studentGroup", "Group"),
            "stream": pick(item, "parentschedule", "stream"),
            "note": pick(item, "note", "Note"),
        })
    result.sort(key=lambda x: (x["date"] or "", x["start"] or ""))
    return result


async def fetch(path: str, params: dict, cache_key: str,
                ttl: int | None = None) -> Any:
    """
    Запрашивает данные с повторными попытками и кэшированием.

    При недоступности источника отдаёт последний удачный ответ.
    Запасная копия кладётся отдельным ключом с длинным сроком жизни:
    раньше её только читали, но никогда не записывали, поэтому
    подстраховка не срабатывала ни разу.
    """
    cached = cache_get(cache_key)
    if cached is not None:
        record_ruz("cache_hit")
        return cached

    last_error = "неизвестная ошибка"
    for _attempt in range(settings.RUZ_RETRIES):
        try:
            async with httpx.AsyncClient(
                timeout=settings.RUZ_TIMEOUT_SECONDS, follow_redirects=True,
                verify=ssl_context(),   # ruz.fa.ru — сертификат Минцифры
            ) as client:
                response = await client.get(
                    f"{settings.RUZ_BASE_URL}{path}",
                    params=params, headers=RUZ_HEADERS,
                )
            if response.status_code == 200:
                data = response.json()
                # Ответ приходит либо списком, либо объектом со списком внутри
                if isinstance(data, dict):
                    for key in ("data", "lessons", "schedule", "items"):
                        if isinstance(data.get(key), list):
                            data = data[key]
                            break
                cache_set(cache_key, data, ttl or settings.CACHE_TTL_RUZ_SECONDS)
                cache_set(f"stale:{cache_key}", data, STALE_TTL_SECONDS)
                record_ruz("success")
                return data

            last_error = f"код ответа {response.status_code}"
            if 400 <= response.status_code < 500:
                break   # повторять бессмысленно

        except httpx.TimeoutException:
            last_error = "превышено время ожидания"
        except Exception as exc:
            last_error = str(exc)[:200]
            break

    record_ruz("failure")
    log.warning("Расписание недоступно", path=path, error=last_error)

    stale = cache_get(f"stale:{cache_key}")
    if stale is not None:
        record_ruz("stale_hit")
        log.info("Отдана сохранённая копия расписания", path=path)
        return stale

    raise RuzUnavailableError(last_error)


# ══════════════════════════════════════════════════════════════════
#  ГОТОВЫЕ ЗАПРОСЫ
# ══════════════════════════════════════════════════════════════════

async def search(term: str, kind: str = "group", limit: int = 20) -> list[dict]:
    """Поиск группы (kind="group") или преподавателя (kind="person")."""
    term = (term or "").strip()
    if not term:
        return []
    data = await fetch(
        "/api/search",
        {"term": term, "type": kind},
        cache_key=f"ruz:search:{kind}:{term.lower()}",
        ttl=3600,
    )
    items = data if isinstance(data, list) else []
    return [
        {"id": str(i.get("id")), "name": i.get("label") or i.get("name"),
         "description": i.get("description")}
        for i in items[:limit] if isinstance(i, dict)
    ]


_GUID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
    re.IGNORECASE,
)


def _safe_id(value: str) -> str:
    """
    Идентификатор для подстановки в путь запроса к ruz.fa.ru.

    Значение приходит из адреса нашего API и попадает прямо в путь
    чужого URL и в ключ кэша. Без проверки «../../» увело бы запрос
    на другой раздел ruz.fa.ru, а произвольная строка засорила бы кэш.

    У групп идентификатор числовой. У преподавателя их два разных:
    числовой — тот, что встречается в расписании группы (так их
    заводит автосинхронизация, см. app/services/sync_service.py), и
    GUID — тот, что отдаёт интерактивный поиск по ФИО
    (`/api/search?type=person`, см. поиск в приложении). Это не два
    написания одного и того же, а два разных раздела ruz.fa.ru:
    числовой ищется через /schedule/lecturer или /teacher,
    GUID — только через /schedule/person. Раньше проверка принимала
    только цифры, и добавить преподавателя через поиск по имени было
    невозможно — GUID всегда отбраковывался с «Некорректный код».
    """
    raw = str(value or "").strip()
    if not raw.isdigit() and not _GUID_RE.match(raw):
        raise RuzUnavailableError(f"некорректный идентификатор: {raw[:40]}")
    return raw


async def group_lessons(ruz_group_id: str, first: str, last: str) -> list[dict]:
    ruz_group_id = _safe_id(ruz_group_id)
    data = await fetch(
        f"/api/schedule/group/{ruz_group_id}",
        {"start": first, "finish": last, "lng": 1},
        cache_key=f"ruz:group:{ruz_group_id}:{first}:{last}",
    )
    return normalize(data)


async def teacher_lessons(ruz_teacher_id: str, first: str, last: str) -> list[dict]:
    """
    Занятия преподавателя.

    Раздел в разных версиях системы называется то lecturer, то teacher,
    поэтому пробуем оба. Ошибка первого варианта не должна прерывать
    попытку второго. Третий раздел, person, — не третье имя того же
    раздела, а единственный, что понимает GUID (см. _safe_id):
    числовой идентификатор туда не заводит ничего, поэтому пробуем
    его первым только для GUID — иначе для обычного преподавателя
    каждый запрос делал бы лишний неудачный вызов.
    """
    ruz_teacher_id = _safe_id(ruz_teacher_id)
    sections = ("person", "lecturer", "teacher") if _GUID_RE.match(ruz_teacher_id) \
        else ("lecturer", "teacher", "person")
    last_error: RuzUnavailableError | None = None
    for section in sections:
        try:
            data = await fetch(
                f"/api/schedule/{section}/{ruz_teacher_id}",
                {"start": first, "finish": last, "lng": 1},
                cache_key=f"ruz:{section}:{ruz_teacher_id}:{first}:{last}",
            )
        except RuzUnavailableError as exc:
            last_error = exc
            continue
        if data:
            return normalize(data)

    if last_error:
        raise last_error
    return []
