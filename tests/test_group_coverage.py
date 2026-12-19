"""
tests/test_group_coverage.py — полнота загрузки групп из расписания.

Недостача групп — самая незаметная из поломок: синхронизация
проходит без ошибок, в отчёте бодрые числа, и только староста
ненайденной группы однажды сообщает, что войти не может.
Поэтому проверяется не «работает ли поиск», а «находит ли всё».
"""

from __future__ import annotations

import asyncio
from datetime import date

import pytest

from app.services import sync_service as SS


def run(coro):
    return asyncio.run(coro)


class TestSearchTerms:
    def test_covers_every_intake_year(self):
        terms = SS.default_search_terms(date(2026, 9, 8))
        # Учебный год начался в сентябре: текущий набор — 26-й
        assert "26-1" in terms
        # И самый старый, кто ещё учится
        assert f"{(2026 - SS.YEARS_BACK + 1) % 100:02d}-1" in terms

    def test_includes_known_prefixes(self):
        terms = SS.default_search_terms(date(2026, 9, 8))
        assert "БАиА" in terms

    def test_extra_prefixes_are_added(self):
        """
        Направления, которых нет во встроенном списке, ищутся
        прицельно — иначе они находятся лишь по счастливой
        случайности, если попадут в выдачу по хвосту названия.
        """
        terms = SS.default_search_terms(date(2026, 9, 8),
                                        extra_prefixes=["МЭиТ", "БАНиА"])
        assert "МЭиТ" in terms and "БАНиА" in terms

    def test_no_duplicates(self):
        terms = SS.default_search_terms(date(2026, 9, 8),
                                        extra_prefixes=["БАиА", "БАиА", "ЮФ"])
        assert len(terms) == len(set(terms))


class TestResultCap:
    def test_repeated_maximum_is_a_cap(self):
        """
        Одинаковая длина ответа у разных запросов — не совпадение,
        а предел выдачи: групп в них разное количество.
        """
        assert SS.detect_result_cap([30, 30, 30, 12, 5]) == 30

    def test_no_cap_when_answers_differ(self):
        assert SS.detect_result_cap([7, 12, 3, 9]) is None

    def test_round_number_is_suspicious_on_its_own(self):
        """Круглое число подозрительно и в единственном экземпляре."""
        assert SS.detect_result_cap([20, 5, 3]) == 20

    def test_tiny_maximum_is_not_a_cap(self):
        """
        Сервис, отдающий по одной записи, не существует. Если счесть
        единицу пределом, «обрезанным» окажется каждый ответ —
        и на ровном месте уйдут сотни лишних уточняющих запросов.
        """
        assert SS.detect_result_cap([1, 1, 1, 1]) is None
        assert SS.detect_result_cap([2, 2, 2]) is None

    def test_empty_input(self):
        assert SS.detect_result_cap([]) is None
        assert SS.detect_result_cap([0, 0]) is None

    def test_unusual_cap_is_detected(self):
        """
        Прежде предел искали в списке круглых чисел. Сервис с пределом
        в 33 совпадения обрезал бы каждый ответ, а дробление ни разу
        не запустилось бы.
        """
        assert SS.detect_result_cap([33, 33, 33, 4]) == 33


class TestGroupNames:
    @pytest.mark.parametrize("name", [
        "БАиА25-1", "ПИ23-4в", "МЕН26-12", "ЮФ22-1м", "*ДЮГП20-2в",
    ])
    def test_real_groups_pass(self, name):
        assert SS.looks_like_group(name)

    @pytest.mark.parametrize("name", [
        '002637_4 Модуль "Психология бизнеса" - 1',
        "006073_2 Иностранный язык (КАЯиПК)-10 СОЦ25-6_7",
        "", "   ", "Кафедра экономики",
    ])
    def test_rubbish_is_rejected(self, name):
        assert not SS.looks_like_group(name)

    def test_stream_splits_into_groups(self):
        """
        Поток записан одной строкой. Это не группа — войти в неё
        некому, — но расписание у неё общее с каждой из перечисленных.
        """
        assert SS.split_group_names("ТД22-1; ТД22-2") == ["ТД22-1", "ТД22-2"]

    def test_single_name_survives(self):
        assert SS.split_group_names("БАиА25-1") == ["БАиА25-1"]


