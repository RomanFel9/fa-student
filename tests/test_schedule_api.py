"""
tests/test_schedule_api.py — избранные расписания и экран недели.

Расписание перестало быть одним на пользователя: у него список
целей, и именно он отвечает на вопрос «чьё расписание показывать»
и «в какой группе учится этот человек».

Обращений к ruz.fa.ru здесь нет: ответы университетской системы
подменяются, иначе тесты зависели бы от чужого сервиса и от того,
какое сегодня число.
"""

from __future__ import annotations

import pytest

import app.models as M
from app.core.security import Role, hash_password
from app.services import ruz_client as ruz


@pytest.fixture
def fake_ruz(monkeypatch):
    """Университетская система, отвечающая предсказуемо."""
    calls: list[tuple] = []

    async def group_lessons(ruz_id, first, last):
        # Настоящий group_lessons отдаёт уже приведённые к общему виду
        # занятия — подмена должна вести себя так же, иначе тест
        # проверял бы не то, что происходит на самом деле
        calls.append(("group", ruz_id, first, last))
        return ruz.normalize([
            {"date": "2026.09.07", "beginLesson": "10:10", "endLesson": "11:40",
             "discipline": "Иностранный язык", "kindOfWork": "практическое занятие",
             "lecturer": "Емельянова Э.Л.", "auditorium": "345", "building": "ВМ"},
            {"date": "2026.09.07", "beginLesson": "10:10", "endLesson": "11:40",
             "discipline": "Иностранный язык", "kindOfWork": "практическое занятие",
             "lecturer": "Логина М.В.", "auditorium": "333", "building": "ВМ"},
            {"date": "2026.09.07", "beginLesson": "14:00", "endLesson": "15:30",
             "discipline": "Финансы", "kindOfWork": "практическое занятие",
             "lecturer": "Сангинова Л.Д.", "auditorium": "553", "building": "ВМ"},
        ])

    async def teacher_lessons(ruz_id, first, last):
        calls.append(("teacher", ruz_id, first, last))
        return []

    async def search(term, kind="group", limit=20):
        if kind == "group":
            return [{"id": "111", "name": "БАиА25-1",
                     "description": "Факультет налогов"}]
        return [{"id": "777", "name": "Иванова Ю.В.",
                 "description": "Департамент математики"}]

    monkeypatch.setattr(ruz, "group_lessons", group_lessons)
    monkeypatch.setattr(ruz, "teacher_lessons", teacher_lessons)
    monkeypatch.setattr(ruz, "search", search)
    return calls


@pytest.fixture
def group_with_ruz(db):
    g = M.Group(name="БАиА25-1", ruz_id="111", is_active=True,
                subscription_active=True,
                student_password_hash=hash_password("GroupPass2026"),
                editor_password_hash=hash_password("EditorPass2026"),
                password_set_at=M.utcnow())
    db.add(g); db.commit(); db.refresh(g)
    return g


@pytest.fixture
def student_headers(client, db):
    """Обучающийся без группы — так теперь выглядит новый пользователь."""
    user = M.User(display_name="Вова", role=int(Role.STUDENT), telegram_id=9001)
    db.add(user); db.commit(); db.refresh(user)

    from app.services.auth_service import issue_tokens
    tokens = issue_tokens(db, user)
    return {"Authorization": f"Bearer {tokens['access_token']}"}


@pytest.fixture
def teacher_headers(client, db):
    """
    Преподаватель с известным ruz_teacher_id — как заводит
    автосинхронизация с ruz.fa.ru (app/services/sync_service.py).
    """
    user = M.User(display_name="Иванова Ю.В.", role=int(Role.TEACHER),
                 ruz_teacher_id="777", telegram_id=9002)
    db.add(user); db.commit(); db.refresh(user)

    from app.services.auth_service import issue_tokens
    tokens = issue_tokens(db, user)
    return {"Authorization": f"Bearer {tokens['access_token']}"}


