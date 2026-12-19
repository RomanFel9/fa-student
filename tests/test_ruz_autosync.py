"""
Тесты недельной загрузки групп из расписания.

Главный риск здесь не в расписании, а в паролях. Новым группам они
выпускаются автоматически, а в базе остаются только хеши: если выгрузка
не сохранилась, пароли утрачены навсегда и в системе появляются группы,
в которые невозможно войти. Поэтому большая часть проверок — про то,
что синхронизация не начинается, когда сохранять выгрузку некуда.
"""
import asyncio
from datetime import date, datetime, timezone

import pytest
from openpyxl import load_workbook

import app.models as M
from app.services import sync_service
from app.workers import scheduler


def run(coro):
    return asyncio.run(coro)


def at(year, month, day, hour):
    """Момент времени без привязки к поясу — для проверки расписания."""
    return datetime(year, month, day, hour, tzinfo=timezone.utc)


@pytest.fixture
def sync_on(monkeypatch, tmp_path):
    """Включает автосинхронизацию с выгрузкой во временный каталог."""
    monkeypatch.setattr(scheduler.settings, "RUZ_SYNC_ENABLED", True)
    monkeypatch.setattr(scheduler.settings, "RUZ_SYNC_WEEKDAY", 6)
    monkeypatch.setattr(scheduler.settings, "RUZ_SYNC_HOUR", 4)
    monkeypatch.setattr(scheduler.settings, "RUZ_SYNC_WITH_TEACHERS", False)
    monkeypatch.setattr(scheduler.settings, "RUZ_SYNC_EXPORT_DIR", tmp_path / "ruz")
    return tmp_path / "ruz"


@pytest.fixture
def fake_ruz(monkeypatch):
    """Подменяет расписание: сеть в тестах не используется."""
    def _install(groups, teachers=None):
        async def fetch_all_groups(terms=None, report=None, on_progress=None):
            return list(groups)

        async def fetch_teachers_of_group(ruz_id):
            return list(teachers or [])

        monkeypatch.setattr(sync_service, "fetch_all_groups", fetch_all_groups)
        monkeypatch.setattr(sync_service, "fetch_teachers_of_group",
                            fetch_teachers_of_group)
    return _install


# ══════════════════════════════════════════════════════════════════
#  РАСПИСАНИЕ ЗАПУСКА
# ══════════════════════════════════════════════════════════════════

class TestSchedule:
    def test_disabled_by_default(self):
        """
        Синхронизация обращается к внешнему сервису и меняет состав
        групп, поэтому по умолчанию она должна быть выключена.
        """
        from app.core.config import Settings
        assert Settings.model_fields["RUZ_SYNC_ENABLED"].default is False

    def test_not_due_when_disabled(self, monkeypatch):
        monkeypatch.setattr(scheduler.settings, "RUZ_SYNC_ENABLED", False)
        monkeypatch.setattr(scheduler.settings, "RUZ_SYNC_WEEKDAY", 6)
        monkeypatch.setattr(scheduler.settings, "RUZ_SYNC_HOUR", 4)
        # Воскресенье, 4 часа — время подходящее, но выключено
        assert scheduler._ruz_sync_due(at(2026, 8, 16, 4), None) is False

    def test_due_at_configured_day_and_hour(self, sync_on):
        assert at(2026, 8, 16, 4).weekday() == 6, "16.08.2026 — воскресенье"
        assert scheduler._ruz_sync_due(at(2026, 8, 16, 4), None) is True

    def test_not_due_on_other_weekday(self, sync_on):
        # Понедельник в тот же час
        assert scheduler._ruz_sync_due(at(2026, 8, 17, 4), None) is False

    def test_not_due_at_other_hour(self, sync_on):
        assert scheduler._ruz_sync_due(at(2026, 8, 16, 5), None) is False

    def test_runs_once_per_day(self, sync_on):
        """Планировщик опрашивает условие каждую минуту — 60 запусков в час не нужны."""
        now = at(2026, 8, 16, 4)
        assert scheduler._ruz_sync_due(now, None) is True
        assert scheduler._ruz_sync_due(now, now.date()) is False

    def test_due_again_next_week(self, sync_on):
        previous = date(2026, 8, 9)
        assert scheduler._ruz_sync_due(at(2026, 8, 16, 4), previous) is True


