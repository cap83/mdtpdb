# Поведение типов в клиентах

Раздел описывает, как клиенты MDTPDB работают с расширенными типами DuckDB
2.0.1: `HUGEINT`, `UHUGEINT`, `BIGNUM`/`VARINT`, `TIME_NS`, `TIMETZ`,
`TIMESTAMP_S`/`TIMESTAMP_MS`/`TIMESTAMP_NS`/`TIMESTAMPTZ_NS`, `INTERVAL`, `BIT`, `UNION`,
`GEOMETRY` и `VARIANT`. Общая wire-матрица — в
[совместимости типов](../type-compatibility.md), продуктовый контракт — в
[контракте системы типов](../type-system.md).

Общие правила:

- Расширенные скалярные типы создаются через SQL `CREATE TABLE`; Flight-клиенты
  дописывают или заменяют данные в существующей таблице.
- Массивы расширенных скалярных типов сохраняют нативный тип DuckDB в SQL,
  каталоге и `mdp_get_ddl`, но на границе протоколов отдаются текстовыми
  массивами: PostgreSQL `text[]`, Flight `list<string>`. Вложенные массивы —
  списки списков строк. Массивы pguint и ENUM сохраняют собственные
  PostgreSQL array OID.
- PostgreSQL показывает `UNION`/`GEOMETRY` обобщёнными текстовыми типами
  `mdp.union`/`mdp.geometry`; исполняемый DDL получайте через `mdp_get_ddl`.
- Значения всех новых типов доступны точным текстом через PostgreSQL-интерфейс;
  Arrow-клиенты получают нативный Arrow там, где он точен, и явные строковые
  extension-ы в остальных случаях.

Страницы клиентов:

- [Python-клиент](python-client.md)
- [SQLAlchemy](sqlalchemy.md)
- [Superset](superset.md)
- [Airflow](airflow.md)
- [Spark](spark.md)
- [Kafka Connect](kafka-connect.md)
- [psql / psycopg](psql-psycopg.md)
- [pgJDBC / DBeaver PostgreSQL](dbeaver-pgjdbc.md)
- [Flight SQL JDBC / DBeaver Flight SQL](flight-sql-jdbc.md)
- [dbt](dbt.md)
- [Power BI](powerbi.md)
