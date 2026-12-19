"""Конфигурация Gunicorn для production."""
import multiprocessing
import os

_cpu = multiprocessing.cpu_count()
workers = int(os.getenv("WEB_CONCURRENCY", min(_cpu * 2 + 1, 12)))
worker_class = "uvicorn.workers.UvicornWorker"
worker_connections = 1000

bind = os.getenv("BIND", "0.0.0.0:8000")
backlog = 2048

timeout = 60                # загрузка файлов может быть долгой
graceful_timeout = 30
keepalive = 5

# Перезапуск воркеров предотвращает накопление утечек памяти.
# Разброс не даёт всем воркерам перезапуститься одновременно.
max_requests = 2000
max_requests_jitter = 400

preload_app = True          # экономия памяти за счёт copy-on-write

accesslog = None            # свой структурный access-лог
errorlog = "-"
loglevel = os.getenv("LOG_LEVEL", "info").lower()

limit_request_line = 8190
limit_request_fields = 100
limit_request_field_size = 8190


def on_starting(server):
    server.log.info(f"Запуск {workers} воркеров ({_cpu} CPU)")


def worker_int(worker):
    worker.log.info(f"Воркер {worker.pid} получил сигнал завершения")
