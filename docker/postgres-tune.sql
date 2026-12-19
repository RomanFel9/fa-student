-- Базовая настройка PostgreSQL под нагрузку учебного портала.
-- Значения рассчитаны на сервер с 4 ГБ ОЗУ; при других объёмах
-- пересчитайте shared_buffers ≈ 25% ОЗУ, effective_cache_size ≈ 75%.
ALTER SYSTEM SET shared_buffers = '1GB';
ALTER SYSTEM SET effective_cache_size = '3GB';
ALTER SYSTEM SET work_mem = '16MB';
ALTER SYSTEM SET maintenance_work_mem = '256MB';
ALTER SYSTEM SET max_connections = 200;
ALTER SYSTEM SET random_page_cost = 1.1;          -- SSD
ALTER SYSTEM SET effective_io_concurrency = 200;
ALTER SYSTEM SET wal_buffers = '16MB';
ALTER SYSTEM SET checkpoint_completion_target = 0.9;
-- Логирование медленных запросов для диагностики
ALTER SYSTEM SET log_min_duration_statement = 500;
ALTER SYSTEM SET log_checkpoints = on;
ALTER SYSTEM SET log_lock_waits = on;
