# Node table-file API (внутренний, ansodp)

Это отдельный внутренний node-level API для ansodp. Он не входит в публичный
`mdtpdb.flight` control API и намеренно не добавляется в оглавление
документации и changelog.

Единица передачи — один parquet-файл таблицы. Часть таблицы можно перечислить,
экспортировать в виде Arrow-строк, импортировать в другую таблицу или
посчитать по ней распределение значений.

## Методы

Сообщения лежат в существующем protobuf-пакете `mdtpdb.flight` и используют
префикс `Node`, чтобы не смешиваться с публичным typed control API.

| Метод | Транспорт | Результат |
|---|---|---|
| `NodeListTableFilesRequest` | Typed read (`FlightDescriptor.command` + `Any`) | Arrow-таблица, одна строка на parquet-файл |
| `NodeGetTableStatsRequest` | Typed read | Arrow-таблица, одна строка на колонку |
| `NodeExportTableFileRequest` | Typed read | Arrow-таблица со строками выбранной части |
| `NodeImportTableFileRequest` | Typed `DoPut`, Arrow-таблица в потоке | `Any(CommandResult)` с detail `NodeImportTableFileResult` |

### `NodeListTableFilesRequest`

Поля: `database`, `schema`, `table`, необязательный `partition`.

Колонки результата:

- `database`, `schema`, `table`;
- `partition` (`null` для непартиционированной таблицы);
- `file` — относительный путь внутри папки таблицы, его удобно передавать в
  export/stats;
- `path` — абсолютный путь на ноде;
- `size_bytes`, `rows`, `row_groups`;
- `exists`.

Метаданные партиций по-прежнему доступны через SQL-представление
`mdp.table_partitions`. Этот метод перечисляет именно parquet-файлы, входящие
в манифест таблицы.

Внешние/Hive- и S3-таблицы пока не поддерживаются этим внутренним file API;
поддерживаются managed local и зарегистрированные local-folder таблицы.

### `NodeGetTableStatsRequest`

Поля:

- `database`, `schema`, `table` — обязательные либо из текущей сессии;
- `file` — необязательное относительное имя файла из `NodeListTableFiles`;
  пустое значение означает всю таблицу;
- `columns` — необязательное подмножество колонок;
- `sample_rows` — необязательное; отсутствует = 100000, `0` = полный скан;
- `top_k` — необязательное; отсутствует или `0` = 10 самых частых значений.

Колонки результата:

- `database`, `schema`, `table`, `file` (`null` для статистики всей таблицы);
- `column`, `data_type`;
- `rows`, `sampled_rows`, `null_count`, `distinct_count`;
- `top_values` — JSON-список `[{"value": "...", "count": N}, ...]`;
- `full` — были ли прочитаны все строки.

Статистика диагностическая и не сохраняется в каталоге. `distinct_count` и
`top_values` описывают выбранку, если `full=false`.

### `NodeExportTableFileRequest`

Поля: `database`, `schema`, `table`, `file`.

Возвращает Arrow-таблицу со строками ровно этого parquet-файла. Схема — схема
данных таблицы. Это row-level экспорт: импорт на целевом узле создаёт новый
parquet-файл и не сохраняет исходные байты файла или границы row group.

### `NodeImportTableFileRequest`

Поля: `database`, `schema`, `table`, `mode` (`append` по умолчанию или
`overwrite`), необязательный `request_id`.

Запрос отправляется в `FlightDescriptor.command` операции `DoPut`; тело
потока — Arrow-таблица со строками. Действует обычная семантика Flight
ingestion:

- отсутствующая целевая таблица создаётся при наличии `CREATE`;
- для существующей таблицы требуется `INSERT`;
- `overwrite` заменяет манифест таблицы импортированной частью;
- партиционированные цели проходят обычную маршрутизацию ingestion по
  партициям.

Ответ `DoPut` — `Any`-обёртка `CommandResult`; его `detail` —
`NodeImportTableFileResult` с полями `database`, `schema`, `table`, `file`,
`rows`, `bytes`.

## Python-клиент

```python
from mdtpdb_client import MdtpFlightClient

with MdtpFlightClient("grpc://127.0.0.1:8815") as client:
    client.login(user="admin", password="secret", database="main")

    files = client.typed.node_list_table_files(
        "events", schema="public"
    )
    file_name = files["file"][0].as_py()

    part = client.typed.node_export_table_file(
        "events", file_name, schema="public"
    )
    stats = client.typed.node_get_table_stats(
        "events", schema="public", file=file_name
    )

    result = client.typed.node_import_table_file(
        part,
        "events_copy",
        database="main",
        schema="public",
        mode="overwrite",
    )
    print(result["rows"])
```

`NodeListTableFiles`, `NodeGetTableStats` и `NodeExportTableFile` требуют
`SELECT` на таблицу. `NodeImportTableFile` использует существующие проверки
ingestion (`CREATE` для новой таблицы, `INSERT` для существующей).

Read-команды также можно отправлять напрямую через
`client.typed.read(request)` / raw Flight; сгенерированные protobuf-сообщения
экспортируются как `mdtpdb_client.MdtpFlight_pb2`.