# ══════════════════════════════════════════════════════════════════
#  СОХРАННОСТЬ ПАРОЛЕЙ
# ══════════════════════════════════════════════════════════════════

class TestPasswordSafety:
    def test_aborts_before_touching_ruz_when_export_impossible(
            self, db, monkeypatch, tmp_path, fake_ruz):
        """
        Если выгрузку записать некуда, синхронизация не должна
        начинаться: иначе пароли новых групп будут выпущены и потеряны.
        """
        blocker = tmp_path / "blocker"
        blocker.write_text("не каталог, а файл")
        monkeypatch.setattr(scheduler.settings, "RUZ_SYNC_ENABLED", True)
        monkeypatch.setattr(scheduler.settings, "RUZ_SYNC_EXPORT_DIR", blocker / "ruz")

        called = []

        async def must_not_run(*args, **kwargs):
            called.append(1)
            raise AssertionError("обращение к расписанию до проверки выгрузки")

        monkeypatch.setattr(sync_service, "sync_from_ruz", must_not_run)

        outcome = run(scheduler.sync_groups_from_ruz())

        assert outcome["ran"] is False
        assert outcome["reason"] == "export_dir_unwritable"
        assert not called
        assert db.query(M.Group).count() == 0

    def test_passwords_land_in_workbook(self, db, sync_on, fake_ruz):
        """Пароли новых групп обязаны оказаться в файле — в базе только хеши."""
        fake_ruz([
            {"name": "БАиА25-1", "ruz_id": "111", "description": ""},
            {"name": "ФР25-2", "ruz_id": "222", "description": ""},
        ])

        outcome = run(scheduler.sync_groups_from_ruz())

        assert outcome["ran"] is True
        assert outcome["groups_created"] == 2

        files = list(sync_on.glob("*.xlsx"))
        assert len(files) == 1, f"ожидался один файл выгрузки, найдено {files}"

        sheet = load_workbook(files[0])
        cells = [str(c.value) for row in sheet[sheet.sheetnames[0]].iter_rows()
                 for c in row if c.value]
        assert "БАиА25-1" in cells
        assert "ФР25-2" in cells

        # В базе — только хеши, открытых паролей быть не должно
        for group in db.query(M.Group).all():
            # Пароль у группы один — старосты
            assert group.editor_password_hash
            assert group.editor_password_hash.startswith("$argon2")

    def test_existing_groups_keep_their_passwords(self, db, sync_on, fake_ruz):
        """
        Недельная задача не должна перевыпускать пароли: иначе она
        каждое воскресенье выбивала бы студентов из аккаунтов.
        """
        fake_ruz([{"name": "БАиА25-1", "ruz_id": "111", "description": ""}])
        run(scheduler.sync_groups_from_ruz())

        group = db.query(M.Group).filter(M.Group.name == "БАиА25-1").one()
        before = group.editor_password_hash

        outcome = run(scheduler.sync_groups_from_ruz())
        db.expire_all()

        group = db.query(M.Group).filter(M.Group.name == "БАиА25-1").one()
        assert group.editor_password_hash == before
        assert outcome["groups_created"] == 0
        assert outcome["groups_updated"] == 1

    def test_second_run_creates_no_empty_workbook(self, db, sync_on, fake_ruz):
        """Без новых паролей выгружать нечего — лишних файлов быть не должно."""
        fake_ruz([{"name": "БАиА25-1", "ruz_id": "111", "description": ""}])
        run(scheduler.sync_groups_from_ruz())
        run(scheduler.sync_groups_from_ruz())

        assert len(list(sync_on.glob("*.xlsx"))) == 1

    def test_group_names_logged_when_saving_fails(self, db, sync_on, fake_ruz,
                                                  monkeypatch):
        """
        Каталог проверен заранее, но запись всё равно может сорваться —
        кончилось место, отключили диск. Тогда задача обязана уцелеть
        и оставить в журнале список групп для ручного перевыпуска.
        """
        fake_ruz([{"name": "БАиА25-1", "ruz_id": "111", "description": ""}])

        real_write_bytes = scheduler.Path.write_bytes

        def failing_write_bytes(self, data):
            if self.suffix == ".xlsx":
                raise OSError("на устройстве не осталось места")
            return real_write_bytes(self, data)

        monkeypatch.setattr(scheduler.Path, "write_bytes", failing_write_bytes)

        recorded = {}

        def capture_critical(message, **kwargs):
            recorded["message"] = message
            recorded.update(kwargs)

        monkeypatch.setattr(scheduler.log, "critical", capture_critical)

        outcome = run(scheduler.sync_groups_from_ruz())

        assert outcome["ran"] is True
        assert outcome["export"] is None
        assert recorded["groups"] == ["БАиА25-1"]
        # Пароли в журнал попасть не должны
        assert "password" not in str(recorded).lower()


