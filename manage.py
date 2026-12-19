#!/usr/bin/env python3
"""
manage.py — служебные команды администратора.

    python manage.py init                        первичная настройка
    python manage.py create-admin --login ivanov
    python manage.py set-group-password БАиА25-1
    python manage.py reset-password --login ivanov
    python manage.py list-users
    python manage.py revoke-sessions --login ivanov
    python manage.py seed-structure               структура Финуниверситета
    python manage.py backup                       резервная копия
    python manage.py cleanup                      обслуживание БД
    python manage.py check                        диагностика
    python manage.py migrate-legacy               перенос из passwords.txt
"""

from __future__ import annotations

import argparse
import gzip
import shutil
import subprocess
import sys
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

# Совместимый вывод подключаем первым: консоль Windows работает
# в cp1251 и не принимает символы вроде «✓»
from app.core import console as C  # noqa: E402
from app.core.compat import UTC  # noqa: E402
from app.core.config import settings  # noqa: E402
from app.core.logging_config import configure_logging  # noqa: E402

configure_logging()

import app.models as M  # noqa: E402
from app.core.database import (  # noqa: E402
    Base,
    SessionLocal,
    add_missing_columns,
    check_connection,
    engine,
    ensure_schema,
    explain_db_error,
    writable_now,
)
from app.core.security import Role, generate_password, hash_password  # noqa: E402

GREEN, RED, YELLOW, BOLD, RESET = C.GREEN, C.RED, C.YELLOW, C.BOLD, C.RESET

# Вывод идёт через модуль console: он подбирает символы под кодировку
# консоли и не позволяет программе упасть из-за неподдерживаемого знака
ok = C.ok
warn = C.warn
err = C.fail
header = C.header
say = C.safe_print


def export_path(explicit: str | None, filename: str) -> Path:
    """
    Путь для таблицы с паролями.

    Без явного --out таблица должна лечь туда же, куда пишет всё
    остальное в проекте (RUZ_SYNC_EXPORT_DIR) — а не в ту папку,
    откуда команду запустили. Раньше несколько команд собирали голое
    имя файла без каталога: результат оказывался то в корне проекта,
    то там, откуда стартовал run.py, — человек искал таблицу
    в data/ruz_sync и не находил её, хотя пароль был выпущен и хеш
    исправно лежал в базе. Найти такую пропажу самостоятельно
    практически невозможно: команда честно отчитывалась об успехе.
    """
    if explicit:
        return Path(explicit)
    directory = Path(settings.RUZ_SYNC_EXPORT_DIR or "./data/ruz_sync")
    directory.mkdir(parents=True, exist_ok=True)
    return directory / filename


# ══════════════════════════════════════════════════════════════════

def cmd_init(args) -> int:
    """Первичная настройка: схема, структура университета, администратор."""
    header("Первичная настройка")

    connected, detail = check_connection()
    if not connected:
        err(f"База данных недоступна: {detail}")
        return 1
    ok(f"База данных доступна ({'SQLite' if settings.is_sqlite else 'PostgreSQL'})")

    Base.metadata.create_all(bind=engine)
    added = add_missing_columns()
    ok(f"Схема создана: {len(Base.metadata.tables)} таблиц")
    if added:
        ok(f"Добавлено столбцов при обновлении: {len(added)}")

    cmd_seed_structure(args)

    db = SessionLocal()
    try:
        existing = db.query(M.User).filter(M.User.role >= int(Role.SUPERADMIN)).first()
        if existing:
            warn(f"Администратор уже существует: {existing.login}")
        else:
            login = settings.BOOTSTRAP_ADMIN_LOGIN or "admin"
            password = settings.BOOTSTRAP_ADMIN_PASSWORD or generate_password(16)
            db.add(M.User(
                login=login,
                password_hash=hash_password(password),
                display_name="Администратор системы",
                role=int(Role.SUPERADMIN),
            ))
            db.commit()
            ok("Учётная запись администратора создана")
            say(f"\n  {BOLD}Логин:  {login}{RESET}")
            say(f"  {BOLD}Пароль: {password}{RESET}")
            say(f"\n  {YELLOW}Сохраните пароль — он больше не будет показан.{RESET}")
            if not settings.BOOTSTRAP_ADMIN_PASSWORD:
                say(f"  {YELLOW}Пароль сгенерирован автоматически.{RESET}")
    finally:
        db.close()

    say()
    ok("Настройка завершена")
    return 0


def cmd_seed_structure(args) -> int:
    """Загружает официальную структуру Финансового университета."""
    from app import fa_structure as FA

    db = SessionLocal()
    created = {"branches": 0, "faculties": 0, "departments": 0}
    try:
        items = (
            [{**b, "kind": "branch"} for b in FA.BRANCHES]
            + [{**c, "kind": "college"} for c in FA.COLLEGES]
            + [{"code": "moscow", "name": "Головной вуз (Москва)",
                "city": "Москва", "url": FA.UNIVERSITY["website"], "kind": "main"}]
        )
        for b in items:
            row = db.query(M.Branch).filter(M.Branch.code == b["code"]).first()
            if row:
                row.name, row.city, row.url, row.kind = b["name"], b.get("city"), b.get("url"), b["kind"]
            else:
                db.add(M.Branch(code=b["code"], name=b["name"], city=b.get("city"),
                                url=b.get("url"), kind=b["kind"]))
                created["branches"] += 1
        db.flush()
        moscow = db.query(M.Branch).filter(M.Branch.code == "moscow").first()

        for f in FA.FACULTIES:
            fac = db.query(M.Faculty).filter(M.Faculty.code == f["code"]).first()
            if not fac:
                fac = M.Faculty(code=f["code"], name=f["name"], short_name=f["short"])
                db.add(fac)
                created["faculties"] += 1
            fac.name, fac.short_name = f["name"], f["short"]
            fac.url, fac.email = f.get("url"), f.get("email")
            fac.address, fac.phone = f.get("address"), f.get("phone")
            fac.branch_id = moscow.id if moscow else None
            db.flush()

            for d in f["departments"]:
                dep = db.query(M.Department).filter(
                    M.Department.name == d["name"], M.Department.faculty_id == fac.id
                ).first()
                if not dep:
                    dep = M.Department(name=d["name"], faculty_id=fac.id)
                    db.add(dep)
                    created["departments"] += 1
                dep.short_name = d.get("short")
                dep.email = d.get("email")
                dep.is_base = bool(d.get("base"))
        db.commit()
        ok(f"Структура: +{created['faculties']} факультетов, "
           f"+{created['departments']} кафедр, +{created['branches']} подразделений")
        return 0
    except Exception as exc:
        db.rollback()
        err(f"Ошибка загрузки структуры: {exc}")
        return 1
    finally:
        db.close()