class TestTeacherPersonalSchedule:
    """
    Преподавателю расписание должно быть доступно сразу, без ручного
    поиска себя же в системе — ensure_default() заводит цель из
    ruz_teacher_id учётной записи, как только он впервые заглянул
    в список расписаний (см. app/services/watch_service.py).
    Тот же механизм разделяют оба бота (schedule_service.target_for_user)
    и сайт (/schedule/watches, /schedule/my).
    """

    def test_own_schedule_appears_without_manual_search(self, client, db,
                                                         teacher_headers, fake_ruz):
        response = client.get("/api/v2/schedule/watches", headers=teacher_headers)
        items = response.json()["items"]
        assert len(items) == 1
        assert items[0]["kind"] == "teacher"
        assert items[0]["ruz_id"] == "777"
        assert items[0]["is_primary"] is True

    def test_my_schedule_fetches_own_lessons(self, client, db,
                                             teacher_headers, fake_ruz):
        response = client.get("/api/v2/schedule/my", headers=teacher_headers)
        assert response.status_code == 200
        assert ("teacher", "777") in {(k, i) for k, i, *_ in fake_ruz}

    def test_role_is_not_downgraded_by_watch(self, client, db,
                                             teacher_headers, fake_ruz):
        """
        bind_group() трогает group_id только у обучающегося — у
        преподавателя свой список групп идёт через teacher_links,
        а не через личную группу, и роль/привязка не должны меняться
        от того, что у него появилась цель расписания.
        """
        client.get("/api/v2/schedule/watches", headers=teacher_headers)
        me = client.get("/api/v2/auth/me", headers=teacher_headers)
        assert me.json()["role"] == "teacher"
        assert me.json()["group_id"] is None


class TestWatches:
    def test_empty_at_first(self, client, db, student_headers):
        response = client.get("/api/v2/schedule/watches", headers=student_headers)
        assert response.status_code == 200
        assert response.json()["items"] == []

    def test_add_and_list(self, client, db, student_headers, group_with_ruz):
        created = client.post("/api/v2/schedule/watches", headers=student_headers,
                              json={"kind": "group", "ruz_id": "111",
                                    "title": "БАиА25-1"})
        assert created.status_code == 201
        body = created.json()
        assert body["is_primary"] is True     # первая цель становится основной

        listed = client.get("/api/v2/schedule/watches", headers=student_headers)
        assert [x["title"] for x in listed.json()["items"]] == ["БАиА25-1"]

    def test_first_group_defines_study_group(self, client, db,
                                             student_headers, group_with_ruz):
        """
        Пароль обучающемуся не выдают, и учебная группа определяется
        тем, чьё расписание он выбрал. Без этого он не увидел бы
        заданий своей группы вовсе.
        """
        client.post("/api/v2/schedule/watches", headers=student_headers,
                    json={"kind": "group", "ruz_id": "111", "title": "БАиА25-1"})
        user = db.query(M.User).filter(M.User.telegram_id == 9001).first()
        db.refresh(user)
        assert user.group_id == group_with_ruz.id

    def test_unknown_group_does_not_break_binding(self, client, db,
                                                  student_headers):
        """Чужой факультет есть в ruz.fa.ru, но не у нас — и это не сбой."""
        response = client.post("/api/v2/schedule/watches", headers=student_headers,
                               json={"kind": "group", "ruz_id": "999",
                                     "title": "ЮР25-1"})
        assert response.status_code == 201
        user = db.query(M.User).filter(M.User.telegram_id == 9001).first()
        assert user.group_id is None

    def test_repeat_is_not_an_error(self, client, db, student_headers,
                                    group_with_ruz):
        payload = {"kind": "group", "ruz_id": "111", "title": "БАиА25-1"}
        first = client.post("/api/v2/schedule/watches",
                            headers=student_headers, json=payload)
        second = client.post("/api/v2/schedule/watches",
                             headers=student_headers, json=payload)
        assert second.status_code == 201
        assert first.json()["id"] == second.json()["id"]

    def test_limit(self, client, db, student_headers):
        for index in range(M.ScheduleWatch.MAX_PER_USER):
            response = client.post("/api/v2/schedule/watches",
                                   headers=student_headers,
                                   json={"kind": "group", "ruz_id": str(100 + index),
                                         "title": f"Группа {index}"})
            assert response.status_code == 201

        extra = client.post("/api/v2/schedule/watches", headers=student_headers,
                            json={"kind": "group", "ruz_id": "200",
                                  "title": "Лишняя"})
        assert extra.status_code == 400
        assert "Уберите" in extra.json()["detail"]

    def test_remove_moves_primary(self, client, db, student_headers):
        first = client.post("/api/v2/schedule/watches", headers=student_headers,
                            json={"kind": "group", "ruz_id": "111",
                                  "title": "Первая"}).json()
        client.post("/api/v2/schedule/watches", headers=student_headers,
                    json={"kind": "group", "ruz_id": "222", "title": "Вторая"})

        assert client.delete(f"/api/v2/schedule/watches/{first['id']}",
                             headers=student_headers).status_code == 204

        items = client.get("/api/v2/schedule/watches",
                           headers=student_headers).json()["items"]
        assert len(items) == 1 and items[0]["is_primary"] is True

    def test_cannot_touch_someone_elses(self, client, db, student_headers,
                                        auth_headers):
        mine = client.post("/api/v2/schedule/watches", headers=student_headers,
                           json={"kind": "group", "ruz_id": "111",
                                 "title": "БАиА25-1"}).json()
        response = client.delete(f"/api/v2/schedule/watches/{mine['id']}",
                                 headers=auth_headers)
        assert response.status_code == 404

    def test_rejects_nonnumeric_id(self, client, student_headers):
        response = client.post("/api/v2/schedule/watches", headers=student_headers,
                               json={"kind": "group", "ruz_id": "../../etc",
                                     "title": "Взлом"})
        assert response.status_code == 400