# ══════════════════════════════════════════════════════════════════
#  ВЫГРУЗКА ДОСТУПНА АДМИНИСТРАТОРУ
# ══════════════════════════════════════════════════════════════════

class TestExportReachableFromWeb:
    def test_admin_downloads_nightly_export(self, db, client, admin_headers,
                                            sync_on, fake_ruz, monkeypatch):
        """
        Планировщик — отдельный процесс, его результат не попадает
        в память веб-сервера. Единственный мост — файл на диске,
        и через него выгрузка обязана скачиваться.
        """
        from app.api import admin as admin_api

        monkeypatch.setattr(admin_api.settings, "RUZ_SYNC_EXPORT_DIR", sync_on)
        admin_api._LAST_SYNC.clear()

        fake_ruz([{"name": "БАиА25-1", "ruz_id": "111", "description": ""}])
        run(scheduler.sync_groups_from_ruz())

        response = client.get("/api/v2/admin/sync/export", headers=admin_headers)

        assert response.status_code == 200
        assert response.content[:2] == b"PK", "ожидался xlsx (zip-контейнер)"
        assert "attachment" in response.headers["content-disposition"]

    def test_clear_message_when_nothing_to_download(self, db, client, admin_headers,
                                                    sync_on, monkeypatch):
        from app.api import admin as admin_api

        monkeypatch.setattr(admin_api.settings, "RUZ_SYNC_EXPORT_DIR", sync_on)
        admin_api._LAST_SYNC.clear()

        response = client.get("/api/v2/admin/sync/export", headers=admin_headers)

        assert response.status_code == 404
        assert "синхронизаци" in response.json()["detail"].lower()

    def test_export_requires_superadmin(self, db, client, auth_headers,
                                        sync_on, monkeypatch):
        """В файле открытые пароли всех групп — доступ только суперадмину."""
        from app.api import admin as admin_api

        monkeypatch.setattr(admin_api.settings, "RUZ_SYNC_EXPORT_DIR", sync_on)

        response = client.get("/api/v2/admin/sync/export", headers=auth_headers)
        assert response.status_code in (401, 403)


# ══════════════════════════════════════════════════════════════════
#  НЕДОСТУПНОЕ РАСПИСАНИЕ
# ══════════════════════════════════════════════════════════════════

class TestRuzUnavailable:
    def test_empty_answer_does_not_wipe_anything(self, db, sync_on, fake_ruz):
        """
        Пустой ответ сервиса — это сбой сети, а не расформирование всех
        групп. Существующие записи должны остаться нетронутыми.
        """
        fake_ruz([{"name": "БАиА25-1", "ruz_id": "111", "description": ""}])
        run(scheduler.sync_groups_from_ruz())
        assert db.query(M.Group).count() == 1

        fake_ruz([])
        outcome = run(scheduler.sync_groups_from_ruz())

        assert outcome["ran"] is False
        assert outcome["reason"] == "ruz_unavailable"
        assert db.query(M.Group).count() == 1

    def test_network_error_does_not_stop_scheduler(self, db, sync_on, monkeypatch):
        """Исключение внутри задачи не должно ронять планировщик."""
        async def boom(*args, **kwargs):
            raise ConnectionError("ruz.fa.ru недоступен")

        monkeypatch.setattr(sync_service, "fetch_all_groups", boom)

        with pytest.raises(ConnectionError):
            run(scheduler.sync_groups_from_ruz())

        # run_forever ловит любые исключения — проверяем, что обработчик есть
        import inspect
        source = inspect.getsource(scheduler.run_forever)
        assert "except Exception" in source


