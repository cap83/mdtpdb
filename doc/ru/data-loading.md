# Загрузка данных

MDTPDB поддерживает два пути загрузки:

1. **Arrow Flight `do_put`** — управляемая загрузка: сервер сам пишет parquet
   в папку таблицы и обновляет каталог.
2. **Папка с parquet** — внешняя таблица: файлы остаются на месте, MDTPDB
   хранит только путь и читает их.

Полная английская версия с дополнительными деталями:
[Data loading](../data-loading.md).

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
- сервер сам пишет parquet и обновляет manifest;
- `append` добавляет файл, `overwrite` атомарно заменяет содержимое;
- старые файлы после `overwrite` удаляются compactor’ом с учётом
  `grace_seconds`;
- работают те же права и аутентификация, что и для SQL;
- подходит любой Arrow Flight-клиент: PyArrow, pandas, Polars.

### Пример

```python
import pyarrow as pa
from mdtpdb.protocols.flight_client import MdtpFlightClient

client = MdtpFlightClient("grpc://127.0.0.1:8815")
client.login(user="admin", password="secret", database="demo")

table = pa.table({
    "sale_id": [1, 2, 3],
    "region": ["eu", "us", "eu"],
    "amount": [49.9, 19.9, 199.0],
})

result = client.put(table, "sales", database="demo", mode="append")
print(result)
client.logout()
```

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
- один очень большой пакет материализуется в памяти родительского процесса;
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
- [Примеры](../../examples/README.md)