class TestTeacherGuidId:
    """
    Поиск преподавателя по ФИО (/api/search?type=person) отдаёт GUID,
    а не число — это отдельный раздел ruz.fa.ru, не другая запись
    числового ruz_teacher_id, который заводит автосинхронизация по
    расписанию группы. Раньше GUID отбраковывался как «некорректный
    код» сразу в трёх местах (add_watch, /schedule/week, ruz_client),
    и добавить преподавателя через поиск по имени было невозможно —
    ровно то, что показано на скриншоте в баг-репорте.
    """

    GUID = "3d219f94-3231-11f0-aefe-005056bf7de8"

    def test_add_watch_accepts_guid_for_teacher(self, client, db, student_headers):
        response = client.post("/api/v2/schedule/watches", headers=student_headers,
                               json={"kind": "teacher", "ruz_id": self.GUID,
                                     "title": "Иванов И.И."})
        assert response.status_code == 201

    def test_add_watch_rejects_guid_for_group(self, client, db, student_headers):
        """
        Исключение — только для преподавателя. У группы код в
        ruz.fa.ru всегда числовой, и ослаблять проверку для неё
        незачем — она же защищает путь запроса от произвольной строки.
        """
        response = client.post("/api/v2/schedule/watches", headers=student_headers,
                               json={"kind": "group", "ruz_id": self.GUID,
                                     "title": "Взлом"})
        assert response.status_code == 400

    def test_week_endpoint_accepts_guid_target(self, client, student_headers, monkeypatch):
        from app.services import ruz_client as ruz

        async def teacher_lessons(ruz_id, first, last):
            assert ruz_id == self.GUID
            return []
        monkeypatch.setattr(ruz, "teacher_lessons", teacher_lessons)

        response = client.get("/api/v2/schedule/week",
                              params={"target": f"teacher:{self.GUID}"},
                              headers=student_headers)
        assert response.status_code == 200

    def test_ruz_client_tries_person_section_first_for_guid(self, monkeypatch):
        import asyncio

        from app.services import ruz_client as ruz

        calls = []

        async def fetch(path, params, cache_key, ttl=None):
            calls.append(path)
            if "/person/" in path:
                return [{"date": "2026.09.07", "beginLesson": "10:10",
                         "endLesson": "11:40", "discipline": "Тест",
                         "kindOfWork": "лекция", "lecturer": "Иванов И.И.",
                         "auditorium": "1", "building": "А"}]
            raise ruz.RuzUnavailableError("нет")
        monkeypatch.setattr(ruz, "fetch", fetch)

        result = asyncio.run(ruz.teacher_lessons(self.GUID, "2026.09.07", "2026.09.13"))
        assert calls[0].startswith("/api/schedule/person/")
        assert len(result) == 1

    def test_ruz_client_tries_lecturer_section_first_for_numeric(self, monkeypatch):
        """
        Для обычного числового id GUID-раздел не пробуется первым —
        иначе каждый запрос расписания обычного преподавателя делал бы
        один лишний заведомо неудачный вызов к ruz.fa.ru.
        """
        import asyncio

        from app.services import ruz_client as ruz

        calls = []

        async def fetch(path, params, cache_key, ttl=None):
            calls.append(path)
            raise ruz.RuzUnavailableError("нет")
        monkeypatch.setattr(ruz, "fetch", fetch)

        with pytest.raises(ruz.RuzUnavailableError):
            asyncio.run(ruz.teacher_lessons("46779", "2026.09.07", "2026.09.13"))
        # person пробуется тоже, но последним — как и раньше для
        # lecturer/teacher, ошибка одного варианта не должна прерывать
        # остальные; важен именно порядок, а не то, что раздел вовсе
        # не тронут
        assert calls[0].startswith("/api/schedule/lecturer/")
        assert calls[-1].startswith("/api/schedule/person/")

    def test_safe_id_accepts_numeric_and_guid(self):
        from app.services.ruz_client import _safe_id
        assert _safe_id("46779") == "46779"
        assert _safe_id(self.GUID) == self.GUID

    def test_safe_id_rejects_garbage(self):
        from app.services.ruz_client import RuzUnavailableError, _safe_id
        with pytest.raises(RuzUnavailableError):
            _safe_id("../../etc")


