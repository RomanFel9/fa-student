"""
app/api/schedule.py — расписание занятий из системы ruz.fa.ru.

Университетская система не позволяет обращаться к ней напрямую
из браузера, поэтому запросы идут через наш сервер.

Загрузка живёт в app/services/ruz_client.py, приведение к виду для
показа — в app/services/schedule_data.py, список избранных
расписаний — в app/services/watch_service.py. Здесь остаётся только
то, что относится к HTTP: проверка параметров и перевод сбоя в код.

Доступ к расписанию открыт всем, кто вошёл, включая роль «гость».
Расписание университета публично: ruz.fa.ru показывает его без
всякого входа, и требовать за него пароль группы значило бы
запирать незапертое, попутно лишая смысла просмотр чужих групп.
Пароль по-прежнему нужен для заданий и материалов — там сведения
уже наши, а не университетской системы.
"""

from __future__ import annotations

from datetime import date, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import AuthContext, get_current_user
from app.core.logging_config import get_logger
from app.services import ruz_client as ruz
from app.services import schedule_data as sd
from app.services import watch_service as watches

log = get_logger("schedule")
router = APIRouter(prefix="/api/v2/schedule", tags=["Расписание"])


def _unavailable(exc: ruz.RuzUnavailableError) -> HTTPException:
    return HTTPException(
        503,
        f"Система расписания ruz.fa.ru временно недоступна ({exc.reason}). "
        f"Попробуйте обновить страницу через несколько минут.",
    )


def _period(start: date | None, end: date | None) -> tuple[str, str]:
    """Границы запрошенного периода; без дат — текущая учебная неделя."""
    if start and end:
        if end < start:
            raise HTTPException(422, "Конец периода раньше начала")
        if (end - start).days > 90:
            raise HTTPException(422, "Период не может превышать 90 дней")
        return ruz.as_ruz_date(start), ruz.as_ruz_date(end)
    return ruz.week_bounds(date.today())


def _target(value: str) -> tuple[str, str]:
    """
    Разбирает «group:12345» или «teacher:678».

    Цель приходит одной строкой, потому что так её удобно держать
    в адресе и в состоянии интерфейса: пара «вид + код» всегда
    ходит вместе, и разделять её на два параметра значит допустить
    состояние, где один есть, а другого нет.
    """
    raw = (value or "").strip()
    kind, _, ruz_id = raw.partition(":")
    kind = kind.lower()
    if kind not in watches.KINDS or not watches.is_valid_ruz_id(kind, ruz_id):
        raise HTTPException(
            422, "Ожидается цель вида «group:12345» или «teacher:678»")
    return kind, ruz_id


# ══════════════════════════════════════════════════════════════════
#  ПОИСК
# ══════════════════════════════════════════════════════════════════

@router.get("/search", summary="Поиск группы или преподавателя")
async def search_any(
    query: str = Query(..., min_length=3, max_length=80, alias="q"),
    limit: int = Query(20, ge=1, le=40),
    ctx: AuthContext = Depends(get_current_user),
):
    """
    Единый поиск: и группы, и преподаватели одним списком.

    Раньше разделов было два, и интерфейс не мог знать заранее, что
    именно вводит человек: «Иванов» ищется среди преподавателей,
    «БАиА25» — среди групп, а «Ба» встречается и там и там. Выбор
    раздела перекладывался на пользователя переключателем, которого
    он не понимал.

    Порог в три символа — не украшение: по двум буквам университетская
    система отдаёт сотни совпадений, из которых нельзя выбрать.
    """
    term = query.strip()
    results: list[dict] = []
    failures = 0

    for kind, api_kind in (("group", "group"), ("teacher", "person")):
        try:
            found = await ruz.search(term, api_kind, limit=limit)
        except ruz.RuzUnavailableError:
            failures += 1
            continue
        for item in found:
            if not item.get("id") or not item.get("name"):
                continue
            results.append({
                "kind": kind,
                "ruz_id": str(item["id"]),
                "title": item["name"],
                "subtitle": item.get("description") or "",
                "target": f"{kind}:{item['id']}",
            })

    # Оба раздела недоступны — это сбой источника, а не пустой ответ:
    # показать «ничего не найдено» здесь означало бы соврать
    if failures == 2:
        raise HTTPException(
            503, "Система расписания ruz.fa.ru временно недоступна. "
                 "Попробуйте повторить поиск через несколько минут.")

    # Совпадение с начала строки человек ищет чаще: набирая «БАиА25»,
    # он хочет свою группу, а не поток, где это упомянуто в описании
    lowered = term.lower()
    results.sort(key=lambda x: (
        not x["title"].lower().startswith(lowered),
        x["kind"] != "group",
        x["title"],
    ))
    return {"query": term, "items": results[:limit]}


@router.get("/search/groups", summary="Поиск учебной группы", deprecated=True)
async def search_groups(
    query: str = Query(..., min_length=2, max_length=60, alias="q"),
    ctx: AuthContext = Depends(get_current_user),
):
    """Оставлен для прежних версий приложения. Используйте /search."""
    try:
        return await ruz.search(query, "group")
    except ruz.RuzUnavailableError as exc:
        raise _unavailable(exc) from exc


