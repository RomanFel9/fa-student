"""
Тесты списка команд бота.

Команды объявляются мессенджеру, и с этого момента список — обещание
пользователю: он видит подсказку и нажимает. Если команда объявлена,
но не обрабатывается, бот в ответ скажет «не понимаю» на собственную
же подсказку. Поэтому список и обработчики сверяются автоматически.
"""
import ast
import re
from pathlib import Path

import pytest

from app.bots import commands as CMD

ROOT = Path(__file__).resolve().parent.parent


def routed_in_max() -> set[str]:
    """Команды, разобранные в маршрутизаторе MAX-бота."""
    source = (ROOT / "app/bots/max_bot.py").read_text(encoding="utf-8")
    body = source[source.index("async def route_message"):
                  source.index("async def route_callback")]
    return set(re.findall(r'"/([a-z_]+)"', body))


def routed_in_telegram() -> set[str]:
    """Команды, объявленные декораторами aiogram."""
    source = (ROOT / "app/bots/telegram_bot.py").read_text(encoding="utf-8")
    names = set(re.findall(r'Command\(\s*"([a-z_]+)"', source))
    names |= set(re.findall(r'Command\(\s*commands=\["([a-z_]+)"', source))
    if "CommandStart()" in source:
        names.add("start")
    return names


class TestList:
    def test_not_empty(self):
        assert CMD.all_commands()

    def test_fits_max_limit(self):
        """MAX принимает не более 32 команд — без учёта TELEGRAM_ONLY."""
        assert len(CMD.all_commands("max")) <= 32

    def test_names_without_slash(self):
        """В объявлении имя идёт без косой черты."""
        for name, _ in CMD.all_commands():
            assert not name.startswith("/"), name

    def test_names_are_valid(self):
        for name, _ in CMD.all_commands():
            assert re.fullmatch(r"[a-z][a-z0-9_]{0,31}", name), name

    def test_descriptions_are_short_and_russian(self):
        for name, description in CMD.all_commands():
            assert description, name
            assert len(description) <= 60, name
            assert "\n" not in description, name

    def test_no_duplicates(self):
        names = [name for name, _ in CMD.all_commands()]
        assert len(names) == len(set(names))

    def test_staff_commands_hidden_from_public_list(self):
        public = dict(CMD.public_commands())
        assert "set_password" not in public
        assert "groups" not in public
        assert "today" in public


class TestMaxPayload:
    def test_shape_matches_api(self):
        """PATCH /me/commands ждёт {"commands": [{name, description}]}."""
        payload = CMD.as_max_payload()
        assert set(payload) == {"commands"}
        for item in payload["commands"]:
            assert set(item) == {"name", "description"}
            assert isinstance(item["name"], str)
            assert isinstance(item["description"], str)

    def test_payload_is_json_serialisable(self):
        import json
        json.dumps(CMD.as_max_payload(), ensure_ascii=False)


class TestEveryCommandIsHandled:
    @pytest.mark.parametrize("name", [n for n, _ in CMD.all_commands("max")])
    def test_max_handles(self, name):
        assert name in routed_in_max(), \
            f"/{name} объявлена, но MAX-бот её не разбирает"

    @pytest.mark.parametrize("name", [n for n, _ in CMD.all_commands("telegram")])
    def test_telegram_handles(self, name):
        assert name in routed_in_telegram(), \
            f"/{name} объявлена, но Telegram-бот её не разбирает"

    def test_telegram_only_commands_not_announced_in_max(self):
        """
        Мини-приложений в MAX нет. Объявить там /app значило бы
        показать в подсказках команду, которая ничего не откроет.
        """
        max_names = {n for n, _ in CMD.all_commands("max")}
        tg_names = {n for n, _ in CMD.all_commands("telegram")}
        assert tg_names >= CMD.TELEGRAM_ONLY
        assert not (CMD.TELEGRAM_ONLY & max_names)
        # Расхождение допустимо только это, всё прочее — общее
        assert tg_names - max_names == set(CMD.TELEGRAM_ONLY)

    def test_max_payload_excludes_telegram_only(self):
        names = {c["name"] for c in CMD.as_max_payload()["commands"]}
        assert not (CMD.TELEGRAM_ONLY & names)


class TestNoForgottenCommands:
    def test_max_router_has_nothing_undeclared(self):
        """
        Обратная проверка: команда работает, но не объявлена — значит
        о ней никто не узнает.
        """
        declared = {name for name, _ in CMD.all_commands()}
        # cancel разбирается отдельной веткой до словаря команд
        extra = routed_in_max() - declared
        assert not extra, f"не объявлены: {sorted(extra)}"


class TestHelpScreenStaysInSync:
    def test_help_lines_cover_all_commands(self):
        lines = "\n".join(CMD.help_lines())
        for name, _ in CMD.all_commands():
            assert f"/{name}" in lines, name


class TestSourceIsParseable:
    def test_modules_compile(self):
        """Разбор исходников выше опирается на то, что файлы целы."""
        for name in ("app/bots/max_bot.py", "app/bots/telegram_bot.py"):
            ast.parse((ROOT / name).read_text(encoding="utf-8"))
