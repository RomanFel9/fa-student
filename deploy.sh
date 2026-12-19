#!/usr/bin/env bash
#
# deploy.sh — быстрый запуск ФА Студент на Linux-сервере через Docker Compose.
#
# Поднимает: PostgreSQL, Redis, миграции, API, фоновые процессы,
# nginx и резервное копирование (см. docker-compose.yml). Боты Telegram/MAX
# включаются сами, если в .env заполнен соответствующий токен.
#
#   ./deploy.sh              собрать и запустить (первый раз создаст .env)
#   ./deploy.sh up           то же самое
#   ./deploy.sh down         остановить и убрать контейнеры
#   ./deploy.sh restart      down + up
#   ./deploy.sh status       список контейнеров и их здоровье
#   ./deploy.sh logs [служба]   логи живым потоком (по умолчанию — все службы)
#   ./deploy.sh update       git pull (если это git-репозиторий) + пересборка
#
# Требует: Docker 20.10+ с плагином Compose v2 (команда `docker compose`).

set -euo pipefail

BASE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$BASE"

# ── Вывод ────────────────────────────────────────────────────────────
if [ -t 1 ]; then
    RED=$'\033[0;31m'; GREEN=$'\033[0;32m'; YELLOW=$'\033[0;33m'
    BOLD=$'\033[1m'; RESET=$'\033[0m'
else
    RED=''; GREEN=''; YELLOW=''; BOLD=''; RESET=''
fi

ok()   { echo "  ${GREEN}✓${RESET} $*"; }
warn() { echo "  ${YELLOW}!${RESET} $*"; }
err()  { echo "  ${RED}✗${RESET} $*" >&2; }
step() { echo; echo "${BOLD}$*${RESET}"; echo "────────────────────────────────────────────────────"; }

# ── Проверка окружения ──────────────────────────────────────────────

check_requirements() {
    step "Проверка окружения"
    local missing=0

    if ! command -v docker >/dev/null 2>&1; then
        err "Не найдена команда docker — установите Docker Engine"
        missing=1
    fi
    if ! docker compose version >/dev/null 2>&1; then
        err "Не найден плагин docker compose (нужен Docker 20.10+ с Compose v2)"
        missing=1
    fi

    if [ "$missing" -ne 0 ]; then
        err "Установите недостающее и запустите снова"
        exit 1
    fi
    ok "docker и docker compose на месте"
}

# ── Файл .env ────────────────────────────────────────────────────────

random_b64() {
    openssl rand -base64 48 2>/dev/null | tr -d '\n' \
        || python3 -c "import secrets; print(secrets.token_urlsafe(48))"
}

random_hex() {
    openssl rand -hex 24 2>/dev/null \
        || python3 -c "import secrets; print(secrets.token_hex(24))"
}

# Заполняет пустую настройку в .env, не трогая уже вписанные значения
fill_if_empty() {
    local name="$1" value="$2"
    if grep -qE "^${name}=.+" .env; then
        return
    fi
    if grep -qE "^${name}=" .env; then
        sed -i "s|^${name}=.*|${name}=${value}|" .env
    else
        echo "${name}=${value}" >> .env
    fi
    ok "${name} сгенерирован автоматически"
}

ensure_env() {
    step "Файл .env"
    if [ ! -f .env ]; then
        if [ ! -f .env.example ]; then
            err ".env.example не найден рядом со скриптом"
            exit 1
        fi
        cp .env.example .env
        ok "Создан .env из .env.example"
    else
        ok ".env уже существует — заполненные значения не трогаю"
    fi

    # DATABASE_URL в .env для Docker неважен: docker-compose.yml задаёт
    # его сам через переменные окружения контейнеров (PostgreSQL вместо
    # SQLite из .env.example) — трогать эту строку незачем.
    fill_if_empty SECRET_KEY "$(random_b64)"
    fill_if_empty POSTGRES_PASSWORD "$(random_hex)"

    if ! grep -qE "^ENVIRONMENT=production" .env; then
        warn "ENVIRONMENT в .env не production — поправьте перед боевым запуском"
    fi
    if grep -qE "^(CORS_ORIGINS|TRUSTED_HOSTS)=\*" .env; then
        warn "CORS_ORIGINS/TRUSTED_HOSTS=* — с этим приложение не стартует в production"
        warn "Впишите в .env настоящий домен, например: CORS_ORIGINS=https://ваш-домен.ru"
    fi
    if ! grep -qE "^TELEGRAM_BOT_TOKEN=.+" .env && ! grep -qE "^MAX_BOT_TOKEN=.+" .env; then
        warn "Ни один токен бота не задан — поднимутся только сайт и API"
    fi
}

# Профили docker compose для ботов включаются сами, если токен на месте —
# так же, как это уже устроено в run.py для локального запуска
bot_profile_args() {
    local args=()
    if grep -qE "^TELEGRAM_BOT_TOKEN=.+" .env; then args+=(--profile telegram); fi
    if grep -qE "^MAX_BOT_TOKEN=.+" .env; then args+=(--profile max); fi
    if [ "${#args[@]}" -gt 0 ]; then
        printf '%s\0' "${args[@]}"
    fi
}

# ── Команды ──────────────────────────────────────────────────────────

wait_for_api() {
    step "Ожидание готовности API"
    local i
    for i in $(seq 1 30); do
        if docker compose exec -T api curl -fsS http://localhost:8000/health/live >/dev/null 2>&1; then
            ok "API отвечает"
            return 0
        fi
        sleep 2
    done
    warn "API не ответил за минуту — смотрите: ./deploy.sh logs api"
}

cmd_up() {
    check_requirements
    ensure_env

    step "Сборка и запуск контейнеров"
    local profile_args=()
    while IFS= read -r -d '' arg; do profile_args+=("$arg"); done < <(bot_profile_args)
    docker compose "${profile_args[@]}" up -d --build
    ok "Контейнеры запущены"

    wait_for_api

    step "Первичная настройка (структура университета, администратор)"
    echo "  Логин и пароль администратора печатаются один раз — при первом запуске."
    docker compose exec -T api python manage.py init

    step "Готово"
    docker compose ps
    echo
    ok "API:    http://localhost:8000  (за nginx — см. PUBLIC_BASE_URL в .env)"
    echo "  Логи:      ./deploy.sh logs"
    echo "  Статус:    ./deploy.sh status"
    echo "  Остановка: ./deploy.sh down"
}

cmd_down() {
    check_requirements
    step "Остановка"
    docker compose down
    ok "Контейнеры остановлены и убраны"
}

cmd_restart() {
    cmd_down
    cmd_up
}

cmd_status() {
    check_requirements
    docker compose ps
}

cmd_logs() {
    check_requirements
    if [ $# -gt 0 ]; then
        docker compose logs -f --tail=200 "$@"
    else
        docker compose logs -f --tail=200
    fi
}

cmd_update() {
    check_requirements
    if [ -d .git ]; then
        step "Обновление кода"
        git pull
        ok "Код обновлён"
    else
        warn "Это не git-репозиторий — код обновите вручную (например, новым архивом)"
    fi
    cmd_up
}

# ── Точка входа ──────────────────────────────────────────────────────

case "${1:-up}" in
    up)      cmd_up ;;
    down)    cmd_down ;;
    restart) cmd_restart ;;
    status)  cmd_status ;;
    logs)    shift; cmd_logs "$@" ;;
    update)  cmd_update ;;
    -h|--help)
        sed -n '2,17p' "$0" | sed 's/^# \{0,1\}//'
        ;;
    *)
        err "Неизвестная команда: $1"
        echo "  Справка: ./deploy.sh --help"
        exit 1
        ;;
esac