class TestWeek:
    def test_week_is_ready_for_display(self, client, student_headers, fake_ruz):
        response = client.get("/api/v2/schedule/week",
                              params={"target": "group:111", "start": "2026-09-08"},
                              headers=student_headers)
        assert response.status_code == 200
        body = response.json()

        assert body["month"] == "Сентябрь"
        assert body["parity_title"] == "Нечётная"
        assert len(body["days"]) == 7

        monday = body["days"][0]
        assert len(monday["lessons"]) == 2          # подгруппы свёрнуты
        assert len(monday["lessons"][0]["places"]) == 2
        assert monday["lessons"][0]["number"] == 2  # по сетке звонков
        assert monday["gaps"][0]["title"] == "2 ч 20 мин"

    def test_target_must_be_well_formed(self, client, student_headers):
        response = client.get("/api/v2/schedule/week",
                              params={"target": "группа-111"},
                              headers=student_headers)
        assert response.status_code == 422

    def test_requires_auth(self, client):
        assert client.get("/api/v2/schedule/week",
                          params={"target": "group:111"}).status_code == 401


class TestSearch:
    def test_groups_and_teachers_together(self, client, student_headers, fake_ruz):
        response = client.get("/api/v2/schedule/search",
                              params={"q": "БАиА"}, headers=student_headers)
        assert response.status_code == 200
        kinds = {x["kind"] for x in response.json()["items"]}
        assert kinds == {"group", "teacher"}

    def test_short_query_refused(self, client, student_headers):
        """По двум буквам система отдаёт сотни совпадений."""
        response = client.get("/api/v2/schedule/search",
                              params={"q": "БА"}, headers=student_headers)
        assert response.status_code == 422

    def test_target_is_ready_to_use(self, client, student_headers, fake_ruz):
        items = client.get("/api/v2/schedule/search", params={"q": "Иванова"},
                           headers=student_headers).json()["items"]
        group = next(x for x in items if x["kind"] == "group")
        assert group["target"] == "group:111"


class TestOverlap:
    def test_free_slots_for_two_groups(self, client, student_headers, fake_ruz):
        response = client.get("/api/v2/schedule/overlap",
                              params={"targets": "group:111,group:222",
                                      "day": "2026-09-07"},
                              headers=student_headers)
        assert response.status_code == 200
        body = response.json()
        assert len(body["columns"]) == 2
        # У обеих групп заняты вторая и четвёртая пары — свободными
        # остаются первая, третья, пятая и шестая
        assert body["free_slots"] == [1, 3, 5, 6]

    def test_needs_at_least_one_target(self, client, student_headers):
        response = client.get("/api/v2/schedule/overlap",
                              params={"targets": ""}, headers=student_headers)
        assert response.status_code == 422