def cmd_create_admin(args) -> int:
    role = Role.from_string(args.role)
    db = SessionLocal()
    try:
        if db.query(M.User).filter(M.User.login == args.login.lower()).first():
            err(f"Пользователь «{args.login}» уже существует")
            return 1
        password = args.password or generate_password(16)
        db.add(M.User(
            login=args.login.lower(),
            password_hash=hash_password(password),
            display_name=args.name or args.login,
            role=int(role),
            faculty_id=args.faculty_id,
            department_id=args.department_id,
        ))
        db.commit()
        ok(f"Создан пользователь «{args.login}» с ролью «{role.title}»")
        say(f"\n  Логин:  {BOLD}{args.login}{RESET}")
        say(f"  Пароль: {BOLD}{password}{RESET}\n")
        return 0
    finally:
        db.close()


def cmd_set_group_password(args) -> int:
    db = SessionLocal()
    try:
        g = db.query(M.Group).filter(M.Group.name == args.group).first()
        if not g:
            if not args.create:
                err(f"Группа «{args.group}» не найдена. Добавьте --create для создания.")
                return 1
            g = M.Group(name=args.group, subscription_active=True)
            db.add(g)
            db.flush()
            ok(f"Группа «{args.group}» создана")

        password = args.password or generate_password(12)
        # Пароль старосты: общий пароль группы отменён, и запись
        # в его поле давала пароль, которым нельзя было войти
        g.editor_password_hash = hash_password(password)
        g.password_hash = None
        g.password_set_at = M.utcnow()
        db.commit()

        # Копия в таблицу — тем же действием, что и выпуск: иначе
        # пароль существует только в этом окне консоли
        from app.services import password_book as book

        saved = book.record(db, reason=f"группа {g.name}",
                            groups=[book.group_row(g, editor_password=password)])

        ok(f"Пароль старосты для группы «{args.group}» установлен")
        say(f"\n  Группа: {BOLD}{g.name}{RESET}")
        say(f"  Пароль: {BOLD}{password}{RESET}")
        if saved:
            say(f"  Таблица: {saved}")
        say()
        return 0
    finally:
        db.close()


def cmd_reset_password(args) -> int:
    db = SessionLocal()
    try:
        u = db.query(M.User).filter(M.User.login == args.login.lower()).first()
        if not u:
            err(f"Пользователь «{args.login}» не найден")
            return 1
        password = args.password or generate_password(16)
        u.password_hash = hash_password(password)
        u.failed_login_count = 0
        u.locked_until = None
        db.commit()
        revoked = db.query(M.UserSession).filter(
            M.UserSession.user_id == u.id, M.UserSession.revoked_at.is_(None)
        ).update({"revoked_at": M.utcnow(), "revoked_reason": "password_reset"},
                 synchronize_session=False)
        db.commit()
        from app.services import password_book as book

        saved = book.record(db, reason=f"вход {u.login}",
                            teachers=[book.teacher_row(u, password)])

        ok(f"Пароль сброшен, сессий завершено: {revoked}")
        say(f"\n  Новый пароль: {BOLD}{password}{RESET}")
        if saved:
            say(f"  Таблица: {saved}")
        say()
        return 0
    finally:
        db.close()


def cmd_list_users(args) -> int:
    db = SessionLocal()
    try:
        q = db.query(M.User)
        if args.role:
            q = q.filter(M.User.role == int(Role.from_string(args.role)))
        users = q.order_by(M.User.role.desc(), M.User.login).limit(args.limit).all()
        header(f"Пользователи ({len(users)})")
        say(f"  {'ID':>5}  {'Логин':<24} {'Роль':<26} {'Активен':<8} Группа")
        say(f"  {'─'*5}  {'─'*24} {'─'*26} {'─'*8} {'─'*14}")
        for u in users:
            role = Role(u.role)
            say(f"  {u.id:>5}  {(u.login or '—')[:24]:<24} {role.title:<26} "
                  f"{'да' if u.is_active else 'нет':<8} {(u.group.name if u.group else '—')}")
        say()
        return 0
    finally:
        db.close()


def cmd_revoke_sessions(args) -> int:
    db = SessionLocal()
    try:
        u = db.query(M.User).filter(M.User.login == args.login.lower()).first()
        if not u:
            err(f"Пользователь «{args.login}» не найден")
            return 1
        count = db.query(M.UserSession).filter(
            M.UserSession.user_id == u.id, M.UserSession.revoked_at.is_(None)
        ).update({"revoked_at": M.utcnow(), "revoked_reason": "admin_revoke"},
                 synchronize_session=False)
        db.commit()
        ok(f"Завершено сессий: {count}")
        return 0
    finally:
        db.close()


def cmd_backup(args) -> int:
    header("Резервное копирование")
    settings.backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = M.utcnow().strftime("%Y%m%d_%H%M%S")

    if settings.is_sqlite:
        src = Path(settings.DATABASE_URL.replace("sqlite:///", ""))
        if not src.exists():
            err(f"Файл БД не найден: {src}")
            return 1
        dest = settings.backup_dir / f"fa_student_{stamp}.db.gz"
        # Штатный механизм SQLite: копия консистентна даже при активной записи
        import sqlite3
        tmp = settings.backup_dir / f".tmp_{stamp}.db"
        with sqlite3.connect(src) as source, sqlite3.connect(tmp) as target:
            source.backup(target)
        with open(tmp, "rb") as f_in, gzip.open(dest, "wb", compresslevel=9) as f_out:
            shutil.copyfileobj(f_in, f_out)
        tmp.unlink()
        ok(f"Копия создана: {dest.name} ({dest.stat().st_size // 1024} КБ)")
    else:
        dest = settings.backup_dir / f"fa_student_{stamp}.sql.gz"
        try:
            proc = subprocess.run(
                ["pg_dump", "--clean", "--if-exists", "--no-owner", settings.DATABASE_URL],
                capture_output=True, check=True,
            )
            with gzip.open(dest, "wb", compresslevel=9) as f:
                f.write(proc.stdout)
            ok(f"Копия создана: {dest.name} ({dest.stat().st_size // 1024} КБ)")
        except FileNotFoundError:
            err("pg_dump не установлен. Требуется пакет postgresql-client.")
            return 1
        except subprocess.CalledProcessError as exc:
            err(f"pg_dump завершился с ошибкой: {exc.stderr.decode()[:200]}")
            return 1

    # Удаляем копии старше срока хранения
    cutoff = M.utcnow() - timedelta(days=args.retention)
    removed = 0
    for f in settings.backup_dir.glob("fa_student_*"):
        from datetime import datetime
        if datetime.fromtimestamp(f.stat().st_mtime, tz=UTC) < cutoff:
            f.unlink()
            removed += 1
    if removed:
        ok(f"Удалено устаревших копий: {removed}")
    return 0