@router.get("/search/teachers", summary="Поиск преподавателя", deprecated=True)
async def search_teachers(
    query: str = Query(..., min_length=3, max_length=80, alias="q"),
    ctx: AuthContext = Depends(get_current_user),
):
    try:
        return await ruz.search(query, "person")
    except ruz.RuzUnavailableError as exc:
        raise _unavailable(exc) from exc


# ══════════════════════════════════════════════════════════════════
#  ИЗБРАННЫЕ РАСПИСАНИЯ
# ══════════════════════════════════════════════════════════════════

class WatchCreate(BaseModel):
    kind: str = Field(..., pattern="^(group|teacher)$")
    ruz_id: str = Field(..., min_length=1, max_length=50)
    title: str = Field(..., min_length=1, max_length=200)
    subtitle: str = Field("", max_length=300)


class WatchOrder(BaseModel):
    order: list[int] = Field(..., max_length=32)


class NotifyFlag(BaseModel):
    notify: bool


@router.get("/watches", summary="Мои расписания")
def my_watches(ctx: AuthContext = Depends(get_current_user),
               db: Session = Depends(get_db)):
    """
    Список целей. Пустым он не остаётся у того, у кого заполнена
    группа: первая цель заводится из карточки пользователя, иначе
    экран расписания встретил бы такого человека пустотой.
    """
    watches.ensure_default(db, ctx.user)
    items = watches.list_watches(db, ctx.user.id)
    return {
        "items": [watches.as_dict(x) for x in items],
        "limit": watches.ScheduleWatch.MAX_PER_USER,
    }


@router.post("/watches", status_code=201, summary="Добавить расписание")
def add_watch(body: WatchCreate, ctx: AuthContext = Depends(get_current_user),
              db: Session = Depends(get_db)):
    try:
        watch = watches.add_watch(
            db, ctx.user, kind=body.kind, ruz_id=body.ruz_id,
            title=body.title, subtitle=body.subtitle,
        )
    except watches.WatchError as exc:
        raise HTTPException(exc.status_code, exc.message) from None
    return watches.as_dict(watch)


@router.delete("/watches/{watch_id}", status_code=204,
               summary="Убрать расписание")
def drop_watch(watch_id: int, ctx: AuthContext = Depends(get_current_user),
               db: Session = Depends(get_db)):
    try:
        watches.remove_watch(db, ctx.user.id, watch_id)
    except watches.WatchError as exc:
        raise HTTPException(exc.status_code, exc.message) from None


@router.post("/watches/{watch_id}/primary", summary="Сделать основным")
def make_primary(watch_id: int, ctx: AuthContext = Depends(get_current_user),
                 db: Session = Depends(get_db)):
    try:
        return watches.as_dict(watches.set_primary(db, ctx.user.id, watch_id))
    except watches.WatchError as exc:
        raise HTTPException(exc.status_code, exc.message) from None


@router.post("/watches/{watch_id}/notify", summary="Уведомления по расписанию")
def switch_notify(watch_id: int, body: NotifyFlag,
                  ctx: AuthContext = Depends(get_current_user),
                  db: Session = Depends(get_db)):
    try:
        return watches.as_dict(
            watches.set_notify(db, ctx.user.id, watch_id, body.notify))
    except watches.WatchError as exc:
        raise HTTPException(exc.status_code, exc.message) from None


@router.post("/watches/order", summary="Порядок расписаний")
def order_watches(body: WatchOrder, ctx: AuthContext = Depends(get_current_user),
                  db: Session = Depends(get_db)):
    items = watches.reorder(db, ctx.user.id, body.order)
    return {"items": [watches.as_dict(x) for x in items]}


# ══════════════════════════════════════════════════════════════════
#  НЕДЕЛЯ
# ══════════════════════════════════════════════════════════════════

@router.get("/week", summary="Неделя расписания")
async def week(
    target: str = Query(..., description="group:12345 или teacher:678"),
    start: date | None = Query(None, description="Любой день нужной недели"),
    ctx: AuthContext = Depends(get_current_user),
):
    """
    Неделя целиком, уже подготовленная к показу: пары свёрнуты из
    подгрупп, проставлены номера по сетке звонков, посчитаны окна,
    чётность и подписи.

    Считать это на стороне приложения означало бы держать вторую
    реализацию тех же правил — а у нас их три потребителя:
    мини-приложение и два бота.
    """
    kind, ruz_id = _target(target)
    monday = sd.monday_of(start or date.today())
    try:
        return await watches.week_for(kind, ruz_id, monday,
                                      target={"kind": kind, "ruz_id": ruz_id,
                                              "target": target})
    except ruz.RuzUnavailableError as exc:
        raise _unavailable(exc) from exc