class TestSearchCoverage:
    """
    Полнота перебора при поиске групп.

    Прежде термины были рукописным списком кодов направлений.
    Группа, чьего кода в списке не оказалось, не находилась никогда,
    и сигнала об этом не было: синхронизация завершалась успешно,
    просто групп приходило меньше, чем есть.
    """

    def test_unknown_prefix_still_found(self, monkeypatch):
        """Группа с кодом, которого нет в списке, всё равно находится."""
        # Направления, которого заведомо нет среди известных кодов
        unknown = "ЮРМАГ25-3"
        assert not any(unknown.startswith(p)
                       for p in sync_service.KNOWN_PREFIXES)

        async def fake_search(term, kind):
            # Сервис ищет по вхождению подстроки — так же, как настоящий
            return [{"id": "9001", "label": unknown}] if term in unknown else []

        monkeypatch.setattr(sync_service, "ruz_search", fake_search)

        found = asyncio.run(sync_service.fetch_all_groups(
            terms=sync_service.default_search_terms(date(2026, 9, 3))))
        assert [g["name"] for g in found] == [unknown]

        # На старом списке та же группа не нашлась бы
        old = asyncio.run(sync_service.fetch_all_groups(
            terms=sync_service.KNOWN_PREFIXES))
        assert old == []

    def test_default_is_the_generated_list(self, monkeypatch):
        """
        Без явных терминов перебор должен идти по сгенерированному
        списку. Проверка отдельная: сама генерация может быть верной,
        а вызывать её забыли — так и было, пока не поймали.
        """
        asked: list[str] = []

        async def fake_search(term, kind):
            asked.append(term)
            return []

        monkeypatch.setattr(sync_service, "ruz_search", fake_search)
        asyncio.run(sync_service.fetch_all_groups())
        assert asked == sync_service.default_search_terms()
        assert len(asked) > len(sync_service.KNOWN_PREFIXES)

    def test_terms_cover_recent_years(self):
        terms = sync_service.default_search_terms(date(2026, 9, 3))
        # 3 сентября учебный год уже 2026/27
        assert "26-1" in terms
        assert "20-1" in terms          # семь лет назад — ещё в охвате
        assert "19-1" not in terms      # глубже не ищем
        assert len(terms) > len(sync_service.KNOWN_PREFIXES)

    def test_academic_year_rolls_over_in_september(self):
        assert "25-1" in sync_service.default_search_terms(date(2026, 8, 31))
        assert "26-1" not in sync_service.default_search_terms(date(2026, 8, 31))
        assert "26-1" in sync_service.default_search_terms(date(2026, 9, 1))

    def test_no_duplicate_terms(self):
        terms = sync_service.default_search_terms(date(2026, 9, 3))
        assert len(terms) == len(set(terms))

    def test_report_flags_truncated_answers(self, monkeypatch):
        """Ровно круглая выдача — признак предела, о нём нужно сказать."""
        async def fake_search(term, kind):
            if term == "26-1":
                return [{"id": str(i), "label": f"АА26-{i}"} for i in range(50)]
            return []

        monkeypatch.setattr(sync_service, "ruz_search", fake_search)
        report: dict = {}
        asyncio.run(sync_service.fetch_all_groups(terms=["26-1", "26-2"],
                                                  report=report))
        by_term = {s["term"]: s for s in report["terms"]}
        assert by_term["26-1"]["possibly_truncated"] is True
        assert by_term["26-2"]["possibly_truncated"] is False
        assert by_term["26-1"]["new"] == 50
        assert report["total"] == 50

    def test_report_counts_only_new_groups(self, monkeypatch):
        """Повтор той же группы другим запросом не учитывается как новая."""
        async def fake_search(term, kind):
            return [{"id": "1", "label": "БАиА25-1"}]

        monkeypatch.setattr(sync_service, "ruz_search", fake_search)
        report: dict = {}
        asyncio.run(sync_service.fetch_all_groups(terms=["а", "б"],
                                                  report=report))
        assert [s["new"] for s in report["terms"]] == [1, 0]
        assert report["total"] == 1