def cmd_cleanup(args) -> int:
    header("Обслуживание базы данных")
    db = SessionLocal()
    try:
        from app.services.auth_service import cleanup_expired_sessions
        n = cleanup_expired_sessions(db)
        ok(f"Удалено истёкших сессий: {n}")

        cutoff = M.utcnow() - timedelta(days=args.audit_days)
        n = db.query(M.AuditLog).filter(M.AuditLog.created_at < cutoff).delete(
            synchronize_session=False)
        db.commit()
        ok(f"Удалено записей аудита старше {args.audit_days} дн.: {n}")

        n = db.query(M.GroupInvite).filter(
            M.GroupInvite.expires_at < M.utcnow(), M.GroupInvite.is_active == True  # noqa: E712
        ).update({"is_active": False}, synchronize_session=False)
        db.commit()
        ok(f"Деактивировано просроченных приглашений: {n}")

        # Файлы, на которые не ссылается ни одна запись
        known = {a.file_path for a in db.query(M.Attachment.file_path).all()}
        orphans = 0
        for folder in (settings.homework_dir, settings.material_dir):
            for f in folder.glob("*"):
                if f.is_file() and str(f) not in known:
                    age_days = (M.utcnow().timestamp() - f.stat().st_mtime) / 86400
                    if age_days > 1:
                        f.unlink()
                        orphans += 1
        ok(f"Удалено файлов без владельца: {orphans}")

        if settings.is_sqlite:
            from sqlalchemy import text
            with engine.connect() as conn:
                conn.execute(text("VACUUM"))
                conn.execute(text("ANALYZE"))
            ok("Выполнены VACUUM и ANALYZE")
        return 0
    finally:
        db.close()


def cmd_check(args) -> int:
    header("Диагностика")
    problems = 0

    connected, detail = check_connection()
    (ok if connected else err)(f"База данных: {detail}")
    problems += 0 if connected else 1

    from app.core import cache
    c_ok, c_detail = cache.check_connection()
    (ok if c_ok else warn)(f"Кэш: {c_detail}")

    if settings.is_production:
        header("Проверки production")
        checks = [
            ("SECRET_KEY не короче 32 символов", len(settings.SECRET_KEY) >= 32),
            ("DEBUG выключен", not settings.DEBUG),
            ("Используется PostgreSQL", not settings.is_sqlite),
            ("CORS_ORIGINS ограничен", settings.CORS_ORIGINS != ["*"]),
            ("TRUSTED_HOSTS ограничен", settings.TRUSTED_HOSTS != ["*"]),
            ("Redis подключён", cache.is_redis()),
            ("HTTPS в PUBLIC_BASE_URL", settings.PUBLIC_BASE_URL.startswith("https")),
        ]
        for label, passed in checks:
            (ok if passed else err)(label)
            problems += 0 if passed else 1
    else:
        warn(f"Окружение: {settings.ENVIRONMENT} (проверки production пропущены)")

    db = SessionLocal()
    try:
        header("Данные")
        for label, model in [
            ("Пользователей", M.User), ("Групп", M.Group), ("Факультетов", M.Faculty),
            ("Кафедр", M.Department), ("Заданий", M.Homework), ("Материалов", M.StudyMaterial),
        ]:
            say(f"  {label:16} {db.query(model).count()}")

        # Считать по одному password_hash нельзя: при выдаче пары
        # паролей это поле намеренно обнуляется, и проверка сообщала
        # «групп без пароля: 722» про группы, у которых пароли есть.
        # Ложная тревога ровно о том, чего администратор и боится
        weak = db.query(M.Group).filter(
            M.Group.is_active == True,  # noqa: E712
            M.Group.password_hash.is_(None),
            M.Group.student_password_hash.is_(None),
            M.Group.editor_password_hash.is_(None),
        ).count()
        if weak:
            warn(f"Групп без пароля: {weak}")

        # Пароль выпущен, но никуда не выгружен — войти в такую
        # группу нельзя, и молчать об этом нельзя тоже
        from app.services.sync_service import groups_with_lost_passwords

        lost = len(groups_with_lost_passwords(db))
        if lost:
            warn(f"Групп с недоступным паролем: {lost}")
            say("    Пароль выпущен, но в таблицу не попал.")
            say("    Восстановить: python manage.py reissue-lost")

        admins = db.query(M.User).filter(M.User.role >= int(Role.SUPERADMIN)).count()
        if admins == 0:
            err("Не создано ни одного администратора — выполните: python manage.py init")
            problems += 1
        else:
            ok(f"Администраторов: {admins}")
    finally:
        db.close()

    say()
    if problems:
        err(f"Обнаружено проблем: {problems}")
        return 1
    ok("Проблем не обнаружено")
    return 0


def cmd_migrate_legacy(args) -> int:
    """Переносит пароли групп из passwords.txt в базу данных."""
    header("Перенос паролей из passwords.txt")
    src = Path(args.file)
    if not src.exists():
        err(f"Файл не найден: {src}")
        return 1

    db = SessionLocal()
    moved = created = skipped = 0
    try:
        for line in src.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or ":" not in line or line.startswith("__"):
                continue
            name, stored = line.split(":", 1)
            name, stored = name.strip(), stored.strip()
            if not name or not stored:
                continue

            g = db.query(M.Group).filter(M.Group.name == name).first()
            if not g:
                g = M.Group(name=name, subscription_active=True)
                db.add(g)
                db.flush()
                created += 1
            if g.password_hash and not args.overwrite:
                skipped += 1
                continue
            # Старый SHA-256 сохраняется как есть: при первом входе
            # пользователя он автоматически заменится на Argon2id.
            g.password_hash = stored
            g.password_set_at = M.utcnow()
            moved += 1
        db.commit()
        ok(f"Перенесено паролей: {moved}, создано групп: {created}, пропущено: {skipped}")
        warn("Старые хеши SHA-256 будут заменены на Argon2id при первом входе.")
        say(f"\n  {YELLOW}После проверки удалите {src} — файл содержит хеши паролей.{RESET}\n")
        return 0
    finally:
        db.close()




