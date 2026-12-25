# Загрузка данных

MDTPDB поддерживает два пути загрузки:

1. **Arrow Flight `do_put`** — управляемая загрузка: сервер сам пишет parquet
   в папку таблицы и обновляет каталог.
2. **Папка с parquet** — внешняя таблица: файлы остаются на месте, MDTPDB
   хранит только путь и читает их.

> [!IMPORTANT]
> **DML — не штатный bulk-путь.** Для постоянных таблиц используйте Arrow
> Flight `do_put`. Если загрузка идёт через DML, всегда применяйте батчевые
> INSERT (сотни–тысячи строк в statement). Построчный INSERT — только
> совместимость и источник мелких parquet.

## Перед загрузкой

База должна существовать. Flight не выполняет DDL каталога, поэтому создайте
базу через PostgreSQL:

```sql
CREATE DATABASE demo;
```

Для новой таблицы нужно право `CREATE` на схему, для существующей —
`INSERT`. Права выдаются через `GRANT`.

## Загрузка через Flight

### Преимущества

- данные передаются в Arrow, без промежуточного CSV/JSON;
- временные типы, decimal, списки, структуры и расширенные типы MDTPDB
  сохраняются при передаче; см. [совместимость типов](type-compatibility.md);
- сервер сам пишет parquet и обновляет manifest;
- `append` добавляет файл, `overwrite` атомарно заменяет содержимое;
- старые файлы после `overwrite` удаляются compactor’ом с учётом
  `grace_seconds`;
- работают те же права и аутентификация, что и для SQL;
- подходит любой Arrow Flight-клиент: PyArrow, pandas, Polars.

Для новой таблицы Flight `do_put` создаёт колонки по Arrow-схеме. Для
расширенных типов MDTPDB (`HUGEINT`, `UHUGEINT`, `BIGNUM`/`VARINT`, `TIME_NS`,
`TIMETZ`, `TIMESTAMP_S/MS/NS`, `INTERVAL`, `BIT`, `UNION`, `GEOMETRY`,
`VARIANT`) сначала создайте таблицу через SQL `CREATE TABLE`, затем
добавляйте или заменяйте данные через Flight. Массивы этих расширенных типов
принимаются как Arrow-списки строк и отдаются текстовыми массивами
(`text[]` / `list<string>`); нативный тип DuckDB сохраняется в SQL и
`mdp_get_ddl`. Минимальный жизненный цикл описан в
[контракте системы типов](type-system.md).

### Пример

В примерах используется отдельный пакет `mdtpdb-client`. В окружении сервера
он установлен как зависимость; для внешнего проекта выполните
`pip install mdtpdb-client` (или `pip install "mdtpdb-client[pandas]"`, если
нужны `execute()`/`to_pandas()`).

```python
import pyarrow as pa
from mdtpdb_client import MdtpFlightClient

with MdtpFlightClient("grpc://127.0.0.1:8815") as client:
    client.login(user="admin", password="secret", database="demo")

    table = pa.table({
        "sale_id": [1, 2, 3],
        "region": ["eu", "us", "eu"],
        "amount": [49.9, 19.9, 199.0],
    })

    result = client.put(table, "sales", database="demo", mode="append")
    print(result)
```

Контекстный менеджер сам вызывает `logout()`. Для сжатия загружаемых
Arrow-батчей можно передать в `put()` параметр `compression="lz4"` или
`compression="zstd"`; результаты запросов сервер пока отправляет без сжатия.
Это **сжатие сетевого потока**, независимое от `parquet.compression`:
серверное `parquet.compression` управляет только файлами на диске, а поток
сжимает клиент. На локальной сети и при CPU-bound нагрузке `None` может быть
быстрее; на медленном канале `lz4`/`zstd` обычно ускоряют загрузку.

Готовый скрипт: [`examples/load_flight.py`](../../examples/load_flight.py).

Ответ `put` содержит `rows`, `file`, `registered` и `mode`. При первом
создании таблицы `registered=true`.

### Пакеты и compaction

Много маленьких `put` создаёт много `part-*.parquet`. Загружайте пакетами
примерно по 50 000–1 000 000 строк, затем при необходимости запускайте
compaction:

```python
client.compact(database="demo", table="sales", force=True)
```

Пример: [`examples/load_flight_batches.py`](../../examples/load_flight_batches.py).

### Ограничения

- база и схема должны быть созданы заранее;
- managed parquet использует глобальную политику `parquet.compression`
  (`snappy` по умолчанию, `zstd` для меньшего размера, `none` для максимальной
  скорости записи); она действует на все пути записи, а старые файлы
  переписываются только DML/compaction;
- Flight gateway и ingestion worker держат по одному батчу; большой
  одиночный пакет занимает память в gateway и в worker (включая
  shared-memory сегмент), поэтому предпочтительнее несколько средних батчей;
- сжатие потока (`put(compression=...)`) и сжатие файлов
  (`parquet.compression`) управляются независимо;
- для TLS используйте `grpc+tls://` и `--tls-ca`.

## Загрузка папки parquet

Внешняя таблица читает `**/*.parquet` на месте, данные не копируются.
Hive-разделы (`year=2026/month=01`) становятся колонками.

Сгенерируйте тестовую папку:

```powershell
.\.venv\Scripts\python.exe examples\generate_parquet_folder.py
```

Для Docker скопируйте папку внутрь контейнера:

```bash
docker cp examples/output/events mdtpdb:/app/data/external/events
docker exec -u root mdtpdb chown -R 10001:10001 /app/data/external/events
```