class TestCombinedStreams:
    """
    Разбор склеек потоков.

    В ruz.fa.ru поток записан одной строкой: «ТД22-1; ТД22-2».
    Заводить такую запись как группу нельзя — это не группа, войти
    в неё некому. Но расписание у потока общее, значит, оно и есть
    расписание каждой входящей группы.
    """

    def test_stream_splits_into_groups(self):
        assert sync_service.split_group_names("ТД22-1; ТД22-2") \
            == ["ТД22-1", "ТД22-2"]

    def test_plain_name_untouched(self):
        assert sync_service.split_group_names("БАиА25-1") == ["БАиА25-1"]

    def test_spaces_trimmed(self):
        assert sync_service.split_group_names("  ПМ23-1 ;  ПМ23-2 ") \
            == ["ПМ23-1", "ПМ23-2"]

    @pytest.mark.parametrize("junk", ["", "   ", ";", " ; ; "])
    def test_junk_yields_nothing(self, junk):
        assert sync_service.split_group_names(junk) == []

    def test_overlong_name_rejected(self):
        """Названия групп короткие; длинная строка — это дисциплина."""
        long_name = "Модуль «Маркетинговые коммуникации» второго семестра"
        assert sync_service.split_group_names(long_name) == []

    def test_overlong_part_dropped_others_kept(self):
        label = "ТД22-1; " + "х" * 60
        assert sync_service.split_group_names(label) == ["ТД22-1"]

    def test_stream_id_goes_to_every_group(self, monkeypatch):
        """
        Идентификатор потока достаётся всем его группам: по нему
        приходит то же самое расписание.
        """
        async def fake_search(term, kind):
            return [{"id": "555", "label": "ТД22-1; ТД22-2"}]

        monkeypatch.setattr(sync_service, "ruz_search", fake_search)
        found = asyncio.run(sync_service.fetch_all_groups(terms=["22-1"]))
        assert sorted(g["name"] for g in found) == ["ТД22-1", "ТД22-2"]
        assert {g["ruz_id"] for g in found} == {"555"}

    def test_combined_label_not_stored_as_group(self, monkeypatch):
        async def fake_search(term, kind):
            return [{"id": "555", "label": "ТД22-1; ТД22-2"}]

        monkeypatch.setattr(sync_service, "ruz_search", fake_search)
        names = [g["name"] for g in
                 asyncio.run(sync_service.fetch_all_groups(terms=["22-1"]))]
        assert not any(";" in name for name in names)


class TestDrillDown:
    """
    Дробление запросов, упёршихся в предел выдачи.

    Сообщить о неполноте мало: недостающие группы так и не появятся.
    Запрос дробится приписыванием буквы слева — у названия «МЕН26-9»
    перед хвостом «26-9» стоит буква кода.
    """

    def test_drill_terms_cover_alphabet(self):
        narrow = sync_service.drill_terms("26-9")
        assert "м26-9" in narrow
        assert len(narrow) == len(sync_service.RU_LETTERS)
        assert all(t.endswith("26-9") for t in narrow)

    def test_capped_term_is_drilled(self, monkeypatch):
        """Ровно 50 ответов — предел; уточнённые запросы обязаны пойти."""
        asked: list[str] = []

        async def fake_search(term, kind):
            asked.append(term)
            if term == "26-9":
                return [{"id": str(i), "label": f"АА26-{i}"} for i in range(50)]
            if term == "м26-9":
                return [{"id": "999", "label": "МЕН26-9"}]
            return []

        monkeypatch.setattr(sync_service, "ruz_search", fake_search)
        found = asyncio.run(sync_service.fetch_all_groups(terms=["26-9"]))

        assert "м26-9" in asked, "обрезанный запрос не раздроблён"
        assert "МЕН26-9" in {g["name"] for g in found}, \
            "группа, потерянная за пределом выдачи, так и не найдена"

    def test_normal_term_not_drilled(self, monkeypatch):
        """Лишних запросов быть не должно: каждый — обращение по сети."""
        asked: list[str] = []

        async def fake_search(term, kind):
            asked.append(term)
            return [{"id": "1", "label": "БАиА25-1"}]

        monkeypatch.setattr(sync_service, "ruz_search", fake_search)
        asyncio.run(sync_service.fetch_all_groups(terms=["25-1"]))
        assert asked == ["25-1"]

    def test_drilled_terms_are_marked_in_report(self, monkeypatch):
        async def fake_search(term, kind):
            if term == "26-9":
                return [{"id": str(i), "label": f"АА26-{i}"} for i in range(50)]
            return []

        monkeypatch.setattr(sync_service, "ruz_search", fake_search)
        report: dict = {}
        asyncio.run(sync_service.fetch_all_groups(terms=["26-9"], report=report))
        drilled = [s for s in report["terms"] if s["drilled"]]
        assert len(drilled) == len(sync_service.RU_LETTERS)

    def test_drilling_has_a_bottom(self, monkeypatch):
        """
        Дробление углубляется, пока запросы упираются в предел, но
        не бесконечно: каждый уровень умножает число обращений на
        длину алфавита, и третий стоил бы двадцати пяти тысяч
        запросов к чужому сервису.

        Прежде уровень был ровно один. Этого мало: если направлений
        с одним годом набора больше, чем сервис отдаёт за раз, часть
        групп терялась даже после дробления — молча.
        """
        asked: list[str] = []

        async def fake_search(term, kind):
            asked.append(term)
            return [{"id": str(i), "label": f"АА26-{i}"} for i in range(50)]

        monkeypatch.setattr(sync_service, "ruz_search", fake_search)
        asyncio.run(sync_service.fetch_all_groups(terms=["26-9"]))

        letters = len(sync_service.RU_LETTERS)
        # Один исходный запрос плюс по уровню дробления на каждый
        # упёршийся: 1 + 29 + 29*29 при глубине два
        expected = 1 + sum(letters ** depth
                           for depth in range(1, sync_service.MAX_DRILL_DEPTH + 1))
        assert len(asked) == expected
        assert sync_service.MAX_DRILL_DEPTH == 2, \
            "глубже двух уровней — уже перебор по числу запросов"