def cmd_reissue_lost(args) -> int:
    """
    Перевыпускает пароли группам, чей пароль потерян.

    Так бывает после обрыва синхронизации: группы записаны в базу,
    хеши паролей есть, а открытого текста нет нигде — в файл он
    попасть не успел. Войти в такую группу нельзя, и восстановить
    прежний пароль невозможно: хеш необратим.

    Групп, чьи пароли уже раздали, команда не касается — иначе
    вход слетел бы у всех разом.
    """
    from app.services.sync_service import (
        build_workbook,
        groups_with_lost_passwords,
        mark_passwords_exported,
        reissue_lost_passwords,
        reissue_teacher_passwords,
        teachers_without_known_password,
    )

    header("Восстановление недоступных паролей")

    since = None
    if args.since:
        from datetime import datetime as _dt
        try:
            since = _dt.fromisoformat(args.since)
        except ValueError:
            err(f"Не понял дату «{args.since}». Нужен вид 2026-09-03 "
                f"или 2026-09-03T08:00")
            return 1
        say(f"  Отбор: пароль выпущен начиная с {since:%d.%m.%Y %H:%M}")

    db = SessionLocal()
    try:
        lost = groups_with_lost_passwords(db, since=since)
        teachers = (teachers_without_known_password(db)
                    if args.teachers else [])
        if teachers:
            warn(f"Преподавателей с невыданным паролем: {len(teachers)}")
            say("  Это те, кто ещё ни разу не менял пароль. Сменивших")
            say("  команда не трогает — их вход продолжит работать.")

        if not lost and not teachers:
            ok("Групп с потерянными паролями нет")
            say("  У всех групп пароль либо выгружен, либо не выпускался.")
            say("  Если файла за какой-то день у вас нет, укажите дату:")
            say("      python manage.py reissue-lost --since 2026-09-03\n")
            return 0

        if lost:
            warn(f"Групп с недоступным паролем: {len(lost)}")
            say("  Пароль выпущен, но в таблицу не попал — войти в них нельзя.")
        if lost:
            say("\n  Например: " + ", ".join(g.name for g in lost[:8]))
            if len(lost) > 8:
                say(f"  …и ещё {len(lost) - 8}")

        if not args.yes:
            say(f"\n  {YELLOW}Пароли этих групп будут перевыпущены.{RESET}")
            say("  Групп, чьи пароли уже раздали, это не коснётся.")
            answer = input("\n  Продолжить? [y/N]: ").strip().lower()
            if answer not in ("y", "yes", "д", "да"):
                say("  Отменено.\n")
                return 1

        # Проверяем возможность записи ДО вычисления хешей.
        # Минуту считать пароли, а потом упасть на коммите — худший
        # исход: работа пропала, а причина выясняется задним числом
        can_write, reason = writable_now()
        if not can_write:
            say()
            err(f"Записать в базу сейчас нельзя: {reason}")
            say("  Закройте другие окна с командами и сервер,")
            say("  затем повторите. Ничего не изменено.\n")
            return 1

        say()
        say(f"  {YELLOW}Считаются хеши паролей — это медленно "
            f"намеренно.{RESET}")
        hashes = len(lost) * 2 + len(teachers)
        say(f"  Примерно {max(1, round(hashes * 0.09 / 60))} мин. "
            f"Не прерывайте: пароли пропадут.\n")

        bar = C.Progress(len(lost) + len(teachers), "Перевыпуск", every=5)
        result = reissue_lost_passwords(db, lost, on_progress=bar.step)
        if teachers:
            reissue_teacher_passwords(db, teachers, result=result,
                                      on_progress=bar.step)
        bar.finish()

        path = export_path(args.out, f"пароли_восстановлены_"
                                     f"{M.utcnow().strftime('%Y%m%d_%H%M')}.xlsx")
        path.write_bytes(build_workbook(result))
        mark_passwords_exported(db, result)

        say()
        ok(f"Пароли групп перевыпущены: {len(result.group_rows)}")
        if result.teacher_rows:
            ok(f"Пароли преподавателей: {len(result.teacher_rows)}")
        ok(f"Таблица: {path}")
        say(f"\n  {YELLOW}Раздайте пароли и удалите файл.{RESET}\n")
        return 0
    finally:
        db.close()


def cmd_reclassify(args) -> int:
    """
    Заново определяет факультет и курс у всех групп.

    Сеть не нужна: номер факультета приехал вместе с группой
    и лежит в базе — раньше он просто не использовался, факультет
    угадывался по коду в названии по неполному списку.
    """
    from app.services.sync_service import reclassify_groups

    header("Пересчёт факультетов и курсов")

    db = SessionLocal()
    try:
        total = db.query(M.Group).count()
        if not total:
            warn("Групп в базе нет")
            return 0

        bar = C.Progress(total, "Обработано", every=25)
        stats = reclassify_groups(db, on_progress=bar.step)
        bar.finish()

        ok(f"Групп обработано: {stats['total']}")
        if stats["filled"]:
            ok(f"Факультет определён дополнительно у {stats['filled']}")
        say(f"  Всего с факультетом: {stats['after']} из {stats['total']}")

        empty = stats["total"] - stats["after"]
        if empty:
            say()
            warn(f"Без факультета осталось: {empty}")
            names = [g.name for g in db.query(M.Group)
                     .filter(M.Group.faculty_id.is_(None))
                     .order_by(M.Group.name).limit(8)]
            say("  Например: " + ", ".join(names))
            say("  Система расписания их принадлежность не сообщает.")
            say("  Назначить вручную: python manage.py set-faculty ГРУППА КОД")
        say()
        return 0
    finally:
        db.close()


def cmd_set_faculty(args) -> int:
    """
    Привязывает группу к факультету вручную.

    Нужна там, где расписание принадлежность не сообщает, — например,
    для групп с кодом на «Д». Угадывать за университет нельзя,
    а оставлять поле пустым навсегда незачем.
    """
    header("Привязка группы к факультету")

    db = SessionLocal()
    try:
        if args.list:
            say("\n  Доступные факультеты:\n")
            for faculty in db.query(M.Faculty).order_by(M.Faculty.code).all():
                say(f"    {faculty.code:<8} {faculty.short_name or ''} — "
                    f"{faculty.name}")
            say()
            return 0

        group = db.query(M.Group).filter(M.Group.name == args.group).first()
        if not group:
            err(f"Группа «{args.group}» не найдена")
            say("  Посмотреть список: python manage.py list-users\n")
            return 1

        faculty = db.query(M.Faculty).filter(M.Faculty.code == args.faculty).first()
        if not faculty:
            err(f"Факультет с кодом «{args.faculty}» не найден")
            say("  Список кодов: python manage.py set-faculty --list\n")
            return 1

        group.faculty_id = faculty.id
        db.commit()
        ok(f"«{group.name}» → {faculty.short_name or faculty.name}")
        say()
        return 0
    finally:
        db.close()


