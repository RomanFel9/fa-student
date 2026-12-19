"""
Тесты производительности.

Ловят регрессии вида N+1: когда на каждую запись выполняется
отдельный запрос к базе. На сотнях записей это превращает
ответ за 15 мс в ответ за 300 мс.
"""
from datetime import date, timedelta

import pytest
from sqlalchemy import event

import app.models as M


@pytest.fixture
def query_counter():
    """Считает SQL-запросы за время выполнения блока."""
    from app.core.database import engine

    counter = {"count": 0}

    def _on_execute(*args):
        counter["count"] += 1

    event.listen(engine, "before_cursor_execute", _on_execute)
    yield counter
    event.remove(engine, "before_cursor_execute", _on_execute)


@pytest.fixture
def many_homeworks(db, group):
    """Сто заданий с отметками и комментариями."""
    user = M.User(display_name="Автор", login="bulk", role=20, group_id=group.id)
    db.add(user)
    db.flush()
    for i in range(100):
        hw = M.Homework(title=f"Задание {i}",
                        due_date=date.today() + timedelta(days=i % 30),
                        group_id=group.id, created_by=user.id)
        db.add(hw)
        db.flush()
        if i % 3 == 0:
            db.add(M.HomeworkCompletion(homework_id=hw.id, user_id=user.id))
        if i % 5 == 0:
            db.add(M.HomeworkComment(homework_id=hw.id, user_id=user.id, text="Вопрос"))
    db.commit()
    return user


class TestNPlusOne:
    def test_homework_list_uses_constant_queries(
        self, client, auth_headers, many_homeworks, query_counter
    ):
        """
        Число запросов не должно расти вместе с числом заданий.
        Порог 20 выбран с запасом: сейчас требуется около 8.
        """
        query_counter["count"] = 0
        r = client.get("/api/v2/homeworks?only_active=false", headers=auth_headers)
        assert r.status_code == 200
        assert len(r.json()) == 100
        assert query_counter["count"] < 20, (
            f"Выполнено {query_counter['count']} запросов на 100 заданий — "
            f"похоже на N+1"
        )

    def test_counters_are_correct(self, client, auth_headers, many_homeworks):
        """Пакетная выборка не должна портить значения счётчиков."""
        rows = client.get("/api/v2/homeworks?only_active=false",
                          headers=auth_headers).json()
        by_title = {r["title"]: r for r in rows}

        assert by_title["Задание 0"]["completions_count"] == 1
        assert by_title["Задание 1"]["completions_count"] == 0
        assert by_title["Задание 0"]["comments_count"] == 1
        assert by_title["Задание 1"]["comments_count"] == 0

    def test_materials_list_is_efficient(self, client, auth_headers, group, db,
                                          query_counter):
        for i in range(50):
            db.add(M.StudyMaterial(title=f"Материал {i}", group_id=group.id))
        db.commit()

        query_counter["count"] = 0
        r = client.get("/api/v2/materials", headers=auth_headers)
        assert r.status_code == 200 and len(r.json()) == 50
        assert query_counter["count"] < 70, (
            f"Список материалов: {query_counter['count']} запросов на 50 записей"
        )

    def test_groups_list_is_efficient(self, client, admin_headers, db, query_counter):
        for i in range(50):
            db.add(M.Group(name=f"ТЕСТ{i:02d}-1", subscription_active=True))
        db.commit()

        query_counter["count"] = 0
        r = client.get("/api/v2/groups", headers=admin_headers)
        assert r.status_code == 200
        assert query_counter["count"] < 20, (
            f"Список групп: {query_counter['count']} запросов на 50 групп — "
            f"похоже на N+1"
        )


class TestResponseSize:
    def test_pagination_limits_response(self, client, auth_headers, many_homeworks):
        rows = client.get("/api/v2/homeworks?only_active=false&limit=10",
                          headers=auth_headers).json()
        assert len(rows) == 10

    def test_offset_works(self, client, auth_headers, many_homeworks):
        first = client.get("/api/v2/homeworks?only_active=false&limit=5",
                           headers=auth_headers).json()
        second = client.get("/api/v2/homeworks?only_active=false&limit=5&offset=5",
                            headers=auth_headers).json()
        assert {r["id"] for r in first}.isdisjoint({r["id"] for r in second})

    def test_limit_is_capped(self, client, auth_headers):
        """Клиент не может запросить неограниченный объём данных."""
        r = client.get("/api/v2/homeworks?limit=100000", headers=auth_headers)
        assert r.status_code == 422