class TestNetworkRetry:
    """
    Повтор запроса при сетевом сбое.

    Один ReadTimeout на запросе «21-1» тихо уносил весь набор
    2021 года: оборванный запрос возвращает пустой список — ровно
    то же, что «ничего не найдено». Разницу было видно только
    по журналу, и то если в него смотреть.
    """

    @pytest.fixture(autouse=True)
    def _no_waiting(self, monkeypatch):
        """Паузы между попытками в тестах ни к чему."""
        async def instant(seconds):
            return None

        monkeypatch.setattr(sync_service.asyncio, "sleep", instant)
        sync_service.failed_terms.clear()

    def test_retries_after_timeout(self, monkeypatch):
        attempts = []

        async def flaky(term, kind):
            attempts.append(term)
            if len(attempts) < 3:
                raise TimeoutError()
            return [{"id": "1", "label": "ФР21-1"}]

        monkeypatch.setattr(sync_service, "_ruz_search_once", flaky)
        found = asyncio.run(sync_service.ruz_search("21-1"))
        assert len(attempts) == 3
        assert found[0]["label"] == "ФР21-1"

    def test_success_on_first_try_does_not_retry(self, monkeypatch):
        attempts = []

        async def fine(term, kind):
            attempts.append(term)
            return []

        monkeypatch.setattr(sync_service, "_ruz_search_once", fine)
        asyncio.run(sync_service.ruz_search("25-1"))
        assert len(attempts) == 1

    def test_gives_up_and_records_failure(self, monkeypatch):
        async def broken(term, kind):
            raise TimeoutError()

        monkeypatch.setattr(sync_service, "_ruz_search_once", broken)
        assert asyncio.run(sync_service.ruz_search("21-1")) == []
        assert "21-1" in sync_service.failed_terms

    def test_failure_reason_is_never_empty(self, monkeypatch):
        """У ReadTimeout текст пустой — в журнале оставалось «error=»."""
        import httpx

        async def timeout(term, kind):
            raise httpx.ReadTimeout("")

        monkeypatch.setattr(sync_service, "_ruz_search_once", timeout)
        asyncio.run(sync_service.ruz_search("21-1"))
        assert sync_service.failed_terms["21-1"] == "ReadTimeout"

    def test_recovery_clears_previous_failure(self, monkeypatch):
        sync_service.failed_terms["21-1"] = "ReadTimeout"

        async def fine(term, kind):
            return [{"id": "1", "label": "ФР21-1"}]

        monkeypatch.setattr(sync_service, "_ruz_search_once", fine)
        asyncio.run(sync_service.ruz_search("21-1"))
        assert "21-1" not in sync_service.failed_terms

    def test_failures_reach_the_report(self, monkeypatch):
        async def broken(term, kind):
            if term == "21-1":
                raise TimeoutError()
            return []

        monkeypatch.setattr(sync_service, "_ruz_search_once", broken)
        report: dict = {}
        asyncio.run(sync_service.fetch_all_groups(terms=["21-1", "22-1"],
                                                  report=report))
        assert list(report["failed"]) == ["21-1"]

    def test_failures_reach_sync_result(self, db, monkeypatch):
        """
        Неполнота должна дойти до человека, а не остаться в журнале.
        """
        async def broken(term, kind):
            if term == "21-1":
                raise TimeoutError()
            return [{"id": "7", "label": "ФР22-1"}]

        monkeypatch.setattr(sync_service, "_ruz_search_once", broken)
        result = asyncio.run(sync_service.sync_from_ruz(
            db, with_teachers=False, terms=["21-1", "22-1"]))

        assert result.groups_created == 1
        assert any("21-1" in e for e in result.errors)

    def test_previous_run_failures_do_not_leak(self, monkeypatch):
        """Счёт неудач ведётся с начала прохода, а не копится вечно."""
        sync_service.failed_terms["древний"] = "ReadTimeout"

        async def fine(term, kind):
            return []

        monkeypatch.setattr(sync_service, "_ruz_search_once", fine)
        report: dict = {}
        asyncio.run(sync_service.fetch_all_groups(terms=["25-1"], report=report))
        assert report["failed"] == {}

    def test_server_overload_is_retried(self, monkeypatch):
        """503 — сервис жив, но сейчас не может. Повтор осмыслен."""
        codes = []

        class FakeResponse:
            def __init__(self, status):
                self.status_code = status

            def json(self):
                return [{"id": "1", "label": "ФР21-1"}]

        async def flaky(term, kind):
            codes.append(1)
            response = FakeResponse(503 if len(codes) < 2 else 200)
            if response.status_code in sync_service.RETRY_STATUS:
                raise sync_service.RuzSearchError(f"HTTP {response.status_code}")
            return response.json()

        monkeypatch.setattr(sync_service, "_ruz_search_once", flaky)
        found = asyncio.run(sync_service.ruz_search("21-1"))
        assert len(codes) == 2
        assert found[0]["label"] == "ФР21-1"

    def test_not_found_is_not_a_failure(self, monkeypatch):
        """Пустой ответ здорового сервиса — не сбой, повторять нечего."""
        attempts = []

        async def empty(term, kind):
            attempts.append(term)
            return []

        monkeypatch.setattr(sync_service, "_ruz_search_once", empty)
        asyncio.run(sync_service.ruz_search("несуществующий"))
        assert len(attempts) == 1
        assert sync_service.failed_terms == {}