def cmd_clean_groups(args) -> int:
    """
    Убирает записи, которые не являются учебными группами.

    Поиск в ruz.fa.ru отвечает не только группами: в выдачу попадают
    дисциплины и модули вида «002637_4 Модуль "Психология бизнеса" - 1»,
    а потоки записаны одной строкой через точку с запятой. Заводить
    их как группы бессмысленно — войти в них некому.

    Записи, к которым привязан хоть один пользователь или хоть одно
    задание, не удаляются никогда: ошибка распознавания не должна
    стоить кому-то доступа.
    """
    from app.services.sync_service import looks_like_group

    header("Очистка списка групп")

    db = SessionLocal()
    try:
        suspects = [g for g in db.query(M.Group).order_by(M.Group.name).all()
                    if not looks_like_group(g.name)]
        if not suspects:
            ok("Посторонних записей нет")
            say()
            return 0

        # Занятые записи не трогаем ни при каких условиях
        safe, busy = [], []
        for group in suspects:
            users = db.query(M.User).filter(M.User.group_id == group.id).count()
            tasks = db.query(M.Homework).filter(
                M.Homework.group_id == group.id).count()
            (busy if (users or tasks) else safe).append(group)

        warn(f"Записей, не похожих на группы: {len(suspects)}")
        say("  Например:")
        for group in safe[:8]:
            say(f"    {group.name[:60]}")
        if busy:
            say()
            warn(f"Из них заняты (есть пользователи или задания): {len(busy)}")
            say("  Такие не удаляются — доступ важнее порядка в списке.")

        if not safe:
            say("\n  Удалять нечего.\n")
            return 0

        if not args.yes:
            say(f"\n  {YELLOW}Будет удалено записей: {len(safe)}{RESET}")
            answer = input("  Продолжить? [y/N]: ").strip().lower()
            if answer not in ("y", "yes", "д", "да"):
                say("  Отменено.\n")
                return 1

        for group in safe:
            db.delete(group)
        db.commit()

        say()
        ok(f"Удалено записей: {len(safe)}")
        ok(f"Осталось групп: {db.query(M.Group).count()}")
        say()
        return 0
    finally:
        db.close()


def cmd_ruz_coverage(args) -> int:
    """
    Показывает, насколько полно находятся группы в расписании.

    Прежний перебор шёл по списку из 32 буквенных кодов направлений,
    и группы всех остальных направлений просто не находились. Заметить
    это по журналу было нельзя: синхронизация отрабатывала успешно,
    просто групп приходило меньше, чем есть. Команда показывает,
    что дал каждый запрос.
    """
    import asyncio

    from app.services.sync_service import default_search_terms, fetch_all_groups

    header("Полнота поиска групп в расписании")
    say(f"  Источник: {settings.RUZ_BASE_URL}")

    terms = default_search_terms()
    say(f"  Запросов: {len(terms)}\n")

    report: dict = {}
    def show(done: int, term: str) -> None:
        say(f"    запросов: {done}, найдено групп: {report.get('total', 0)}"
            f"   последний: {term}")

    groups = asyncio.run(fetch_all_groups(terms, report=report,
                                          on_progress=show))
    stats = report.get("terms", [])

    if not groups:
        err("Не найдено ни одной группы")
        say("\n  Проверьте доступность ruz.fa.ru: python manage.py check-tls\n")
        return 1

    productive = [s for s in stats if s["new"]]
    empty = [s for s in stats if not s["returned"]]
    truncated = [s for s in stats if s["possibly_truncated"]]

    ok(f"Найдено групп: {len(groups)}")
    say(f"  Запросов, давших новые группы: {len(productive)} из {len(stats)}")
    if empty:
        say(f"  Запросов без результата: {len(empty)}")

    failed = report.get("failed") or {}
    if failed:
        say()
        warn(f"Не выполнено запросов: {len(failed)}")
        say("  Оборванный запрос возвращает пустой ответ — так же, как")
        say("  «ничего не найдено». Значит, часть групп могла не приехать.")
        for term, reason in sorted(failed.items())[:8]:
            say(f"    {term:8} — {reason}")

    if truncated:
        say()
        warn(f"Ответ обрезан по пределу выдачи у {len(truncated)} запросов")
        say("  Значит, часть групп осталась за краем и найдена не вся.")
        say("  Термины: " + ", ".join(s["term"] for s in truncated[:12]))

    if args.verbose:
        say("\n  Вклад каждого запроса:")
        for s in sorted(stats, key=lambda x: -x["new"]):
            if s["new"] or s["returned"]:
                mark = " (обрезан)" if s["possibly_truncated"] else ""
                say(f"    {s['term']:8} вернул {s['returned']:4}, "
                    f"новых {s['new']:4}{mark}")

    say("\n  Первые найденные: " + ", ".join(g["name"] for g in groups[:8]))
    say("\n  Загрузить их в базу: python manage.py sync-ruz --out пароли.xlsx\n")
    return 0


def cmd_check_tls(args) -> int:
    """
    Проверяет доверие к сертификатам живым подключением.

    Разбор файлов в каталоге ничего не доказывает: важно, установится
    ли соединение с ruz.fa.ru и MAX на самом деле. Команда отвечает
    на это прямо, вместо того чтобы гадать по строкам в журнале.
    """
    import ssl as ssl_module

    import httpx

    from app.core.tls import extra_ca_files, is_gost_certificate, ssl_context

    header("Сертификаты и подключение")

    found = extra_ca_files()
    if not found:
        warn(f"В каталоге {settings.CERTS_DIR} сертификатов нет")
        say("  Используется только стандартный набор Python.")
    else:
        for path in found:
            try:
                raw = path.read_bytes()
            except OSError as exc:
                err(f"{path.name}: не читается ({exc})")
                continue
            fmt = "PEM" if b"-----BEGIN" in raw else "DER"
            if is_gost_certificate(raw):
                warn(f"{path.name}: ГОСТ, {fmt} — Python не поддерживает, пропускается")
            else:
                ok(f"{path.name}: {fmt}, подходит")

    say()
    context = ssl_context()
    say(f"  Доверенных корневых сертификатов: {len(context.get_ca_certs())}")

    say()
    failures = 0
    for name, url in (("Расписание", settings.RUZ_BASE_URL),
                      ("MAX", settings.MAX_API_BASE)):
        try:
            with httpx.Client(timeout=15, verify=context,
                              follow_redirects=True) as client:
                response = client.get(url)
            ok(f"{name}: соединение установлено ({url}, код {response.status_code})")
        except ssl_module.SSLCertVerificationError as exc:
            failures += 1
            err(f"{name}: сертификат не подтверждён — {str(exc)[:110]}")
        except Exception as exc:
            # Сюда попадает и обычная недоступность сети: это не то же
            # самое, что недоверие к сертификату, и путать их не нужно
            text = str(exc)
            if "CERTIFICATE_VERIFY_FAILED" in text:
                failures += 1
                err(f"{name}: сертификат не подтверждён")
            else:
                warn(f"{name}: не удалось подключиться — {text[:110]}")

    say()
    if failures:
        err("Проверка сертификатов не пройдена")
        say("\n  Скачайте корневой и выпускающий сертификаты "
            "с https://www.gosuslugi.ru/crt")
        say(f"  и положите в {settings.CERTS_DIR}")
        say("  Файлы с «gost» в названии не подойдут — нужен вариант на RSA.\n")
        return 1
    ok("Сертификаты в порядке")
    return 0


