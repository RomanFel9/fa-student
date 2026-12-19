"""
Тесты дописывания настроек в существующий .env.

Файл .env принадлежит пользователю: в нём лежат SECRET_KEY, при смене
которого аннулируются все входы, пароль администратора и токены ботов.
Обновление обязано добавлять только отсутствующие строки и ни при каких
условиях не трогать уже заданные значения.
"""
import importlib.util
from pathlib import Path

import pytest

BASE = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="module")
def runpy_module():
    """
    Загружает run.py как модуль.

    Обычный import невозможен: run.py при загрузке делает os.chdir
    и настраивает консоль, поэтому подключаем его напрямую и только
    ради функций работы с .env.
    """
    spec = importlib.util.spec_from_file_location("fa_run", BASE / "run.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


OLD_ENV = """# Файл, созданный прежней версией
SECRET_KEY=существующий-ключ-терять-который-нельзя-32
BOOTSTRAP_ADMIN_PASSWORD=ПарольАдминистратора
DATABASE_URL=sqlite:///./data/fa_student.db
TELEGRAM_BOT_TOKEN=123456:МОЙ-ТОКЕН
"""


class TestUpdateEnv:
    def test_adds_missing_settings(self, runpy_module, tmp_path):
        env = tmp_path / ".env"
        env.write_text(OLD_ENV, encoding="utf-8")

        runpy_module.update_env(env)
        text = env.read_text(encoding="utf-8")

        for name, _value, _comment in runpy_module.LATER_SETTINGS:
            assert f"{name}=" in text, f"настройка {name} не добавлена"

    def test_keeps_user_values_untouched(self, runpy_module, tmp_path):
        """Ключ подписи и токен бота обязаны остаться прежними."""
        env = tmp_path / ".env"
        env.write_text(OLD_ENV, encoding="utf-8")

        runpy_module.update_env(env)
        text = env.read_text(encoding="utf-8")

        assert "SECRET_KEY=существующий-ключ-терять-который-нельзя-32" in text
        assert "BOOTSTRAP_ADMIN_PASSWORD=ПарольАдминистратора" in text
        assert "TELEGRAM_BOT_TOKEN=123456:МОЙ-ТОКЕН" in text
        assert text.startswith("# Файл, созданный прежней версией")

    def test_idempotent(self, runpy_module, tmp_path):
        """Повторный запуск не должен плодить дубликаты."""
        env = tmp_path / ".env"
        env.write_text(OLD_ENV, encoding="utf-8")

        runpy_module.update_env(env)
        after_first = env.read_text(encoding="utf-8")
        runpy_module.update_env(env)
        runpy_module.update_env(env)

        assert env.read_text(encoding="utf-8") == after_first
        assert after_first.count("RUZ_SYNC_ENABLED=") == 1

    def test_respects_setting_user_already_changed(self, runpy_module, tmp_path):
        """Если пользователь уже включил синхронизацию, значение не сбрасывается."""
        env = tmp_path / ".env"
        env.write_text(OLD_ENV + "RUZ_SYNC_ENABLED=true\n", encoding="utf-8")

        runpy_module.update_env(env)
        text = env.read_text(encoding="utf-8")

        assert "RUZ_SYNC_ENABLED=true" in text
        assert "RUZ_SYNC_ENABLED=false" not in text
        assert text.count("RUZ_SYNC_ENABLED=") == 1

    def test_comments_contain_no_assignments(self, runpy_module, tmp_path):
        """
        В пояснениях не должно быть строк вида ИМЯ=значение: тогда поиск
        настройки по файлу — и глазами, и grep — находит только её саму.
        """
        env = tmp_path / ".env"
        env.write_text(OLD_ENV, encoding="utf-8")
        runpy_module.update_env(env)

        for line in env.read_text(encoding="utf-8").splitlines():
            if line.lstrip().startswith("#"):
                for name, _value, _comment in runpy_module.LATER_SETTINGS:
                    assert f"{name}=" not in line, f"присваивание в комментарии: {line}"

    def test_respects_commented_out_setting(self, runpy_module, tmp_path):
        """Закомментированная строка — тоже осознанный выбор пользователя."""
        env = tmp_path / ".env"
        env.write_text(OLD_ENV + "# RUZ_SYNC_HOUR=23\n", encoding="utf-8")

        runpy_module.update_env(env)
        text = env.read_text(encoding="utf-8")

        assert text.count("RUZ_SYNC_HOUR") == 1
        assert "# RUZ_SYNC_HOUR=23" in text

    def test_nothing_written_when_all_present(self, runpy_module, tmp_path):
        env = tmp_path / ".env"
        full = OLD_ENV + "".join(
            f"{name}={value}\n" for name, value, _ in runpy_module.LATER_SETTINGS
        )
        env.write_text(full, encoding="utf-8")

        runpy_module.update_env(env)

        assert env.read_text(encoding="utf-8") == full


class TestValuesMatchCodeDefaults:
    def test_added_values_do_not_change_behaviour(self, runpy_module):
        """
        Дописанные значения обязаны совпадать с умолчаниями в коде,
        иначе обновление .env молча изменило бы работу системы.
        """
        from app.core.config import Settings

        for name, value, _comment in runpy_module.LATER_SETTINGS:
            default = Settings.model_fields[name].default
            if isinstance(default, Path):
                # В .env путь относительный, в коде — абсолютный
                assert Path(value).name == default.name
            elif isinstance(default, bool):
                assert value == str(default).lower(), \
                    f"{name}: в .env {value}, в коде {default}"
            else:
                # В .env всё строки, поэтому сравниваем в строковом виде
                assert value == str(default), \
                    f"{name}: в .env {value}, в коде {default}"

    def test_sync_stays_off_after_upgrade(self, runpy_module):
        """Обновление не должно само включать обращения к внешнему сервису."""
        values = {name: value for name, value, _ in runpy_module.LATER_SETTINGS}
        assert values["RUZ_SYNC_ENABLED"] == "false"


class TestTemplateForNewInstalls:
    def test_new_env_template_has_sync_settings(self, runpy_module):
        """
        Свежая установка получает .env из шаблона внутри run.py —
        настройки должны быть и там, иначе про них никто не узнает.
        """
        source = (BASE / "run.py").read_text(encoding="utf-8")
        template = source[source.index("def create_env"):]
        for name, _value, _comment in runpy_module.LATER_SETTINGS:
            assert f"{name}=" in template, f"{name} нет в шаблоне нового .env"

    def test_env_example_documents_settings(self):
        """`.env.example` — то, что читают руками."""
        example = (BASE / ".env.example").read_text(encoding="utf-8")
        for name in ("RUZ_SYNC_ENABLED", "RUZ_SYNC_WEEKDAY", "RUZ_SYNC_HOUR",
                     "RUZ_SYNC_WITH_TEACHERS", "RUZ_SYNC_EXPORT_DIR"):
            assert name in example, f"{name} не описан в .env.example"
