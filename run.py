#!/usr/bin/env python3
"""
run.py — запуск ФА Студент на личном компьютере.

    python run.py menu       меню запуска (его открывает ЗАПУСТИТЬ.bat)
    python run.py            подготовка и запуск сервера
    python run.py bot        запуск Telegram-бота
    python run.py max        запуск MAX-бота
    python run.py all        сервер и боты в одном окне
    python run.py public     то же плюс временный https-адрес,
                             без которого не работает мини-приложение
    python run.py setup      только подготовка, без запуска
    python run.py update     обновление после правок: библиотеки,
                             миграции, пересборка интерфейса
    python run.py check      самопроверка установки
    python run.py reset      удалить базу и начать заново

Скрипт сам проверит версию Python, установит недостающие пакеты,
создаст файл .env, заполнит базу структурой университета и заведёт
учётную запись администратора.
"""

from __future__ import annotations

import contextlib
import io
import os
import platform
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent
os.chdir(BASE)

IS_WINDOWS = platform.system() == "Windows"

# ══════════════════════════════════════════════════════════════════
#  ВЫВОД В КОНСОЛЬ
# ══════════════════════════════════════════════════════════════════
# Этот раздел намеренно не зависит от кода приложения: скрипт
# запускается до установки библиотек, и любой импорт мог бы упасть.
#
# Консоль Windows работает в кодировке cp1251, где нет символов
# «✓», «✗», «━». Печать такого символа завершает программу ошибкой,
# поэтому сначала пробуем перевести вывод в UTF-8, а если консоль
# этого не умеет — подставляем равнозначные знаки из доступного набора.


def _setup_console() -> bool:
    """Готовит вывод. Возвращает True, если юникод печатать безопасно."""
    if IS_WINDOWS:
        try:
            import ctypes

            ctypes.windll.kernel32.SetConsoleOutputCP(65001)
            ctypes.windll.kernel32.SetConsoleCP(65001)
        except Exception:
            pass

    for stream in (sys.stdout, sys.stderr):
        with contextlib.suppress(Exception):
            stream.reconfigure(encoding="utf-8", errors="replace")

    if os.environ.get("FA_ASCII_OUTPUT"):
        return False

    encoding = (getattr(sys.stdout, "encoding", "") or "ascii").lower()
    if encoding in ("utf-8", "utf8", "cp65001"):
        return True
    try:
        "✓✗━▪".encode(encoding)
        return True
    except (UnicodeEncodeError, LookupError):
        return False


UNICODE_OK = _setup_console()

MARK_OK   = "✓" if UNICODE_OK else "[OK]"
MARK_BAD  = "✗" if UNICODE_OK else "[X] "
MARK_WARN = "!" if UNICODE_OK else "[!] "
LINE      = "─" if UNICODE_OK else "-"


def _colors_available() -> bool:
    if os.environ.get("NO_COLOR"):
        return False
    if not sys.stdout.isatty():
        return False
    if IS_WINDOWS:
        try:
            import ctypes

            handle = ctypes.windll.kernel32.GetStdHandle(-11)
            mode = ctypes.c_ulong()
            ctypes.windll.kernel32.GetConsoleMode(handle, ctypes.byref(mode))
            ctypes.windll.kernel32.SetConsoleMode(handle, mode.value | 4)
            return True
        except Exception:
            return False
    return True


if _colors_available():
    G, R, Y, C, B, X = ("\033[92m", "\033[91m", "\033[93m",
                        "\033[96m", "\033[1m", "\033[0m")
else:
    G = R = Y = C = B = X = ""


def say(*parts, **kwargs) -> None:
    """
    Печатает текст, не роняя программу из-за неподдерживаемого символа.
    Пишет напрямую в поток, чтобы исключить любую рекурсию.
    """
    text = " ".join(str(p) for p in parts)
    end = kwargs.get("end", "\n")
    stream = kwargs.get("file") or sys.stdout
    try:
        stream.write(text + end)
    except UnicodeEncodeError:
        encoding = getattr(stream, "encoding", None) or "ascii"
        stream.write(text.encode(encoding, "replace").decode(encoding) + end)
    except Exception:
        pass
    with contextlib.suppress(Exception):
        stream.flush()


def ok(msg):   say(f"{G}{MARK_OK}{X} {msg}")
def bad(msg):  say(f"{R}{MARK_BAD}{X} {msg}")
def warn(msg): say(f"{Y}{MARK_WARN}{X} {msg}")


def step(msg):
    say(f"\n{B}{C}{msg}{X}")
    say(LINE * min(len(msg) + 2, 60))


def child_env() -> dict:
    """
    Окружение для дочерних процессов.
    Без PYTHONIOENCODING они унаследуют cp1251 и упадут
    на первом же символе «✓».
    """
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    if not UNICODE_OK:
        env["FA_ASCII_OUTPUT"] = "1"
    return env


def die(message: str, hint: str = "") -> None:
    say()
    bad(message)
    if hint:
        say(f"\n  {hint}\n")
    input("Нажмите Enter для выхода...")
    sys.exit(1)


# ══════════════════════════════════════════════════════════════════
#  ПРОВЕРКИ
# ══════════════════════════════════════════════════════════════════

def check_python() -> None:
    major, minor = sys.version_info[:2]
    if (major, minor) < (3, 10):
        die(
            f"Нужен Python 3.10 или новее, установлен {major}.{minor}",
            "Скачайте с python.org и при установке отметьте "
            "«Add Python to PATH».",
        )
    ok(f"Python {major}.{minor} подходит")