def cmd_teacher_groups(args) -> int:
    """
    Показывает и правит закрепление преподавателя за группами.

    Основа берётся из расписания при синхронизации, но замены
    и совместные курсы там не видны — их закрепляют вручную.
    Ручное закрепление синхронизацией не снимается.
    """
    from app.services import teacher_links as TL

    db = SessionLocal()
    try:
        if not args.login:
            header("Закрепление преподавателей за группами")
            info = TL.stats(db)
            say(f"  Преподавателей с группами: {info['teachers']}")
            say(f"  Связей всего: {info['links']} (вручную: {info['manual']})")
            say("\n  Подробнее: manage.py teacher-groups --login ivanov.ii")
            return 0

        user = db.query(M.User).filter(M.User.login == args.login).first()
        if not user:
            err(f"Пользователь «{args.login}» не найден")
            return 1

        for name in args.add or []:
            group = db.query(M.Group).filter(M.Group.name == name).first()
            if not group:
                warn(f"Группа «{name}» не найдена")
                continue
            added = TL.link(db, user_id=user.id, group_id=group.id,
                            source=TL.SOURCE_MANUAL)
            ok(f"Закреплена: {name}" if added else f"Уже закреплена: {name}")

        for name in args.remove or []:
            group = db.query(M.Group).filter(M.Group.name == name).first()
            if not group:
                warn(f"Группа «{name}» не найдена")
                continue
            removed = TL.unlink(db, user_id=user.id, group_id=group.id)
            ok(f"Снято закрепление: {name}" if removed
               else f"Закрепления не было: {name}")

        db.commit()

        header(f"Группы преподавателя {user.display_name}")
        rows = (db.query(M.TeacherGroup, M.Group)
                .join(M.Group, M.Group.id == M.TeacherGroup.group_id)
                .filter(M.TeacherGroup.user_id == user.id)
                .order_by(M.Group.name).all())
        if not rows:
            warn("Групп не закреплено — заданий выдавать некуда")
            say("\n  Закрепить: --add БАиА25-1")
            return 0
        for link_row, group in rows:
            mark = "вручную" if link_row.source == TL.SOURCE_MANUAL else "расписание"
            say(f"  {group.name:20} {mark}")
        return 0
    finally:
        db.close()


def cmd_sync_ruz(args) -> int:
    """Забирает группы из расписания и выпускает пароли."""
    import asyncio

    from app.services.sync_service import (
        build_workbook,
        mark_passwords_exported,
        sync_from_ruz,
    )

    header("Загрузка групп из системы расписания")
    say(f"  Источник: {settings.RUZ_BASE_URL}")
    if args.limit:
        warn(f"Пробный запуск: не более {args.limit} групп")

    path = export_path(args.out, f"пароли_{M.utcnow().strftime('%Y%m%d_%H%M')}.xlsx")

    def save_now(partial) -> None:
        """
        Сохраняет пароли групп, не дожидаясь конца работы.

        Дальше идёт перебор преподавателей — сотни запросов к расписанию.
        Раньше файл писался только после него, и обрыв на этом отрезке
        означал: группы в базе есть, а паролей к ним нет ни у кого,
        потому что в базе лежат только хеши.
        """
        path.write_bytes(build_workbook(partial))
        mark_passwords_exported(db, partial)
        ok(f"Пароли групп сохранены: {path}")
        say(f"  {YELLOW}Файл уже можно открыть. Он будет дополнен "
            f"преподавателями.{RESET}\n")

    search_report: dict = {}

    def search_progress(done: int, term: str) -> None:
        """
        Показывает ход поиска групп.

        Предел выдачи расписания — пятнадцать совпадений, и больше
        половины запросов в него упираются. Каждый такой уточняется
        ещё двадцатью девятью, так что запросов выходят тысячи.
        Без вестей это выглядит зависанием — и работу прерывают
        на середине, теряя уже выпущенные пароли.

        Число найденного берётся из search_report — того же словаря,
        что уходит в sync_from_ruz. Раньше здесь стоял пустой набор,
        который никогда не пополнялся: индикатор всю дорогу показывал
        «найдено 0», и это само по себе выглядело как повод прервать
        работу на середине.
        """
        say(f"  Поиск групп: запросов {done}, найдено {search_report.get('total', 0)}")

    teachers_bar: list = []

    def teacher_progress(done: int, total: int) -> None:
        """
        Показывает ход опроса преподавателей.

        Он делает по запросу к расписанию на каждую группу — это
        минуты. Без вестей выглядит зависанием, и человек прерывает
        работу, хотя надо просто подождать.
        """
        if not teachers_bar:
            say(f"\n  Опрос преподавателей: {total} групп, "
                f"по запросу на каждую. Это несколько минут.")
            teachers_bar.append(C.Progress(total, "Преподаватели", every=5))
            return
        teachers_bar[0].done = done - 1
        teachers_bar[0].step()

    db = SessionLocal()
    try:
        result = asyncio.run(sync_from_ruz(
            db,
            with_teachers=not args.no_teachers,
            reissue_passwords=args.reissue,
            limit=args.limit,
            on_groups_ready=save_now,
            on_teacher_progress=teacher_progress,
            on_search_progress=search_progress,
            search_report=search_report,
        ))
        if teachers_bar:
            teachers_bar[0].finish()
    except KeyboardInterrupt:
        # Прерывание после выпуска паролей — самый обидный случай:
        # группы уже в базе, а открытый текст исчезает вместе с процессом
        say()
        warn("Прервано. Группы, заведённые до этого момента, сохранены "
             "в базе, их пароли — в файле выше.")
        return 1
    finally:
        db.close()

    if result.errors and not result.total:
        for message in result.errors[:3]:
            err(message)
        return 1

    ok(f"Групп создано: {result.groups_created}")
    if result.groups_updated:
        ok(f"Групп обновлено: {result.groups_updated}")
    if result.teachers_created:
        ok(f"Преподавателей заведено: {result.teachers_created}")
    if result.skipped:
        warn(f"Пропущено: {result.skipped}")
    for message in result.errors[:5]:
        warn(message)

    if not (result.group_rows or result.teacher_rows):
        warn("Новых паролей нет — выгружать нечего")
        return 0

    path.write_bytes(build_workbook(result))
    ok(f"Таблица с паролями: {path}")
    say(f"\n  {YELLOW}Пароли хранятся только в этом файле — в базе лежат "
        f"их зашифрованные образы.{RESET}")
    say(f"  {YELLOW}Сохраните файл в защищённом месте и удалите после раздачи.{RESET}\n")
    return 0


