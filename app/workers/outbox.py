"""
app/workers/outbox.py — отправка сообщений из очереди.

Паттерн Transactional Outbox: сообщение сохраняется в БД в той же
транзакции, что и породившее его действие, а отправляется отдельным
процессом. Это гарантирует, что уведомление не потеряется при сбое
и не уйдёт дважды.
"""

from __future__ import annotations

import asyncio
import json
from datetime import timedelta

from app.core.config import settings
from app.core.database import session_scope
from app.core.logging_config import get_logger
from app.models import OutboxMessage, utcnow

log = get_logger("outbox")

BATCH_SIZE = 25
POLL_INTERVAL = 5          # секунд между опросами очереди
MAX_ATTEMPTS = 5
SEND_PAUSE = 0.05          # пауза между отправками: лимиты мессенджеров


async def _send_telegram(recipient_id: int, text: str) -> None:
    if not settings.TELEGRAM_BOT_TOKEN:
        raise RuntimeError("TELEGRAM_BOT_TOKEN не задан")
    import httpx

    async with httpx.AsyncClient(timeout=20) as client:
        r = await client.post(
            f"https://api.telegram.org/bot{settings.TELEGRAM_BOT_TOKEN}/sendMessage",
            json={"chat_id": recipient_id, "text": text, "parse_mode": "HTML"},
        )
        if r.status_code != 200:
            raise RuntimeError(f"Telegram API {r.status_code}: {r.text[:200]}")


async def _send_max(recipient_id: int, text: str) -> None:
    """
    Получатель передаётся в query-параметре, а не в теле запроса.

    В теле MAX ждёт только NewMessageBody: text, attachments, format.
    Поля recipient там нет — прежний вариант получал 400 «Unknown
    recipient», и напоминания в MAX не доходили вовсе. Формат должен
    совпадать с app/bots/max_bot.py: отправка идёт в те же диалоги.
    """
    if not settings.MAX_BOT_TOKEN:
        raise RuntimeError("MAX_BOT_TOKEN не задан")
    import httpx

    from app.core.tls import ssl_context

    async with httpx.AsyncClient(timeout=20, verify=ssl_context()) as client:
        r = await client.post(
            f"{settings.MAX_API_BASE}/messages",
            headers={"Authorization": settings.MAX_BOT_TOKEN},
            params={"user_id": recipient_id},
            json={"text": text},
        )
        if r.status_code >= 400:
            raise RuntimeError(f"MAX API {r.status_code}: {r.text[:200]}")


SENDERS = {"telegram": _send_telegram, "max": _send_max}


def recover_stuck_messages(minutes: int = 10) -> int:
    """
    Возвращает в очередь сообщения, зависшие в состоянии «отправляется».

    Такое случается, если процесс остановили между отметкой «взято в работу»
    и записью результата: при перезапуске сервиса или нехватке памяти.
    Без этой процедуры сообщения не ушли бы никогда — запрос выбирает
    только записи со статусом «в очереди».
    """
    threshold = utcnow() - timedelta(minutes=minutes)
    with session_scope() as db:
        recovered = (
            db.query(OutboxMessage)
            .filter(OutboxMessage.status == "sending",
                    OutboxMessage.created_at < threshold,
                    OutboxMessage.attempts < MAX_ATTEMPTS)
            .update({"status": "pending"}, synchronize_session=False)
        )
    if recovered:
        log.warning("Возвращены в очередь зависшие сообщения", count=recovered)
    return recovered


async def process_batch() -> int:
    """Обрабатывает одну порцию сообщений. Возвращает число отправленных."""
    sent = 0
    with session_scope() as db:
        rows = (
            db.query(OutboxMessage)
            .filter(OutboxMessage.status == "pending",
                    OutboxMessage.attempts < MAX_ATTEMPTS)
            .order_by(OutboxMessage.created_at)
            .limit(BATCH_SIZE)
            .all()
        )
        if not rows:
            return 0

        # Помечаем взятые в работу, чтобы параллельный процесс их не подхватил
        for msg in rows:
            msg.status = "sending"
            msg.attempts = (msg.attempts or 0) + 1
        db.commit()

        for msg in rows:
            sender = SENDERS.get(msg.channel)
            if not sender:
                msg.status = "failed"
                msg.last_error = f"Неизвестный канал: {msg.channel}"
                continue
            try:
                payload = json.loads(msg.payload)
                await sender(msg.recipient_id, payload.get("text", ""))
                msg.status = "sent"
                msg.processed_at = utcnow()
                sent += 1
            except Exception as exc:
                error = str(exc)[:500]
                if msg.attempts >= MAX_ATTEMPTS:
                    msg.status = "failed"
                    log.warning("Сообщение не доставлено", id=msg.id, error=error)
                else:
                    msg.status = "pending"   # повтор на следующем цикле
                msg.last_error = error
            await asyncio.sleep(SEND_PAUSE)
        db.commit()

    if sent:
        log.info("Отправлено сообщений", count=sent)
    return sent


async def cleanup_old() -> None:
    """Удаляет доставленные сообщения старше недели."""
    with session_scope() as db:
        removed = (
            db.query(OutboxMessage)
            .filter(OutboxMessage.status == "sent",
                    OutboxMessage.processed_at < utcnow() - timedelta(days=7))
            .delete(synchronize_session=False)
        )
        if removed:
            log.info("Удалены отправленные сообщения", count=removed)


async def run_forever() -> None:
    log.info("Обработчик очереди сообщений запущен")

    # При старте возвращаем в очередь всё, что зависло
    # после предыдущей остановки сервиса
    recover_stuck_messages(minutes=0)

    ticks = 0
    while True:
        try:
            await process_batch()
            ticks += 1
            if ticks % 120 == 0:      # примерно раз в десять минут
                recover_stuck_messages()
            if ticks % 720 == 0:      # примерно раз в час
                await cleanup_old()
        except Exception as exc:
            log.exception("Сбой обработчика очереди", error=str(exc))
        await asyncio.sleep(POLL_INTERVAL)