def install_dependencies(with_bots: bool) -> None:
    required = [
        ("fastapi", "fastapi"),
        ("uvicorn", "uvicorn[standard]"),
        ("sqlalchemy", "sqlalchemy"),
        ("pydantic_settings", "pydantic-settings"),
        ("dotenv", "python-dotenv"),
        ("argon2", "argon2-cffi"),
        ("jwt", "PyJWT"),
        ("httpx", "httpx"),
        ("multipart", "python-multipart"),
        ("structlog", "structlog"),
        ("prometheus_client", "prometheus-client"),
        ("alembic", "alembic"),
        ("openpyxl", "openpyxl"),
        # Читает хранилище сертификатов Windows: max.ru и ruz.fa.ru
        # подписаны сертификатом Минцифры, которого нет в наборе Python
        ("truststore", "truststore"),
    ]
    if with_bots:
        required.append(("aiogram", "aiogram"))

    import importlib.util

    missing = [pkg for mod, pkg in required if importlib.util.find_spec(mod) is None]
    if not missing:
        ok("Все библиотеки установлены")
        return

    say(f"  Нужно установить: {', '.join(missing)}")
    say("  Это займёт минуту-две...")
    result = subprocess.run(
        [sys.executable, "-m", "pip", "install", "--quiet", "--disable-pip-version-check",
         *missing],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    if result.returncode != 0:
        die(
            "Не удалось установить библиотеки",
            f"Выполните вручную:\n  {sys.executable} -m pip install "
            + " ".join(missing) + f"\n\nОшибка: {result.stderr[:300]}",
        )
    ok(f"Установлено библиотек: {len(missing)}")


# Настройки, появившиеся позже первой версии .env. У кого файл уже
# создан, тот при обновлении их не увидит и не догадается вписать —
# поэтому отсутствующие строки дописываются автоматически. Значения
# совпадают с умолчаниями в коде, так что поведение не меняется.
LATER_SETTINGS = (
    ("RUZ_SYNC_ENABLED",       "false",            "загрузка групп с ruz.fa.ru раз в неделю"),
    ("MORNING_DIGEST_ENABLED", "false",            "утренняя рассылка расписания"),
    ("MORNING_DIGEST_HOUR",    "7",                "час рассылки по TIMEZONE"),
    ("RUZ_SYNC_WEEKDAY",       "6",                "0 - понедельник, 6 - воскресенье"),
    ("RUZ_SYNC_HOUR",          "4",                "час по TIMEZONE"),
    ("RUZ_SYNC_WITH_TEACHERS", "true",             "заодно заводить преподавателей"),
    ("RUZ_SYNC_EXPORT_DIR",    "./data/ruz_sync",  "куда сохранять пароли новых групп"),
)


def update_env(env) -> None:
    """
    Дописывает в существующий .env настройки, которых там ещё нет.

    Значения пользователя не трогаются: сравнение идёт по именам,
    и уже присутствующая строка (в том числе закомментированная)
    считается заданной.
    """
    text = env.read_text(encoding="utf-8")
    present = {
        line.split("=", 1)[0].strip().lstrip("#").strip()
        for line in text.splitlines() if "=" in line
    }
    missing = [s for s in LATER_SETTINGS if s[0] not in present]
    if not missing:
        return

    block = [
        "",
        "# " + LINE * 62,
        "#  Автозагрузка групп из расписания. Добавлено обновлением.",
        "#  Значения совпадают с умолчаниями, поэтому пока автозагрузка",
        "#  выключена, ничего не меняется. Подробности - в ЗАПУСК.md, шаг 6.",
        "#  (в комментариях намеренно нет строк вида ИМЯ=значение:",
        "#   иначе поиск настройки по файлу находил бы и пояснение)",
        "# " + LINE * 62,
    ]
    width = max(len(f"{name}={value}") for name, value, _ in missing)
    for name, value, comment in missing:
        block.append(f"{name}={value}".ljust(width + 2) + f"# {comment}")

    env.write_text(text.rstrip("\n") + "\n" + "\n".join(block) + "\n",
                   encoding="utf-8")
    ok(f"В .env добавлено настроек: {len(missing)}")


def create_env() -> None:
    env = BASE / ".env"
    if env.exists():
        ok("Файл .env найден")
        update_env(env)
        return

    key = secrets.token_urlsafe(48)
    admin_password = "".join(
        secrets.choice("abcdefhjkmnpqrstuvwxyACDEFHJKLMNPQRTUVWXY34679")
        for _ in range(16)
    )
    env.write_text(
        f"""# Настройки ФА Студент. Файл создан автоматически.
# Не публикуйте его и не добавляйте в git.

ENVIRONMENT=development
DEBUG=false
LOG_LEVEL=INFO
LOG_FORMAT=console

# Ключ подписи сессий. При его смене все входы аннулируются.
SECRET_KEY={key}

# Учётная запись администратора создаётся при первом запуске
BOOTSTRAP_ADMIN_LOGIN=admin
BOOTSTRAP_ADMIN_PASSWORD={admin_password}

DATABASE_URL=sqlite:///./data/fa_student.db
TIMEZONE=Europe/Moscow
PUBLIC_BASE_URL=http://localhost:8000

# ── Боты ───────────────────────────────────────────────────────
# Telegram: получите токен у @BotFather и вставьте сюда
TELEGRAM_BOT_TOKEN=

# MAX: токен выдаётся на dev.max.ru в разделе «Чат-боты»
MAX_BOT_TOKEN=

# ── Автозагрузка групп из расписания ───────────────────────────
# Раз в неделю список групп забирается с ruz.fa.ru. Работает
# только при «python run.py all» — планировщик живёт там.
#
# Новым группам выпускаются пароли, а в базе остаются лишь их
# зашифрованные образы: открытый текст попадает единственный раз
# в таблицу RUZ_SYNC_EXPORT_DIR. Подробности — в ЗАПУСК.md, шаг 6.
RUZ_SYNC_ENABLED=false
RUZ_SYNC_WEEKDAY=6               # 0 — понедельник, 6 — воскресенье
RUZ_SYNC_HOUR=4                  # час по TIMEZONE
RUZ_SYNC_WITH_TEACHERS=true      # заодно заводить преподавателей
RUZ_SYNC_EXPORT_DIR=./data/ruz_sync

# ── Утренняя рассылка расписания ───────────────────────────────
# Пары на сегодня каждое утро. Нужен «python run.py all».
# В дни без занятий бот молчит. Отписка — команда /digest_off.
MORNING_DIGEST_ENABLED=false
MORNING_DIGEST_HOUR=7
""",
        encoding="utf-8",
    )
    ok("Создан файл .env")
    say(f"\n  {B}Логин администратора:{X}  admin")
    say(f"  {B}Пароль:{X}                {admin_password}")
    say(f"\n  {Y}Запишите пароль — он сохранён в файле .env{X}")


def prepare_database() -> None:
    (BASE / "data").mkdir(exist_ok=True)
    result = subprocess.run(
        [sys.executable, "manage.py", "init"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        env=child_env(),
    )
    output = (result.stdout or "") + (result.stderr or "")
    if result.returncode != 0:
        die("Не удалось подготовить базу данных", output[-600:])

    # Отметки различаются: «✓» в юникодном режиме и «[OK]» в ASCII
    markers = (MARK_OK, "✓", "[OK]", "Пароль:", "Логин:")
    for line in output.splitlines():
        clean = line.strip()
        if any(m in clean for m in markers):
            say("  " + clean)
    ok("База данных готова")


def build_ui() -> None:
    """
    Собирает интерфейс и кладёт его туда, откуда его отдаёт сервер.

    Исходники интерфейса лежат в ui/ (стили, разметка, сценарии),
    а сервер раздаёт каталог web/. Между ними — сборка в один файл,
    и раньше её приходилось помнить и запускать руками. Забытая
    сборка выглядит хуже любой ошибки: код изменён, тесты зелёные,
    а в браузере старая версия, и непонятно, почему.
    """
    source = BASE / "ui" / "build.py"
    web = BASE / "web"
    web.mkdir(exist_ok=True)

    if source.exists():
        result = subprocess.run(
            [sys.executable, str(source)],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            env=child_env(), cwd=str(BASE / "ui"),
        )
        if result.returncode != 0:
            warn("Не удалось собрать интерфейс, оставлена прежняя версия")
            say("  " + (result.stderr or "")[-300:])
        else:
            ok((result.stdout or "Интерфейс собран").strip().splitlines()[-1])

    # Вместе со страницей копируется служебный сценарий: в нём
    # записано имя хранилища, и если он останется прежним, браузер
    # продолжит показывать сохранённую сборку
    changed = []
    for name in ("index.html", "sw.js"):
        built = BASE / "ui" / name
        if not built.exists():
            continue
        target = web / name
        # Сравнение по содержимому, а не по времени: файл мог быть
        # скопирован туда-сюда, а изменения — нет
        if not target.exists() or target.read_bytes() != built.read_bytes():
            target.write_bytes(built.read_bytes())
            changed.append(name)

    if changed:
        ok(f"Интерфейс обновлён в web/: {', '.join(changed)}")
    else:
        ok("Интерфейс в web/ актуален")

    for name in ("manifest.json", "sw.js", "Logotip-na-russkom-yazyke.png"):
        candidate = BASE / name
        if candidate.exists() and not (web / name).exists():
            (web / name).write_bytes(candidate.read_bytes())

    if not (web / "index.html").exists():
        warn("Файл web/index.html не найден — доступен будет только API")


def _alembic(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        env=child_env(), cwd=str(BASE),
    )


def _migration_state() -> str:
    """
    В каком состоянии база относительно миграций.

    «tracked»  — версия записана, миграции применимы обычным образом;
    «untracked» — схема есть, но её создавал create_all: прогонять
                  по ней миграции с самого начала нельзя, первая же
                  попытка создать существующую таблицу оборвётся;
    «unknown»  — до базы не достучались.
    """
    probe = (
        "import sys\n"
        "from sqlalchemy import inspect\n"
        "from app.core.database import engine\n"
        "names = set(inspect(engine).get_table_names())\n"
        "print('tracked' if 'alembic_version' in names else 'untracked')\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", probe],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        env=child_env(), cwd=str(BASE),
    )
    output = (result.stdout or "").strip().splitlines()
    return output[-1] if result.returncode == 0 and output else "unknown"


def apply_migrations() -> None:
    """
    Приводит схему базы к текущей версии.

    Тонкость, из-за которой этот шаг выглядит сложнее, чем «alembic
    upgrade head»: схему здесь создаёт не alembic, а create_all при
    подготовке базы. Он строит её сразу по актуальным моделям, но
    ничего не записывает в alembic_version — и alembic, увидев пустую
    историю, честно пытается выполнить первую миграцию, которая
    создаёт уже существующие таблицы. Раньше это заканчивалось
    ошибкой «table already exists» на каждом запуске.

    Поэтому: если версия не записана, схема уже актуальна — её
    только помечают текущей (stamp). Если записана — обычное
    обновление, которое и добавит новые столбцы.
    """
    if not (BASE / "alembic.ini").exists():
        return

    # Столбцы, добавленные в существующие таблицы, create_all
    # не создаёт: он умеет только новые таблицы целиком
    subprocess.run(
        [sys.executable, "-c",
         "from app.core.database import add_missing_columns;"
         "added = add_missing_columns();"
         "print('Дописано столбцов:', len(added)) if added else None"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        env=child_env(), cwd=str(BASE),
    )

    state = _migration_state()
    if state == "unknown":
        warn("До базы данных не удалось достучаться, миграции пропущены")
        return

    # Перенос данных выполняется всегда, а не внутри миграции: на этой
    # установке миграции обычно не выполняются вовсе — схему создаёт
    # create_all, и alembic сразу получает отметку «всё применено».
    # Пока перенос жил только в миграции, обновление старой базы
    # прятало накопленную переписку и теряло расписания
    transfer = subprocess.run(
        [sys.executable, "-m", "app.core.backfill"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        env=child_env(), cwd=str(BASE),
    )
    for line in (transfer.stdout or "").strip().splitlines():
        # Отчёт печатается обычным print, а рядом в тот же поток
        # пишет структурированный журнал — его строки человеку здесь
        # не нужны и только загромождают вывод
        clean = line.strip()
        if clean and "[info" not in clean and "[warning" not in clean:
            ok(clean)

    if state == "untracked":
        result = _alembic("stamp", "head")
        if result.returncode == 0:
            ok("Схема отмечена как актуальная")
        else:
            warn("Не удалось отметить версию схемы")
            say("  " + ((result.stdout or "") + (result.stderr or "")).strip()[-300:])
        return

    result = _alembic("upgrade", "head")
    if result.returncode == 0:
        ok("Схема базы данных обновлена")
        return

    output = ((result.stdout or "") + (result.stderr or "")).strip()

    # Отдельный случай: миграция создаёт то, что уже создано.
    # Так выходит, когда между обновлениями программу успели
    # запустить: create_all завёл новые таблицы сам, не тронув
    # отметку о версии. Схема при этом верна — не хватает только
    # записи о ней, и упрямо повторять upgrade бессмысленно:
    # он будет падать на том же месте при каждом обновлении
    already = ("already exists" in output.lower()
               or "duplicate column" in output.lower())
    if already:
        stamped = _alembic("stamp", "head")
        if stamped.returncode == 0:
            ok("Схема уже соответствует коду, версия отмечена")
            return

    # Не повод останавливать запуск: недостающее уже дописано выше.
    # Но знать об этом нужно — молчаливый пропуск миграции однажды
    # обернётся расхождением схемы и кода
    warn("Миграции не применились, схема достроена по месту")
    say("  " + output[-300:])


# ══════════════════════════════════════════════════════════════════
#  ЗАПУСК
# ══════════════════════════════════════════════════════════════════

def token_present(name: str) -> bool:
    env = BASE / ".env"
    if not env.exists():
        return False
    for line in env.read_text(encoding="utf-8").splitlines():
        if line.startswith(f"{name}="):
            return bool(line.split("=", 1)[1].strip())
    return False


def read_setting(name: str) -> str:
    env = BASE / ".env"
    if not env.exists():
        return ""
    for line in env.read_text(encoding="utf-8").splitlines():
        if line.startswith(f"{name}="):
            return line.split("=", 1)[1].split("#")[0].strip()
    return ""


def write_setting(name: str, value: str) -> None:
    """Меняет одну настройку в .env, не трогая остальные строки."""
    env = BASE / ".env"
    lines = env.read_text(encoding="utf-8").splitlines() if env.exists() else []
    for index, line in enumerate(lines):
        if line.startswith(f"{name}="):
            lines[index] = f"{name}={value}"
            break
    else:
        lines.append(f"{name}={value}")
    env.write_text("\n".join(lines) + "\n", encoding="utf-8")


# ══════════════════════════════════════════════════════════════════
#  ТУННЕЛЬ ДЛЯ МИНИ-ПРИЛОЖЕНИЯ
# ══════════════════════════════════════════════════════════════════
#
# Telegram открывает мини-приложение только по https и только на
# доступном из интернета адресе. Компьютер дома под это условие не
# подходит: http://localhost видит лишь он сам. Поэтому кнопка
# мини-приложения у бота просто не появляется — не из-за поломки,
# а потому что вести ей некуда.
#
# Туннель решает это за минуту: сторонняя служба выдаёт временный
# https-адрес и переправляет запросы на локальный порт. Ставить его
# автоматически здесь нельзя — скачивание и запуск чужого файла
# должен одобрить человек, — поэтому используется уже установленный.

TUNNEL_TOOLS = (
    ("cloudflared", ["cloudflared", "tunnel", "--url", "http://localhost:8000"],
     "winget install --id Cloudflare.cloudflared"),
    ("ngrok", ["ngrok", "http", "8000", "--log", "stdout",
               "--log-format", "logfmt"],
     "winget install --id Ngrok.Ngrok"),
)

# Сколько ждать адрес. Cloudflare выдаёт его за секунды, ngrok
# при первом запуске дольше — проверяет ключ и версию
TUNNEL_WAIT_SECONDS = 45

TUNNEL_URL_PATTERN = re.compile(r"https://[a-z0-9][a-z0-9.-]*\.(?:trycloudflare\.com"
                                r"|ngrok-free\.app|ngrok\.io|ngrok\.app)")


def _find_program(name: str) -> str | None:
    """
    Ищет программу так же, как её ищет человек.

    `shutil.which` смотрит только в PATH, а туннель нередко просто
    скачан и положен рядом с проектом или в «Загрузки» — в PATH его
    при этом нет, и сообщение «программа не найдена» выглядит
    неправдой: файл-то вот он.
    """
    found = shutil.which(name)
    if found:
        return found

    filename = name + (".exe" if IS_WINDOWS else "")
    places = [BASE, BASE / "tools", Path.home() / "Downloads", Path.home()]
    for place in places:
        candidate = place / filename
        if candidate.exists():
            return str(candidate)
    return None


def find_tunnel() -> tuple[str, list[str]] | None:
    for name, command, _hint in TUNNEL_TOOLS:
        program = _find_program(command[0])
        if program:
            return name, [program, *command[1:]]
    return None


def running_tunnel() -> str | None:
    """
    Адрес туннеля, поднятого вручную.

    Если человек уже запустил ngrok в соседнем окне — а это первое,
    что делают, — поднимать второй незачем: бесплатная учётная
    запись больше одного и не разрешит. ngrok держит на 4040
    описание своих туннелей, оттуда адрес и берётся.
    """
    try:
        import json
        import urllib.request

        with urllib.request.urlopen("http://127.0.0.1:4040/api/tunnels",
                                    timeout=2) as response:
            data = json.loads(response.read().decode("utf-8"))
    except Exception:
        return None

    for item in data.get("tunnels", []):
        url = item.get("public_url", "")
        if url.startswith("https://"):
            return url
    return None


def start_tunnel() -> tuple[subprocess.Popen, str] | None:
    """
    Поднимает туннель и возвращает выданный адрес.

    Читать вывод программы построчно в основном потоке — ошибка,
    которая стоила зависания: ngrok по умолчанию рисует в консоли
    свой интерфейс и в стандартный вывод не пишет ничего, поэтому
    чтение строки блокировалось навсегда, а отмерянное время
    так и не проверялось — программа висела молча.

    Теперь адрес добывается двумя способами сразу: у ngrok его
    спрашивают по локальному адресу 4040, а вывод cloudflared
    читает отдельный поток, который никого не задерживает.
    """
    found = find_tunnel()
    if found is None:
        return None

    name, command = found
    say(f"  Поднимаю туннель через {name}. Обычно это занимает секунд десять.")

    process = subprocess.Popen(
        command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf-8", errors="replace", bufsize=1,
    )

    # Вывод читается в стороне: он нужен и для поиска адреса
    # у cloudflared, и для объяснения, если запуск не удался
    collected: list[str] = []
    address: list[str] = []

    def reader() -> None:
        for line in process.stdout or []:
            collected.append(line)
            if not address:
                match = TUNNEL_URL_PATTERN.search(line)
                if match:
                    address.append(match.group(0))

    watcher = threading.Thread(target=reader, daemon=True)
    watcher.start()

    deadline = time.time() + TUNNEL_WAIT_SECONDS
    reported = 0
    while time.time() < deadline:
        if address:
            return process, address[0]

        # ngrok сообщает о своих туннелях по локальному адресу —
        # это надёжнее разбора вывода и работает при любом режиме
        live = running_tunnel()
        if live:
            return process, live

        if process.poll() is not None:
            break

        waited = int(time.time() - (deadline - TUNNEL_WAIT_SECONDS))
        if waited >= reported + 10:
            reported = waited
            say(f"  Жду адрес... {waited} с")
        time.sleep(0.5)

    process.terminate()

    # Причина почти всегда написана в выводе программы: чаще всего
    # это незарегистрированный ngrok, который без ключа не работает
    text = "".join(collected)
    if text.strip():
        say()
        warn("Туннель не поднялся. Что сказала программа:")
        for line in text.strip().splitlines()[-8:]:
            say("  " + line.strip()[:110])
        if "authtoken" in text.lower() or "ERR_NGROK_4018" in text:
            say()
            say("  ngrok требует бесплатной регистрации:")
            say("    1. зарегистрируйтесь на dashboard.ngrok.com")
            say("    2. скопируйте ключ со страницы Your Authtoken")
            say("    3. выполните: ngrok config add-authtoken ВАШ_КЛЮЧ")
    return None


def run_public() -> None:
    """
    Запуск с публичным адресом — режим, в котором работает
    мини-приложение Telegram.
    """
    step("Публичный запуск для Telegram")

    if not token_present("TELEGRAM_BOT_TOKEN"):
        die("Не задан TELEGRAM_BOT_TOKEN",
            "Получите токен у @BotFather и впишите его в файл .env:\n"
            "    TELEGRAM_BOT_TOKEN=ваш_токен")

    # Туннель, поднятый вручную, используем как есть
    process: subprocess.Popen | None = None
    url = running_tunnel()
    if url:
        ok(f"Найден уже запущенный туннель: {url}")
    else:
        tunnel = start_tunnel()
        if tunnel is None:
            hints = "\n".join(f"    {hint}" for _n, _c, hint in TUNNEL_TOOLS)
            die(
                "Не нашлась программа для туннеля",
                "Мини-приложение Telegram открывается только по https, "
                "а домашний компьютер такого адреса не имеет.\n\n"
                "  Установите одну из программ (любую) и повторите:\n"
                f"{hints}\n\n"
                "  Либо запустите туннель сами в соседнем окне:\n"
                "    ngrok http 8000\n"
                "  — программа подхватит его адрес.\n\n"
                "  Другой путь — разместить систему на сервере с доменом "
                "и вписать его адрес в PUBLIC_BASE_URL.",
            )
        process, url = tunnel
    previous = read_setting("PUBLIC_BASE_URL")
    write_setting("PUBLIC_BASE_URL", url)
    ok(f"Публичный адрес: {url}")
    say("  Этот адрес временный: при следующем запуске он изменится,")
    say("  и настройка обновится сама.\n")

    try:
        run_all()
    finally:
        # Чужой туннель не трогаем: его запускал человек, ему и решать
        if process is not None:
            process.terminate()
        # Возвращаем прежнее значение: временный адрес, оставшийся
        # в настройках после закрытия окна, ведёт в никуда, и бот
        # предлагал бы кнопку, которая не открывается
        if previous:
            write_setting("PUBLIC_BASE_URL", previous)
        say("  Работа завершена, прежний адрес возвращён")


def run_server() -> None:
    step("Сервер запускается")
    say(f"  Сайт:        {B}http://localhost:8000{X}")
    say(f"  Описание API:{B} http://localhost:8000/docs{X}")
    say(f"\n  {Y}Остановить — Ctrl+C{X}\n")
    subprocess.run([sys.executable, "-m", "uvicorn", "app.main:app",
                    "--host", "0.0.0.0", "--port", "8000"],
                   env=child_env())


def run_bot(kind: str) -> None:
    module, token, source = {
        "bot": ("app.bots.telegram_bot", "TELEGRAM_BOT_TOKEN", "@BotFather в Telegram"),
        "max": ("app.bots.max_bot", "MAX_BOT_TOKEN", "dev.max.ru, раздел «Чат-боты»"),
    }[kind]

    if not token_present(token):
        die(
            f"Не задан {token}",
            f"Получите токен: {source}\n"
            f"  Затем откройте файл .env и впишите:\n"
            f"    {token}=ваш_токен",
        )

    step(f"Запуск: {module}")
    say(f"  {Y}Остановить — Ctrl+C{X}\n")
    subprocess.run([sys.executable, "-m", module], env=child_env())


def run_all() -> None:
    """Сервер и доступные боты параллельно, в одном окне."""
    step("Запуск всех сервисов")
    processes = []

    env = child_env()
    processes.append(("Сервер", subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app",
         "--host", "0.0.0.0", "--port", "8000"], env=env)))
    say("  ✓ Сервер: http://localhost:8000")

    if token_present("TELEGRAM_BOT_TOKEN"):
        processes.append(("Telegram-бот", subprocess.Popen(
            [sys.executable, "-m", "app.bots.telegram_bot"], env=env)))
        say("  ✓ Telegram-бот")
    else:
        say("  – Telegram-бот пропущен: не задан TELEGRAM_BOT_TOKEN")

    if token_present("MAX_BOT_TOKEN"):
        processes.append(("MAX-бот", subprocess.Popen(
            [sys.executable, "-m", "app.bots.max_bot"], env=env)))
        say("  ✓ MAX-бот")
    else:
        say("  – MAX-бот пропущен: не задан MAX_BOT_TOKEN")

    processes.append(("Напоминания", subprocess.Popen(
        [sys.executable, "-m", "app.workers"], env=env)))
    say("  ✓ Напоминания и очередь сообщений")

    say(f"\n  {Y}Остановить всё — Ctrl+C{X}\n")
    try:
        processes[0][1].wait()
    except KeyboardInterrupt:
        say("\n  Останавливаю...")
    finally:
        for _name, proc in processes:
            proc.terminate()
        say("  Все процессы остановлены")


def whoami_telegram() -> None:
    """
    Спрашивает у Telegram, какому боту принадлежит токен.

    Самая частая причина отказа «не удалось подтвердить, что окно
    открыто из Telegram» — не поломка, а несовпадение: мини-приложение
    открыли у одного бота, а сервер проверяет подпись ключом другого.
    Подписи при этом не сходятся, и понять это, глядя на строку токена,
    невозможно — а по имени бота видно сразу.
    """
    token = read_setting("TELEGRAM_BOT_TOKEN")
    try:
        import json
        import urllib.request

        with urllib.request.urlopen(
            f"https://api.telegram.org/bot{token}/getMe", timeout=10
        ) as response:
            data = json.loads(response.read().decode("utf-8"))
    except Exception as exc:
        warn(f"Не удалось спросить Telegram про токен: {str(exc)[:120]}")
        return

    if not data.get("ok"):
        bad("Telegram не принял токен бота")
        say(f"  Ответ: {str(data.get('description'))[:150]}")
        say("  Возьмите свежий токен у @BotFather и впишите в .env")
        return

    bot = data.get("result", {})
    ok(f"Токен принадлежит боту @{bot.get('username')} ({bot.get('first_name')})")
    say("  Мини-приложение должно открываться именно из этого бота —")
    say("  у другого подпись не сойдётся.")


def menu() -> None:
    """
    Меню запуска.

    Живёт здесь, а не в .bat-файле, по причине сугубо практической:
    cmd читает командный файл в однобайтовой кодировке консоли, и
    русский текст внутри него либо выводится крякозябрами, либо —
    после смены кодовой страницы — разъезжается так, что интерпретатор
    теряет начало строки и ругается на обрывки собственных сообщений.
    В Python этой беды нет: вывод настроен один раз при запуске.
    """
    first = True
    while True:
        if not first:
            say()
            say(f"{B}{C}  ФА Студент{X}")
            say(f"  {LINE * 46}")
        first = False
        say()
        say(f"    {B}1{X}  Запустить с мини-приложением Telegram")
        say("       временный https-адрес, нужен cloudflared или ngrok")
        say()
        say(f"    {B}2{X}  Запустить всё локально      сайт, боты, рассылки")
        say(f"    {B}3{X}  Только сайт                 http://localhost:8000")
        say(f"    {B}4{X}  Только Telegram-бот")
        say(f"    {B}5{X}  Только MAX-бот")
        say()
        say(f"    {B}6{X}  Проверить установку")
        say(f"    {B}7{X}  Обновить после изменений в коде")
        say(f"    {B}8{X}  Открыть файл настроек .env")
        say()
        say(f"    {B}9{X}  Группы и пароли")
        say(f"    {B}10{X} Отчёт для разработчика   сохранит в ошибка.log и откроет")
        say()
        say(f"    {B}0{X}  Выход")
        say()

        try:
            choice = input("  Что запустить? [1]: ").strip() or "1"
        except KeyboardInterrupt:
            return
        except EOFError:
            # Ввод недоступен — окно закрылось бы мгновенно и молча,
            # а человек увидел бы только мелькнувшую консоль.
            # Так выглядит запуск не из проводника, а, например,
            # из редактора, где ввод перенаправлен
            say()
            bad("Не удалось прочитать ввод с клавиатуры")
            say("\n  Меню работает только в обычном окне консоли.")
            say("  Запустите ЗАПУСТИТЬ.bat двойным щелчком из папки")
            say("  с программой — или задайте действие сразу:")
            say("    run.py all      сайт и боты")
            say("    run.py public   то же плюс адрес для Telegram")
            say("    run.py check    самопроверка\n")
            sys.exit(2)

        if choice == "0":
            return

        try:
            if choice == "1":
                _prepare(with_bots=True)
                run_public()
            elif choice == "2":
                _prepare(with_bots=True)
                run_all()
            elif choice == "3":
                _prepare(with_bots=False)
                run_server()
            elif choice in ("4", "5"):
                _prepare(with_bots=True)
                run_bot("bot" if choice == "4" else "max")
            elif choice == "6":
                check()
            elif choice == "7":
                _prepare(with_bots=True)
                prepare_database()
                apply_migrations()
                ok("Обновление завершено")
                warn("Если программа сейчас запущена в другом окне — "
                     "перезапустите её")
            elif choice == "8":
                open_settings()
            elif choice == "9":
                passwords_menu()
            elif choice == "10":
                diagnostics_report()
            else:
                continue
        except KeyboardInterrupt:
            say("\n  Остановлено")
        except SystemExit:
            raise
        except Exception as exc:
            # Сбой одного пункта не должен закрывать окно: человек
            # прочитает, что случилось, и попробует другой
            say()
            bad(f"Не получилось: {exc}")
            say("  Подробности — в отчёте ПРОВЕРКА.bat")

        say()
        try:
            input("  Enter — вернуться в меню...")
        except KeyboardInterrupt:
            return
        except EOFError:
            return


def _manage(*args: str) -> int:
    """Запускает служебную команду и показывает её вывод как есть."""
    return subprocess.run([sys.executable, "manage.py", *args],
                          env=child_env(), cwd=str(BASE)).returncode


def groups_summary() -> None:
    """
    Короткая сводка по группам и паролям.

    Отвечает на вопрос, с которого начинается работа: сколько групп
    заведено, у скольких есть пароли и — главное — сколько таких,
    чей пароль выпущен, но никому не достался. Последнее незаметно
    и обиднее всего: войти в такую группу невозможно, а выглядит
    она полностью настроенной.
    """
    probe = (
        "from app.core.database import SessionLocal\n"
        "from app.models import Group, User\n"
        "db = SessionLocal()\n"
        "total = db.query(Group).filter(Group.is_active == True).count()\n"
        "with_ruz = db.query(Group).filter(Group.ruz_id.isnot(None),\n"
        "                                  Group.ruz_id != '').count()\n"
        "with_pass = db.query(Group).filter(\n"
        "    Group.editor_password_hash.isnot(None)).count()\n"
        "lost = db.query(Group).filter(\n"
        "    Group.editor_password_hash.isnot(None),\n"
        "    Group.passwords_exported_at.is_(None)).count()\n"
        "teachers = db.query(User).filter(User.ruz_teacher_id.isnot(None),\n"
        "                                 User.ruz_teacher_id != '').count()\n"
        "temp = db.query(User).filter(User.password_is_temporary == True).count()\n"
        "print(f'{total}|{with_ruz}|{with_pass}|{lost}|{teachers}|{temp}')\n"
        "db.close()\n"
    )
    result = subprocess.run([sys.executable, "-c", probe],
                            capture_output=True, text=True, encoding="utf-8",
                            errors="replace", env=child_env(), cwd=str(BASE))
    line = (result.stdout or "").strip().splitlines()
    if not line or "|" not in line[-1]:
        warn("Не удалось прочитать сведения из базы")
        return

    total, with_ruz, with_pass, lost, teachers, temp = line[-1].split("|")
    say()
    say(f"  Групп в системе:           {total}")
    say(f"  Из них с кодом расписания: {with_ruz}")
    say(f"  С паролем старосты:        {with_pass}")
    if int(lost):
        warn(f"Пароль выпущен, но не выгружен: {lost}")
        say("  В такую группу войти нельзя: открытый пароль нигде")
        say("  не сохранился. Лечится пунктом 3.")
    say(f"  Преподавателей:            {teachers} "
        f"(с временным паролем: {temp})")


def passwords_menu() -> None:
    """
    Группы и пароли.

    Пароль старосты — единственное, что осталось за паролем, и
    выпускается он не поштучно, а разом: группы приезжают из
    расписания сотнями. Открытый текст пароля существует ровно один
    раз — в таблице выгрузки; в базе от него остаётся необратимый
    отпечаток. Потерянную таблицу восстановить нельзя, можно только
    выпустить пароли заново.
    """
    while True:
        step("Группы и пароли")
        groups_summary()
        say()
        say(f"    {B}1{X}  Загрузить группы из расписания")
        say("       новым группам выпускаются пароли, таблица —")
        say("       в папке data/ruz_sync")
        say()
        say(f"    {B}2{X}  Проверить полноту поиска групп")
        say(f"    {B}3{X}  Выдать пароли тем, у кого они потерялись")
        say(f"    {B}4{X}  Перевыпустить пароли всем группам")
        say(f"    {B}5{X}  Пароли преподавателей")
        say()
        say(f"    {B}6{X}  Открыть папку с таблицами паролей")
        say(f"    {B}7{X}  Применить пароли, исправленные в таблице")
        say("       поменяли пароль в файле — станет действующим")
        say()
        say(f"    {B}8{X}  Пароль одной группе")
        say("       не нашли пароль в старых таблицах — выпустит новый")
        say("       сразу для одной группы, остальных не тронет")
        say()
        say(f"    {B}9{X}  Убрать записи-мусор")
        say("       дисциплины и модули из выдачи расписания — это не")
        say("       группы; спросит подтверждение, занятые не тронет")
        say()
        say(f"    {B}10{X} Завести сотрудника (роль на сайте и в боте)")
        say("       завкафедрой, администратор, преподаватель с личным")
        say("       входом — логин и пароль печатаются один раз")
        say()
        say(f"    {B}0{X}  Назад")
        say()

        try:
            choice = input("  Что сделать? [0]: ").strip() or "0"
        except (EOFError, KeyboardInterrupt):
            return
        if choice == "0":
            return

        if choice == "1":
            warn("Запрос идёт к ruz.fa.ru и занимает несколько минут")
            _manage("sync-ruz")
        elif choice == "2":
            _manage("ruz-coverage")
        elif choice == "3":
            # Самый нужный пункт: группы есть, хеши есть, а войти
            # некому — открытый пароль не успел попасть в файл
            _manage("reissue-lost", "--out", "пароли_восстановленные.xlsx")
        elif choice == "4":
            warn("Прежние пароли перестанут работать сразу")
            _manage("export-passwords", "--out", "пароли_все.xlsx")
        elif choice == "5":
            _manage("list-users", "--role", "teacher", "--limit", "20")
            say()
            say("  Пароли преподавателей выпускаются вместе с загрузкой")
            say("  групп (пункт 1) и попадают в ту же таблицу.")
        elif choice == "6":
            open_folder(passwords_dir())
        elif choice == "7":
            apply_passwords()
        elif choice == "8":
            single_group_password()
        elif choice == "9":
            _manage("clean-groups")
        elif choice == "10":
            create_staff_account()
        else:
            continue

        say()
        with contextlib.suppress(EOFError, KeyboardInterrupt):
            input("  Enter — вернуться...")


def passwords_dir() -> Path:
    """Папка с таблицами паролей — та же, что у синхронизации."""
    configured = read_setting("RUZ_SYNC_EXPORT_DIR") or "./data/passwords"
    path = Path(configured)
    if not path.is_absolute():
        path = BASE / configured.lstrip("./")
    return path


def apply_passwords() -> None:
    """
    Применяет пароли, исправленные прямо в таблице.

    Файл выбирается из списка: набирать путь к файлу с русским
    именем в консоли — занятие, на котором обычно и заканчивается
    попытка что-то поправить.
    """
    folder = passwords_dir()
    folder.mkdir(parents=True, exist_ok=True)
    files = sorted(folder.glob("*.xlsx"), key=lambda p: p.stat().st_mtime,
                   reverse=True)[:9]

    if not files:
        warn(f"В папке {folder} нет таблиц")
        say("  Таблица появляется при любом выпуске паролей —")
        say("  например, после загрузки групп (пункт 1).")
        return

    say()
    say("  Какую таблицу применить:")
    for index, path in enumerate(files, 1):
        moment = datetime.fromtimestamp(path.stat().st_mtime)
        say(f"    {B}{index}{X}  {path.name}   ({moment:%d.%m %H:%M})")
    say(f"    {B}0{X}  Отмена")
    say()

    try:
        choice = input("  Номер файла [0]: ").strip() or "0"
    except (EOFError, KeyboardInterrupt):
        return
    if not choice.isdigit() or not (1 <= int(choice) <= len(files)):
        return

    chosen = files[int(choice) - 1]
    say()
    warn("Пароли из таблицы станут действующими, прежние перестанут работать")
    try:
        confirm = input("  Продолжить? [y/N]: ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        return
    if confirm not in ("y", "yes", "да"):
        say("  Отменено")
        return

    _manage("apply-passwords", str(chosen), "--yes")


def single_group_password() -> None:
    """
    Пароль старосты для одной группы.

    Пункт для самого частого практического случая: пароль группы
    потерян или не нашёлся в старых таблицах выгрузки (а найти его
    там непросто — файлов в data/ruz_sync за время работы копится
    много, и без этого пункта единственный способ был лезть
    в документацию за именем команды set-group-password). Выпускает
    новый пароль сразу, печатает его на экране и кладёт в таблицу —
    остальные группы при этом не трогает.
    """
    say()
    try:
        name = input("  Название группы (например, БАиА25-1): ").strip()
    except (EOFError, KeyboardInterrupt):
        return
    if not name:
        return

    warn(f"Прежний пароль группы «{name}» перестанет работать сразу")
    try:
        confirm = input("  Продолжить? [y/N]: ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        return
    if confirm not in ("y", "yes", "да"):
        say("  Отменено")
        return

    code = _manage("set-group-password", name)
    if code != 0:
        # Самая частая причина отказа — опечатка в названии, а не
        # действительно новая группа, поэтому создание не по умолчанию
        say()
        try:
            create = input(
                f"  Группы «{name}» нет в системе. Завести новую? [y/N]: "
            ).strip().lower()
        except (EOFError, KeyboardInterrupt):
            return
        if create in ("y", "yes", "да"):
            _manage("set-group-password", name, "--create")


def create_staff_account() -> None:
    """
    Заводит сотрудника с ролью — завкафедрой, администратора или
    преподавателя с отдельным входом (не через пароль группы).

    Такой аккаунт работает и на сайте, и в боте: в боте — командой
    /login (логин и пароль через пробел), а не /editor — тот принимает
    только пароль группы или общий пароль администратора из .env.
    """
    say()
    say("  Роль:")
    say(f"    {B}1{X}  Завкафедрой (dept_admin)   свои группы и преподаватели")
    say(f"    {B}2{X}  Администратор факультета (faculty_admin)")
    say(f"    {B}3{X}  Администратор системы (superadmin)   полный доступ")
    say(f"    {B}4{X}  Преподаватель (teacher)   отдельный вход без расписания")
    say()
    try:
        role_choice = input("  Роль [1]: ").strip() or "1"
    except (EOFError, KeyboardInterrupt):
        return
    role = {
        "1": "dept_admin", "2": "faculty_admin",
        "3": "superadmin", "4": "teacher",
    }.get(role_choice)
    if not role:
        return

    say()
    try:
        login = input("  Логин (латиницей, например ivanov): ").strip()
    except (EOFError, KeyboardInterrupt):
        return
    if not login:
        return
    try:
        name = input("  Имя (для отображения, необязательно): ").strip()
    except (EOFError, KeyboardInterrupt):
        return

    args = ["create-admin", "--login", login, "--role", role]
    if name:
        args += ["--name", name]
    code = _manage(*args)
    if code == 0:
        say()
        say("  Готово. В боте (Telegram или MAX) этот человек вводит:")
        say(f"    {B}/login {login} <пароль>{X}")
        say("  Пароль виден только что выше — сохраните его сейчас, повторно")
        say("  узнать нельзя, только выпустить новый той же командой.")


def open_folder(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    try:
        if IS_WINDOWS:
            os.startfile(str(path))  # noqa: S606
        else:
            subprocess.run(["xdg-open", str(path)], check=False)
        ok(f"Открыта папка: {path}")
    except Exception:
        say(f"  Папка: {path}")


def _prepare(with_bots: bool) -> None:
    """Общая подготовка перед любым запуском из меню."""
    step("Проверка окружения")
    check_python()
    install_dependencies(with_bots=with_bots)
    create_env()
    build_ui()


def open_settings() -> None:
    """Открывает .env в текстовом редакторе."""
    env = BASE / ".env"
    if not env.exists():
        warn("Файла .env нет — сначала выполните установку")
        return
    try:
        if IS_WINDOWS:
            os.startfile(str(env))  # noqa: S606
        else:
            subprocess.run(["xdg-open", str(env)], check=False)
        ok("Файл настроек открыт")
    except Exception:
        say(f"  Откройте вручную: {env}")


def check() -> None:
    """
    Самопроверка установки.

    Отвечает на вопрос «почему не работает» до того, как он задан:
    большинство обращений — это незаполненный токен, старый
    интерфейс в web/ или база, до которой не дошли миграции.
    Каждая строка проверки — реальная причина из практики.
    """
    step("Самопроверка")
    problems = 0

    # Какой именно интерпретатор работает: на машине их обычно
    # несколько, и «у меня не ставится библиотека» чаще всего
    # означает, что ставили её в другой
    ok(f"Python {sys.version_info.major}.{sys.version_info.minor}: {sys.executable}")

    # Заглушка магазина приложений: в PATH она стоит раньше
    # настоящего Python и на «python» отзывается первой, ничего
    # при этом не исполняя
    if "windowsapps" in sys.executable.lower():
        bad("Это заглушка магазина приложений, а не Python")
        say("  Отключите её: Параметры → Приложения → "
            "Дополнительные параметры → Псевдонимы выполнения,")
        say("  выключите python.exe и python3.exe.")
        problems += 1

    env = BASE / ".env"
    if env.exists():
        ok("Файл .env на месте")
    else:
        bad("Нет файла .env — запустите установку")
        problems += 1

    database = BASE / "data" / "fa_student.db"
    if database.exists():
        ok(f"База данных: {database.stat().st_size // 1024} КБ")
    else:
        warn("База ещё не создана — она появится при первом запуске")

    built = BASE / "ui" / "index.html"
    served = BASE / "web" / "index.html"
    if not served.exists():
        bad("web/index.html отсутствует — сайт открываться не будет")
        problems += 1
    elif built.exists() and built.read_bytes() != served.read_bytes():
        # Именно этим объясняется «я всё поправил, а в браузере старое»
        warn("Интерфейс в web/ отличается от собранного — нужна пересборка")
        say("  Запустите обновление (ОБНОВИТЬ.bat) или python run.py update")
        problems += 1
    else:
        ok("Интерфейс актуален")

    for name, source in (("TELEGRAM_BOT_TOKEN", "@BotFather в Telegram"),
                         ("MAX_BOT_TOKEN", "dev.max.ru, раздел «Чат-боты»")):
        if token_present(name):
            ok(f"{name} задан")
        else:
            warn(f"{name} не задан — этот бот не запустится ({source})")

    if token_present("TELEGRAM_BOT_TOKEN"):
        whoami_telegram()

    public = read_setting("PUBLIC_BASE_URL")
    host = public.split("//")[-1].split("/")[0].lower()
    local = host.startswith(("localhost", "127.", "0.0.0.0"))  # noqa: S104

    if public.startswith("https://") and not local:
        ok(f"Мини-приложение откроется: {public}")
    else:
        # Ровно эта строка объясняет жалобу «мини-приложение
        # не запускается»: бот не создаёт кнопку, потому что вести
        # ей некуда — Telegram не открывает http и не ходит
        # на localhost
        warn("Мини-приложение Telegram работать не будет")
        say(f"  Сейчас PUBLIC_BASE_URL={public or 'не задан'}")
        say("  Telegram открывает мини-приложения только по https")
        say("  и только на адресах, видимых из интернета.")
        live = running_tunnel()
        tunnel = find_tunnel()
        if live:
            say(f"  Туннель уже работает: {live}")
            say("  Запустите пункт 1 в меню — адрес подхватится сам.")
        elif tunnel:
            say(f"  Программа для туннеля найдена ({tunnel[0]}) — "
                f"запустите пункт 1 в меню.")
        else:
            say("  Установите туннель и запускайте пункт 1 в меню:")
            for _n, _c, hint in TUNNEL_TOOLS:
                say(f"    {hint}")

    say()
    if problems:
        bad(f"Замечаний, требующих внимания: {problems}")
    else:
        ok("Всё на месте")


def diagnostics_report() -> None:
    """
    Полная диагностика в файл — раньше это делал ПРОВЕРКА.bat.

    В отличие от самопроверки на экране (пункт 6), здесь сведения
    остаются в файле: их удобно приложить к сообщению об ошибке,
    а не пересказывать по памяти то, что промелькнуло в окне
    и уже прокручено вверх. Заодно ловит случай, когда python
    в PATH — не тот, что нужен: раньше это была частая причина
    «библиотека не ставится», и без явного `where python` рядом
    с рабочим интерпретатором её было не видно.
    """
    step("Полная диагностика")
    lines: list[str] = []

    def record(*parts) -> None:
        lines.append(" ".join(str(p) for p in parts) if parts else "")

    record("Отчёт о проверке")
    record("=" * 40)
    record(datetime.now().strftime("%d.%m.%Y %H:%M:%S"))
    record()
    record("Папка:", BASE)
    record()

    if IS_WINDOWS:
        record("Что находится в PATH под именем python:")
        try:
            where = subprocess.run(["where", "python"], capture_output=True,
                                   text=True, encoding="utf-8", errors="replace")
            record((where.stdout or where.stderr or "(не найдено)").strip())
        except Exception as exc:
            record(f"(не удалось спросить: {exc})")
        record()

        record("Версии, известные launcher'у py:")
        try:
            pyver = subprocess.run(["py", "-0p"], capture_output=True,
                                   text=True, encoding="utf-8", errors="replace")
            record((pyver.stdout or pyver.stderr or "(команда py недоступна)").strip())
        except Exception as exc:
            record(f"(команда py недоступна: {exc})")
        record()

    record(f"Используемый интерпретатор: {sys.executable}")
    record(f"Версия: {sys.version}")
    record()

    record("Проверка установки:")
    record("-" * 40)
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        try:
            check()
        except Exception as exc:
            print(f"Проверка прервалась: {exc}")
    record(buffer.getvalue().rstrip())

    log_path = BASE / "ошибка.log"
    log_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    ok(f"Отчёт сохранён: {log_path.name}")

    try:
        if IS_WINDOWS:
            os.startfile(str(log_path))  # noqa: S606
        else:
            subprocess.run(["xdg-open", str(log_path)], check=False)
        ok("Файл открыт")
    except Exception:
        say(f"  Откройте вручную: {log_path}")


def reset() -> None:
    step("Удаление базы данных")
    removed = 0
    for pattern in ("data/fa_student.db*", "data/*.db"):
        for f in BASE.glob(pattern):
            f.unlink()
            removed += 1
    ok(f"Удалено файлов: {removed}")
    say("\n  Запустите «python run.py» для повторной настройки")


# ══════════════════════════════════════════════════════════════════

def main() -> None:
    command = sys.argv[1].lower() if len(sys.argv) > 1 else "server"

    say()
    say(f"{B}{C}  ФА Студент{X}")
    say("  Финансовый университет при Правительстве РФ")
    say(f"  {LINE * 44}")

    if command == "reset":
        reset()
        return

    if command == "check":
        check()
        return

    if command == "menu":
        menu()
        return

    step("Проверка окружения")
    check_python()
    install_dependencies(with_bots=command in ("bot", "all", "update"))
    create_env()
    build_ui()

    step("Подготовка базы данных")
    prepare_database()
    apply_migrations()

    if command in ("setup", "update"):
        say()
        ok("Подготовка завершена" if command == "setup" else "Обновление завершено")
        if command == "update":
            # Страницу сервер отдаёт с диска, а свой код держит
            # в памяти. Поэтому после обновления интерфейс выглядит
            # новым, а отвечает ему прежний сервер: новые разделы
            # он не знает, и в приложении это выглядит ошибкой
            say()
            warn("Перезапустите программу, если она была запущена")
            say("  Иначе новый экран будет обращаться к старому серверу.")
        say("\n  Дальше:")
        say("    python run.py        запустить сайт")
        say("    python run.py bot    запустить Telegram-бота")
        say("    python run.py all    запустить всё сразу\n")
        return

    if command == "public":
        run_public()
    elif command in ("bot", "max"):
        run_bot(command)
    elif command == "all":
        run_all()
    else:
        run_server()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        say("\n  Остановлено")
    except Exception as exc:
        die(f"Непредвиденная ошибка: {exc}",
            "Сообщите разработчику текст ошибки выше")