def cmd_import_groups(args) -> int:
    """Заводит группы по списку названий из текстового файла."""
    from app.services.sync_service import build_workbook, sync_group_names

    header("Создание групп по списку")
    source = Path(args.file)
    if not source.exists():
        err(f"Файл не найден: {source}")
        say("\n  Подготовьте текстовый файл, по одному названию группы в строке:")
        say("    БАиА25-1")
        say("    БАиА25-2\n")
        return 1

    names = [
        line.strip() for line in source.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.startswith("#")
    ]
    if not names:
        err("В файле нет названий групп")
        return 1
    say(f"  Найдено названий: {len(names)}")

    db = SessionLocal()
    try:
        result = sync_group_names(db, names, reissue_passwords=args.reissue)
    finally:
        db.close()

    ok(f"Создано: {result.groups_created}, обновлено: {result.groups_updated}")
    for message in result.errors[:5]:
        warn(message)

    if result.group_rows:
        path = export_path(args.out, f"пароли_{M.utcnow().strftime('%Y%m%d_%H%M')}.xlsx")
        path.write_bytes(build_workbook(result))
        ok(f"Таблица с паролями: {path}")
        say(f"\n  {YELLOW}Пароли есть только в этом файле.{RESET}\n")
    return 0


def cmd_apply_passwords(args) -> int:
    """
    Применяет пароли, исправленные прямо в таблице.

    Таблицу открывают, чтобы раздать пароли, и там же удобнее всего
    их поменять: вписать свой для конкретной группы. Раньше это
    ничего не давало — файл был односторонней выгрузкой, и правку
    приходилось повторять отдельной командой, помня точное название
    группы.

    Что считается правкой: пароль в ячейке сверяется с отпечатком
    в базе. Совпал — строку не трогаем; не совпал — это новый
    пароль. Поэтому повторный запуск на том же файле ничего
    не меняет и ничего не ломает.
    """
    from pathlib import Path

    from app.services import password_book as book

    path = Path(args.file)
    if not path.exists():
        err(f"Файл не найден: {path}")
        return 1

    header("Применение паролей из таблицы")
    say(f"  Файл: {path}")

    if not args.yes:
        say("\n  Пароли, изменённые в таблице, станут действующими.")
        say("  Прежние перестанут работать.")
        answer = input("  Продолжить? [y/N]: ").strip().lower()
        if answer not in ("y", "yes", "да"):
            say("  Отменено")
            return 0

    db = SessionLocal()
    try:
        report = book.apply_workbook(db, path)
    except Exception as exc:
        err(f"Не удалось прочитать таблицу: {str(exc)[:200]}")
        return 1
    finally:
        db.close()

    say()
    if report.total_changed:
        ok(f"Изменено паролей: {report.total_changed}")
        for name in report.changed_groups[:15]:
            say(f"    группа {name}")
        for login in report.changed_teachers[:15]:
            say(f"    вход {login}")
        if report.total_changed > 30:
            say(f"    …и ещё {report.total_changed - 30}")
    else:
        ok("Изменений нет — в таблице те же пароли, что в системе")

    if report.unchanged:
        say(f"  Без изменений: {report.unchanged}")

    if report.weak:
        say()
        warn(f"Отклонено слишком коротких: {len(report.weak)}")
        say(f"  Пароль короче {book.MIN_PASSWORD_LEN} знаков не защищает ничего —")
        say("  такое значение почти всегда описка.")
        for name in report.weak[:8]:
            say(f"    {name}")

    if report.missing:
        say()
        warn(f"Не найдено в системе: {len(report.missing)}")
        say("  Строки из таблицы, которым не нашлось пары. Возможно,")
        say("  группу переименовали или удалили.")
        for name in report.missing[:8]:
            say(f"    {name}")

    say()
    return 0