class TestFetchAllGroups:
    """
    Проверка самой сборки: расписание подменяется, чтобы можно было
    задать и предел выдачи, и обрывы связи.
    """

    def _fake_search(self, monkeypatch, catalog: list[str], cap: int):
        """Поиск по подстроке с обрезкой выдачи, как у настоящего."""
        calls: list[str] = []

        async def search(term, kind="group"):
            calls.append(term)
            hits = [n for n in catalog if term.lower() in n.lower()]
            return [{"id": str(1000 + catalog.index(n)), "label": n,
                     "description": ""} for n in hits[:cap]]

        monkeypatch.setattr(SS, "ruz_search", search)
        return calls

    def test_finds_everything_within_cap(self, monkeypatch):
        catalog = ["БАиА25-1", "БАиА25-2", "ЮФ25-1"]
        self._fake_search(monkeypatch, catalog, cap=50)
        found = run(SS.fetch_all_groups(terms=["25-"]))
        assert {g["name"] for g in found} == set(catalog)

    def test_drilling_recovers_truncated_answers(self, monkeypatch):
        """
        Главный случай: групп больше, чем сервис отдаёт за раз.
        Без дробления половина потерялась бы молча.
        """
        catalog = [f"{code}25-1" for code in
                   ("АА", "ББ", "ВВ", "ГГ", "ДД", "ЕЕ", "ЖЖ", "ЗЗ",
                    "ИИ", "КК", "ЛЛ", "ММ")]
        self._fake_search(monkeypatch, catalog, cap=6)

        report: dict = {}
        found = run(SS.fetch_all_groups(terms=["25-1"], report=report))
        names = {g["name"] for g in found}

        # Каждая группа начинается со своей буквы — дробление по
        # алфавиту достаёт их все
        assert names == set(catalog), f"потеряны: {set(catalog) - names}"
        assert report["total"] == len(catalog)

    def test_broken_requests_are_reported(self, monkeypatch):
        """
        Оборванный запрос возвращает пустой список — ровно то же,
        что «ничего не найдено». Молчать об этом нельзя.
        """
        async def search(term, kind="group"):
            SS.failed_terms[term] = "ReadTimeout"
            return []

        monkeypatch.setattr(SS, "ruz_search", search)
        report: dict = {}
        run(SS.fetch_all_groups(terms=["25-1"], report=report))
        assert report["failed"], "неудачные запросы не попали в отчёт"

    def test_streams_give_schedule_to_each_group(self, monkeypatch):
        """У потока один код расписания — он достаётся всем его группам."""
        async def search(term, kind="group"):
            return [{"id": "555", "label": "ТД22-1; ТД22-2", "description": ""}]

        monkeypatch.setattr(SS, "ruz_search", search)
        found = run(SS.fetch_all_groups(terms=["22-"]))
        assert {g["name"] for g in found} == {"ТД22-1", "ТД22-2"}
        assert all(g["ruz_id"] == "555" for g in found)

    def test_own_record_wins_over_stream_regardless_of_order(self, monkeypatch):
        """
        Настоящая находка: код потока не всегда ведёт к расписанию.
        У ruz.fa.ru встречаются записи вида «БАНиА26-1; …; БАНиА26-8»
        рядом с отдельной записью «БАНиА26-2» — и расписание по коду
        потока может быть пустым, хотя у самой группы занятия идут.
        Если группа находится и в потоке, и отдельной записью, должен
        остаться код отдельной записи — независимо от того, в каком
        порядке они пришли.
        """
        async def search_stream_first(term, kind="group"):
            return [
                {"id": "999", "label": "БАНиА26-1; БАНиА26-2", "description": ""},
                {"id": "111", "label": "БАНиА26-2", "description": ""},
            ]

        monkeypatch.setattr(SS, "ruz_search", search_stream_first)
        found = {g["name"]: g["ruz_id"] for g in run(SS.fetch_all_groups(terms=["26-"]))}
        assert found["БАНиА26-2"] == "111"
        assert found["БАНиА26-1"] == "999"  # для неё own-записи не было

        async def search_own_first(term, kind="group"):
            return [
                {"id": "111", "label": "БАНиА26-2", "description": ""},
                {"id": "999", "label": "БАНиА26-1; БАНиА26-2", "description": ""},
            ]

        monkeypatch.setattr(SS, "ruz_search", search_own_first)
        found2 = {g["name"]: g["ruz_id"] for g in run(SS.fetch_all_groups(terms=["26-"]))}
        assert found2["БАНиА26-2"] == "111"