class TestTeacherNetworkRetry:
    """
    Повтор запроса о преподавателях группы при сетевом сбое.

    Раньше у этого запроса не было ни одной попытки повтора — в отличие
    от поиска групп. Один ReadTimeout на одной группе из полутора тысяч
    отдавал пустой список молча, и это неотличимо от группы, у которой
    в ближайший месяц действительно нет занятий: преподаватели такой
    группы пропадали из синхронизации без единого следа.
    """

    @pytest.fixture(autouse=True)
    def _no_waiting(self, monkeypatch):
        """Паузы между попытками в тестах ни к чему."""
        async def instant(seconds):
            return None

        monkeypatch.setattr(sync_service.asyncio, "sleep", instant)
        sync_service.failed_teacher_groups.clear()

    def test_retries_after_timeout(self, monkeypatch):
        attempts = []

        async def flaky(ruz_group_id, start, finish):
            attempts.append(ruz_group_id)
            if len(attempts) < 3:
                raise TimeoutError()
            return [{"lecturer": "Иванов Иван Иванович"}]

        monkeypatch.setattr(sync_service, "_fetch_teachers_of_group_once", flaky)
        found = asyncio.run(sync_service.fetch_teachers_of_group("100"))
        assert len(attempts) == 3
        assert found[0]["name"] == "Иванов Иван Иванович"

    def test_success_on_first_try_does_not_retry(self, monkeypatch):
        attempts = []

        async def fine(ruz_group_id, start, finish):
            attempts.append(ruz_group_id)
            return []

        monkeypatch.setattr(sync_service, "_fetch_teachers_of_group_once", fine)
        asyncio.run(sync_service.fetch_teachers_of_group("100"))
        assert len(attempts) == 1

    def test_gives_up_and_records_failure(self, monkeypatch):
        async def broken(ruz_group_id, start, finish):
            raise TimeoutError()

        monkeypatch.setattr(sync_service, "_fetch_teachers_of_group_once", broken)
        assert asyncio.run(sync_service.fetch_teachers_of_group("100")) == []
        assert "100" in sync_service.failed_teacher_groups

    def test_recovery_clears_previous_failure(self, monkeypatch):
        sync_service.failed_teacher_groups["100"] = "ReadTimeout"

        async def fine(ruz_group_id, start, finish):
            return []

        monkeypatch.setattr(sync_service, "_fetch_teachers_of_group_once", fine)
        asyncio.run(sync_service.fetch_teachers_of_group("100"))
        assert "100" not in sync_service.failed_teacher_groups

    def test_failures_reach_sync_result(self, db, monkeypatch):
        """Недостача должна дойти до человека, а не остаться в журнале."""
        async def fetch(terms=None, report=None, on_progress=None):
            return [{"name": "ТЕСТ25-1", "ruz_id": "100", "description": ""}]

        async def broken(ruz_group_id, start, finish):
            raise TimeoutError()

        monkeypatch.setattr(sync_service, "fetch_all_groups", fetch)
        monkeypatch.setattr(sync_service, "_fetch_teachers_of_group_once", broken)

        result = asyncio.run(sync_service.sync_from_ruz(db, with_teachers=True))
        assert any("преподавателей" in e for e in result.errors)

    def test_one_failed_group_does_not_lose_the_others(self, db, monkeypatch):
        """Обрыв на одной группе не должен утаскивать за собой остальные."""
        async def fetch(terms=None, report=None, on_progress=None):
            return [
                {"name": "ТЕСТ25-1", "ruz_id": "100", "description": ""},
                {"name": "ТЕСТ25-2", "ruz_id": "101", "description": ""},
            ]

        async def flaky(ruz_group_id, start, finish):
            if ruz_group_id == "100":
                raise TimeoutError()
            return [{"lecturer": "Иванов Иван Иванович"}]

        monkeypatch.setattr(sync_service, "fetch_all_groups", fetch)
        monkeypatch.setattr(sync_service, "_fetch_teachers_of_group_once", flaky)

        result = asyncio.run(sync_service.sync_from_ruz(db, with_teachers=True))
        assert result.teachers_created == 1
        assert "100" in sync_service.failed_teacher_groups


