# Совместимость инструментов

Эта страница — точка входа по совместимости клиентов и BI-инструментов. Она
связывает инструменты из тестовой матрицы с проверенными сценариями и текущим
отчётом по проверенным DAX-функциям Power BI.

## Оглавление

- [Что мы тестируем](#что-мы-тестируем)
- [Поведение типов в клиентах](#поведение-типов-в-клиентах)
- [SQL-клиенты](#sql-клиенты)
- [Arrow Flight SQL JDBC](#arrow-flight-sql-jdbc)
- [dbt](#dbt)
- [SQLAlchemy](#sqlalchemy)
- [Superset](#superset)
- [Airflow](#airflow)
- [Kafka](#kafka)
- [Spark](#spark)
- [DBeaver](#dbeaver)
- [Power BI DirectQuery](#power-bi-directquery)
  - [Проверенные DAX-функции](#проверенные-dax-функции)

## Что мы тестируем

| Область | Инструменты | Что проверяется |
| --- | --- | --- |
| PostgreSQL wire-клиенты | `psql`, JDBC/pgJDBC, `psycopg` | Аутентификация, simple и extended protocol, catalog-запросы, транзакции, отмена, DML и prepared statements |
| Arrow Flight SQL JDBC | DBeaver (подключение Flight SQL), Python `pyarrow` | Prepared statements, Flight ingest и метаданные типов; ограничение JSON описано ниже |
| Каталог и SQL-поверхность | `psql`, JDBC/pgJDBC, DBeaver | `pg_catalog`/`information_schema`, DDL, команды каталога, метаданные типов и SQL-совместимость |
| SQL-трансформации | dbt Core (`dbt-postgres`) | `debug`, view/table-модели, seed, snapshot, generic data tests и incremental-модели с макросами совместимости из репозитория |
| Python SQL toolkit | SQLAlchemy Core (`mdtpdb-sqlalchemy`) | Подключение через psycopg, отражение схем/таблиц/вью/колонок, parameterized SELECT, DML с `WAIT` и документированные границы транзакций |
| BI и SQL UI | Apache Superset 6.1 (`mdtpdb-superset`) | Подключение к базе, SQL Lab, reflection table dataset, создание графика и выполнение запроса графика |
| Оркестрация | Apache Airflow (`mdtpdb-airflow`) | Flight-загрузка через `MdtpdbFlightLoadOperator`, connection type `mdtpdb`, идемпотентные request id и пример DAG |
| Потоковая загрузка | Apache Kafka Connect (`mdtpdb-kafka-connect`) | Flight sink для schemaful-записей, маппинг topic→table, ожидание батча и идемпотентные request id |
| Пакетная обработка | Apache Spark 3.5 (`mdtpdb-spark`) | `DataFrameWriter` Flight sink, режимы append/overwrite/ignore, примитивные и логические типы колонок |
| GUI/SQL UI | DBeaver | Ручные проверки подключения, просмотра метаданных, DDL/SQL editor и редактирования данных |
| BI-коннектор | Встроенный PostgreSQL-коннектор Power BI Desktop | DirectQuery-подключение, обнаружение типов Npgsql, сброс сессии и базовые запросы отчётов |
| BI semantic layer | Локальный SSAS Power BI Desktop | Ручное покрытие DAX через локальный Analysis Services |

## Поведение типов в клиентах

Поведение типов для поддерживаемых типов по клиентам описано в
[поведении типов в клиентах](clients/README.md). Оно покрывает PostgreSQL,
Flight SQL и Arrow-представления там, где они отличаются от базового маппинга
PostgreSQL.

## SQL-клиенты

`psql` и JDBC/pgJDBC — обязательные тестовые клиенты; `psycopg` покрыт
протокольными и интеграционными тестами. См.
[руководство по integration SQL-тестам](../../tests/integration_sql/README.md),
[руководство пользователя](user-guide.md) и [SQL reference](sql-reference.md).

## Arrow Flight SQL JDBC

DBeaver также может подключаться через Apache Arrow Flight SQL JDBC-драйвер
(`org.apache.arrow.driver.jdbc.ArrowFlightJdbcDriver`). Через этот путь
работают prepared statements, Flight ingest и DML.

### Ограничение метаданных JSON

Проверено 2026-12-25 на Arrow Java: сервер отдаёт JSON как Arrow
`extension<arrow.json>` и сохраняет `JSON` в DuckDB/каталоге/Parquet, но Arrow
Flight SQL JDBC сообщает колонку как JDBC `VARCHAR`. Поэтому DBeaver
показывает `varchar(65535)`.

Это разрыв в маппинге upstream-драйвера, а не понижение типа на сервере:

- В Arrow Java v20.0.0 (2026-11-21) есть `JsonType`/`JsonVector` из
  [PR #1303](https://github.com/apache/arrow-java/pull/1303), но это поддержка
  векторного слоя; PR не добавляет JSON в JDBC metadata/accessor.
- Flight SQL JDBC core по-прежнему маппит Arrow `Utf8` в
  `java.sql.Types.VARCHAR` в
  [`SqlTypes`](https://github.com/apache/arrow-java/blob/main/flight/flight-sql-jdbc-core/src/main/java/org/apache/arrow/driver/jdbc/utils/SqlTypes.java),
  а [`ConvertUtils`](https://github.com/apache/arrow-java/blob/main/flight/flight-sql-jdbc-core/src/main/java/org/apache/arrow/driver/jdbc/utils/ConvertUtils.java)
  специально обрабатывает только `UuidType`; `arrow.json` откатывается к
  storage-типу `Utf8`.
- Поддержка UUID в JDBC уже смержена ([PR #930](https://github.com/apache/arrow-java/pull/930));
  эквивалентного JSON-специфичного JDBC PR/issue в открытом трекере на момент
  проверки не найдено. Общая работа с JDBC metadata, например
  [`DatabaseMetaData.getTypeInfo` PR #1391](https://github.com/apache/arrow-java/pull/1391),
  маппинг JSON не меняет.

Следствия и обход:

- JSON-значения через Arrow Flight SQL JDBC читаются как строки; серверное
  хранение JSON, валидация и Flight `arrow.json` при этом не страдают.
- Для корректного определения типа и JSON OID 114 / Python `dict` в DBeaver
  используйте подключение через PostgreSQL Wire JDBC (или `psql`/`psycopg`), а
  не Flight SQL.
- Не ориентируйтесь на `varchar(65535)` из DBeaver как на описание типа колонки
  MDTPDB.

## dbt

dbt Core подключается через стандартный адаптер `dbt-postgres`. Проверенный
стек — `dbt-core 1.11.17` и `dbt-postgres 1.11.0`:

- материализации `view`, `table` и generic data tests работают со штатным
  адаптером;
- seed, timestamp snapshots и incremental-модели `delete+insert`/`append`
  используют макросы совместимости из
  [`examples/dbt`](../../examples/dbt/README.md): постоянный DML завершается
  `WAIT`, вставки seed ждут завершения, update/insert snapshot выполняются
  отдельными запросами, а staging использует catalog-таблицу вместо session
  `TEMP`;
- `incremental_strategy: merge` перенаправляется на full-row delete+insert
  (нативный `MERGE` не реализован); partial-update merge-конфиги отклоняются;
- `microbatch` использует этот merge-alias на каждом event-time батче и
  удаляет per-batch staging; snapshot `check`-стратегии пока не
  сертифицированы.

dbt открывает транзакции, но `BEGIN`/`COMMIT`/`ROLLBACK` в MDTPDB — это
протокольные теги без ACID-отката. DDL и поставленный в очередь DML применяются
сразу. См. [поддержку dbt](dbt.md) — там описаны проверенный объём, границы
транзакций и серверная совместимость.

## SQLAlchemy

SQLAlchemy Core подключается через опциональный диалект `mdtpdb-sqlalchemy`,
который оборачивает PostgreSQL-диалект SQLAlchemy для `psycopg`. Проверенный
путь — SQLAlchemy 2.1.10 и psycopg 3:

- схемы, таблицы, вью и колонки отражаются из метаданных MDTPDB;
- parameterized `SELECT` идёт через PostgreSQL extended protocol;
- постоянные `INSERT`, `UPDATE` и `DELETE` компилируются с `WAIT`, поэтому
  запрос возвращается только после завершения поставленной в очередь мутации;
  многострочные вставки отправляются через `executemany`;
- метаданные primary key, foreign key, индексов, unique/check-ограничений и
  комментариев пусты, потому что MDTPDB не моделирует такие объекты.

Команды `BEGIN`, `COMMIT`, `ROLLBACK` и savepoint принимаются, но не дают
ACID-изоляцию и откат постоянного DML MDTPDB. `RETURNING` не поддерживается.
Диалект рассчитан на SQLAlchemy Core; полное поведение ORM не заявляется.
См. [поддержку SQLAlchemy](sqlalchemy.md) — там описаны мотивация, проверенный
набор типов, границы транзакций и осознанные не-цели.

## Superset

Apache Superset 6.1 использует опциональный пакет совместимости
`mdtpdb-superset` для SQLAlchemy 1.4. Проверенный путь:

- подключение через SQLAlchemy-диалект `mdtpdb` и engine spec `mdtpdb`
  Superset (отображается как MDTPDB);
- список схем и таблиц, SQL Lab и `pg_backend_pid()`;
- создание table dataset с отражёнными колонками и типами;
- создание простого графика и выполнение его запроса.

Superset 6.1 закрепляет SQLAlchemy 1.4. Пакет нужен потому, что штатный
PostgreSQL-диалект в reflection использует функции и типы, которых нет в
MDTPDB. Метаданные ограничений и индексов возвращаются пустыми. Superset — это
read/query UI; загрузка остаётся операцией Arrow Flight. См.
[поддержку Superset](superset.md) и
[README пакета](../../packages/mdtpdb-superset/README.md).

## Airflow

Apache Airflow 3.4.1 использует опциональный пакет `mdtpdb-airflow`.
Проверенный путь:

- connection type `mdtpdb` на базе `MdtpdbFlightHook`;
- `MdtpdbFlightLoadOperator`, который читает локальный Parquet/CSV/JSONL и
  вызывает Arrow Flight `do_put`;
- режимы `append` и `overwrite`, опциональное сжатие потока `lz4`/`zstd` и
  идемпотентный `request_id`, derived из DAG run, task, map index, пути
  источника и таблицы.

Загрузка через Airflow не использует PostgreSQL DML. Целевая база должна
существовать; таблица создаётся Flight-загрузкой при первом `do_put`. Upsert/
merge через Flight не поддерживается. См. [поддержку Airflow](airflow.md) и
[пример](../../examples/airflow/README.md).

## Kafka

Apache Kafka 4.4.0 используется с Kafka Connect 4.4.0 и опциональным sink
`mdtpdb-kafka-connect`. Проверенный путь:

- schemaful-значения Kafka Connect (JSON с `schemas.enable=true` или
  Avro/Protobuf) преобразуются в Arrow;
- батчи пишутся через Arrow Flight `do_put` в режиме append;
- offset коммитится только после подтверждения Flight;
- таблица по умолчанию = имя topic, с опциональным `mdtpdb.table` и
  подстановкой `${topic}`;
- идемпотентный request id вычисляется из целевой таблицы и Kafka offsets.

Загрузка не использует PostgreSQL DML. Вложенные схемы в этой версии не
поддерживаются. См. [поддержку Kafka](kafka.md),
[пример](../../examples/kafka/README.md),
[результаты теста на 10 млн записей](kafka-performance.md) и
[скрипты воспроизведения](../../examples/kafka/perf/README.md).

## Spark

Apache Spark 3.5.10 со Scala 2.12 используется с опциональным sink
`mdtpdb-spark` для `DataFrameWriter`. Проверенный путь:

- `df.write.format("mdtpdb")` с `mdtpdb.table` и параметрами подключения Flight;
- режимы append, overwrite, ErrorIfExists и Ignore;
- плоские примитивные и логические колонки (boolean, целые, floating point,
  string, binary, date, timestamp, timestamp_ntz, decimal);
- task-локальная конвертация в Arrow и отправка батчей через Flight `do_put`;
- стабильные request id для повторяемых Spark-задач.

Загрузка не использует PostgreSQL DML. Чтение и Structured Streaming в этой
версии не поддерживаются; для чтения используйте Spark JDBC. См.
[поддержку Spark](spark.md), [пример](../../examples/spark/README.md),
[результаты Spark ETL](spark-performance.md) и
[скрипт воспроизведения](../../examples/spark/perf/README.md).

## DBeaver

DBeaver — тестируемый GUI/SQL-интерфейс. Ручные проверки включают подключение и
метаданные каталога, DDL, SQL editor, транзакции и построчное редактирование
данных. См. [руководство пользователя](user-guide.md) и раздел
[«Большие таблицы в DBeaver»](user-guide.md#большие-таблицы-в-dbeaver).

DBeaver при генерации PostgreSQL DDL использует внутренние имена array-типов
PostgreSQL (`_bool`, `_int4`, `_numeric`). MDTPDB принимает их в
`CREATE TABLE` и `CREATE TEMP TABLE` как алиасы `BOOLEAN[]`, `INTEGER[]`,
`DECIMAL[]` и других поддерживаемых array-типов. DBeaver может терять
модификаторы элемента и дополнительные размерности в сгенерированном DDL; для
точного скрипта используйте `mdp_get_ddl`. Для расширенных типов
PostgreSQL-типы отображения `mdp.union` и `mdp.geometry` обобщённые:
сгенерированный DDL может потерять сигнатуру union и CRS геометрии. Для таких
колонок также используйте `mdp_get_ddl`. Flight SQL JDBC-драйвер показывает
массивы только как общий `ARRAY`, поэтому для этого подключения ограничение
DBeaver такое же.

## Power BI DirectQuery

Power BI Desktop подключается через встроенный PostgreSQL-коннектор. Проверены
базовые сценарии DirectQuery: настройка подключения и обнаружение типов Npgsql,
настройка сессии (`DISCARD ...`), загрузка таблиц, простые агрегаты и фильтры,
извлечение дат (`YEAR()` отправляется как PostgreSQL `extract`). Текущие ручные
проверки выполнены в Power BI Desktop 2.161.851.0 (26.12). См.
[руководство пользователя](user-guide.md#power-bi-directquery-базовая-совместимость).

### Проверенные DAX-функции

Ручной DAX-харнесс подключается к локальному Analysis Services, который
запускает Power BI Desktop, и выполняет JSON-манифест `EVALUATE`-запросов.
Текущий отчёт:
[`powerbi-dax-coverage.md`](powerbi-dax-coverage.md) (английская версия:
[`../powerbi-dax-coverage.md`](../powerbi-dax-coverage.md)).

Проверенный набор сейчас:

| Категория | Проверенные функции |
| --- | --- |
| Aggregation | `SUM`, `AVERAGE`, `MIN`, `MAX`, `COUNTROWS`, `DISTINCTCOUNT`, `COUNT`, `COUNTA`, `SUMX`, `MAXX` |
| Math and trigonometry | `DIVIDE`, `ROUND`, `POWER`, `SQRT`, `INT`, `MOD`, `TRUNC`, `SIGN`, `ROUNDDOWN`, `ROUNDUP`, `ABS` |
| Date and time | `YEAR`, `MONTH`, `QUARTER`, `WEEKDAY`, `DAY`, `DATE`, `DATEDIFF`, `HOUR`, `MINUTE`, `SECOND`, `WEEKNUM`, `DATEVALUE` |
| Time intelligence | `DATEADD`, `TOTALYTD`, `SAMEPERIODLASTYEAR`, `PARALLELPERIOD` |
| Filter | `CALCULATE`, `FILTER`, `ALL`, `ALLEXCEPT`, `KEEPFILTERS`, `VALUES`, `DISTINCT`, `ALLSELECTED` |
| Table manipulation | `SUMMARIZE`, `SUMMARIZECOLUMNS`, `SELECTCOLUMNS`, `ADDCOLUMNS`, `TOPN` |
| Text | `UPPER`, `LEFT`, `LEN`, `CONCATENATE`, `CONTAINSSTRING`, `EXACT`, `LOWER`, `MID`, `RIGHT`, `TRIM` |
| Logical | `IF`, `AND`, `OR`, `NOT`, `SWITCH`, `ISBLANK` |
| Statistical | `STDEV.P`, `VAR.P` |

Статусы кейсов в отчёте разделены на три категории:

- `PASS` — Power BI вернул результат;
- `CLIENT-FOLD` — Power BI не свёл выражение и не отправил SQL в MDTPDB (это не
  ошибка MDTPDB);
- `SERVER-FAIL` — SQL дошёл до MDTPDB и упал уже на сервере.

Сейчас client-fold: `DATEDIFF`, `CONTAINSSTRING`, `ROUNDDOWN`, `HOUR`, `MINUTE`,
`SECOND`, `WEEKNUM`, `DATEVALUE`.
