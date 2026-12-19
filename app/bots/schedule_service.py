"""
app/bots/schedule_service.py — чьё расписание показывать и откуда брать.

Связывает пользователя бота с системой расписания: у преподавателя
своё расписание, у остальных — расписание учебной группы. Оба бота
пользуются этим модулем, поэтому правило «чьё расписание» описано
один раз.

Разбирается и случай, когда показать нечего: группа не выбрана либо
у неё не заполнен идентификатор в ruz.fa.ru. Это не сбой, а состояние,
о котором нужно сказать пользователю понятными словами.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

from app.services import ruz_client as ruz


@dataclass
class Target:
    """Чьё расписание запрашивать."""
    kind: str        # "group" или "teacher"
    ruz_id: str
    title: str       # что показать пользователю: имя группы или ФИО


@dataclass
class Problem:
    """Показать нечего, и это ожидаемо."""
    message: str
    hint: str = ""


def target_for_user(user, db=None) -> Target | Problem:
    """
    Определяет владельца расписания.

    Сначала спрашиваем список избранных расписаний: человек мог
    выбрать не свою группу — поток военной подготовки, соседнюю
    группу, преподавателя, — и его выбор важнее того, что записано
    у него в карточке.

    Дальше — прежний порядок: преподавателю своё расписание,
    остальным расписание их группы. Он остался значением по
    умолчанию для тех, кто ничего не выбирал.
    """
    if db is not None:
        from app.services import watch_service as WS

        watch = WS.primary_watch(db, user.id)
        if watch is not None:
            return Target(watch.kind, str(watch.ruz_id), watch.title)

    if getattr(user, "ruz_teacher_id", None):
        return Target("teacher", str(user.ruz_teacher_id),
                      user.display_name or "Преподаватель")

    group = getattr(user, "group", None)
    if not group:
        return Problem(
            "Расписание не выбрано",
            "Найдите свою группу — бот будет показывать её расписание. "
            "Пароль для этого не нужен.",
        )
    if not group.ruz_id:
        return Problem(
            f"Для группы «{group.name}» не указан код в системе расписания",
            "Это заполняется при загрузке групп с ruz.fa.ru. "
            "Сообщите администратору системы.",
        )
    return Target("group", str(group.ruz_id), group.name)


async def lessons_for(target: Target, first: date, last: date) -> list[dict]:
    """
    Занятия за период. Может поднять RuzUnavailableError — обработчик
    показывает пользователю отдельный экран, а не молчит.
    """
    start, finish = ruz.as_ruz_date(first), ruz.as_ruz_date(last)
    if target.kind == "teacher":
        return await ruz.teacher_lessons(target.ruz_id, start, finish)
    return await ruz.group_lessons(target.ruz_id, start, finish)


async def lessons_for_day(target: Target, day: date) -> list[dict]:
    """
    Занятия на один день.

    Запрашивается неделя целиком: система расписания одинаково
    отвечает на день и на неделю, а недельный ответ переиспользуется
    кэшем при переходе «сегодня → завтра → неделя» без новых запросов.
    """
    monday = day - timedelta(days=day.weekday())
    return await lessons_for(target, monday, monday + timedelta(days=6))


async def lessons_for_week(target: Target, anchor: date) -> tuple[date, list[dict]]:
    """Неделя, содержащая указанную дату. Возвращает понедельник и занятия."""
    monday = anchor - timedelta(days=anchor.weekday())
    return monday, await lessons_for(target, monday, monday + timedelta(days=6))


async def lessons_ahead(target: Target, moment: date, days: int = 8) -> list[dict]:
    """
    Занятия от указанной даты вперёд — для экрана «сейчас и дальше».

    Период с запасом: вечером в пятницу «дальше» находится только
    в понедельник, и без запаса экран оказался бы пустым.
    """
    return await lessons_for(target, moment, moment + timedelta(days=days))


async def search_groups(term: str, limit: int = 8) -> list[dict]:
    return await ruz.search(term, "group", limit=limit)


async def search_teachers(term: str, limit: int = 8) -> list[dict]:
    return await ruz.search(term, "person", limit=limit)
