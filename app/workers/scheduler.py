"""
app/workers/scheduler.py — периодические задачи.

Напоминания о сроках сдачи, обслуживание БД, резервные копии,
недельная загрузка списка групп из расписания университета.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from datetime import date, datetime, timedelta
from pathlib import Path

from sqlalchemy.orm import joinedload

from app.core import clock
from app.core.config import settings
from app.core.database import session_scope
from app.core.logging_config import get_logger
from app.models import (
    Group,
    Homework,
    OutboxMessage,
    ScheduleSnapshot,
    ScheduleWatch,
    User,
    utcnow,
)

log = get_logger("scheduler")

REMINDER_HOUR = 18        # час отправки напоминаний
MAINTENANCE_HOUR = 3      # час ночного обслуживания

# Как часто сверять расписание с университетской системой.
# Раз в час: переносы объявляют днём, и узнать о них к вечеру
# бесполезно, а чаще — значит стучаться в чужой сервис без нужды
SCHEDULE_CHECK_MINUTES = 60
# Ночью проверять нечего: расписание правят в рабочее время,
# а уведомление в три часа ночи будит без всякой пользы
SCHEDULE_CHECK_HOURS = range(7, 22)


def _local_now() -> datetime:
    """
    Текущее время в часовом поясе университета.

    Реализация переехала в app/core/clock.py: тем же временем живут
    боты и расписание, а два независимых определения «сегодня»
    рано или поздно разошлись бы. Имя оставлено — на него смотрят тесты.
    """
    return clock.local_now()


async def send_deadline_reminders() -> int:
    """
    Уведомляет о заданиях, срок которых наступает завтра.
    Сообщения кладутся в очередь — их отправит обработчик outbox.
    """
    tomorrow = date.today() + timedelta(days=1)
    queued = 0

    with session_scope() as db:
        homeworks = (
            db.query(Homework)
            .options(joinedload(Homework.subject), joinedload(Homework.group))
            .join(Group, Homework.group_id == Group.id)
            .filter(Homework.due_date == tomorrow,
                    Homework.is_deleted == False,          # noqa: E712
                    Homework.reminder_sent == False,       # noqa: E712
                    Group.subscription_active == True)     # noqa: E712
            .all()
        )
        if not homeworks:
            return 0

        by_group: dict[int, list[Homework]] = {}
        for hw in homeworks:
            by_group.setdefault(hw.group_id, []).append(hw)

        users = (
            db.query(User)
            .filter(User.group_id.in_(by_group.keys()),
                    User.is_active == True,        # noqa: E712
                    User.is_anonymized == False)   # noqa: E712
            .all()
        )

        for user in users:
            items = by_group.get(user.group_id, [])
            if not items:
                continue
            lines = ["⏰ <b>Напоминание: задания на завтра</b>", ""]
            for i, hw in enumerate(items, 1):
                subject = hw.subject.name if hw.subject else "Без предмета"
                lines.append(f"{i}. <b>{hw.title}</b>\n   {subject}")
            text = "\n".join(lines)

            for channel, recipient in (("telegram", user.telegram_id), ("max", user.max_id)):
                if not recipient:
                    continue
                db.add(OutboxMessage(
                    channel=channel, recipient_id=recipient, group_id=user.group_id,
                    payload=json.dumps({"text": text}, ensure_ascii=False),
                ))
                queued += 1

        for hw in homeworks:
            hw.reminder_sent = True

    if queued:
        log.info("Напоминания поставлены в очередь", count=queued, homeworks=len(homeworks))
    return queued


def _ensure_watches(db) -> int:
    """
    Заводит первую цель тем, у кого её ещё нет.

    Список расписаний появился позже самих пользователей: у части
    из них заполнена только учебная группа в карточке. Миграция
    перенесла тех, кто был на момент обновления, но люди приходят
    и после — через бота, по паролю старосты, из выгрузки
    преподавателей. Без этого шага они молча выпали бы из рассылки:
    цели нет, значит и рассылать нечего.
    """
    from app.services import watch_service as WS

    orphans = (
        db.query(User)
        .outerjoin(ScheduleWatch, ScheduleWatch.user_id == User.id)
        .filter(ScheduleWatch.id.is_(None),
                User.is_active == True,           # noqa: E712
                User.is_anonymized == False,      # noqa: E712
                User.morning_digest == True)      # noqa: E712
        .all()
    )
    created = 0
    for user in orphans:
        if WS.ensure_default(db, user) is not None:
            created += 1
    if created:
        log.info("Расписания заведены из карточек пользователей", count=created)
    return created


async def send_morning_digest() -> int:
    """
    Рассылает расписание на сегодня тем, кто не отписался.

    Рассылка идёт по целям (ScheduleWatch), а не по учебным группам:
    у человека их несколько, и утром ему нужны все — своя группа
    и поток военной подготовки в один день расходятся по разным
    корпусам. Прежняя версия знала только `users.group_id` и о
    второй половине дня умалчивала.

    Занятия запрашиваются один раз на цель, а не на человека:
    за группой следят десятки студентов, и отдельный запрос на
    каждого положил бы и наш кэш, и чужой сервис.

    В выходные без занятий сообщение не отправляется: «сегодня пар
    нет» каждое воскресенье — это не забота, а навязчивость.
    """
    from app.bots import schedule_view as SV
    from app.services import ruz_client as ruz
    from app.services import watch_service as WS

    today = clock.local_today()
    queued = 0

    with session_scope() as db:
        _ensure_watches(db)
        rows = (
            db.query(ScheduleWatch, User)
            .join(User, User.id == ScheduleWatch.user_id)
            .filter(ScheduleWatch.notify == True,     # noqa: E712
                    User.is_active == True,           # noqa: E712
                    User.is_anonymized == False,      # noqa: E712
                    User.morning_digest == True)      # noqa: E712
            .all()
        )
        if not rows:
            return 0

        # Слушатели группируются по цели: расписание одно на всех,
        # кто за ней следит
        # Группы с приостановленным доступом: деканат отключил их
        # от системы, и рассылать им расписание — как будто ничего
        # не произошло — нельзя
        suspended = {
            str(ruz_id) for (ruz_id,) in
            db.query(Group.ruz_id)
            .filter(Group.subscription_active == False,   # noqa: E712
                    Group.ruz_id.isnot(None))
            .all()
        }

        listeners: dict[tuple[str, str], list[tuple[ScheduleWatch, User]]] = {}
        for watch, user in rows:
            if watch.kind == "group" and str(watch.ruz_id) in suspended:
                continue
            if user.telegram_id or user.max_id:
                listeners.setdefault((watch.kind, watch.ruz_id), []).append((watch, user))

        for (kind, ruz_id), people in listeners.items():
            try:
                lessons = await WS.lessons_for(kind, ruz_id, today, today)
            except ruz.RuzUnavailableError as exc:
                log.warning("Расписание для рассылки недоступно",
                            kind=kind, ruz_id=ruz_id, error=exc.reason)
                continue

            if not lessons:
                continue      # выходной или занятий нет — молчим

            title = people[0][0].title
            for channel, attr in (("telegram", "telegram_id"), ("max", "max_id")):
                html = channel == "telegram"
                text = SV.day_from_lessons(lessons, today, subtitle=title, html=html)
                text += "\n\nОтключить рассылку — /digest_off"
                for _watch, user in people:
                    recipient = getattr(user, attr)
                    if not recipient:
                        continue
                    db.add(OutboxMessage(
                        channel=channel, recipient_id=recipient,
                        group_id=user.group_id,
                        payload=json.dumps({"text": text}, ensure_ascii=False),
                    ))
                    queued += 1

    if queued:
        log.info("Утренняя рассылка поставлена в очередь", count=queued)
    return queued


async def check_schedule_changes() -> int:
    """
    Замечает изменения в расписании и сообщает о них.

    Университетская система не объявляет о переносах: она просто
    начинает отдавать другой ответ. Студент узнаёт о замене, придя
    к запертой аудитории, — и это то немногое, что программа
    действительно может исправить.

    Сравнивается отпечаток недели: он меняется тогда и только тогда,
    когда меняется видимое человеку. Перестановка подгрупп внутри
    ответа отпечаток не трогает, иначе группу будило бы каждое
    обновление кэша.

    Проверяются текущая и следующая недели. Дальше загадывать
    бессмысленно: расписание на месяц вперёд правят постоянно,
    и уведомление о паре, до которой три недели, — шум.
    """
    from app.services import ruz_client as ruz
    from app.services import schedule_data as sd
    from app.services import watch_service as WS

    today = clock.local_today()
    weeks = [sd.monday_of(today), sd.monday_of(today) + timedelta(days=7)]
    queued = 0

    with session_scope() as db:
        rows = (
            db.query(ScheduleWatch, User)
            .join(User, User.id == ScheduleWatch.user_id)
            .filter(ScheduleWatch.notify == True,     # noqa: E712
                    User.is_active == True,           # noqa: E712
                    User.is_anonymized == False)      # noqa: E712
            .all()
        )
        listeners: dict[tuple[str, str], list[tuple[ScheduleWatch, User]]] = {}
        for watch, user in rows:
            if user.telegram_id or user.max_id:
                listeners.setdefault((watch.kind, watch.ruz_id), []).append((watch, user))

        for (kind, ruz_id), people in listeners.items():
            for monday in weeks:
                try:
                    lessons = await WS.lessons_for(kind, ruz_id, monday,
                                                   monday + timedelta(days=6))
                except ruz.RuzUnavailableError:
                    continue

                mark = sd.fingerprint(lessons)
                snapshot = (
                    db.query(ScheduleSnapshot)
                    .filter(ScheduleSnapshot.kind == kind,
                            ScheduleSnapshot.ruz_id == ruz_id,
                            ScheduleSnapshot.week_start == monday)
                    .first()
                )
                payload = json.dumps([x.as_dict() for x in lessons],
                                     ensure_ascii=False)

                if snapshot is None:
                    # Первая встреча с этой неделей: сравнивать не с чем,
                    # и объявлять «добавлены все пары» было бы нелепо
                    db.add(ScheduleSnapshot(
                        kind=kind, ruz_id=ruz_id, week_start=monday,
                        fingerprint=mark, payload=payload, checked_at=utcnow(),
                    ))
                    continue

                if snapshot.fingerprint == mark:
                    snapshot.checked_at = utcnow()
                    continue

                try:
                    was = json.loads(snapshot.payload)
                except ValueError:
                    was = []
                changes = sd.diff(was, lessons)

                snapshot.fingerprint = mark
                snapshot.payload = payload
                snapshot.checked_at = utcnow()

                if not changes:
                    continue
                # Больше пяти строк за раз — это не перенос пары,
                # а перевыкладка расписания целиком: пересказывать
                # её списком бесполезно
                title = people[0][0].title
                if len(changes) > 5:
                    body = (f"🗓 {title}: расписание на неделю "
                            f"{sd.week_range_title(monday)} заметно изменилось. "
                            f"Откройте приложение, чтобы посмотреть.")
                else:
                    body = (f"🗓 {title}: изменения в расписании\n\n"
                            + "\n".join("• " + line for line in changes))

                for _watch, user in people:
                    for channel, attr in (("telegram", "telegram_id"),
                                          ("max", "max_id")):
                        recipient = getattr(user, attr)
                        if not recipient:
                            continue
                        db.add(OutboxMessage(
                            channel=channel, recipient_id=recipient,
                            group_id=user.group_id,
                            payload=json.dumps({"text": body}, ensure_ascii=False),
                        ))
                        queued += 1

    if queued:
        log.info("Уведомления об изменениях расписания поставлены в очередь",
                 count=queued)
    return queued


def _digest_due(now: datetime, last: date | None) -> bool:
    """Пора ли рассылать расписание на сегодня."""
    return (
        settings.MORNING_DIGEST_ENABLED
        and now.hour == settings.MORNING_DIGEST_HOUR
        and last != now.date()
    )


def _ruz_sync_due(now: datetime, last: date | None) -> bool:
    """
    Пора ли забирать группы из расписания.

    Вынесено отдельной функцией, потому что расписание раз в неделю
    иначе проверялось бы только живым ожиданием нужного дня и часа.
    """
    return (
        settings.RUZ_SYNC_ENABLED
        and now.weekday() == settings.RUZ_SYNC_WEEKDAY
        and now.hour == settings.RUZ_SYNC_HOUR
        and last != now.date()
    )


def _export_dir_writable() -> Path | None:
    """
    Проверяет каталог выгрузки ДО обращения к расписанию.

    Порядок именно такой не случайно: пароли новых групп существуют
    в открытом виде ровно один раз — в объекте результата. Если после
    синхронизации окажется, что записать файл некуда, узнать их будет
    уже негде, а в базе появятся группы, в которые невозможно войти.
    Поэтому право на запись подтверждается заранее, и при неудаче
    синхронизация не начинается вовсе.
    """
    directory = Path(settings.RUZ_SYNC_EXPORT_DIR)
    probe = directory / ".write_probe"
    try:
        directory.mkdir(parents=True, exist_ok=True)
        probe.write_bytes(b"")
        probe.unlink()
        return directory
    except OSError as exc:
        log.error("Каталог выгрузки паролей недоступен для записи",
                  directory=str(directory), error=str(exc)[:150])
        return None


async def sync_groups_from_ruz() -> dict:
    """
    Забирает список групп из ruz.fa.ru и сохраняет выданные пароли.

    Существующим группам пароли не перевыпускаются: иначе недельная
    задача каждую неделю выбивала бы студентов из аккаунтов. Пароли
    появляются только у групп, которых в базе ещё не было.

    Повторный запуск безопасен: уже известные группы лишь обновляются,
    новых паролей при этом не возникает.

    Возвращает сводку с флагом «ran». Флаг назван не «skipped»:
    в SyncResult.summary() уже есть поле с таким именем — число
    пропущенных групп, — и при объединении словарей оно затирало флаг.
    """
    from app.services.sync_service import (
        build_workbook,
        mark_passwords_exported,
        sync_from_ruz,
    )

    directory = _export_dir_writable()
    if directory is None:
        return {"ran": False, "reason": "export_dir_unwritable"}

    path = directory / f"пароли_{_local_now():%Y%m%d_%H%M}.xlsx"

    def _write(rows) -> None:
        path.write_bytes(build_workbook(rows))
        # Файл с открытыми паролями — доступ только владельцу.
        # На Windows права работают иначе, поэтому неудача не критична.
        with contextlib.suppress(OSError, NotImplementedError):
            path.chmod(0o600)

    with session_scope() as db:
        def save_now(partial) -> None:
            """
            Кладёт пароли групп на диск до фазы преподавателей.

            Она длится минуты и делает сотни запросов к расписанию.
            Обрыв на ней означал бы, что группы заведены, а открытых
            паролей не осталось нигде: в базе только хеши.
            """
            _write(partial)
            mark_passwords_exported(db, partial)
            log.info("Пароли групп сохранены до фазы преподавателей",
                     path=str(path), groups=len(partial.group_rows))

        result = await sync_from_ruz(
            db,
            with_teachers=settings.RUZ_SYNC_WITH_TEACHERS,
            reissue_passwords=False,
            on_groups_ready=save_now,
        )

    if result.errors and not result.total:
        log.warning("Расписание не вернуло групп, синхронизация пропущена",
                    errors=result.errors[:3])
        return {"ran": False, "reason": "ruz_unavailable"}

    export: str | None = None
    if result.group_rows or result.teacher_rows:
        try:
            _write(result)
            export = str(path)
        except OSError as exc:
            # Каталог проверялся заранее, так что это редкий случай:
            # кончилось место, файл занят, диск отключили. Пароли уже
            # не восстановить, поэтому в журнал уходит список групп —
            # по нему администратор перевыпустит пароли вручную
            # командой set-group-password. Сами пароли не логируются.
            log.critical(
                "Не удалось сохранить выгрузку паролей — перевыпустите их вручную",
                error=str(exc)[:150],
                groups=[row["group"] for row in result.group_rows][:50],
                teachers=[row["login"] for row in result.teacher_rows][:50],
            )

    log.info("Группы загружены из расписания",
             created=result.groups_created,
             updated=result.groups_updated,
             teachers=result.teachers_created,
             skipped=result.skipped,
             export=export)
    return {"ran": True, "export": export, **result.summary()}


async def nightly_maintenance() -> None:
    """Очистка сессий, устаревшего аудита и просроченных приглашений."""
    from app.models import AuditLog, GroupInvite
    from app.services.auth_service import cleanup_expired_sessions

    with session_scope() as db:
        cleanup_expired_sessions(db)

        removed = (
            db.query(AuditLog)
            .filter(AuditLog.created_at < utcnow() - timedelta(days=365))
            .delete(synchronize_session=False)
        )
        deactivated = (
            db.query(GroupInvite)
            .filter(GroupInvite.expires_at < utcnow(),
                    GroupInvite.is_active == True)  # noqa: E712
            .update({"is_active": False}, synchronize_session=False)
        )
    log.info("Ночное обслуживание выполнено",
             audit_removed=removed, invites_deactivated=deactivated)


async def run_forever() -> None:
    log.info("Планировщик задач запущен",
             ruz_sync=settings.RUZ_SYNC_ENABLED,
             morning_digest=settings.MORNING_DIGEST_ENABLED)
    last_reminder: date | None = None
    last_maintenance: date | None = None
    last_ruz_sync: date | None = None
    last_digest: date | None = None
    last_schedule_check: datetime | None = None

    while True:
        try:
            now = _local_now()
            today = now.date()

            if now.hour == REMINDER_HOUR and last_reminder != today:
                await send_deadline_reminders()
                last_reminder = today

            if now.hour == MAINTENANCE_HOUR and last_maintenance != today:
                await nightly_maintenance()
                last_maintenance = today

            if _digest_due(now, last_digest):
                last_digest = today
                await send_morning_digest()

            if (now.hour in SCHEDULE_CHECK_HOURS
                    and (last_schedule_check is None
                         or (now - last_schedule_check).total_seconds()
                            >= SCHEDULE_CHECK_MINUTES * 60)):
                last_schedule_check = now
                await check_schedule_changes()

            if _ruz_sync_due(now, last_ruz_sync):
                # Отметка ставится до запуска: синхронизация идёт долго
                # и может упасть, но повторять её в тот же час незачем.
                last_ruz_sync = today
                await sync_groups_from_ruz()

        except Exception as exc:
            log.exception("Сбой планировщика", error=str(exc))

        await asyncio.sleep(60)
