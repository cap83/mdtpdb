# Поддержка dbt

Поведение типов для новых типов: [dbt](clients/dbt.md).

dbt — это слой SQL-трансформаций для MDTPDB. Это не путь загрузки данных:
исходные таблицы загружаются через Arrow Flight (или небольшими SQL-записями),
а dbt строит поверх них вью, таблицы и data tests.

MDTPDB говорит по PostgreSQL-протоколу, поэтому dbt подключается через
стандартный адаптер `dbt-postgres`. Проверенный стек — `dbt-core 1.11.17` и
`dbt-postgres 1.11.0` (dbt v1). Пример в репозитории находится в
[`examples/dbt`](../../examples/dbt/README.md), интеграционный тест —
[`tests/integration_sql/test_dbt.py`](../../tests/integration_sql/test_dbt.py).

## Быстрый старт

Установка адаптера:

```bash
python -m pip install "dbt-core==1.11.17" "dbt-postgres==1.11.0"
```

Создайте исходную таблицу для примера:

```sql
CREATE TABLE public.raw_orders (
    id INTEGER,
    status VARCHAR,
    amount DOUBLE,
    sold_at TIMESTAMP
);
```

Затем настройте профиль и запустите dbt из репозитория:

```bash
export MDTPDB_DBT_HOST=127.0.0.1
export MDTPDB_DBT_PORT=5432
export MDTPDB_DBT_DBNAME=main
export MDTPDB_DBT_SCHEMA=dbt_dev
export MDTPDB_DBT_PASSWORD=secret123

dbt seed     --profiles-dir examples/dbt --project-dir examples/dbt
dbt debug    --profiles-dir examples/dbt --project-dir examples/dbt
dbt run      --profiles-dir examples/dbt --project-dir examples/dbt \
  --event-time-start 2026-01-01 --event-time-end 2026-03-01
dbt snapshot --profiles-dir examples/dbt --project-dir examples/dbt
dbt test     --profiles-dir examples/dbt --project-dir examples/dbt
```

Тип профиля — `postgres`; отдельный адаптер-пакет для MDTPDB не требуется.
В примере есть view, table, incremental-модели delete+insert, merge-alias,
microbatch и append, seed, timestamp snapshot, generic tests и совместимостные
макросы, описанные ниже. `dbt debug` также проверяет наличие `git` в `PATH`; для
`run`/`test`/`snapshot` он не нужен. Без флагов event-time microbatch
выполняет все батчи от `begin` до текущего времени.

## Проверенный объём

| Возможность | Статус | Примечание |
| --- | --- | --- |
| Материализация `view` | проверено | dbt создаёт временную view с parenthesized `SELECT`, затем переименовывает её; MDTPDB это поддерживает. |
| Материализация `table` | проверено | dbt готовит таблицу в целевой схеме и переименовывает её; MDTPDB переносит папку parquet вместе с rename. |
| Generic data tests | проверено | Тесты `unique` и `not_null` выполняются как обычные `SELECT`. |
| `seed` | проверено с макросами примера | Макрос seed добавляет `WAIT 30` к каждому батчевому `INSERT`. |
| Incremental `delete+insert` | проверено с макросами примера | Нужны макросы из [`examples/dbt/macros/mdtpdb.sql`](../../examples/dbt/macros/mdtpdb.sql). |
| Incremental `append` | проверено с макросами примера | Те же макросы добавляют `WAIT 30` и используют catalog-таблицу для staging. |
| Incremental стратегия `merge` | проверено как alias | Перенаправляется на тот же full-row delete+insert; это не нативный `MERGE`. `merge_update_columns` и `merge_exclude_columns` отклоняются. |
| Стратегия `microbatch` | проверено с макросами примера | Требует `event_time`, `batch_size`, `begin` и `unique_key`; dbt сам добавляет event-time фильтры, каждый батч приходит в merge-alias. Per-batch staging удаляется. |
| Timestamp `snapshot` | проверено с макросами примера | Staging — catalog-таблица; `UPDATE ... FROM` и `INSERT` истории выполняются отдельными запросами с `WAIT`; staging удаляется после запуска. |
| Snapshot `check`-стратегии | пока не сертифицированы | Не ожидайте их работы без отдельного прохода совместимости. |

Макросы проекта решают два ограничения MDTPDB:

- постоянные `INSERT`/`UPDATE`/`DELETE` ставятся в очередь. Запрос с
  суффиксом `WAIT 30` ждёт завершения, поэтому seed, incremental и microbatch
  не заканчиваются раньше, чем строки станут видимыми;
- worker-процессы очереди DML не видят session `TEMP`-таблицы. Пример
  превращает staging-отношения incremental, microbatch и snapshot в обычные
  таблицы целевой схемы и удаляет их через hooks модели, merge-макрос и
  post-snapshot макрос.
  История snapshot при этом не атомарна: сбой между `UPDATE` и `INSERT` может
  оставить частично обновлённую историю.

`view`, `table` и data tests работают со стандартным адаптером и без этих
макросов. Перед использованием incremental-моделей или snapshots добавьте
макросы примера в свой dbt-проект.

## Стратегия merge

MDTPDB не реализует PostgreSQL `MERGE INTO`. Тем не менее пример принимает
`incremental_strategy: merge` с `unique_key`: макрос стратегии перенаправляет
его на существующий full-row путь `delete+insert`. Это удобно для проектов,
где уже указан `merge`, но это не нативный merge с сохранением частичных
обновлений. Модели, которым нужны частичные обновления, не должны
использовать этот alias; `merge_update_columns` и `merge_exclude_columns`
вызывают ошибку компиляции, а не игнорируются молча. Нативный `MERGE`
остаётся отдельной будущей реализацией.

## Границы транзакций

dbt открывает транзакции и ожидает `BEGIN`, `COMMIT`, `ROLLBACK`. MDTPDB
принимает эти команды как command tags, но они не дают ACID-изоляцию и откат
постоянных данных MDTPDB. DDL и поставленный в очередь DML применяются
сразу.

Неудачный запуск dbt поэтому может оставить уже созданные вью/таблицы или уже
применённый DML. С макросами incremental из примера каждый DML ждёт
завершения; без них dbt может продолжить работу, пока постоянный DML ещё
стоит в очереди. Это та же граница, что описана для PostgreSQL-протокола и
SQLAlchemy.

## Серверная совместимость

В рамках dbt-среза добавлены следующие PostgreSQL-совместимые поведения:

- ведущие SQL-комментарии (query comment, который вставляет dbt) игнорируются
  при разборе catalog-команд и постоянного DML;
- `CREATE TABLE ... AS (SELECT ...)` и `CREATE VIEW ... AS (SELECT ...)`
  принимают parenthesized-форму запроса, которую использует dbt;
- `ALTER TABLE|VIEW ... RENAME TO ...` переименовывает отношение в текущей
  схеме; папка managed-таблицы переносится вместе с метаданными;
- `INSERT INTO ... (SELECT ...)` принимает parenthesized источник.

Это сознательно не полная PostgreSQL-реализация `ALTER`. Например,
`CREATE OR REPLACE VIEW` и общий DDL колонок/индексов в этот срез не входят.

## Замечание о версии

Проверенный путь — стек dbt v1 (`dbt-core` + `dbt-postgres`). dbt v2 —
отдельная поставка; в этом проходе она не оценивалась.
