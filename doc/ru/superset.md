# Поддержка Superset

Для Apache Superset 6.1 есть опциональный пакет совместимости
[`mdtpdb-superset`](../../packages/mdtpdb-superset/README.md).

Superset — это BI- и SQL-интерфейс; он не загружает данные в MDTPDB. Массовая
загрузка по-прежнему идёт через Arrow Flight `do_put`.

## Зачем нужен пакет

Superset 6.1 закрепляет SQLAlchemy 1.4. Штатный PostgreSQL-диалект выбирает
reflection-запросы для PostgreSQL 10+ по версии сервера. Эти запросы вызывают
`pg_get_serial_sequence`, `json_build_object` и `generate_subscripts`, а также
используют тип `regclass`. MDTPDB такие функции и типы не реализует.

Со штатным PostgreSQL-диалектом Superset подключается и выполняет запросы в
SQL Lab, но создание table dataset падает на reflection колонок и ограничений.
Опциональный пакет регистрирует SQLAlchemy-диалект `mdtpdb` (driver `psycopg2`)
и отдельный Superset engine spec `mdtpdb`. Поэтому Superset видит базу как
**MDTPDB**, а не как PostgreSQL. Диалект использует путь reflection для
PostgreSQL 9.6 и пустые метаданные ограничений/индексов; engine spec
переиспользует PostgreSQL-генерацию SQL и time grain из Superset.

## Установка

Установите пакет в Python-окружение Superset:

```bash
pip install mdtpdb-superset
```

Для официального Docker-образа Superset 6.1 нужен `psycopg2` в том же
окружении. Минимальный образ:

```dockerfile
FROM apache/superset:6.1.0
USER root
RUN uv pip install --python /app/.venv/bin/python --no-cache \
    psycopg2-binary mdtpdb-superset
USER superset
```

Требуется MDTPDB 0.6.0 или новее: Superset использует `pg_backend_pid()` для
метаданных отмены запроса.

## Подключение

SQLAlchemy URI:

```text
mdtpdb+psycopg2://admin:secret@127.0.0.1:55450/main
```

Backend и engine Superset — `mdtpdb`; SQLAlchemy driver — `psycopg2`.

## Проверенный объём

Проверенный стек: MDTPDB 0.6.0, Apache Superset 6.1.0, SQLAlchemy 1.4.54,
psycopg2 2.9.13 и Python 3.10. Проверены:

- engine spec MDTPDB (`engine=mdtpdb`, driver `psycopg2`);
- тест подключения к базе;
- список схем и таблиц;
- запросы в SQL Lab;
- создание table dataset с отражёнными колонками и типами;
- создание простого графика и выполнение его запроса;
- `pg_backend_pid()` через PostgreSQL wire-протокол.

Отражаются только колонки, таблицы, схемы и вью. Primary key, foreign key,
индексы, unique/check-ограничения и комментарии возвращаются пустыми, потому
что MDTPDB не моделирует и не проверяет такие объекты. Layout дашбордов и
алерты/отчёты Superset отдельно не сертифицировались.

Пользовательские типы `mdp` отражаются как `MDTPDBUserDefinedType`, массивы
расширенных скалярных типов — как `text[]`/`ARRAY(TEXT)`, а массивы pguint и
ENUM сохраняют custom array OID. Автоматическое определение типа для таких
user-defined колонок в чартах остаётся обобщённым. См.
[поведение типов в Superset](clients/superset.md).

В Superset 7 используется SQLAlchemy 2.0; этот пакет рассчитан на Superset 6.1
и SQLAlchemy 1.4, поэтому для 7.x потребуется порт engine spec на SQLAlchemy 2.
