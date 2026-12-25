# Flight SQL JDBC / DBeaver Flight SQL

Общая wire-матрица: [совместимость типов](../type-compatibility.md). Контракт: [система типов](../type-system.md).

Область: Arrow Flight SQL через Arrow Flight SQL JDBC-драйвер / подключение
DBeaver Flight SQL.

Flight SQL передаёт Arrow, а не PostgreSQL OID. Сервер использует те же
Arrow-типы, что и Python-клиент:

- нативный Arrow: `HUGEINT` (`decimal128`), `TIME_NS`,
  `TIMESTAMP_S`/`MS`/`NS`, `INTERVAL`, `UNION` (sparse union), `GEOMETRY`
  (binary с geoarrow-метаданными);
- строки/extension-ы: `UHUGEINT`, `BIGNUM`/`VARINT`, `TIMETZ`, `BIT`,
  `VARIANT`;
- расширенные массивы: `list<string>` (вложенные — списки списков строк).

JDBC-драйвер сам переводит эти Arrow-типы в JDBC-значения; его type map может
отдавать строковые extension-ы как `VARCHAR`, geometry — как `VARBINARY`, и
может не поддерживать Arrow union или все time units. Этот путь не передаёт
custom-имена PostgreSQL-типов `mdp.*`. Для метаданных типов PostgreSQL
используйте PostgreSQL JDBC, а для нативных Arrow-типов — Python Arrow-клиент.

Этот путь не входит в автоматическую матрицу новых типов 0.7.2; известное
ограничение JSON во Flight SQL JDBC по-прежнему описано в
[совместимости инструментов](../tool-compatibility.md).
