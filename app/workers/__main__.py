"""
Точка входа фоновых процессов.

    python -m app.workers            все задачи
    python -m app.workers outbox     только очередь сообщений
    python -m app.workers scheduler  только планировщик
"""

from __future__ import annotations

import asyncio
import contextlib
import signal
import sys

from app.core.logging_config import configure_logging, get_logger

configure_logging()
log = get_logger("workers")


async def main() -> None:
    from app.workers import outbox, scheduler

    which = sys.argv[1] if len(sys.argv) > 1 else "all"
    tasks = []

    if which in ("all", "outbox"):
        tasks.append(asyncio.create_task(outbox.run_forever(), name="outbox"))
    if which in ("all", "scheduler"):
        tasks.append(asyncio.create_task(scheduler.run_forever(), name="scheduler"))

    if not tasks:
        log.error("Неизвестная задача", requested=which)
        sys.exit(1)

    stop = asyncio.Event()

    def _shutdown(*_):
        log.info("Получен сигнал остановки")
        stop.set()

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, _shutdown)

    log.info("Фоновые процессы запущены", tasks=[t.get_name() for t in tasks])
    await stop.wait()

    for t in tasks:
        t.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    log.info("Фоновые процессы остановлены")


if __name__ == "__main__":
    from app.core.database import ensure_schema

    ensure_schema()
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(main())