def cmd_export_passwords(args) -> int:
    """
    Перевыпускает пароли и выгружает их в таблицу.

    Вместе с группами перевыпускаются пароли преподавателей: они
    нужны тем же людям и в тот же момент — деканат раздаёт их одним
    заходом. Прежде преподаватели требовали отдельной команды, и
    таблица с паролями групп приезжала без них; в итоге доступ
    у преподавателей появлялся неделей позже, отдельным разговором.
    """
    from app.services.sync_service import (
        build_workbook,
        reissue_teacher_passwords,
        sync_group_names,
        teachers_without_known_password,
    )

    header("Перевыпуск паролей")
    db = SessionLocal()
    try:
        query = db.query(M.Group).filter(M.Group.is_active == True)  # noqa: E712
        if args.faculty:
            faculty = db.query(M.Faculty).filter(M.Faculty.code == args.faculty).first()
            if not faculty:
                err(f"Факультет «{args.faculty}» не найден")
                return 1
            query = query.filter(M.Group.faculty_id == faculty.id)
        names = [g.name for g in query.order_by(M.Group.name).all()]
    finally:
        db.close()

    if not names:
        err("Подходящих групп не найдено")
        return 1

    db = SessionLocal()
    try:
        teachers = [] if args.groups_only else teachers_without_known_password(db)
        teacher_count = len(teachers)
    finally:
        db.close()

    say(f"  Групп к перевыпуску: {len(names)}")
    if teacher_count:
        say(f"  Преподавателей:      {teacher_count}")
    warn("Прежние пароли перестанут работать сразу после выполнения")
    if not args.yes:
        answer = input("  Продолжить? [y/N]: ").strip().lower()
        if answer not in ("y", "yes", "да"):
            say("  Отменено")
            return 0

    db = SessionLocal()
    try:
        result = sync_group_names(db, names, reissue_passwords=True)
        if not args.groups_only:
            # Перевыпускаются только выданные системой и не менявшиеся
            # пароли: сменённый вручную трогать нельзя, человек уже
            # им пользуется
            reissue_teacher_passwords(db, teachers_without_known_password(db),
                                      result=result)
            db.commit()
    finally:
        db.close()

    path = export_path(args.out, f"пароли_{M.utcnow().strftime('%Y%m%d_%H%M')}.xlsx")
    path.write_bytes(build_workbook(result))
    ok(f"Пароли перевыпущены: {len(result.group_rows)} групп")
    if result.teacher_rows:
        ok(f"Преподавателей: {len(result.teacher_rows)}")
    ok(f"Таблица: {path}")

    # Копия в общую папку — там их ищут
    db = SessionLocal()
    try:
        from app.services import password_book as book

        saved = book.record(db, reason="перевыпуск",
                            groups=result.group_rows,
                            teachers=result.teacher_rows)
        if saved:
            say(f"  Копия: {saved}")
    finally:
        db.close()
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="ФА Студент — управление системой",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init", help="первичная настройка").set_defaults(func=cmd_init)
    sub.add_parser("seed-structure", help="структура Финуниверситета").set_defaults(func=cmd_seed_structure)
    sub.add_parser("check", help="диагностика").set_defaults(func=cmd_check)

    p = sub.add_parser("create-admin", help="создать пользователя с правами")
    p.add_argument("--login", required=True)
    p.add_argument("--password")
    p.add_argument("--name")
    p.add_argument("--role", default="superadmin",
                   choices=["editor", "teacher", "dept_admin", "faculty_admin", "superadmin"])
    p.add_argument("--faculty-id", type=int)
    p.add_argument("--department-id", type=int)
    p.set_defaults(func=cmd_create_admin)

    p = sub.add_parser("set-group-password", help="задать пароль учебной группы")
    p.add_argument("group")
    p.add_argument("--password")
    p.add_argument("--create", action="store_true", help="создать группу, если её нет")
    p.set_defaults(func=cmd_set_group_password)

    p = sub.add_parser("reset-password", help="сбросить пароль пользователя")
    p.add_argument("--login", required=True)
    p.add_argument("--password")
    p.set_defaults(func=cmd_reset_password)

    p = sub.add_parser("list-users", help="список пользователей")
    p.add_argument("--role")
    p.add_argument("--limit", type=int, default=50)
    p.set_defaults(func=cmd_list_users)

    p = sub.add_parser("revoke-sessions", help="завершить все сессии пользователя")
    p.add_argument("--login", required=True)
    p.set_defaults(func=cmd_revoke_sessions)

    p = sub.add_parser("backup", help="резервная копия")
    p.add_argument("--retention", type=int, default=30, help="срок хранения копий, дней")
    p.set_defaults(func=cmd_backup)

    p = sub.add_parser("cleanup", help="обслуживание БД")
    p.add_argument("--audit-days", type=int, default=365)
    p.set_defaults(func=cmd_cleanup)

    p = sub.add_parser("sync-ruz", help="загрузить группы из расписания")
    p.add_argument("--no-teachers", action="store_true", help="без преподавателей")
    p.add_argument("--reissue", action="store_true", help="перевыпустить пароли существующим")
    p.add_argument("--limit", type=int, help="ограничение для пробного запуска")
    p.add_argument("--out", help="куда сохранить таблицу с паролями")
    p.set_defaults(func=cmd_sync_ruz)

    p = sub.add_parser("reissue-lost",
                       help="перевыпустить пароли группам, чей пароль потерян")
    p.add_argument("--out", help="куда сохранить таблицу")
    p.add_argument("--since", help="перевыпустить всем, чей пароль выпущен "
                                   "начиная с этой даты (2026-09-03)")
    p.add_argument("--teachers", action="store_true",
                   help="заодно перевыпустить пароли преподавателям")
    p.add_argument("--yes", action="store_true", help="без подтверждения")
    p.set_defaults(func=cmd_reissue_lost)

    p = sub.add_parser("reclassify",
                       help="пересчитать факультеты и курсы групп")
    p.set_defaults(func=cmd_reclassify)

    p = sub.add_parser("set-faculty", help="привязать группу к факультету")
    p.add_argument("group", nargs="?", help="название группы")
    p.add_argument("faculty", nargs="?", help="код факультета")
    p.add_argument("--list", action="store_true", help="показать коды факультетов")
    p.set_defaults(func=cmd_set_faculty)

    p = sub.add_parser("clean-groups",
                       help="убрать записи, которые не являются группами")
    p.add_argument("--yes", action="store_true", help="без подтверждения")
    p.set_defaults(func=cmd_clean_groups)

    p = sub.add_parser("ruz-coverage",
                       help="проверить, насколько полно находятся группы")
    p.add_argument("--verbose", action="store_true",
                   help="показать вклад каждого запроса")
    p.set_defaults(func=cmd_ruz_coverage)

    p = sub.add_parser("check-tls",
                       help="проверить сертификаты и подключение к ruz.fa.ru и MAX")
    p.set_defaults(func=cmd_check_tls)

    p = sub.add_parser("teacher-groups",
                       help="закрепление преподавателя за группами")
    p.add_argument("--login", help="логин преподавателя")
    p.add_argument("--add", nargs="*", metavar="ГРУППА",
                   help="закрепить группы вручную")
    p.add_argument("--remove", nargs="*", metavar="ГРУППА",
                   help="снять закрепление")
    p.set_defaults(func=cmd_teacher_groups)

    p = sub.add_parser("import-groups", help="создать группы по списку из файла")
    p.add_argument("file", help="текстовый файл, по названию группы в строке")
    p.add_argument("--reissue", action="store_true")
    p.add_argument("--out", help="куда сохранить таблицу с паролями")
    p.set_defaults(func=cmd_import_groups)

    p = sub.add_parser("apply-passwords",
                       help="применить пароли, исправленные в таблице")
    p.add_argument("file", help="файл .xlsx с паролями")
    p.add_argument("--yes", action="store_true", help="без подтверждения")
    p.set_defaults(func=cmd_apply_passwords)

    p = sub.add_parser("export-passwords",
                       help="перевыпустить пароли групп и преподавателей")
    p.add_argument("--faculty", help="только группы факультета, например ff")
    p.add_argument("--groups-only", action="store_true",
                   help="без преподавателей")
    p.add_argument("--out", help="куда сохранить таблицу")
    p.add_argument("--yes", action="store_true", help="без подтверждения")
    p.set_defaults(func=cmd_export_passwords)

    p = sub.add_parser("migrate-legacy", help="перенос из passwords.txt")
    p.add_argument("--file", default="passwords.txt")
    p.add_argument("--overwrite", action="store_true")
    p.set_defaults(func=cmd_migrate_legacy)

    args = parser.parse_args()

    # Схему подтягиваем до выполнения команды, а не только в init.
    #
    # Столбец, добавленный в модель после того, как база уже создана,
    # иначе роняет любую команду, читающую эту таблицу: SQLAlchemy
    # запрашивает все столбцы модели, а в базе их нет. Человек при этом
    # ничего не менял — он просто обновил программу, и получил
    # «no such column» там, где вчера всё работало.
    #
    # Операция строго добавляющая и молчаливая: сообщать не о чем,
    # если дописывать нечего.
    if args.command != "init":          # там она вызывается явно, с отчётом
        try:
            added = ensure_schema()
            if added:
                ok(f"База обновлена: добавлено столбцов — {len(added)}")
        except Exception as exc:
            warn(f"Не удалось обновить схему базы: {str(exc)[:150]}")

    try:
        return args.func(args)
    except KeyboardInterrupt:
        say("\nПрервано")
        return 130
    except Exception as exc:
        # «database is locked» и «no such column» переводятся
        # в указание, что делать: сама формулировка этого не даёт
        err(f"Ошибка: {explain_db_error(exc)}")
        if settings.DEBUG:
            import traceback
            traceback.print_exc()
        return 1


if __name__ == "__main__":
    sys.exit(main())
