"""
app/core/backfill.py — перенос данных при обновлении установки.

Схему на личном компьютере достраивает `add_missing_columns`: он
добавляет появившиеся столбцы в существующие таблицы. Но столбец —
это только место, а не смысл. Новому столбцу нужно значение,
согласованное с тем, что уже накоплено, и вот это здесь и делается.

Почему не в миграциях. Миграции в такой установке чаще всего не
выполняются вовсе: схему создаёт `create_all` сразу по актуальным
моделям, alembic получает отметку «всё применено» и переносы данных
внутри миграций не запускаются никогда. Пока перенос жил только там,
обновление старой базы молча оставляло её в неверном состоянии:
переписка группы пряталась, расписания исчезали.

Всё здесь идемпотентно: повторный запуск ничего не портит. Это
обязательное свойство — функция вызывается при каждом обновлении.
"""

from __future__ import annotations

from sqlalchemy import text

from app.core.database import engine
from app.core.logging_config import get_logger

log = get_logger("backfill")


def publish_existing_comments() -> int:
    """
    Комментарии, написанные до появления проверки, остаются видимыми.

    Столбец `status` добавляется со значением по умолчанию «на
    проверке» — правильным для новых комментариев и разрушительным
    для старых: вся уже прочитанная переписка исчезла бы из
    обсуждений, и никто бы не понял почему.

    Признак «написан раньше» — отсутствие отметки о проверке
    у комментария, который не проверял никто. Такие могли появиться
    только до того, как проверка существовала.
    """
    with engine.begin() as conn:
        rows = conn.execute(text(
            "UPDATE homework_comments "
            "   SET status = 'published' "
            " WHERE status = 'pending' "
            "   AND moderated_at IS NULL "
            "   AND moderated_by IS NULL "
            "   AND created_at < :boundary"
        ), {"boundary": _first_run_boundary(conn)}).rowcount or 0

    if rows:
        log.info("Прежние комментарии оставлены опубликованными", count=rows)
    return rows


def _first_run_boundary(conn) -> str:
    """
    Граница «до обновления».

    Ею служит момент, когда в таблице появился первый проверенный
    комментарий: всё, что старше, писалось до появления проверки.
    Если проверенных нет вовсе, границей становится текущий момент —
    то есть опубликованными останутся все накопленные комментарии,
    что и требуется при первом обновлении.
    """
    earliest = conn.execute(text(
        "SELECT MIN(moderated_at) FROM homework_comments "
        " WHERE moderated_at IS NOT NULL"
    )).scalar()
    if earliest:
        return str(earliest)
    return "9999-12-31"


def fill_schedule_watches() -> int:
    """
    Переносит учебную группу из карточки пользователя в список
    расписаний.

    До появления списка «чьё расписание показывать» отвечало поле
    `users.group_id`. Без переноса все, кто был заведён раньше,
    открыли бы приложение с пустым экраном и решили, что оно
    сломалось.

    Выполняется только для тех, у кого целей ещё нет: у того, кто
    уже выбрал расписания сам, ничего не меняется.
    """
    moved = 0
    with engine.begin() as conn:
        moved += conn.execute(text("""
            INSERT INTO schedule_watches
                (user_id, kind, ruz_id, title, subtitle,
                 position, is_primary, notify, created_at)
            SELECT u.id, 'teacher', u.ruz_teacher_id,
                   COALESCE(u.display_name, 'Преподаватель'), u.position,
                   0, 1, u.morning_digest, CURRENT_TIMESTAMP
              FROM users u
             WHERE u.ruz_teacher_id IS NOT NULL
               AND u.ruz_teacher_id <> ''
               AND u.is_anonymized = 0
               AND NOT EXISTS (SELECT 1 FROM schedule_watches w
                                WHERE w.user_id = u.id)
        """)).rowcount or 0

        moved += conn.execute(text("""
            INSERT INTO schedule_watches
                (user_id, kind, ruz_id, title, subtitle,
                 position, is_primary, notify, created_at)
            SELECT u.id, 'group', g.ruz_id, g.name, g.ruz_description,
                   0, 1, u.morning_digest, CURRENT_TIMESTAMP
              FROM users u
              JOIN groups g ON g.id = u.group_id
             WHERE g.ruz_id IS NOT NULL
               AND g.ruz_id <> ''
               AND u.is_anonymized = 0
               AND NOT EXISTS (SELECT 1 FROM schedule_watches w
                                WHERE w.user_id = u.id)
        """)).rowcount or 0

    if moved:
        log.info("Расписания перенесены из карточек пользователей", count=moved)
    return moved


def run() -> dict[str, int]:
    """Все переносы разом. Возвращает отчёт для вывода в консоль."""
    report: dict[str, int] = {}
    for name, action in (
        ("comments", publish_existing_comments),
        ("watches", fill_schedule_watches),
    ):
        try:
            report[name] = action()
        except Exception as exc:
            # Обновление не должно останавливаться из-за переноса:
            # схема уже верна, приложение работает, а недостающее
            # доберётся при следующем запуске
            log.warning("Перенос не выполнен", step=name, error=str(exc)[:200])
            report[name] = 0
    return report


if __name__ == "__main__":
    import app.models  # noqa: F401  — регистрирует модели в метаданных

    outcome = run()
    if outcome.get("comments"):
        print(f"Оставлено опубликованными комментариев: {outcome['comments']}")
    if outcome.get("watches"):
        print(f"Перенесено расписаний: {outcome['watches']}")
