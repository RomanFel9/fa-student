"""
Тесты совместимого вывода.

Консоль Windows работает в cp1251 и не содержит символов «✓», «✗», «━».
Попытка их напечатать завершает программу ошибкой UnicodeEncodeError —
именно так падала подготовка базы данных при первом запуске.
"""
import io
import subprocess
import sys
from pathlib import Path

import pytest

from app.core import console as C


class TestSymbols:
    def test_unicode_symbols_when_supported(self, monkeypatch):
        monkeypatch.setattr(C, "UNICODE_OK", True)
        assert C.OK_MARK in ("✓", "[OK]")

    def test_ascii_symbols_encode_in_cp1251(self):
        """Запасной набор должен помещаться в кодировку консоли Windows."""
        for symbol in ("[OK]", "[X]", "[!]", "=", "-", "*", "->"):
            symbol.encode("cp1251")   # не должно поднять исключение

    def test_all_symbols_defined(self):
        for name in ("OK_MARK", "FAIL_MARK", "WARN_MARK",
                     "RULE", "THIN", "BULLET", "ARROW"):
            assert getattr(C, name), f"символ {name} не задан"


class TestSafePrint:
    def test_prints_normally(self, capsys):
        C.safe_print("обычный текст")
        assert "обычный текст" in capsys.readouterr().out

    def test_survives_unsupported_symbol(self, monkeypatch, capsys):
        """
        Главная проверка: программа не должна падать, даже если
        какой-то символ не помещается в кодировку консоли.
        """
        class NarrowStream(io.StringIO):
            encoding = "cp1251"

            def write(self, text):
                text.encode("cp1251")   # поднимет UnicodeEncodeError на «✓»
                return super().write(text)

        monkeypatch.setattr(sys, "stdout", NarrowStream())
        C.safe_print("Готово ✓ ━ ▪")   # не должно поднять исключение

    def test_helpers_do_not_raise(self, capsys):
        C.ok("успех")
        C.fail("ошибка")
        C.warn("предупреждение")
        C.header("Заголовок")
        C.field("Поле", "значение")
        assert capsys.readouterr().out


class TestSubprocessEnvironment:
    def test_forces_utf8(self):
        """
        Без этого дочерний процесс на Windows унаследует cp1251
        и упадёт на первом же символе «✓».
        """
        env = C.subprocess_env()
        assert env["PYTHONIOENCODING"] == "utf-8"
        assert env["PYTHONUTF8"] == "1"

    def test_passes_ascii_mode_down(self, monkeypatch):
        monkeypatch.setattr(C, "UNICODE_OK", False)
        assert C.subprocess_env().get("FA_ASCII_OUTPUT") == "1"


class TestRealScripts:
    """Скрипты запускаются в имитации консоли Windows."""

    BASE = Path(__file__).resolve().parent.parent

    def _run(self, args, env_extra):
        import os

        env = os.environ.copy()
        env.update(env_extra)
        return subprocess.run(
            [sys.executable, *args],
            cwd=self.BASE, capture_output=True, text=True,
            encoding="utf-8", errors="replace", env=env, timeout=90,
        )

    @pytest.mark.parametrize("encoding_env", [
        {"PYTHONIOENCODING": "cp1251", "FA_ASCII_OUTPUT": "1"},
        {"PYTHONIOENCODING": "cp866", "FA_ASCII_OUTPUT": "1"},
        {"PYTHONIOENCODING": "utf-8"},
    ])
    def test_manage_check_survives(self, encoding_env, tmp_path):
        env = dict(encoding_env)
        env["DATABASE_URL"] = f"sqlite:///{tmp_path / 'проверка.db'}"
        result = self._run(["manage.py", "check"], env)
        assert "UnicodeEncodeError" not in result.stderr, (
            "скрипт упал из-за кодировки консоли"
        )

    def test_run_setup_survives_cp1251(self, tmp_path):
        env = {
            "PYTHONIOENCODING": "cp1251",
            "FA_ASCII_OUTPUT": "1",
            "DATABASE_URL": f"sqlite:///{tmp_path / 'настройка.db'}",
        }
        result = self._run(["run.py", "setup"], env)
        assert "UnicodeEncodeError" not in result.stderr
        assert "charmap" not in result.stderr


class TestRunScriptIsolation:
    """
    run.py запускается до установки библиотек, поэтому не должен
    зависеть от кода приложения. Ранее он импортировал app.core.console,
    а при сбое импорта переходил на запасной вариант с ошибкой,
    которая приводила к бесконечной рекурсии.
    """

    BASE = Path(__file__).resolve().parent.parent

    def test_does_not_import_app_package(self):
        source = (self.BASE / "run.py").read_text(encoding="utf-8")
        for forbidden in ("from app.core import", "from app import",
                          "import app."):
            assert forbidden not in source, (
                f"run.py импортирует {forbidden} — он должен работать "
                f"до установки библиотек"
            )

    def test_output_helper_has_no_recursion(self):
        """
        Функция вывода не должна вызывать саму себя: такая ошибка
        завершалась переполнением стека вместо запуска программы.
        """
        source = (self.BASE / "run.py").read_text(encoding="utf-8")
        start = source.index("def say(")
        end = source.index("\ndef ", start + 10)
        body = source[start:end]
        assert "say(" not in body[body.index(":") :], (
            "функция say вызывает саму себя — это приведёт к рекурсии"
        )

    def test_runs_without_app_package(self, tmp_path):
        """Копируем только run.py — без остального проекта."""
        import os
        import shutil

        isolated = tmp_path / "изолированно"
        isolated.mkdir()
        shutil.copy(self.BASE / "run.py", isolated / "run.py")

        env = os.environ.copy()
        env.update({"PYTHONIOENCODING": "cp1251", "FA_ASCII_OUTPUT": "1"})

        result = subprocess.run(
            [sys.executable, "run.py", "setup"],
            cwd=isolated, capture_output=True, text=True,
            encoding="utf-8", errors="replace", env=env, timeout=90,
        )
        assert "RecursionError" not in result.stderr
        assert "UnicodeEncodeError" not in result.stderr
        assert "Python" in result.stdout

    def test_ascii_mode_avoids_unicode_separators(self, tmp_path):
        """В режиме ASCII не должно остаться юникодных символов оформления."""
        import os
        import shutil

        isolated = tmp_path / "ascii"
        isolated.mkdir()
        shutil.copy(self.BASE / "run.py", isolated / "run.py")

        env = os.environ.copy()
        env.update({"PYTHONIOENCODING": "cp1251", "FA_ASCII_OUTPUT": "1"})
        result = subprocess.run(
            [sys.executable, "run.py", "setup"],
            cwd=isolated, capture_output=True, text=True,
            encoding="utf-8", errors="replace", env=env, timeout=90,
        )
        for symbol in ("✓", "✗", "━", "─", "▪"):
            assert symbol not in result.stdout, (
                f"символ {symbol} не поместится в cp1251"
            )
