#!/bin/sh
# Резервное копирование БД каждые сутки в 03:00 по московскому времени.
# Копии старше RETENTION_DAYS удаляются.
set -eu
RETENTION_DAYS="${RETENTION_DAYS:-30}"
echo "[backup] служба запущена, хранение копий: ${RETENTION_DAYS} дн."

while true; do
    NOW=$(date +%s)
    NEXT=$(date -d "tomorrow 03:00" +%s 2>/dev/null || echo $((NOW + 86400)))
    SLEEP=$((NEXT - NOW))
    [ "$SLEEP" -le 0 ] && SLEEP=86400
    echo "[backup] следующая копия через $((SLEEP / 3600)) ч."
    sleep "$SLEEP"

    STAMP=$(date +%Y%m%d_%H%M%S)
    FILE="/backups/fa_student_${STAMP}.sql.gz"
    echo "[backup] создание ${FILE}"
    if pg_dump --clean --if-exists --no-owner | gzip -9 > "$FILE"; then
        SIZE=$(du -h "$FILE" | cut -f1)
        echo "[backup] готово: ${FILE} (${SIZE})"
        # Проверяем, что архив читается
        gzip -t "$FILE" && echo "[backup] контроль целостности пройден"
    else
        echo "[backup] ОШИБКА создания копии" >&2
        rm -f "$FILE"
    fi
    find /backups -name "fa_student_*.sql.gz" -mtime "+${RETENTION_DAYS}" -delete
done