class TestTeacherPace:
    """
    Скорость опроса преподавателей. Не в одном классе с
    TestTeacherNetworkRetry: там asyncio.sleep глушится автоматически
    для всех тестов, чтобы повторы не ждали по-настоящему, — а здесь,
    наоборот, нужна настоящая задержка, чтобы увидеть параллелизм.
    """

    def test_requests_go_in_parallel(self, db, monkeypatch):
        """
        Опрос преподавателей — запрос на каждую группу. Последовательно
        это часы на полутора тысячах групп; параллельно, как и поиск
        групп, — минуты.
        """
        async def fetch(terms=None, report=None, on_progress=None):
            return [{"name": f"ТЕСТ25-{i}", "ruz_id": str(i), "description": ""}
                    for i in range(1, 21)]

        peak = 0
        now = 0

        async def slow(ruz_group_id, start, finish):
            nonlocal peak, now
            now += 1
            peak = max(peak, now)
            await asyncio.sleep(0.01)
            now -= 1
            return []

        monkeypatch.setattr(sync_service, "fetch_all_groups", fetch)
        monkeypatch.setattr(sync_service, "_fetch_teachers_of_group_once", slow)

        asyncio.run(sync_service.sync_from_ruz(db, with_teachers=True))
        assert peak > 1, "запросы о преподавателях идут по одному"
        assert peak <= sync_service.RUZ_CONCURRENCY, "чужой сервис нельзя заваливать"
