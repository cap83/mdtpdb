# MDTPDB

**Metadata-Driven Tabular Platform, DuckDB Backend** — платформа для
аналитической работы с табличными данными: PostgreSQL-wire и Arrow Flight,
хранение в parquet, каталог метаданных и вычислительный движок на DuckDB.
Каталог определяет, какие таблицы существуют, где лежат их данные и кому
разрешён доступ; SQL переписывается по каталогу перед выполнением.

Версия: **0.0.1**.

> [!WARNING]
> **Ранняя стадия разработки.** Проект активно развивается и **не
> рекомендуется для production**: API, схема каталога, поведение SQL и
> форматы на диске могут меняться без предупреждения; гарантий стабильности
> и безопасности пока нет.

## Документация

- [Русская документация](doc/ru/README.md)
- [English documentation](doc/README.md)
- [Руководство пользователя (RU)](doc/ru/user-guide.md) · [User guide (EN)](doc/user-guide.md)
- [Архитектура (RU)](doc/ru/arch.md) · [Architecture (EN)](doc/arch.md)
- [SQL reference (RU)](doc/ru/sql-reference.md) · [SQL reference (EN)](doc/sql-reference.md)
- [Деплой на Linux (RU)](doc/ru/deploy.md) · [Deploy on Linux (EN)](doc/deploy.md)
- [Установщики для Windows](packaging/windows/README.md)

## Быстрый старт

Windows, проектное окружение:

```powershell
.\.venv\Scripts\python.exe src\server.py
```

Сервер слушает PostgreSQL (`5432`) и Arrow Flight (`8815`). Каталог
метаданных — `data/system.db`, данные — папки parquet. Подробности в
руководстве пользователя.

---

Изначально проект назывался «Made with Duct Tape and Prayers».
