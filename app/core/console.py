"""
app/core/console.py — совместимый вывод в консоль.

Консоль Windows по умолчанию работает в кодировке cp1251, которая
не содержит символов «✓», «✗», «━» и подобных. Попытка их напечатать
завершает программу ошибкой UnicodeEncodeError.

Модуль решает это двумя способами: сначала пробует перевести вывод
в UTF-8, а если консоль этого не поддерживает — подставляет
равнозначные символы из доступного набора.
"""

from __future__ import annotations

import contextlib
import os
import sys

# ── Подготовка потоков вывода ─────────────────────────────────────

def _prepare_streams() -> bool:
    """
    Переводит стандартные потоки в UTF-8.
    Возвращает True, если вывод юникода безопасен.
    """
    # На Windows пытаемся переключить кодовую страницу консоли на UTF-8
    if sys.platform == "win32":
        try:
            import ctypes

            ctypes.windll.kernel32.SetConsoleOutputCP(65001)
            ctypes.windll.kernel32.SetConsoleCP(65001)
        except Exception:
            pass

    ok = True
    for stream in (sys.stdout, sys.stderr):
        if stream is None:
            continue
        try:
            # Python 3.7+: смена кодировки уже открытого потока.
            # errors="replace" гарантирует, что программа не упадёт,
            # даже если какой-то символ всё же не поддерживается.
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            encoding = (getattr(stream, "encoding", "") or "").lower()
            if encoding not in ("utf-8", "utf8", "cp65001"):
                ok = False
    return ok


def _can_print_unicode() -> bool:
    """Проверяет, действительно ли консоль принимает нужные символы."""
    if os.environ.get("FA_ASCII_OUTPUT"):
        return False
    encoding = (getattr(sys.stdout, "encoding", "") or "ascii").lower()
    if encoding in ("utf-8", "utf8", "cp65001"):
        return True
    try:
        "✓ ✗ ━ ▪".encode(encoding)
        return True
    except (UnicodeEncodeError, LookupError):
        return False


_prepare_streams()
UNICODE_OK = _can_print_unicode()


# ── Символы ───────────────────────────────────────────────────────

if UNICODE_OK:
    OK_MARK, FAIL_MARK, WARN_MARK, INFO_MARK = "✓", "✗", "!", "·"
    RULE, THIN, BULLET, ARROW = "━", "─", "▪", "→"
else:
    # Набор, доступный в cp1251 и cp866
    OK_MARK, FAIL_MARK, WARN_MARK, INFO_MARK = "[OK]", "[X]", "[!]", "-"
    RULE, THIN, BULLET, ARROW = "=", "-", "*", "->"


# ── Цвета ─────────────────────────────────────────────────────────

def _colors_supported() -> bool:
    if os.environ.get("NO_COLOR") or not sys.stdout.isatty():
        return False
    if sys.platform == "win32":
        try:
            import ctypes

            handle = ctypes.windll.kernel32.GetStdHandle(-11)
            mode = ctypes.c_ulong()
            ctypes.windll.kernel32.GetConsoleMode(handle, ctypes.byref(mode))
            # ENABLE_VIRTUAL_TERMINAL_PROCESSING
            ctypes.windll.kernel32.SetConsoleMode(handle, mode.value | 4)
            return True
        except Exception:
            return False
    return True


COLOR_OK = _colors_supported()

GREEN  = "\033[92m" if COLOR_OK else ""
RED    = "\033[91m" if COLOR_OK else ""
YELLOW = "\033[93m" if COLOR_OK else ""
CYAN   = "\033[96m" if COLOR_OK else ""
BOLD   = "\033[1m"  if COLOR_OK else ""
RESET  = "\033[0m"  if COLOR_OK else ""


# ── Печать ────────────────────────────────────────────────────────

def safe_print(*parts, **kwargs) -> None:
    """
    Печатает текст, не роняя программу из-за неподдерживаемых символов.
    Последняя линия обороны, если что-то прошло мимо проверок выше.
    """
    text = " ".join(str(p) for p in parts)
    try:
        print(text, **kwargs)
    except UnicodeEncodeError:
        encoding = (getattr(sys.stdout, "encoding", "") or "ascii")
        print(text.encode(encoding, errors="replace").decode(encoding), **kwargs)


def ok(message: str) -> None:
    safe_print(f"{GREEN}{OK_MARK}{RESET} {message}")


def fail(message: str) -> None:
    safe_print(f"{RED}{FAIL_MARK}{RESET} {message}")


def warn(message: str) -> None:
    safe_print(f"{YELLOW}{WARN_MARK}{RESET} {message}")


def info(message: str) -> None:
    safe_print(f"  {message}")


class Progress:
    """
    Показывает ход долгой операции одной перезаписываемой строкой.

    Молчание — не безобидная мелочь. Перевыпуск паролей считает
    сотни хешей Argon2 по девяносто миллисекунд каждый, опрос
    преподавателей делает сотни запросов к чужому сервису: минуты
    без единого знака. Человек решает, что программа зависла, и жмёт
    Ctrl+C — а именно прерывание и уничтожает выданные пароли.

    Вывод идёт возвратом каретки, чтобы не разматывать экран
    на сотни строк. Если вывод перенаправлен в файл, возврат каретки
    там бесполезен, поэтому пишется только начало и конец.
    """

    def __init__(self, total: int, title: str = "", every: int = 10) -> None:
        self.total = max(total, 1)
        self.title = title
        self.every = max(every, 1)
        self.done = 0
        try:
            self._live = bool(sys.stdout.isatty())
        except Exception:
            self._live = False
        # Когда вывод перенаправлен, перезаписывать строку бессмысленно:
        # в файле останется каша из возвратов каретки. Пишем один раз
        if title and not self._live:
            with contextlib.suppress(Exception):
                safe_print(f"  {title}: {total}…")

    def step(self, count: int = 1) -> None:
        self.done += count
        if self.done % self.every and self.done < self.total:
            return
        if not self._live:
            return
        share = int(self.done * 100 / self.total)
        line = f"  {self.title}: {self.done} из {self.total} ({share}%)"
        with contextlib.suppress(Exception):
            print(f"\r{line}   ", end="", flush=True)

    def finish(self, message: str = "") -> None:
        if self._live:
            with contextlib.suppress(Exception):
                print("\r" + " " * 70 + "\r", end="", flush=True)
        if message:
            ok(message)


def header(message: str) -> None:
    safe_print(f"\n{BOLD}{CYAN}{message}{RESET}")
    safe_print(THIN * min(len(message) + 2, 60))


def field(label: str, value) -> None:
    safe_print(f"  {label:22} {BOLD}{value}{RESET}")


def subprocess_env() -> dict:
    """
    Окружение для дочерних процессов Python.
    Без PYTHONIOENCODING дочерний процесс на Windows унаследует
    cp1251 и упадёт на первом же символе «✓».
    """
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    if not UNICODE_OK:
        env["FA_ASCII_OUTPUT"] = "1"
    return env