@router.get("/now", summary="Что идёт сейчас")
async def now(
    target: str = Query(...),
    ctx: AuthContext = Depends(get_current_user),
):
    """
    Текущая и следующая пара. Отдельный лёгкий запрос: экран «сейчас»
    обновляется чаще, чем неделя, и тянуть ради него семь дней
    незачем.
    """
    kind, ruz_id = _target(target)
    today = date.today()
    try:
        lessons = await watches.lessons_for(kind, ruz_id, today, today)
    except ruz.RuzUnavailableError as exc:
        raise _unavailable(exc) from exc
    return sd.now_status(lessons)


@router.get("/exams", summary="Сессия")
async def exam_list(
    target: str = Query(...),
    ctx: AuthContext = Depends(get_current_user),
):
    """Экзамены, зачёты и консультации на ближайшие два с половиной месяца."""
    kind, ruz_id = _target(target)
    try:
        items = await watches.exams_for(kind, ruz_id)
    except ruz.RuzUnavailableError as exc:
        raise _unavailable(exc) from exc
    return {"items": items, "horizon_days": watches.EXAM_HORIZON_DAYS}


@router.get("/overlap", summary="Совмещённый день")
async def overlap(
    targets: str = Query(..., description="Цели через запятую"),
    day: date | None = Query(None),
    ctx: AuthContext = Depends(get_current_user),
):
    """
    Один день у нескольких целей рядом.

    Нужно тем, ради кого вообще заведён список: старосте, который
    ищет общее окно двух групп, и преподавателю, который сверяет
    свои пары с группой. Пересечение считается по времени, а не по
    предмету: занято время, а не дисциплина.
    """
    parsed = [_target(x) for x in targets.split(",") if x.strip()][:4]
    if not parsed:
        raise HTTPException(422, "Не указано ни одной цели")

    when = day or date.today()
    columns = []
    for kind, ruz_id in parsed:
        try:
            lessons = await watches.lessons_for(kind, ruz_id, when, when)
        except ruz.RuzUnavailableError as exc:
            raise _unavailable(exc) from exc
        columns.append({
            "target": f"{kind}:{ruz_id}",
            **sd.day_payload(when, lessons),
        })

    # Свободные часы: время, в которое не занят никто. Считается по
    # номерам пар — так его называют, договариваясь о встрече
    busy: set[int] = set()
    for column in columns:
        for lesson in column["lessons"]:
            if lesson["number"]:
                busy.add(lesson["number"])
    free = [n for n, _ in sd.BELLS if n not in busy and n <= 6]

    return {"date": when.isoformat(), "columns": columns, "free_slots": free}


# ══════════════════════════════════════════════════════════════════
#  ПРЕЖНИЕ АДРЕСА
# ══════════════════════════════════════════════════════════════════

@router.get("/group/{ruz_group_id}", summary="Расписание группы")
async def group_schedule(
    ruz_group_id: str,
    start: date | None = Query(None, description="Начало периода"),
    end: date | None = Query(None, description="Конец периода"),
    ctx: AuthContext = Depends(get_current_user),
):
    """
    Занятия группы за период. Без указания дат возвращается
    текущая учебная неделя.
    """
    first, last = _period(start, end)
    try:
        lessons = await ruz.group_lessons(ruz_group_id, first, last)
    except ruz.RuzUnavailableError as exc:
        raise _unavailable(exc) from exc
    return {"start": first, "end": last, "lessons": lessons}


@router.get("/teacher/{ruz_teacher_id}", summary="Расписание преподавателя")
async def teacher_schedule(
    ruz_teacher_id: str,
    start: date | None = Query(None),
    end: date | None = Query(None),
    ctx: AuthContext = Depends(get_current_user),
):
    first, last = _period(start, end)
    try:
        lessons = await ruz.teacher_lessons(ruz_teacher_id, first, last)
    except ruz.RuzUnavailableError as exc:
        raise _unavailable(exc) from exc
    return {"start": first, "end": last, "lessons": lessons}


@router.get("/my", summary="Моё расписание")
async def my_schedule(
    start: date | None = Query(None),
    end: date | None = Query(None),
    ctx: AuthContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """
    Расписание основной цели.

    Прежде выбор был жёстким: преподавателю — своё, остальным —
    расписание их группы. Теперь выбирает сам пользователь, а это
    правило осталось лишь как значение по умолчанию для того,
    кто ничего не выбирал.
    """
    watch = watches.primary_watch(db, ctx.user.id) or watches.ensure_default(db, ctx.user)
    if watch is None:
        raise HTTPException(
            400,
            "Не выбрано ни одного расписания. Найдите свою группу "
            "или преподавателя в поиске и добавьте кнопкой «+».",
        )

    first = start or date.today()
    last = end or (first + timedelta(days=6))
    try:
        lessons = await watches.lessons_for(watch.kind, watch.ruz_id, first, last)
    except ruz.RuzUnavailableError as exc:
        raise _unavailable(exc) from exc

    return {
        "start": first.isoformat(),
        "end": last.isoformat(),
        "target": {"kind": watch.kind, "ruz_id": watch.ruz_id,
                   "title": watch.title},
        "lessons": [x.as_dict() for x in lessons],
    }
