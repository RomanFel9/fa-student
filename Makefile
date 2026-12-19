.PHONY: help install dev test lint migrate up down logs backup check

help:
	@echo "  make install   установка зависимостей"
	@echo "  make dev       запуск сервера разработки"
	@echo "  make test      прогон тестов"
	@echo "  make lint      проверка стиля кода"
	@echo "  make migrate   применение миграций"
	@echo "  make up        запуск в Docker"
	@echo "  make down      остановка Docker"
	@echo "  make logs      логи Docker"
	@echo "  make backup    резервная копия"
	@echo "  make check     диагностика"

install:
	pip install -r requirements-dev.txt

dev:
	uvicorn app.main:app --reload --host 0.0.0.0 --port 8000

test:
	pytest tests/ -v --cov=app --cov-report=term-missing

lint:
	ruff check app/ tests/
	ruff format --check app/ tests/

migrate:
	alembic upgrade head

migration:
	alembic revision --autogenerate -m "$(m)"

up:
	docker compose up -d --build

down:
	docker compose down

logs:
	docker compose logs -f api

backup:
	python manage.py backup

check:
	python manage.py check
