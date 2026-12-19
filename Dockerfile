# ═══ Сборка ═══════════════════════════════════════════════════════
FROM python:3.12-slim AS builder

ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1

RUN apt-get update && apt-get install -y --no-install-recommends \
        build-essential libpq-dev \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /build
COPY requirements.txt .
RUN python -m venv /opt/venv && \
    /opt/venv/bin/pip install --upgrade pip && \
    /opt/venv/bin/pip install -r requirements.txt

# ═══ Исполнение ═══════════════════════════════════════════════════
FROM python:3.12-slim AS runtime

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PATH="/opt/venv/bin:$PATH" \
    TZ=Europe/Moscow

# tzdata обязателен: без него переменная TZ игнорируется и напоминания
# уходили бы по UTC, то есть на три часа позже московского времени.
# ca-certificates нужен для проверки сертификатов api.telegram.org.
RUN apt-get update && apt-get install -y --no-install-recommends \
        libpq5 curl tini tzdata ca-certificates \
    && ln -snf /usr/share/zoneinfo/$TZ /etc/localtime \
    && echo $TZ > /etc/timezone \
    && update-ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd -r fa --gid 1000 \
    && useradd -r -g fa --uid 1000 --create-home fa

COPY --from=builder /opt/venv /opt/venv

WORKDIR /srv/app
COPY --chown=fa:fa . .

RUN mkdir -p /srv/app/data/homework_files \
             /srv/app/data/material_files \
             /srv/app/data/backups \
    && chown -R fa:fa /srv/app/data

USER fa
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD curl -fsS http://localhost:8000/health/live || exit 1

# tini корректно обрабатывает сигналы и не оставляет процессов-зомби
ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["gunicorn", "app.main:app", "-c", "gunicorn.conf.py"]
