# FA Student

**Информационная система для учебных расписаний, домашних заданий и учебных материалов.**

[![Python](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115+-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![PostgreSQL](https://img.shields.io/badge/PostgreSQL-16-4169E1?logo=postgresql&logoColor=white)](https://www.postgresql.org/)
[![Docker](https://img.shields.io/badge/Docker-ready-2496ED?logo=docker&logoColor=white)](https://www.docker.com/)

Проект автоматизирует взаимодействие студентов, старост, преподавателей и администратора с учебной информацией: получает расписание, публикует задания, синхронизирует структуры факультета и уведомляет пользователей через Telegram и MAX.

## Возможности

- **Расписание** — актуальные занятия, фильтрация по группе и преподавателю.
- **Учебный контент** — задания, материалы, файлы и отметки о выполнении.
- **Роли и доступ** — обучающийся, староста, преподаватель, администраторы кафедры и факультета.
- **Два мессенджер-бота** — единая логика для Telegram и MAX.
- **Автосинхронизация** — загрузка структуры и расписания с внешнего источника РУЗ.
- **Уведомления** — утренние рассылки, напоминания и очередь исходящих сообщений.
- **Безопасность** — Argon2id, JWT с ротацией refresh-токенов, блокировка перебора и журнал действий.
- **Production-ready инфраструктура** — PostgreSQL, Redis, nginx, резервные копии и TLS.

## Технологический стек

| Слой | Технологии |
|---|---|
| Backend | Python 3.12, FastAPI, SQLAlchemy, Alembic |
| База данных | PostgreSQL; SQLite поддерживается для локальной разработки |
| Кэш и очереди | Redis или резервный in-memory-кэш |
| Боты | aiogram для Telegram, HTTP API MAX |
| Frontend | адаптивный HTML/CSS/JavaScript PWA |
| Инфраструктура | Docker Compose, nginx, Gunicorn |
| Качество | pytest, Ruff, Pyright |

## Архитектура

```text
app/
├── api/          HTTP-маршруты и валидация запросов
├── bots/         Telegram и MAX, общий сервисный слой
├── core/         конфигурация, БД, безопасность и middleware
├── services/     бизнес-логика, синхронизация и уведомления
├── workers/      планировщик и очередь исходящих сообщений
├── models.py     модели базы данных
├── schemas.py    схемы API
└── main.py       точка входа FastAPI

ui/               исходники интерфейса
tests/            модульные и интеграционные тесты
alembic/          миграции базы данных
docker/           nginx и резервное копирование
```

## Быстрый запуск

### Локальная разработка

```bash
git clone https://github.com/RomanFel9/fa-student.git
cd fa-student

python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

cp .env.example .env
python -c "import secrets; print('SECRET_KEY=' + secrets.token_urlsafe(48))" >> .env

python manage.py init
uvicorn app.main:app --reload
```

Документация API будет доступна по адресу:

```text
http://localhost:8000/docs
```

### Docker

```bash
cp .env.example .env
docker compose up -d --build
docker compose exec api python manage.py init
```

Docker Compose запускает API, PostgreSQL, Redis, nginx и фоновые процессы.

## Конфигурация

Все секреты задаются только через переменные окружения. Создайте `.env` из `.env.example` и заполните реальные значения локально.

| Переменная | Назначение |
|---|---|
| `SECRET_KEY` | Ключ подписи JWT и защитных механизмов |
| `DATABASE_URL` | Подключение к SQLite или PostgreSQL |
| `POSTGRES_PASSWORD` | Пароль PostgreSQL для Docker |
| `TELEGRAM_BOT_TOKEN` | Токен бота Telegram |
| `MAX_BOT_TOKEN` | Токен бота MAX |
| `VAPID_PUBLIC_KEY` | Публичный ключ web push |
| `VAPID_PRIVATE_KEY` | Приватный ключ web push |
| `TIMEZONE` | Часовой пояс рассылок |

> ⚠️ Никогда не коммитьте реальный `.env`, токены, ключи или дампы базы данных.

## Боты

Оба бота используют общий сервисный слой, поэтому Telegram и MAX получают одинаковую логику и оформление.

```bash
python -m app.bots.telegram_bot
python -m app.bots.max_bot
python -m app.workers
```

Основные команды:

```text
/start  /menu  /whoami  /structure  /faculty
/set_password  /groups  /delete_my_data
```

## Тестирование

```bash
pytest -q
pytest --cov=app tests
ruff check .
```

Проект содержит тесты API, ролей и границ доступа, аутентификации, ботов, синхронизации расписания, миграций и интерфейса.

## Основные команды

```bash
python manage.py init
python manage.py check
python manage.py create-admin --login ivanov --role faculty_admin
python manage.py set-group-password БАиА25-1 --create
python manage.py reset-password --login ivanov
python manage.py revoke-sessions --login ivanov
python manage.py backup
python manage.py cleanup
```

## Безопасность

- Пароли хранятся с Argon2id.
- Access-токены краткоживущие, refresh-токены ротируются.
- Повторное использование отозванного refresh-токена аннулирует сессии.
- Учётные записи блокируются после неудачных попыток входа.
- Загрузка файлов ограничена типом и проверкой содержимого.
- Ответы снабжены защитными заголовками и ограничением частоты запросов.
- Аудит фиксирует значимые действия пользователей.

## Структура папок

```text
.
├── app/             backend-приложение
├── alembic/         миграции БД
├── docker/          nginx и резервное копирование
├── tests/           тестовый набор
├── ui/              исходники PWA-интерфейса
├── web/             собранная PWA-вариант
├── Dockerfile
├── docker-compose.yml
├── requirements.txt
└── pyproject.toml
```

## Вклад в проект

Перед отправкой изменений:

1. Создайте отдельную ветку от `main`.
2. Добавьте тесты для нового поведения.
3. Проверьте форматирование и тесты.
4. Не коммитьте `.env`, базы данных и реальные идентификаторы.