class TestPace:
    """
    Скорость обхода. Настоящий предел выдачи ruz.fa.ru — пятнадцать
    совпадений, и в него упирается больше половины запросов: групп
    одного года набора в университете сотни. Последовательный перебор
    уточнений — это тысячи обращений по одному, то есть полчаса
    тишины, неотличимой от зависшей программы.
    """

    def test_requests_go_in_parallel(self, monkeypatch):
        import asyncio as aio

        peak = 0
        now = 0

        async def search(term, kind="group"):
            nonlocal peak, now
            now += 1
            peak = max(peak, now)
            await aio.sleep(0.01)
            now -= 1
            return []

        monkeypatch.setattr(SS, "ruz_search", search)
        run(SS.fetch_all_groups(terms=[f"т{i}" for i in range(30)]))
        assert peak > 1, "запросы идут по одному — обход растянется на часы"
        assert peak <= SS.RUZ_CONCURRENCY, "чужой сервис нельзя заваливать"

    def test_progress_is_reported(self, monkeypatch):
        async def search(term, kind="group"):
            return []

        monkeypatch.setattr(SS, "ruz_search", search)
        seen: list[int] = []
        run(SS.fetch_all_groups(
            terms=[f"т{i}" for i in range(SS.PROGRESS_EVERY * 2)],
            on_progress=lambda done, term: seen.append(done),
        ))
        assert seen, "о ходе работы не сообщается — выглядит зависанием"

    def test_report_total_grows_during_the_run(self, monkeypatch):
        """
        Число найденных групп должно быть видно, пока обход ещё идёт,
        а не только после того, как он весь закончится.

        Раньше report['total'] выставлялся последней строкой
        fetch_all_groups — уже после дробления всех уточнений. Любой,
        кто читал report во время работы (как читает manage.py в
        индикаторе хода), всю дорогу видел ноль — и это само по себе
        выглядело как повод прервать долгий обход на середине.
        """
        async def search(term, kind="group"):
            # term сам по себе — валидное имя группы вида «ГР25-N»,
            # чтобы его не отбросил split_group_names
            return [{"id": term, "label": term, "description": ""}]

        monkeypatch.setattr(SS, "ruz_search", search)
        monkeypatch.setattr(SS, "PROGRESS_EVERY", 5)

        report: dict = {}
        totals_seen: list[int] = []

        def on_progress(done, term):
            totals_seen.append(report.get("total", 0))

        run(SS.fetch_all_groups(
            terms=[f"ГР25-{i}" for i in range(1, 21)],
            report=report, on_progress=on_progress,
        ))

        assert totals_seen, "колбэк ни разу не вызван"
        assert totals_seen[0] > 0, (
            "report['total'] всё ещё пуст во время первого отчёта о ходе "
            "работы — счётчик обновляется только в самом конце"
        )
        assert report["total"] == 20

    def test_budget_stops_runaway_drilling(self, monkeypatch):
        """
        Второй уровень дробления в худшем случае требует сорока тысяч
        запросов. Столько не выдержит ни чужой сервис, ни терпение.
        """
        monkeypatch.setattr(SS, "MAX_REQUESTS", 200)

        async def search(term, kind="group"):
            # Каждый ответ упирается в предел — дробить будет нечего
            return [{"id": str(i), "label": f"АА25-{i}"} for i in range(15)]

        monkeypatch.setattr(SS, "ruz_search", search)
        report: dict = {}
        run(SS.fetch_all_groups(terms=["25-1", "25-2"], report=report))
        assert len(report["terms"]) <= SS.MAX_REQUESTS + len(SS.CAP_PROBES)
