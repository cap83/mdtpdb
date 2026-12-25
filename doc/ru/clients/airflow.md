# Airflow

Общая wire-матрица: [совместимость типов](../type-compatibility.md). Контракт: [система типов](../type-system.md).

Область: `mdtpdb-airflow` — `MdtpdbFlightHook` и
`MdtpdbFlightLoadOperator`.

Airflow — **загрузчик**, он не предоставляет типизированный read API. Оператор
читает Parquet, CSV или JSONL в одну Arrow-таблицу и отправляет её через Arrow
Flight.

- Для новой таблицы сервер берёт схему из Arrow. Строки создают `VARCHAR`;
  расширенные скалярные типы не выводятся автоматически. Создайте целевую
  таблицу через SQL `CREATE TABLE` до загрузки extended-типов.
- В существующую таблицу передавайте расширенные скаляры строками
  (`UHUGEINT`, `BIGNUM`, `TIME_NS`, `TIMETZ`, `TIMESTAMP_*`, `INTERVAL`, `BIT`,
  `UNION` JSON, `GEOMETRY` WKT, `VARIANT` JSON). `HUGEINT` можно передать как
  Decimal(38,0) или строкой.
- Расширенные массивы должны прийти как Arrow list of strings (JSON-строки для
  элементов UNION/VARIANT, WKT для geometry); они сохраняются логически как
  нативный массив DuckDB и отдаются текстовыми массивами.
- Оператор не проверяет типы целевых колонок; несовпадение схемы/типа сообщает
  MDTPDB.

`mdp.union` и `mdp.geometry` — не исполняемые DDL-алиасы; скрипт целевой
таблицы получайте через `mdp_get_ddl`.
