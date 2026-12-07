# Документация MDTPDB

**Metadata-Driven Tabular Platform, DuckDB Backend.**

- [Сценарии использования](use-cases.md) — аналитики, S3 parquet, BI-витрины для Superset;
- [Быстрый старт](quickstart.md) — запуск, подключение, INSERT/SELECT, постоянная таблица;
- [Руководство пользователя](user-guide.md) — подключение, SQL, каталог, загрузка, права, сессии;
- [Загрузка данных](data-loading.md) — Flight, пакеты, папки parquet;
- [Импорт базы DuckDB](import-duckdb.md) — импорт файла `.duckdb` в новую базу;
- [Роли](roles.md) — роли PostgreSQL-стиля и наследование прав;
- [SQL-регрессия](../tests/integration_sql/README.md) — сквозные сценарии на свежем образе;
- [Руководство администратора](admin-guide.md) — деплой, права, backup, TLS, compaction;
- [Примеры](../../examples/README.md) — запускаемые скрипты загрузки, запросов и обслуживания.
- [Архитектура](arch.md) — каталог, сессии, переписывание SQL, хранение, планы;
- [SQL reference](sql-reference.md) — операторы, типы и функции;
- [Приложение: функции DuckDB](functions-appendix.md) — сгенерированный список функций;
- [Бенчмарк](benchmark.md) — замеры загрузки и запросов;
- [Деплой на Linux](deploy.md) — Docker, тесты, compose, диагностика.
- [Метрики](metrics.md) — Prometheus endpoint и список метрик.
- [Внешние таблицы S3](s3.md) — read-only parquet-префиксы в S3/MinIO.
- [Манифест бэкапа](backup.md) — файлы для файлового бэкапа.
- [Обзор безопасности](security.md) — находки, TLS и чек-лист развёртывания.
- [История версий](CHANGELOG.md) — release notes для каждой версии.
- [Лицензия](../../LICENSE) — Apache License 2.0; сторонние компоненты — [third-party notices](../../THIRD_PARTY_NOTICES.md).
- [English documentation](../README.md)

0.1.10 — текущий стабильный релиз. Совместимость и обновление см. в [истории версий](CHANGELOG.md).
