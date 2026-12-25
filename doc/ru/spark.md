# Поддержка Spark

Поведение типов для новых типов: [Spark](clients/spark.md).

В репозитории есть опциональный Spark sink:
[`packages/mdtpdb-spark`](../../packages/mdtpdb-spark/README.md). Он реализует
формат Spark `DataFrameWriter` с именем `mdtpdb` и загружает батчи через
Arrow Flight `do_put` MDTPDB. Загрузка не идёт через PostgreSQL DML.

## Проверенный стек

- Java 17;
- Apache Spark 3.5.10, Scala 2.12.18;
- Arrow 12.0.1 из состава Spark 3.5;
- MDTPDB с включённым Flight.

Spark driver и executor'ам нужен direct-buffer access:

```bash
export JAVA_TOOL_OPTIONS="--add-opens=java.base/java.nio=ALL-UNNAMED"
```

Для кластера пропишите ту же опцию в `spark.driver.extraJavaOptions` и
`spark.executor.extraJavaOptions`.

## Поведение коннектора

```python
df.write.format("mdtpdb") \
  .mode("append") \
  .option("mdtpdb.host", "127.0.0.1") \
  .option("mdtpdb.port", "8815") \
  .option("mdtpdb.database", "demo") \
  .option("mdtpdb.schema", "public") \
  .option("mdtpdb.table", "orders") \
  .option("mdtpdb.user", "admin") \
  .option("mdtpdb.password", "secret") \
  .save()
```

- `append` отправляет Flight-батчи в режиме append.
- `overwrite` сводит запись к одной Spark-партиции, первый батч отправляет с
  `mode=overwrite`, последующие — с `mode=append`; пустой DataFrame заменяет
  таблицу на таблицу из 0 строк. Flight-overwrite секционированных таблиц
  MDTPDB сервер не поддерживает.
- `error` / `ErrorIfExists` проверяет существование таблицы через Flight и
  падает, если таблица уже есть.
- `ignore` пропускает запись, если таблица уже есть.
- Поддерживаются колонки boolean, byte, short, int, long, float, double,
  string, binary, date, timestamp, timestamp_ntz и decimal.
- Вложенные struct, array и map отклоняются.
- Чтение и Structured Streaming не реализованы; для чтения используйте Spark
  JDBC, для потоков — коннектор источника (например, Kafka).
- `insertInto`, интеграция с каталогом `saveAsTable` и `partitionBy` не
  реализованы.

Каждая Spark-запись получает случайный write id; стабильные Flight request id
вычисляются из write id, целевой таблицы, id Spark-партиции и номера батча.
Повторное выполнение той же задачи идемпотентно для тех же батчей; доставка
остаётся at-least-once, а не транзакционным exactly-once.

## Пример и ручная проверка

В репозитории есть PySpark-пример и инструкция сборки shaded JAR:
[`examples/spark`](../../examples/spark/README.md). Бенчмарк чтения,
трансформации и записи 1 млн строк описан в
[результатах Spark ETL](spark-performance.md), скрипт — в
[`examples/spark/perf`](../../examples/spark/perf/README.md). На тестовом
стенде 4070 Spark 3.5.10 установлен в
`/home/anton/tools/spark-3.5.10-bin-hadoop3`, окружение подключается через
`/home/anton/spark-dev/env.sh`.

Функциональная проверка включает:

- DataFrame на 1000 строк с 4 партициями и `mdtpdb.batch.size=300`;
- типы integer, string, boolean, double, date, timestamp, decimal и binary;
- режимы append, overwrite, ErrorIfExists, Ignore и пустой overwrite;
- 1000 строк после первого append и затем ожидаемое состояние по режимам;
- в `mdp.dml_queue` нет строк для тестовой таблицы.

Артефакты теста Spark лежат в базе `spark_demo`.
