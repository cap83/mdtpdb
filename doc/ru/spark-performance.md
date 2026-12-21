# Нагрузочный тест Spark ETL

Измерения выполнены на тестовом стенде 4070:

- MDTPDB 0.5.3, Apache Spark 3.5.10, Scala 2.12.18, Java 17;
- `mdtpdb-spark` 0.1.0;
- PostgreSQL JDBC driver 42.7.15 для чтения через Spark JDBC;
- Spark `local[4]`, driver memory 2 GiB;
- 1 000 000 строк;
- JDBC-чтение с 8 партициями;
- Flight-запись с `mdtpdb.batch.size=100000` и Spark `overwrite`.

Пример генерирует исходную таблицу через Spark и загружает её через Flight
sink, затем читает её обратно через Spark JDBC, трансформирует в Spark SQL и
пишет результат во вторую Flight-таблицу. Путь чтения — JDBC, путь записи —
Arrow Flight без PostgreSQL DML.

## Конвейер

Источник `spark_demo.public.orders_source`:

```text
id          int
status      string
amount      double
event_date  date
active      boolean
```

SQL-трансформация:

```sql
SELECT
  id,
  upper(status) AS status,
  amount,
  round(amount * 1.2, 2) AS gross_amount,
  CASE WHEN amount >= 500 THEN 'high' ELSE 'normal' END AS tier,
  event_date,
  active
FROM orders_source
```

Целевая таблица `spark_demo.public.orders_transformed` содержит id, status,
amount, gross_amount, tier, event_date и active.

## Тайминги

Пять запусков на одном и том же наборе из 1 000 000 строк:

| Этап | Диапазон | Медиана |
|---|---:|---:|
| Генерация источника + Flight-запись | 2.813–3.149 с | 2.859 с |
| Spark JDBC read + count | 2.917–3.271 с | 3.152 с |
| Spark SQL transform + count | 0.525–0.646 с | 0.607 с |
| Flight-запись результата | 1.920–2.192 с | 1.933 с |
| Чтение + трансформация + запись | 5.449–6.153 с | 5.766 с |
| Вместе с генерацией/записью источника | 8.788–9.444 с | 9.233 с |

Сквозная скорость ETL-записи — около 173 000 строк/с (1 млн строк за
5.766 с по медиане); на самом этапе Flight-записи — около 517 000 строк/с.
Запись источника — около 350 000 строк/с.

Количество строк проверено через `count(*)`: в источнике и результате по
1 000 000 строк. В `mdp.dml_queue` для `orders_source` и
`orders_transformed` — 0 строк.

## Parquet

Запись источника и результата использует Spark `overwrite`, который сводится
к одной Spark-партиции: первый батч на 100 000 строк идёт с
`mode=overwrite`, последующие — с `mode=append`. Итоговые активные файлы:

| Таблица | Активных файлов | Активных байт |
|---|---:|---:|
| `spark_demo.public.orders_source` | 10 | 6 552 647 (~6.25 MiB) |
| `spark_demo.public.orders_transformed` | 10 | 6 749 267 (~6.44 MiB) |

`mdp.table_sizes` может учитывать файлы, ожидающие удаления после повторных
overwrite; активные файлы — это строки `mdp.compaction_files` со
`state = 'manifest'`.

## Воспроизведение

Скрипты и настройка лежат в
[`examples/spark/perf`](../../examples/spark/perf/README.md). Измеренная
команда:

```bash
spark-submit \
  --master local[4] \
  --conf spark.driver.memory=2g \
  --jars /home/anton/mdtpdb-spark/target/mdtpdb-spark-0.1.0.jar,/home/anton/spark-dev/postgresql-42.7.15.jar \
  examples/spark/perf/run_etl.py
```

Артефакты теста остались в `spark_demo`: `orders_source` и
`orders_transformed`, по 1 000 000 строк.

## Сжатие Flight-потока

В этой версии Spark-коннектор не предоставляет сжатие Flight-потока: в
Arrow Flight Java 12 нет `IpcWriteOptions`-опции сжатия для клиентского
`do_put`. Сервер принимает сжатые Flight-потоки от клиентов, которые это
умеют (например, Python/Airflow), но Spark-путь отправляет несжатые
Arrow-батчи. Сжатие Parquet задаётся сервером MDTPDB и в тестах было SNAPPY.
