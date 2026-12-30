# Секционирование

Секционирование управляется каталогом: в каталоге хранятся спецификация
партиций, границы/значения и manifest файлов каждой партиции. Имена директорий
не используются для вывода ключа партиционирования.

Реализация поддерживает RANGE и LIST-секционирование, один ключ на таблицу,
явно созданные партиции и декларативный lifecycle для RANGE с автосозданием
партиций и retention.

## SQL

```sql
CREATE TABLE events (
    event_date DATE,
    id BIGINT
) PARTITION BY RANGE (event_date);

ALTER TABLE events ADD PARTITION p2026_01
    FOR VALUES FROM ('2026-01-01') TO ('2026-02-01');

INSERT INTO events VALUES (DATE '2026-01-10', 1)
    WAIT 5;
```

LIST:

```sql
CREATE TABLE regions (
    region TEXT,
    id BIGINT
) PARTITION BY LIST (region);

ALTER TABLE regions ADD PARTITION p_eu
    FOR VALUES IN ('eu', 'uk');
```

Операции:

```sql
ALTER TABLE events ADD PARTITION p2026_03
    FOR VALUES FROM ('2026-03-01') TO ('2026-04-01');
ALTER TABLE events DROP PARTITION p2026_03;
ALTER TABLE events DETACH PARTITION p2026_01 TO '<abs path>';
ALTER TABLE events TRUNCATE PARTITION p2026_01;
TRUNCATE TABLE events;

-- Загрузка через буфер: новая или замена существующей партиции.
ALTER TABLE events ATTACH PARTITION p2026_03
    FOR VALUES FROM ('2026-03-01') TO ('2026-04-01')
    FROM TABLE staging.events_buf;
ALTER TABLE events REPLACE PARTITION p2026_01 FROM TABLE staging.events_buf;
ALTER TABLE events EXCHANGE PARTITION p2026_01 WITH TABLE staging.events_buf;

-- Декларативный lifecycle (RANGE, DATE/TIMESTAMP-ключ):
ALTER TABLE events SET PARTITION INTERVAL '1 month';
ALTER TABLE events SET PARTITION RETENTION '12 months';
```

`ATTACH PARTITION` и `REPLACE PARTITION` берут файлы из непартиционированной
managed-таблицы в той же базе. Имена и типы колонок источника должны точно
совпадать с target. Все строки источника проверяются на попадание в границы
или LIST-значения до публикации. `ATTACH` требует новую партицию и явные
границы `FOR VALUES ...`; `REPLACE` — существующую. Операция копирует файлы
источника в каталог партиции и публикует её manifest одним коммитом каталога,
поэтому читатель не видит частично загруженную партицию. Буфер-источник не
очищается: после успешной подмены его нужно `TRUNCATE` или перезаписать.
Старые файлы заменённой партиции сохраняются, пока их могут читать активные
reader'ы.

`EXCHANGE PARTITION p WITH TABLE source` меняет данные местами между
существующей непустой партицией и непартиционированной managed-таблицей
источника без копирования parquet-байтов. Используются hard links с обеих
сторон: target получает hard links на файлы источника, а источник — hard links
на старые файлы партиции. Источник и target должны быть на одной файловой
системе; иначе операция завершается ошибкой, а не молча переходит к
копированию. Таблица-источник сохраняет имя, но теперь содержит старые данные
партиции, поэтому после exchange её можно очистить `TRUNCATE` или удалить.
Исходные файлы сохраняются, пока их могут читать активные reader'ы.

Имена партиций — простые SQL-идентификаторы. RANGE полуоткрытый:
`[lower, upper)`. Значения LIST не повторяются. Менять партиции может владелец
таблицы или superuser.

`SET PARTITION INTERVAL` включает автосоздание подходящей RANGE-партиции,
когда INSERT/Flight ingest встречает отсутствующий bucket по DATE/TIMESTAMP.
`SET PARTITION RETENTION` удаляет активные RANGE-партиции, у которых upper
старше окна retention; просроченные партиции удаляются после ingest и во время
запусков compaction. `ALTER TABLE ... PARTITION BY ... INTERVAL` для
существующей таблицы также включает автосоздание будущих bucket’ов.

In-flight UPDATE/DELETE и compaction берут per-partition leases. Retention
пропускает lease-нутые партиции; DROP/DETACH/TRUNCATE PARTITION завершается
ошибкой, пока target lease-нут. Leases сейчас живут в памяти процесса с TTL и
не входят в каталог.

## Партиционирование существующей непартиционированной таблицы

Managed-таблицу без партиций можно преобразовать на месте:

```sql
ALTER TABLE uber.trips
    PARTITION BY RANGE (pickup_datetime) INTERVAL '1 month';
```

Операция поддерживает DATE/TIMESTAMP-ключ и интервалы `1 month`, `1 day`,
`1 year` (можно кратные, с выравниванием по месяцу/дню). Все файлы партиций
сначала пишутся в staging-каталог, затем каталог переключается одним
обновлением; только после этого удаляются старые плоские файлы. Операция
блокирующая и держит catalog write lock. Для ценной таблицы держите отдельную
копию исходных данных.

## Чтение и pruning

Для партиционированной таблицы rewriter собирает активные партиции, применяет
статический pruning из `WHERE` ближайшего `SELECT` и передаёт в `read_parquet`
только файлы выбранных партиций. Если подходящих партиций нет, таблица
заменяется пустым отношением с сохранением схемы.

Поддерживаются `=`, `<`, `<=`, `>`, `>=`, `BETWEEN`, `IN`, `AND`, `OR` для
прямого сравнения с ключом. Остальные выражения считаются неизвестными и
читают все партиции. Динамического pruning по JOIN нет.

По умолчанию `EXPLAIN` выводит `QUERY PLAN` в стиле PostgreSQL и добавляет
секцию `Partition pruning:` с выбранными именами партиций и файлами. При
`is_duckdb_explain = true` в исходном выводе DuckDB дополнительно появляется
строка `explain_key = 'partition_pruning'`, где `explain_value` — JSON с тем же
выбором по таблицам; статический pruning по-прежнему отражён, включая явный
пустой выбор.

```sql
SELECT partition_name, lower_bound, upper_bound, rows, file_count, state
FROM mdp.table_partitions
WHERE table_name = 'events';
```

## Запись

Permanent `INSERT` маршрутизирует строки условием по метаданным каталога и
пишет staging-дерево через `COPY ... PARTITION_BY`. Single-job путь читает
источник INSERT через lazy view с приведением к схеме target-таблицы;
объединённые батчи и автосоздание RANGE-партиций могут сначала материализовать
одну временную DuckDB-таблицу. Commit каталога затем переносит файлы в каталоги
затронутых партиций. Flight append по-прежнему разбивает входящий Arrow-батч
по ключу и пишет отдельный parquet в каждую затронутую партицию. Operation id
даёт идемпотентность файлов партиции. Строка без подходящей партиции или с
NULL-ключом завершает DML ошибкой.

## UPDATE и DELETE

Постоянные `UPDATE` и `DELETE` работают на партиционированных таблицах.
Ближайший `WHERE` по ключу партиции отсекает кандидатов до чтения файлов;
запрос без предиката по ключу сканирует все активные партиции. Подходящие файлы
переписываются по партициям, затем manifest-ы всех затронутых партиций
переключаются одним коммитом каталога. `mdp.table_partitions` показывает новые
rows/file counts.

Изменение ключа партиции в `UPDATE` пока не поддерживается: такой запрос падает
с SQLSTATE `0A000`, потому что перенос строки в другую партицию — отдельная
операция. Обновление неключевых колонок и поддерживаемые `DELETE` разрешены.

Hive-таблицы и Flight `mode=overwrite` для партиционированных таблиц пока не
реализованы; для manifest-level подмены используйте staging-таблицу с
`ATTACH`/`REPLACE`. Background и manual compaction независимо объединяют мелкие файлы
внутри каждой активной партиции через per-partition manifest CAS; устаревшие
файлы удаляются после настроенного grace-периода. UPDATE/DELETE также удаляют
устаревшие файлы best-effort после переключения manifest. Автоматический
lifecycle применяется только к RANGE на DATE/TIMESTAMP; LIST остаётся явным.
Для файлов удалённых партиций retention сейчас не использует grace-период.

## Расположение

```text
<database>/<schema>/<table>/
  partitions/
    p2026_01/
      dml-<operation>-p2026_01.parquet
```

`TableMetadata.partition_columns` оставлен для совместимости/внешних Hive
метаданных; managed-партиционирование использует `partition_strategy` и
`partition_column`. Метаданные партиций хранятся в `catalog_partition`.

## Совместимость

- Старые таблицы остаются непартиционированными, данные при обновлении не
  переносятся.
- Catalog upsert теперь перечисляет все колонки явно, поэтому добавление полей
  в старый каталог не сдвигает значения.
- `ALTER TABLE ... SET SCHEMA` переносит всю managed-папку таблицы, включая
  `partitions/`.
- `DROP TABLE` удаляет строки партиций и managed-папку.