`docker cp` создаёт файлы от root; сервер работает под uid 10001 и должен
иметь доступ на чтение.

Зарегистрируйте и проверьте:

```sql
CREATE DATABASE IF NOT EXISTS parquet_demo;
-- подключитесь к parquet_demo

CREATE EXTERNAL TABLE events_folder
STORED AS PARQUET
LOCATION '/app/data/external/events';

SELECT count(*), min(event_time), max(event_time)
FROM events_folder;

SELECT year, month, count(*)
FROM events_folder
GROUP BY year, month
ORDER BY year, month;
```

Готовый SQL: [`examples/load_parquet_folder.sql`](../../examples/load_parquet_folder.sql).

Важно:

- путь видит **сервер**, а не клиент psql;
- папка должна быть доступна пользователю контейнера `mdtpdb` (uid 10001);
- внешняя таблица **read-only**, compaction её не трогает;
- `DROP TABLE` удаляет только запись каталога, parquet-файлы остаются;
- для S3 используйте `LOCATION 's3://bucket/prefix/'`, см. [S3](s3.md).

## Секционирование

Управляемого `PARTITION BY` в MDTPDB нет: Flight ingest, `CREATE TABLE ... AS
SELECT` и импорт DuckDB пишут плоские `part-*.parquet` в одну папку таблицы.
Поле каталога `partition_columns` зарезервировано и этими командами не
заполняется.

Секционированные данные поддерживаются через **read-only внешнюю таблицу** с
Hive-раскладкой:

```text
/app/data/external/events/
  year=2026/
    month=01/part-000.parquet
    month=02/part-000.parquet
```

```sql
CREATE EXTERNAL TABLE events_folder
STORED AS PARQUET
LOCATION '/app/data/external/events';

SELECT year, month, count(*)
FROM events_folder
GROUP BY year, month
ORDER BY year, month;
```

DuckDB выводит `year` и `month` из имён каталогов. Фильтр по этим колонкам
включает **partition pruning**: открываются только файлы подходящих
партиций. Проверка:

```sql
EXPLAIN SELECT *
FROM events_folder
WHERE year = 2026 AND month = '01';
```

В плане должны быть file filter и меньшее число сканируемых файлов, чем всего
партиций. Типы партиций выводятся автоматически (`year` обычно `BIGINT`,
`month` — `VARCHAR`), поэтому сравнивайте с литералом того же типа или
делайте явный cast.

Внешняя таблица остаётся read-only: нет `INSERT`, compaction, manifest и
`PARTITION BY`; `DROP TABLE` не удаляет папку. Та же Hive-раскладка работает
для S3-префиксов.

## Импорт базы DuckDB

Импортирует отдельный файл DuckDB в новую базу MDTPDB на parquet. Файл
должен быть доступен процессу сервера MDTPDB.

### SQL

```sql
SELECT mdp_import_duckdb('/imports/tpch-sf1.db', 'tpch');
```

Имя `name` необязательно — без него используется имя файла. Имя базы должно
начинаться с буквы или `_` и содержать только буквы, цифры и `_`.

Функция возвращает одну строку:

```text
database | schemas | tables | rows | views_skipped | location
```

### Что импортируется

- все обычные таблицы из всех несистемных схем;
- схема DuckDB `main` становится схемой MDTPDB `public`;
- каждая таблица записывается в parquet и регистрируется в каталоге;
- view, индексы, ограничения и последовательности не копируются
  (`views_skipped` показывает число пропущенных view).

Целевая база создаётся в корне данных рядом с базой по умолчанию
(`data/<name>`). Существующая база или папка не перезаписываются.

### Пример с официальной TPC-H базой DuckDB

Скачайте заранее сгенерированную базу на хосте сервера:

```bash
mkdir -p /srv/mdtpdb-imports
curl -L -o /srv/mdtpdb-imports/tpch-sf1.db \
  https://blobs.duckdb.org/data/tpch-sf1.db
```

Смонтируйте её в контейнер только для чтения (или скопируйте в volume):

```bash
docker run ... -v /srv/mdtpdb-imports:/imports:ro ...
```

Выполните под суперпользователем:

```sql
SELECT mdp_import_duckdb('/imports/tpch-sf1.db', 'tpch');
```

Затем подключитесь к базе `tpch`:

```sql
SHOW SCHEMAS;
SHOW TABLES;
SELECT count(*) FROM customer;
SELECT count(*) FROM lineitem;
```

На `tpch-sf1.db` импортируются 8 таблиц и 8 661 245 строк.

### Права

Функция доступна только суперпользователю. Импортированные объекты принадлежат
импортировавшему пользователю и подчиняются обычным правилам
`GRANT`/`REVOKE`. Автоматические гранты не создаются, если не настроены
default privileges.

### Безопасность

- Путь читает сервер, а не клиент.
- Имена базы, схем и таблиц проверяются до записи файлов.
- Импорт — разовая копия; файл DuckDB не остаётся подключённым, последующие
  изменения источника не отслеживаются.

## Что выбрать

| | Flight `do_put` | Папка parquet |
|---|---|---|
| Данные копируются | да, в папку таблицы | нет, читаются на месте |
| Запись | append/overwrite | read-only |
| Compaction | да | нет |
| Схема | из Arrow | выводится из файлов |
| Когда использовать | загрузка приложением | готовый parquet от другого процесса |

## См. также

- [Руководство администратора](admin-guide.md)
- [Руководство пользователя](user-guide.md)
- [SQL reference](sql-reference.md)
